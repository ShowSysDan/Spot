from __future__ import annotations

import logging
import socket
import threading
import time
from sqlalchemy.exc import IntegrityError

from .config import Config
from .db import session_scope
from .ingest import MalformedData, ingest_raw
from .models import Monitor
from .workers import WorkerRegistry

log = logging.getLogger("spot.listeners")

# Caps on a single line / datagram to bound memory. Lines longer than this
# are dropped (and logged as malformed).
MAX_LINE_BYTES = 8192
RECV_CHUNK = 4096
MAX_DATAGRAM = 8192
TCP_IDLE_TIMEOUT = 60.0
# Cap on simultaneous TCP connections per listener. Each connection gets its
# own handler thread; without a cap a misbehaving client (or a port scanner)
# could open connections until the process runs out of threads/memory.
MAX_TCP_CONNECTIONS = 32
# Connections waiting in the kernel while every handler slot is busy. Spot
# stops accepting (backpressure) instead of accepting and dropping, so a
# sender sees a slow or refused connect rather than silently lost lines.
TCP_BACKLOG = 64
# "All slots busy" is logged at most this often per listener.
BUSY_LOG_SECONDS = 30


class _BaseListener(threading.Thread):
    proto: str = ""

    def __init__(self, monitor_id: int, monitor_name: str, port: int,
                 value_regex: str | None = None, kind: str = "numeric"):
        super().__init__(daemon=True, name=f"{self.proto}-{monitor_name}-{port}")
        self.monitor_id = monitor_id
        self.monitor_name = monitor_name
        self.port = port
        self.value_regex = value_regex
        self.kind = kind
        # Named _stop_event (not _stop) so it can't shadow the private
        # Thread._stop() method that Python <= 3.12 calls from join()/is_alive().
        self._stop_event = threading.Event()
        self._sock: socket.socket | None = None

    def stop(self) -> None:
        self._stop_event.set()
        try:
            if self._sock:
                self._sock.close()
        except Exception:
            pass

    def _ingest_line(self, line: bytes, src: str) -> None:
        if not line or self._stop_event.is_set():
            return  # stopped (disabled / deleted): don't store lines still buffered
        if len(line) > MAX_LINE_BYTES:
            log.warning("dropping oversized %s line (%d bytes) monitor=%s src=%s",
                        self.proto, len(line), self.monitor_name, src)
            return
        text = line.decode("utf-8", errors="replace").strip()
        if not text:
            return
        try:
            ingest_raw(self.monitor_id, self.monitor_name, text, src,
                       regex=self.value_regex, kind=self.kind)
        except MalformedData:
            pass  # already logged
        except IntegrityError:
            # The monitor was deleted while lines were in flight.
            log.debug("%s line for a deleted monitor dropped monitor=%s", self.proto, self.monitor_name)
        except Exception:
            log.exception("%s ingest error monitor=%s", self.proto, self.monitor_name)


class TCPListener(_BaseListener):
    proto = "tcp"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._slots = threading.BoundedSemaphore(MAX_TCP_CONNECTIONS)
        self._conns: set[socket.socket] = set()
        self._conns_lock = threading.Lock()

    def stop(self) -> None:
        super().stop()
        # Close live client sockets so their handler threads exit now rather
        # than lingering until TCP_IDLE_TIMEOUT.
        with self._conns_lock:
            conns = list(self._conns)
        for c in conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                c.close()
            except OSError:
                pass

    def run(self) -> None:
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("0.0.0.0", self.port))
            srv.listen(TCP_BACKLOG)
            srv.settimeout(1.0)
            self._sock = srv
            log.info("TCP listener started: monitor=%s port=%d", self.monitor_name, self.port)
        except OSError as e:
            log.error("TCP listener failed to bind monitor=%s port=%d err=%s",
                      self.monitor_name, self.port, e)
            return

        busy_logged = 0.0
        try:
            while not self._stop_event.is_set():
                # Take a handler slot first; while none is free, leave new
                # connections queued in the kernel (backpressure).
                if not self._slots.acquire(timeout=1.0):
                    if time.monotonic() - busy_logged > BUSY_LOG_SECONDS:
                        busy_logged = time.monotonic()
                        log.warning("TCP monitor=%s has %d connections open; new ones wait until "
                                    "one closes", self.monitor_name, MAX_TCP_CONNECTIONS)
                    continue
                try:
                    conn, addr = srv.accept()
                except socket.timeout:
                    self._slots.release()
                    continue
                except OSError:
                    self._slots.release()
                    break
                with self._conns_lock:
                    self._conns.add(conn)
                try:
                    threading.Thread(
                        target=self._handle_conn, args=(conn, addr), daemon=True,
                        name=f"tcp-conn-{self.monitor_name}",
                    ).start()
                except RuntimeError as e:  # can't start new thread
                    log.error("TCP monitor=%s cannot start a handler for %s:%s: %s",
                              self.monitor_name, addr[0], addr[1], e)
                    with self._conns_lock:
                        self._conns.discard(conn)
                    self._slots.release()
                    try:
                        conn.close()
                    except OSError:
                        pass
        finally:
            try:
                srv.close()
            except Exception:
                pass
            log.info("TCP listener stopped: monitor=%s port=%d", self.monitor_name, self.port)

    def _handle_conn(self, conn: socket.socket, addr) -> None:
        src = f"tcp:{addr[0]}:{addr[1]}"
        try:
            conn.settimeout(TCP_IDLE_TIMEOUT)
            buf = bytearray()
            discarding = False  # inside the rest of an over-long line
            while not self._stop_event.is_set():
                try:
                    chunk = conn.recv(RECV_CHUNK)
                except socket.timeout:
                    break
                except OSError:
                    break
                if not chunk:
                    break
                buf.extend(chunk)
                # Bound buffer; if a peer never sends a newline, drop and reset.
                while not self._stop_event.is_set():
                    nl = buf.find(b"\n")
                    if nl < 0:
                        break
                    line = bytes(buf[:nl])
                    del buf[:nl + 1]
                    if discarding:
                        discarding = False  # end of the over-long line: drop its tail
                        continue
                    self._ingest_line(line, src)
                if len(buf) > MAX_LINE_BYTES:
                    if not discarding:
                        log.warning("TCP line longer than %d bytes dropped monitor=%s src=%s",
                                    MAX_LINE_BYTES, self.monitor_name, src)
                    buf.clear()
                    discarding = True
            if buf and not discarding and not self._stop_event.is_set():
                self._ingest_line(bytes(buf), src)
        finally:
            with self._conns_lock:
                self._conns.discard(conn)
            self._slots.release()
            try:
                conn.close()
            except Exception:
                pass


class UDPListener(_BaseListener):
    proto = "udp"

    def run(self) -> None:
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("0.0.0.0", self.port))
            srv.settimeout(1.0)
            self._sock = srv
            log.info("UDP listener started: monitor=%s port=%d", self.monitor_name, self.port)
        except OSError as e:
            log.error("UDP listener failed to bind monitor=%s port=%d err=%s",
                      self.monitor_name, self.port, e)
            return

        try:
            while not self._stop_event.is_set():
                try:
                    data, addr = srv.recvfrom(MAX_DATAGRAM)
                except socket.timeout:
                    continue
                except OSError:
                    break
                src = f"udp:{addr[0]}:{addr[1]}"
                for raw in (data.splitlines() or [data]):
                    self._ingest_line(raw, src)
        finally:
            try:
                srv.close()
            except Exception:
                pass
            log.info("UDP listener stopped: monitor=%s port=%d", self.monitor_name, self.port)


class ListenerManager:
    """One TCPListener/UDPListener thread per enabled TCP/UDP monitor."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._workers: WorkerRegistry[_BaseListener] = WorkerRegistry()

    def start_enabled(self) -> None:
        with session_scope() as s:
            for m in s.query(Monitor).filter(Monitor.enabled.is_(True)).all():
                self.start_monitor(m.id, m.name, m.listener_type, m.port, m.value_regex,
                                   m.kind or "numeric")

    def start_monitor(self, monitor_id: int, name: str, listener_type: str,
                      port: int | None, value_regex: str | None = None,
                      kind: str = "numeric") -> None:
        if listener_type not in ("tcp", "udp") or not port:
            return
        cls = TCPListener if listener_type == "tcp" else UDPListener
        self._workers.spawn(monitor_id, lambda: cls(monitor_id, name, port, value_regex, kind))

    def stop_monitor(self, monitor_id: int) -> None:
        self._workers.stop(monitor_id)

    def shutdown(self) -> None:
        self._workers.shutdown()

    def status(self) -> dict[int, bool]:
        return self._workers.status()

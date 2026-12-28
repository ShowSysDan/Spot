"""Forward log monitors' lines to a syslog collector (e.g. FetchLog).

Each new label-only reading on a log monitor with "forward to syslog" on is
queued here and sent by one background thread as an RFC 5424 line:

    <PRI>1 2026-11-29T21:03:04.123456Z WDT_QLab qlab - - - GO 24 · intro music (Audio)

HOSTNAME is the monitor's name (spaces → _; for an amplifier's event log the
amplifier's name), APP-NAME the monitor's syslog app name. The destination (host:port, UDP/TCP, facility) is set once on
Setup → Logging and stored in the settings table.

Ingest never waits on the network: the queue is bounded and a full queue
drops lines (counted) instead of blocking a listener.
"""
from __future__ import annotations

import json
import logging
import queue
import re
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select

from .db import session_scope
from .logging_config import FACILITIES, SyslogSender, _FACILITY_MAP
from .models import DbAmp, Monitor, Setting

log = logging.getLogger("spot.logforward")

SETTING_KEY = "log_forward"
QUEUE_MAX = 10_000
# The queue is also capped by size, so an outage can't hold ~10k × 8 KiB.
QUEUE_MAX_BYTES = 8 * 1024 * 1024
# While the destination can't be reached, lines wait (up to the caps above)
# and a reconnect is tried this often instead of once per line.
RETRY_SECONDS = 15
# Per-monitor forwarding choices are re-read this often (and on save).
REFRESH_SECONDS = 30
MAX_LINE_BYTES = 8192
# App name when a monitor doesn't set one, by listener type ("spot-log" otherwise).
DEFAULT_APPS = {"qlab": "qlab", "dbamp": "dbamp", "firepanel": "firepanel"}
_NAME_RX = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass
class ForwardSettings:
    address: str = ""          # host:port (blank = forwarding off)
    protocol: str = "udp"      # udp | tcp
    facility: str = "local1"

    @classmethod
    def load(cls) -> "ForwardSettings":
        try:
            with session_scope() as s:
                row = s.get(Setting, SETTING_KEY)
                raw = row.value if row else None
        except Exception:
            log.exception("could not read log forwarding settings")
            return cls()
        if not raw:
            return cls()
        try:
            data = json.loads(raw)
        except ValueError:
            return cls()
        out = cls()
        for k in ("address", "protocol", "facility"):
            if isinstance(data.get(k), str):
                setattr(out, k, data[k].strip())
        if out.protocol not in ("udp", "tcp"):
            out.protocol = "udp"
        if out.facility not in FACILITIES:
            out.facility = "local1"
        return out

    def save(self) -> None:
        with session_scope() as s:
            row = s.get(Setting, SETTING_KEY)
            raw = json.dumps(asdict(self), sort_keys=True)
            if row is None:
                s.add(Setting(key=SETTING_KEY, value=raw))
            else:
                row.value = raw


def syslog_name(text: str | None, fallback: str) -> str:
    """A syslog HOSTNAME / APP-NAME token: printable ASCII, no spaces."""
    out = _NAME_RX.sub("_", (text or "").strip()).strip("_")
    return (out or fallback)[:48]


def utf8_clip(data: bytes, limit: int) -> bytes:
    """Cut to at most `limit` bytes without splitting a UTF-8 character (a
    broken sequence makes collectors decode the whole line as latin-1)."""
    if len(data) <= limit:
        return data
    return data[:limit].decode("utf-8", "ignore").encode("utf-8")


def frame(facility: str, hostname: str, app: str, ts: datetime, message: str) -> bytes:
    pri = _FACILITY_MAP.get(facility, _FACILITY_MAP["local1"]) * 8 + 6  # informational
    stamp = ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    msg = " ".join(message.split())  # one line
    line = f"<{pri}>1 {stamp} {hostname} {app} - - - {msg}"
    return utf8_clip(line.encode("utf-8", "replace"), MAX_LINE_BYTES)


def address_problem(address: str) -> str | None:
    """Why a host:port destination can't work, or None."""
    host, _, port = address.rpartition(":")
    host = host.strip("[]")
    if not host or not port.isdigit() or not 1 <= int(port) <= 65535:
        return "use host:port with a port from 1 to 65535"
    try:
        host.encode("idna")
    except UnicodeError:
        return f"“{host}” is not a valid host name"
    return None


class _PreframedSender(SyslogSender):
    """SyslogSender (reconnect, back-off, counters) for lines framed here."""

    def _frame(self, record: logging.LogRecord) -> bytes:
        import socket as _s
        data: bytes = record.spot_frame  # type: ignore[attr-defined]
        return data + b"\n" if self._sock_kind == _s.SOCK_STREAM else data


class LogForwarder(threading.Thread):
    def __init__(self) -> None:
        super().__init__(daemon=True, name="log-forwarder")
        self._q: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        # monitor id -> (hostname, app name); only monitors that forward.
        self._targets: dict[int, tuple[str, str]] = {}
        self._loaded = 0.0
        self._reload = threading.Event()
        self.settings = ForwardSettings()
        self._sender: _PreframedSender | None = None
        self._sender_key: tuple | None = None
        self._retry_at = 0.0
        self._bytes = 0           # approximate size of what's queued
        self.queued = 0
        self.dropped = 0
        # Totals for the life of the process (a sender is rebuilt per destination).
        self._sent_before = 0
        self._failed_before = 0
        self.last_error: str | None = None

    # -- called from ingest threads (must never block) -------------------------

    def submit(self, monitor_id: int, ts: datetime, label: str) -> None:
        size = len(label) + 64
        with self._lock:
            target = self._targets.get(monitor_id)
            if target is None:
                return
            if self._bytes + size > QUEUE_MAX_BYTES:
                self.dropped += 1
                return
            try:
                self._q.put_nowait((target, ts, label, size))
            except queue.Full:
                self.dropped += 1
                return
            self._bytes += size
            self.queued += 1

    def reload(self) -> None:
        """Monitors or settings changed: the worker re-reads them before its
        next line (refreshes only ever run on the worker, so an older
        snapshot can't overwrite a newer one)."""
        self._reload.set()

    # -- worker ---------------------------------------------------------------

    def stop(self) -> None:
        self._stop_event.set()

    def _refresh(self, force: bool = False) -> None:
        if self._reload.is_set():
            self._reload.clear()
            force = True
        if not force and time.monotonic() - self._loaded < REFRESH_SECONDS:
            return
        settings = ForwardSettings.load()
        targets: dict[int, tuple[str, str]] = {}
        if settings.address:
            try:
                with session_scope() as s:
                    rows = s.execute(select(
                        Monitor.id, func.coalesce(DbAmp.name, Monitor.name),
                        Monitor.syslog_app_name, Monitor.listener_type,
                    ).outerjoin(DbAmp, Monitor.dbamp_id == DbAmp.id).where(
                        Monitor.kind == "log", Monitor.syslog_forward.is_(True),
                        Monitor.enabled.is_(True))).all()
            except Exception:
                log.exception("could not read forwarding monitors")
                return
            for mid, name, app, ltype in rows:
                targets[mid] = (syslog_name(name, "spot"),
                                syslog_name(app, DEFAULT_APPS.get(ltype, "spot-log")))
        with self._lock:
            self._targets = targets
            self.settings = settings
        self._loaded = time.monotonic()

    def _get_sender(self) -> _PreframedSender | None:
        """The sender for the current destination; None while it's off or
        can't be reached (then retried every RETRY_SECONDS, not per line)."""
        st = self.settings
        key = (st.address, st.protocol)
        if not st.address:
            self._close_sender()
            return None
        if self._sender is not None and self._sender_key == key:
            return self._sender
        if self._sender_key != key:
            self._close_sender()
            self._sender_key = key
            self._retry_at = 0.0
            self.last_error = None
        if time.monotonic() < self._retry_at:
            return None
        problem = address_problem(st.address)
        try:
            if problem:
                raise OSError(problem)
            self._sender = _PreframedSender(st.address, st.protocol, st.facility, "spot")
            self.last_error = None
            log.info("log forwarding connected: %s %s", st.protocol, st.address)
        except Exception as e:  # OSError, and UnicodeError from a bad name
            self._retry_at = time.monotonic() + RETRY_SECONDS
            msg = str(e) or e.__class__.__name__
            if msg != self.last_error:
                log.warning("log forwarding destination %s unusable (retrying every %d s): %s",
                            st.address, RETRY_SECONDS, msg)
            self.last_error = msg
            return None
        return self._sender

    def _close_sender(self) -> None:
        if self._sender is not None:
            self._sent_before += self._sender.sent
            self._failed_before += self._sender.failed
            try:
                self._sender.close()
            except Exception:
                pass
        self._sender = None
        self._sender_key = None

    def _take(self) -> None:
        """Remove the head line from the queue (sent or given up on)."""
        item = self._q.get_nowait()
        with self._lock:
            self._bytes -= item[3]

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._run_once()
            except Exception:
                # Never let one bad line or destination end forwarding for good.
                log.exception("log forwarder error")
                self._stop_event.wait(1.0)
        self._close_sender()

    def _run_once(self) -> None:
        self._refresh()
        if self._q.empty():
            self._stop_event.wait(0.5)
            return
        if not self.settings.address:
            # Forwarding turned off: what's waiting is dropped.
            while not self._q.empty():
                self._take()
                with self._lock:
                    self.dropped += 1
            return
        sender = self._get_sender()
        if sender is None:
            # Unreachable: keep the lines (the queue caps bound them) and wait.
            self._stop_event.wait(1.0)
            return
        (hostname, app), ts, label, _size = self._q.queue[0]
        rec = logging.LogRecord("spot.logforward", logging.INFO, __file__, 0, "", None, None)
        rec.spot_frame = frame(self.settings.facility, hostname, app, ts, label)
        failed_before = sender.failed
        sender.handle(rec)
        if sender.failed > failed_before:
            # Lost connection: SyslogSender backs off; keep this line and wait.
            # New lines are dropped at submit() once the queue caps are hit.
            self.last_error = sender.last_error
            self._stop_event.wait(1.0)
            return
        self._take()

    def status(self) -> dict[str, Any]:
        with self._lock:
            s = self._sender
            return {
                "address": self.settings.address,
                "protocol": self.settings.protocol,
                "facility": self.settings.facility,
                "monitors": len(self._targets),
                "queued": self.queued,
                "waiting": self._q.qsize(),
                "dropped": self.dropped,
                "sent": self._sent_before + (s.sent if s else 0),
                "failed": self._failed_before + (s.failed if s else 0),
                "last_error": self.last_error or (s.last_error if s else None),
                "alive": self.is_alive(),
            }


_forwarder: LogForwarder | None = None


def start() -> LogForwarder:
    global _forwarder
    if _forwarder is None or not _forwarder.is_alive():
        _forwarder = LogForwarder()
        _forwarder.start()
    return _forwarder


def get() -> LogForwarder | None:
    return _forwarder


def submit(monitor_id: int, ts: datetime, label: str) -> None:
    f = _forwarder
    if f is not None:
        f.submit(monitor_id, ts, label)


def reload() -> None:
    f = _forwarder
    if f is not None:
        f.reload()

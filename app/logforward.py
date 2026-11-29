"""Forward log monitors' lines to a syslog collector (e.g. FetchLog).

Each new label-only reading on a log monitor with "forward to syslog" on is
queued here and sent by one background thread as an RFC 5424 line:

    <PRI>1 2026-11-29T21:03:04.123456Z WDT_QLab qlab - - - GO 24 · intro music (Audio)

HOSTNAME is the monitor's name (spaces → _), APP-NAME the monitor's syslog
app name. The destination (host:port, UDP/TCP, facility) is set once on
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

from sqlalchemy import select

from .db import session_scope
from .logging_config import FACILITIES, SyslogSender, _FACILITY_MAP
from .models import Monitor, Setting

log = logging.getLogger("spot.logforward")

SETTING_KEY = "log_forward"
QUEUE_MAX = 10_000
# Per-monitor forwarding choices are re-read this often (and on save).
REFRESH_SECONDS = 30
MAX_LINE_BYTES = 8192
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


def frame(facility: str, hostname: str, app: str, ts: datetime, message: str) -> bytes:
    pri = _FACILITY_MAP.get(facility, _FACILITY_MAP["local1"]) * 8 + 6  # informational
    stamp = ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    msg = " ".join(message.split())  # one line
    line = f"<{pri}>1 {stamp} {hostname} {app} - - - {msg}"
    return line.encode("utf-8", "replace")[:MAX_LINE_BYTES]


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
        self.queued = 0
        self.dropped = 0
        self.last_error: str | None = None

    # -- called from ingest threads (must never block) -------------------------

    def submit(self, monitor_id: int, ts: datetime, label: str) -> None:
        with self._lock:
            target = self._targets.get(monitor_id)
        if target is None:
            return
        try:
            self._q.put_nowait((target, ts, label))
            with self._lock:
                self.queued += 1
        except queue.Full:
            with self._lock:
                self.dropped += 1

    def reload(self) -> None:
        """Monitors or settings changed: re-read before the next line."""
        self._reload.set()
        self._refresh(force=True)

    # -- worker ---------------------------------------------------------------

    def stop(self) -> None:
        self._stop_event.set()

    def _refresh(self, force: bool = False) -> None:
        if not force and time.monotonic() - self._loaded < REFRESH_SECONDS:
            return
        settings = ForwardSettings.load()
        targets: dict[int, tuple[str, str]] = {}
        if settings.address:
            try:
                with session_scope() as s:
                    rows = s.execute(select(Monitor.id, Monitor.name, Monitor.syslog_app_name,
                                            Monitor.listener_type).where(
                        Monitor.kind == "log", Monitor.syslog_forward.is_(True),
                        Monitor.enabled.is_(True))).all()
            except Exception:
                log.exception("could not read forwarding monitors")
                return
            for mid, name, app, ltype in rows:
                targets[mid] = (syslog_name(name, "spot"),
                                syslog_name(app, "qlab" if ltype == "qlab" else "spot-log"))
        with self._lock:
            self._targets = targets
            self.settings = settings
        self._loaded = time.monotonic()

    def _get_sender(self) -> _PreframedSender | None:
        st = self.settings
        key = (st.address, st.protocol)
        if not st.address:
            self._close_sender()
            return None
        if self._sender is not None and self._sender_key == key:
            return self._sender
        self._close_sender()
        try:
            self._sender = _PreframedSender(st.address, st.protocol, st.facility, "spot")
            self._sender_key = key
            self.last_error = None
        except OSError as e:
            self.last_error = str(e)
            log.warning("log forwarding destination %s unusable: %s", st.address, e)
            return None
        return self._sender

    def _close_sender(self) -> None:
        if self._sender is not None:
            try:
                self._sender.close()
            except Exception:
                pass
        self._sender = None
        self._sender_key = None

    def run(self) -> None:
        self._refresh(force=True)
        try:
            while not self._stop_event.is_set():
                try:
                    item = self._q.get(timeout=1.0)
                except queue.Empty:
                    self._refresh()
                    continue
                self._refresh()
                sender = self._get_sender()
                if sender is None:
                    with self._lock:
                        self.dropped += 1
                    if self.last_error:
                        time.sleep(1.0)  # unusable destination: don't spin through the queue
                    continue
                (hostname, app), ts, label = item
                rec = logging.LogRecord("spot.logforward", logging.INFO, __file__, 0,
                                        "", None, None)
                rec.spot_frame = frame(self.settings.facility, hostname, app, ts, label)
                sender.handle(rec)
                if sender.last_error:
                    self.last_error = sender.last_error
        finally:
            self._close_sender()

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
                "sent": s.sent if s else 0,
                "failed": s.failed if s else 0,
                "last_error": (s.last_error if s and s.last_error else self.last_error),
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

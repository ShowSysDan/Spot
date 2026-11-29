"""QLab show control broadcast → Spot log monitors.

QLab 5 reports what happens in a workspace (GO, cues starting and stopping,
panics…) to any OSC client that asks with /listen. Over UDP it forgets a
client after 61 s of silence, so Spot re-sends /udpKeepAlive and /listen
every KEEPALIVE_SECONDS from the same socket it receives on (QLab replies to
the sender's address and port).

One QLabClient thread per enabled monitor with listener_type "qlab". Each
event becomes a label-only reading, e.g. "GO 24 · intro music (Audio)".
See https://qlab.app/docs/v5/networking/show-control-broadcast/
"""
from __future__ import annotations

import collections
import json
import logging
import socket
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from .config import Config
from .db import session_scope
from .ingest import MalformedData, store_reading
from .models import Monitor
from .osc import OSCError, decode_packet, encode_message
from .workers import WorkerRegistry

log = logging.getLogger("spot.qlab")

DEFAULT_PORT = 53000
# QLab drops idle UDP clients after 61 s; stay well inside that.
KEEPALIVE_SECONDS = 20
# QLab counts as "answering" while something arrived within this long.
ANSWER_GRACE_SECONDS = 2 * KEEPALIVE_SECONDS + 5
MAX_DATAGRAM = 65535
RECENT_EVENTS = 25
MAX_FIELD_CHARS = 200
# Resolve the QLab host again this often (DHCP, a renamed Mac).
RESOLVE_SECONDS = 300


@dataclass(frozen=True)
class Event:
    key: str          # what follows /qlab/event/workspace/ and /listen/
    label: str        # shown in the UI and at the start of each log line
    has_args: bool    # sends {number} {name} {uniqueID} {type}
    default: bool     # subscribed unless the monitor says otherwise


EVENTS: tuple[Event, ...] = (
    Event("go", "GO", True, True),
    Event("auditionGo", "Audition GO", True, True),
    Event("cue/start", "Start", True, True),
    Event("cue/stop", "Stop", True, True),
    Event("playhead", "Playhead", True, False),  # moves on every arrow key: off by default
    Event("pauseAll", "Pause All", False, True),
    Event("resumeAll", "Resume All", False, True),
    Event("panicAll", "Panic All", False, True),
    Event("stopAll", "Stop All", False, True),
    Event("hardStopAll", "Hard Stop All", False, True),
    Event("resetAll", "Reset All", False, True),
)
EVENT_MAP = {e.key: e for e in EVENTS}
DEFAULT_EVENTS = tuple(e.key for e in EVENTS if e.default)
_DETAIL_SUFFIXES = ("number", "name", "uniqueID", "type")
_EVENT_PREFIX = "/qlab/event/workspace/"


def parse_events(raw: str | None) -> tuple[str, ...]:
    """Monitor.qlab_events → known event keys, in catalogue order."""
    if raw is None:
        return DEFAULT_EVENTS
    wanted = {p.strip() for p in raw.split(",") if p.strip()}
    return tuple(e.key for e in EVENTS if e.key in wanted)


def _clip(v: Any) -> str:
    s = "" if v is None else str(v)
    s = " ".join(s.split())  # no newlines / tabs in a log line
    return s[:MAX_FIELD_CHARS]


def format_event(address: str, args: list[Any]) -> tuple[str | None, str | None]:
    """(event key, log line) for one QLab message; (None, None) to skip it.

    QLab sends each argument-carrying event twice over: one message with all
    four arguments and four single-argument copies (…/go/number etc.). Only
    the first is recorded.
    """
    if not address.startswith(_EVENT_PREFIX):
        return None, None
    rest = address[len(_EVENT_PREFIX):]
    ev = EVENT_MAP.get(rest)
    if ev is None:
        base, _, last = rest.rpartition("/")
        if last in _DETAIL_SUFFIXES and base in EVENT_MAP:
            return None, None  # single-argument duplicate
        detail = " ".join(_clip(a) for a in args[:4])
        return rest, _clip(f"{rest} {detail}".strip())
    if not ev.has_args:
        return ev.key, ev.label
    number, name, _uid, ctype = (list(args) + [None] * 4)[:4]
    number, name, ctype = _clip(number), _clip(name), _clip(ctype)
    line = ev.label
    line += f" {number}" if number else " (no number)"
    if name:
        line += f" · {name}"
    if ctype:
        line += f" ({ctype})"
    return ev.key, line


def listen_messages(events: tuple[str, ...], workspace: str | None) -> list[str]:
    """/listen for everything, or /listen/<event> per chosen event."""
    prefix = f"/workspace/{workspace}" if workspace else ""
    if set(events) >= {e.key for e in EVENTS}:
        return [f"{prefix}/listen"]
    return [f"{prefix}/listen/{k}" for k in events]


class QLabClient(threading.Thread):
    """Keeps one QLab subscription alive and stores what it reports."""

    def __init__(self, monitor_id: int, name: str, host: str, port: int,
                 passcode: str | None, workspace: str | None, events: tuple[str, ...]):
        super().__init__(daemon=True, name=f"qlab-{name}")
        self.monitor_id = monitor_id
        self.monitor_name = name
        self.host = host
        self.port = port
        self.passcode = passcode or None
        self.workspace = workspace or None
        self.events = events
        self._wanted = set(events)
        self._stop_event = threading.Event()
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()
        self._addrs: set[str] = set()
        self._target: tuple | None = None
        self._resolved_at = 0.0
        # In-memory picture for the monitor page (bounded).
        self.started_at = datetime.now(timezone.utc)
        self.packets = 0
        self.ignored = 0
        self.stored = 0
        self.last_packet_at: datetime | None = None
        self.last_event_at: datetime | None = None
        self.last_reply: dict[str, Any] | None = None
        self.last_error: str | None = None
        self.by_event: dict[str, int] = {}
        self.recent: collections.deque = collections.deque(maxlen=RECENT_EVENTS)
        self._answering = False

    # -- control --------------------------------------------------------------

    def stop(self) -> None:
        self._stop_event.set()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "started_at": self.started_at,
                "packets": self.packets,
                "ignored": self.ignored,
                "stored": self.stored,
                "last_packet_at": self.last_packet_at,
                "last_event_at": self.last_event_at,
                "last_reply": dict(self.last_reply) if self.last_reply else None,
                "last_error": self.last_error,
                "by_event": dict(self.by_event),
                "recent": list(self.recent),
                "answering": self._is_answering(),
                "target": f"{self.host}:{self.port}",
                "events": list(self.events),
            }

    def _is_answering(self) -> bool:
        if self.last_packet_at is None:
            return False
        return (datetime.now(timezone.utc) - self.last_packet_at).total_seconds() \
            <= ANSWER_GRACE_SECONDS

    # -- network --------------------------------------------------------------

    def _resolve(self) -> bool:
        try:
            infos = socket.getaddrinfo(self.host, self.port, socket.AF_INET, socket.SOCK_DGRAM)
        except OSError as e:
            self._note_error(f"cannot resolve {self.host}: {e}")
            return False
        self._target = infos[0][4]
        self._addrs = {i[4][0] for i in infos}
        self._resolved_at = time.monotonic()
        return True

    def _send(self, address: str, *args: Any) -> None:
        if self._sock is None or self._target is None:
            return
        try:
            self._sock.sendto(encode_message(address, *args), self._target)
        except OSError as e:
            self._note_error(f"send {address} failed: {e}")

    def _subscribe(self, first: bool) -> None:
        prefix = f"/workspace/{self.workspace}" if self.workspace else ""
        if self.passcode:
            self._send(f"{prefix}/connect", self.passcode)
        self._send("/udpKeepAlive", True)
        if first:
            # Another client may have set a custom format for us; get the default back.
            self._send(f"{prefix}/eventFormat", "")
        for addr in listen_messages(self.events, self.workspace):
            self._send(addr)

    def _note_error(self, msg: str) -> None:
        with self._lock:
            changed = msg != self.last_error
            self.last_error = msg
        if changed:
            log.warning("qlab monitor=%s %s", self.monitor_name, msg)

    def run(self) -> None:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("0.0.0.0", 0))
            sock.settimeout(1.0)
            self._sock = sock
        except OSError as e:
            log.error("qlab monitor=%s cannot open a UDP socket: %s", self.monitor_name, e)
            return
        log.info("qlab client started: monitor=%s target=%s:%d local_port=%d events=%s",
                 self.monitor_name, self.host, self.port, sock.getsockname()[1],
                 ",".join(self.events) or "none")
        next_keepalive = 0.0
        first = True
        try:
            while not self._stop_event.is_set():
                now = time.monotonic()
                if self._target is None or now - self._resolved_at > RESOLVE_SECONDS:
                    self._resolve()
                if now >= next_keepalive:
                    self._subscribe(first or not self._answering)
                    first = False
                    next_keepalive = now + KEEPALIVE_SECONDS
                    self._track_answering()
                try:
                    data, addr = sock.recvfrom(MAX_DATAGRAM)
                except socket.timeout:
                    continue
                except OSError:
                    if self._stop_event.is_set():
                        break
                    time.sleep(1.0)
                    continue
                try:
                    self._on_datagram(data, addr[0])
                except Exception:
                    log.exception("qlab handler error monitor=%s", self.monitor_name)
        finally:
            prefix = f"/workspace/{self.workspace}" if self.workspace else ""
            self._send(f"{prefix}/ignore")
            try:
                sock.close()
            except OSError:
                pass
            self._sock = None
            log.info("qlab client stopped: monitor=%s", self.monitor_name)

    def _track_answering(self) -> None:
        with self._lock:
            now_answering = self._is_answering()
        if now_answering != self._answering:
            self._answering = now_answering
            if now_answering:
                log.info("qlab monitor=%s: QLab at %s:%d is answering",
                         self.monitor_name, self.host, self.port)
            else:
                log.warning("qlab monitor=%s: no answer from QLab at %s:%d",
                            self.monitor_name, self.host, self.port)

    def _on_datagram(self, data: bytes, src_ip: str) -> None:
        if self._addrs and src_ip not in self._addrs:
            with self._lock:
                self.ignored += 1
            return
        now = datetime.now(timezone.utc)
        with self._lock:
            self.packets += 1
            self.last_packet_at = now
        if not self._answering:
            self._track_answering()
        try:
            messages = decode_packet(data)
        except OSCError as e:
            with self._lock:
                self.ignored += 1
            log.debug("qlab monitor=%s unreadable packet: %s", self.monitor_name, e)
            return
        for address, args in messages:
            if address.startswith("/reply/") or address.startswith("/update/"):
                self._on_reply(address, args)
                continue
            key, line = format_event(address, args)
            if line is None:
                continue
            if key in EVENT_MAP and key not in self._wanted:
                continue  # e.g. still subscribed from before a settings change
            try:
                store_reading(self.monitor_id, None, line)
            except MalformedData as e:
                log.warning("qlab store failed monitor=%s err=%s", self.monitor_name, e)
                continue
            with self._lock:
                self.stored += 1
                self.last_event_at = now
                if key in EVENT_MAP:  # bounded: only catalogue keys are counted by name
                    self.by_event[key] = self.by_event.get(key, 0) + 1
                self.recent.append((now, line))

    def _on_reply(self, address: str, args: list[Any]) -> None:
        reply: dict[str, Any] = {"address": address[:200]}
        if args and isinstance(args[0], str):
            try:
                body = json.loads(args[0])
                if isinstance(body, dict):
                    reply["status"] = _clip(body.get("status"))
            except ValueError:
                pass
        with self._lock:
            self.last_reply = reply
        if reply.get("status") in ("denied", "error"):
            self._note_error(f"QLab answered {address} with “{reply['status']}”"
                             + (" — check the passcode" if reply["status"] == "denied" else ""))


class QLabManager:
    """One QLabClient per enabled QLab monitor."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._workers: WorkerRegistry[QLabClient] = WorkerRegistry()

    def start_enabled(self) -> None:
        with session_scope() as s:
            rows = s.query(Monitor).filter(Monitor.enabled.is_(True),
                                           Monitor.listener_type == "qlab").all()
            specs = [_spec(m) for m in rows]
        for spec in specs:
            self.start(spec)

    def start(self, spec: dict[str, Any]) -> None:
        if spec.get("listener_type") != "qlab" or not spec.get("enabled") or not spec.get("qlab_host"):
            return
        mid = spec["id"]
        self._workers.spawn(mid, lambda: QLabClient(
            mid, spec["name"], spec["qlab_host"], spec.get("qlab_port") or DEFAULT_PORT,
            spec.get("qlab_passcode"), spec.get("qlab_workspace"),
            parse_events(spec.get("qlab_events"))))

    def stop(self, monitor_id: int) -> None:
        self._workers.stop(monitor_id)

    def restart(self, spec: dict[str, Any]) -> None:
        self.stop(spec["id"])
        self.start(spec)

    def shutdown(self) -> None:
        self._workers.shutdown()

    def status(self) -> dict[int, bool]:
        return self._workers.status()

    def snapshot(self, monitor_id: int) -> Optional[dict[str, Any]]:
        t = self._workers.get(monitor_id)
        return t.snapshot() if t is not None and t.is_alive() else None


def _spec(m: Monitor) -> dict[str, Any]:
    return {"id": m.id, "name": m.name, "listener_type": m.listener_type,
            "enabled": m.enabled, "qlab_host": m.qlab_host, "qlab_port": m.qlab_port,
            "qlab_passcode": m.qlab_passcode, "qlab_workspace": m.qlab_workspace,
            "qlab_events": m.qlab_events}

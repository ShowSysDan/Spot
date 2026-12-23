"""AES70 / OCA control protocol over TCP (OCP.1): framing, encoding and a
small synchronous client link.

Only what Spot needs to *listen* to a device: identify it, subscribe to
property changes, read a value once, keep the connection alive. There is
deliberately no encoder for "set" commands here, so nothing in Spot can
change a setting on a device by accident.

Wire format (all big-endian). A PDU is a sync byte 0x3B followed by a
9-byte header and one or more messages:

    0x3B | version u16 | size u32 (header + payload) | type u8 | count u16
"""
from __future__ import annotations

import logging
import math
import select
import socket
import struct
import threading
import time
from dataclasses import dataclass
from typing import Callable

log = logging.getLogger("spot.dbamp")

SYNC = 0x3B
VERSION = 1
HEADER_SIZE = 9          # after the sync byte
# Nothing Spot asks for comes near this; a larger size means the stream is
# not OCP.1 (or is corrupt) and must not make Spot buffer it.
MAX_PDU = 64 * 1024

MSG_COMMAND = 0
MSG_COMMAND_RRQ = 1      # command, response required
MSG_NOTIFICATION = 2
MSG_RESPONSE = 3
MSG_KEEPALIVE = 4

STATUS_OK = 0
DEVICE_MANAGER = 1       # object number fixed by the standard
SUBSCRIPTION_MANAGER = 4
_PROPERTY_CHANGED = (1, 1)   # event id: OcaRoot level, PropertyChanged


class ProtocolError(Exception):
    """The peer sent something that isn't valid OCP.1."""


class RequestTimeout(Exception):
    """No answer to a command in time (the connection may still be fine)."""


@dataclass(frozen=True)
class Response:
    handle: int
    status: int
    data: bytes          # parameters, after the parameter count

    @property
    def ok(self) -> bool:
        return self.status == STATUS_OK


@dataclass(frozen=True)
class Notification:
    ono: int             # object that changed
    prop_level: int      # which of its properties
    prop_index: int
    data: bytes          # the new value


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------

def pdu(msg_type: int, payload: bytes, count: int = 1) -> bytes:
    return struct.pack(">BHIBH", SYNC, VERSION, HEADER_SIZE + len(payload),
                       msg_type, count) + payload


def command(handle: int, ono: int, level: int, method: int,
            params: bytes = b"", n_params: int = 0) -> bytes:
    body = struct.pack(">IIIHHB", 17 + len(params), handle, ono, level, method, n_params)
    return pdu(MSG_COMMAND_RRQ, body + params)


def subscribe(handle: int, ono: int) -> bytes:
    """Ask for a notification whenever a property of object `ono` changes."""
    params = (struct.pack(">IHH", ono, *_PROPERTY_CHANGED)      # what to watch
              + struct.pack(">IHH", ono, 3, 1)                  # subscriber (echoed back)
              + struct.pack(">H", 0)                            # no context
              + struct.pack(">B", 1)                            # reliable: this TCP connection
              + struct.pack(">HI", 4, 0))                       # destination info (unused)
    return command(handle, SUBSCRIPTION_MANAGER, 3, 1, params, 5)


def keepalive(seconds: int) -> bytes:
    return pdu(MSG_KEEPALIVE, struct.pack(">H", seconds))


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------

class Decoder:
    """Reassembles PDUs from a TCP stream, which may split or join them."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[Response | Notification]:
        """Responses and notifications completed by `data` (keep-alives and
        anything Spot doesn't use are consumed silently)."""
        self._buf += data
        out: list[Response | Notification] = []
        while len(self._buf) >= 1 + HEADER_SIZE:
            sync, _version, size, msg_type, count = struct.unpack_from(">BHIBH", self._buf)
            if sync != SYNC:
                raise ProtocolError(f"bad sync byte 0x{sync:02x}")
            if not HEADER_SIZE <= size <= MAX_PDU:
                raise ProtocolError(f"bad message size {size}")
            if len(self._buf) < 1 + size:
                break
            payload = bytes(self._buf[1 + HEADER_SIZE:1 + size])
            del self._buf[:1 + size]
            if msg_type in (MSG_RESPONSE, MSG_NOTIFICATION):
                out.extend(self._messages(msg_type, payload, count))
        return out

    @staticmethod
    def _messages(msg_type: int, payload: bytes, count: int):
        at = 0
        for _ in range(count):
            if at + 4 > len(payload):
                raise ProtocolError("message cut short")
            (size,) = struct.unpack_from(">I", payload, at)
            if size < 10 or at + size > len(payload):
                raise ProtocolError(f"bad message length {size}")
            msg = payload[at:at + size]
            at += size
            if msg_type == MSG_RESPONSE:
                handle, status, _n = struct.unpack_from(">IBB", msg, 4)
                yield Response(handle, status, msg[10:])
                continue
            note = _notification(msg)
            if note is not None:
                yield note


def _notification(msg: bytes) -> Notification | None:
    # size, target ono, method (level, index), parameter count, context length
    if len(msg) < 15:
        raise ProtocolError("notification cut short")
    (context,) = struct.unpack_from(">H", msg, 13)
    at = 15 + context
    # emitter ono, event (level, index), property (level, index), value…, change type
    if len(msg) < at + 13:
        raise ProtocolError("notification cut short")
    ono, ev_level, ev_index, p_level, p_index = struct.unpack_from(">IHHHH", msg, at)
    if (ev_level, ev_index) != _PROPERTY_CHANGED:
        return None
    return Notification(ono, p_level, p_index, msg[at + 12:-1])


def _need(data: bytes, n: int) -> None:
    if len(data) < n:
        raise ProtocolError(f"value cut short ({len(data)} of {n} bytes)")


def read_bool(data: bytes) -> bool:
    _need(data, 1)
    return data[0] > 0


def read_mute(data: bytes) -> bool:
    """OcaMute state: 1 = muted, 2 = unmuted."""
    _need(data, 1)
    return data[0] == 1


def read_u16(data: bytes) -> int:
    _need(data, 2)
    return struct.unpack_from(">H", data)[0]


def read_int32(data: bytes) -> int:
    _need(data, 4)
    return struct.unpack_from(">i", data)[0]


def read_float(data: bytes) -> float | None:
    """None for NaN / infinity, which can't be stored or charted."""
    _need(data, 4)
    v = struct.unpack_from(">f", data)[0]
    return v if math.isfinite(v) else None


def read_string(data: bytes) -> str:
    """Length-prefixed text. AES70 counts characters, some devices bytes;
    for plain ASCII they agree, and cutting decoded text to the count is
    right for the first and harmless for the second."""
    _need(data, 2)
    n = struct.unpack_from(">H", data)[0]
    text = data[2:].decode("utf-8", "replace")[:n]
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


# ---------------------------------------------------------------------------
# Link
# ---------------------------------------------------------------------------

class Link:
    """One OCP.1 connection, driven by a single thread. Only `keep_alive()`
    and `close()` may be called from others.

    Commands go out strictly one at a time: `call()` sends one and waits for
    its answer before anything else is asked, so a device never has a queue
    of requests from Spot to work through. Notifications that arrive at any
    point are handed to `on_notify`.
    """

    POLL_SECONDS = 0.5       # longest a socket read blocks

    def __init__(self, host: str, port: int, timeout: float,
                 on_notify: Callable[[Notification], None] | None = None,
                 keepalive_seconds: int = 5):
        self.on_notify = on_notify
        self.keepalive_seconds = keepalive_seconds
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(5.0)      # for sending; reads wait in poll()
        self._readable = select.poll()
        self._readable.register(self._sock, select.POLLIN)
        self._send_lock = threading.Lock()
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.peer_ip: str = self._sock.getpeername()[0]
        self._decoder = Decoder()
        self._handle = 0
        self._answers: dict[int, Response] = {}
        self._waiting: int | None = None
        self.last_rx = time.monotonic()
        self._last_keepalive = 0.0
        self.messages = 0        # notifications received

    def close(self) -> None:
        """Safe from another thread: wakes a read in progress."""
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()

    def _send(self, data: bytes) -> None:
        with self._send_lock:
            self._sock.sendall(data)

    def keep_alive(self) -> None:
        """Send the heartbeat if it is due."""
        now = time.monotonic()
        if now - self._last_keepalive >= self.keepalive_seconds:
            self._last_keepalive = now
            self._send(keepalive(self.keepalive_seconds))

    def poll(self) -> None:
        """Read what has arrived, waiting at most POLL_SECONDS. Drops a link
        gone quiet: by the standard, three missed heartbeats mean the peer is
        gone. (Judged only when nothing is waiting to be read, so that a pause
        on Spot's side isn't blamed on the amp.)"""
        if not self._readable.poll(int(self.POLL_SECONDS * 1000)):
            silent = time.monotonic() - self.last_rx
            if silent > 3 * self.keepalive_seconds + 1:
                raise ConnectionError(f"nothing received for {int(silent)} s")
            return
        data = self._sock.recv(16384)
        if not data:
            raise ConnectionError("connection closed by the amplifier")
        self.last_rx = time.monotonic()
        for m in self._decoder.feed(data):
            if isinstance(m, Response):
                if m.handle == self._waiting:
                    self._answers[m.handle] = m
            else:
                self.messages += 1
                if self.on_notify:
                    self.on_notify(m)

    def _exchange(self, build: Callable[[int], bytes], timeout: float) -> Response:
        self.keep_alive()        # reading a whole amp takes many requests
        self._handle = self._handle % 0x7FFFFFFF + 1
        handle = self._handle
        self._waiting = handle
        try:
            self._send(build(handle))
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                self.poll()
                answer = self._answers.pop(handle, None)
                if answer is not None:
                    return answer
                self.keep_alive()
        finally:
            self._waiting = None
        raise RequestTimeout("no answer to a request")

    def call(self, ono: int, level: int, method: int, timeout: float = 5.0) -> Response:
        """Run a parameterless (read) method and wait for its answer."""
        return self._exchange(lambda h: command(h, ono, level, method), timeout)

    def subscribe(self, ono: int, timeout: float = 5.0) -> Response:
        return self._exchange(lambda h: subscribe(h, ono), timeout)

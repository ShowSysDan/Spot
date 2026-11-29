"""Minimal Open Sound Control (OSC 1.0) encoding and decoding.

Only what Spot needs to talk to QLab: build a message with string / int /
float / boolean arguments, and read messages (and bundles) back. No
dependency, no network code.
"""
from __future__ import annotations

import struct
from typing import Any


class OSCError(ValueError):
    pass


def _pad(b: bytes) -> bytes:
    """OSC strings and blobs are padded with NULs to a multiple of 4 bytes."""
    return b + b"\0" * (4 - len(b) % 4 if len(b) % 4 else 0)


def _osc_string(s: str) -> bytes:
    return _pad(s.encode("utf-8") + b"\0")


def encode_message(address: str, *args: Any) -> bytes:
    """One OSC message. str → s, bool → T/F, int → i, float → f, bytes → b."""
    if not address.startswith("/"):
        raise OSCError("OSC address must start with /")
    tags = ","
    payload = b""
    for a in args:
        if isinstance(a, bool):  # before int: bool is an int subclass
            tags += "T" if a else "F"
        elif isinstance(a, int):
            tags += "i"
            payload += struct.pack(">i", a)
        elif isinstance(a, float):
            tags += "f"
            payload += struct.pack(">f", a)
        elif isinstance(a, str):
            tags += "s"
            payload += _osc_string(a)
        elif isinstance(a, (bytes, bytearray)):
            tags += "b"
            payload += struct.pack(">i", len(a)) + _pad(bytes(a))
        else:
            raise OSCError(f"unsupported OSC argument type: {type(a).__name__}")
    return _osc_string(address) + _osc_string(tags) + payload


def _read_string(data: bytes, pos: int) -> tuple[str, int]:
    end = data.find(b"\0", pos)
    if end < 0:
        raise OSCError("unterminated OSC string")
    s = data[pos:end].decode("utf-8", errors="replace")
    pos = end + 1
    pos += (4 - pos % 4) % 4
    return s, pos


def _need(data: bytes, pos: int, n: int) -> None:
    if pos + n > len(data):
        raise OSCError("OSC message is truncated")


def decode_message(data: bytes) -> tuple[str, list[Any]]:
    """(address, args) for one OSC message (not a bundle)."""
    address, pos = _read_string(data, 0)
    if not address.startswith("/"):
        raise OSCError("not an OSC message")
    if pos >= len(data):
        return address, []  # very old senders omit the type tag string
    tags, pos = _read_string(data, pos)
    if not tags.startswith(","):
        raise OSCError("missing OSC type tags")
    args: list[Any] = []
    for t in tags[1:]:
        if t == "s" or t == "S":
            v, pos = _read_string(data, pos)
            args.append(v)
        elif t == "i":
            _need(data, pos, 4)
            args.append(struct.unpack_from(">i", data, pos)[0]); pos += 4
        elif t == "f":
            _need(data, pos, 4)
            args.append(struct.unpack_from(">f", data, pos)[0]); pos += 4
        elif t == "h":
            _need(data, pos, 8)
            args.append(struct.unpack_from(">q", data, pos)[0]); pos += 8
        elif t == "d":
            _need(data, pos, 8)
            args.append(struct.unpack_from(">d", data, pos)[0]); pos += 8
        elif t == "b":
            _need(data, pos, 4)
            n = struct.unpack_from(">i", data, pos)[0]; pos += 4
            if n < 0:
                raise OSCError("negative OSC blob length")
            _need(data, pos, n)
            args.append(data[pos:pos + n]); pos += n + (4 - n % 4) % 4
        elif t == "T":
            args.append(True)
        elif t == "F":
            args.append(False)
        elif t in "NI":
            args.append(None)
        else:
            raise OSCError(f"unsupported OSC type tag {t!r}")
    return address, args


def decode_packet(data: bytes, depth: int = 0) -> list[tuple[str, list[Any]]]:
    """Every message in a packet: a lone message, or a (nested) bundle."""
    if data.startswith(b"#bundle\0"):
        if depth > 4:
            raise OSCError("OSC bundles nested too deeply")
        out: list[tuple[str, list[Any]]] = []
        pos = 16  # "#bundle\0" + 8-byte time tag
        while pos + 4 <= len(data):
            n = struct.unpack_from(">i", data, pos)[0]
            pos += 4
            if n <= 0 or pos + n > len(data):
                raise OSCError("bad OSC bundle element size")
            out.extend(decode_packet(data[pos:pos + n], depth + 1))
            pos += n
        return out
    return [decode_message(data)]

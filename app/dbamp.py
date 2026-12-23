"""d&b audiotechnik amplifiers: one AES70/OCA (OCP.1) connection per amp that
listens to what the amp reports and feeds its sub monitors.

Read-only and gentle by design:

  * one TCP connection per amp, one request in flight at a time;
  * after connecting, Spot subscribes to each value once and reads it once;
    from then on the amp pushes changes and Spot only sends a heartbeat
    every 5 seconds;
  * nothing here can change a setting (see ocp1.py), and a lost connection
    is retried with a growing pause (5 s up to 30 s).

Every amp gets an event log monitor (status changes, mutes, clips, presets,
identity), a status monitor and one numeric monitor per channel for each
chosen metric. Levels arrive several times a second; they are gathered and
stored at most once per `interval_seconds`.

The model identification, object numbers and status rules below are derived
from the d&b Q-SYS plug-in (V1.16.0), whose licence requires this notice:

  Copyright (C) 2026 d&b audiotechnik GmbH & Co. KG. All Rights Reserved.

  Redistribution and use in source and binary forms, with or without
  modification, are permitted provided that the following conditions are met:

  1. Redistributions of source code must retain the above copyright notice,
  this list of conditions and the following disclaimer.

  2. Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.

  3. The name of the author may not be used to endorse or promote products
  derived from this software without specific prior written permission.

  THIS SOFTWARE IS PROVIDED BY d&b audiotechnik GmbH & Co. KG "AS IS" AND ANY
  EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
  WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
  DISCLAIMED. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY DIRECT, INDIRECT,
  INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
  LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR
  PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF
  LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE
  OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF
  ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

Spot is not a d&b audiotechnik product and is not endorsed by them.
"""
from __future__ import annotations

import collections
import ipaddress
import json
import logging
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, NamedTuple
from urllib.parse import urlencode, urlsplit, urlunsplit

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import logforward, ocp1
from .config import Config
from .db import session_scope
from .ingest import MalformedData, store_reading, store_values
from .models import DbAmp, DbAmpIdentity, Monitor, Setting
from .notify import http_request
from .workers import WorkerRegistry

log = logging.getLogger("spot.dbamp")

CHANNELS = ("A", "B", "C", "D")
CATEGORY = "Amplifiers"
MAX_NAME = 80                 # leaves room for " Ch A level" in monitor names

CONNECT_TIMEOUT = 3.0
REQUEST_TIMEOUT = 5.0
RECONNECT_FIRST = 5           # seconds; grows by this much per failure…
RECONNECT_MAX = 30            # …up to this
UNSUPPORTED_RETRY = 120       # something answers, but it isn't a known d&b amp
MONITOR_CACHE_SECONDS = 60    # a change in the UI refreshes straight away
SETTLE_SECONDS = 1.0          # an error flag and its text arrive separately
CLIP_LOG_SECONDS = 60         # clips are logged once, then summed up per this
STATUS_HEARTBEAT = 60
LAST_SEEN_SECONDS = 60
MAX_PENDING_EVENTS = 500      # held while the database can't be reached
RECENT_EVENTS = 30
DB_RETRY_SECONDS = 5          # pause after the database failed
GONE_SECONDS = 180            # not seen for this long: not in use there any more
SAME_PLACE_SECONDS = 86400    # a venue changed within a day was a correction, not a move
DEFAULT_INTERVAL = 10
MIN_INTERVAL, MAX_INTERVAL = 1, 300


# ---------------------------------------------------------------------------
# Models and object numbers
# ---------------------------------------------------------------------------

# Last byte of the model GUID -> (model, object number set).
MODELS: dict[int, tuple[str, str]] = {
    0x07: ("D80", "dx"), 0x09: ("D20", "dx"), 0x0B: ("30D", "dx"), 0x0A: ("10D", "dx"),
    0x10: ("D90", "dy"), 0x12: ("D40", "dy"), 0x16: ("D25", "dy"), 0x13: ("40D", "dy"),
    0x15: ("25D", "dy"),
    0xE0: ("5D", "d5"), 0xE1: ("5DM", "d5"),
}
_DB_GUID = bytes((0x3C, 0xC0, 0xC6, 0xDB))   # manufacturer id + d&b's own marker
# D80, D20, 30D and 10D listen on 30013, the others on 50014.
PORTS = (50014, 30013)


@dataclass(frozen=True)
class Obj:
    """One value the amp reports: how to address it and how to read it."""
    key: str
    level: int                         # definition level of its class
    read: Callable[[bytes], Any]
    numbers: dict[str, int]            # object number per set; absent = not on that model


def _nums(dx: int | None, dy: int | None, d5: int | None) -> dict[str, int]:
    return {k: v for k, v in (("dx", dx), ("dy", dy), ("d5", d5)) if v is not None}


DEVICE_OBJECTS: tuple[Obj, ...] = (
    Obj("device_name", 5, ocp1.read_string, _nums(0x10D, 0x10C, 0x108)),
    Obj("power_ok", 5, ocp1.read_bool, _nums(0x300, 0x300, 0x301)),
    Obj("general_error", 5, ocp1.read_bool, _nums(0x500, 0x500, 0x501)),
    Obj("device_error", 5, ocp1.read_bool, _nums(0x515, 0x514, 0x508)),
    Obj("device_error_text", 5, ocp1.read_string, _nums(0x502, 0x502, 0x503)),
    Obj("active_preset", 5, ocp1.read_int32, _nums(0x120, 0x114, None)),
    Obj("preset_modified", 5, ocp1.read_int32, _nums(0x314, 0x311, None)),
    # Whether connectors 1/2 and 3/4 are analog or digital (D80 and D20 only).
    Obj("input_mode", 4, ocp1.read_u16, _nums(0x10F, None, None)),
    Obj("fallback_active", 4, ocp1.read_u16, _nums(0x35A, 0x338, 0x307)),
    Obj("override_active", 4, ocp1.read_u16, _nums(0x35B, 0x339, 0x308)),
)
CHANNEL_OBJECTS: tuple[Obj, ...] = (
    Obj("error", 5, ocp1.read_bool, _nums(0x600, 0x600, 0x601)),
    Obj("error_text", 5, ocp1.read_string, _nums(0x602, 0x602, 0x603)),
    Obj("name", 5, ocp1.read_string, _nums(0x215, 0x213, 0x204)),
    Obj("mute", 4, ocp1.read_mute, _nums(0x205, 0x205, 0x205)),
    Obj("gain", 4, ocp1.read_float, _nums(0x206, 0x206, 0x206)),
    Obj("signal", 5, ocp1.read_bool, _nums(0x400, 0x400, 0x401)),
    Obj("gr", 5, ocp1.read_bool, _nums(0x41D, 0x401, 0x402)),
    Obj("clip", 5, ocp1.read_bool, _nums(0x41E, 0x402, 0x403)),
    Obj("level", 4, ocp1.read_float, _nums(0x40C, 0x40A, 0x404)),
    # Input routing: 1–4 are the analog inputs, 5–8 the digital ones.
    *(Obj(f"input{n}", 4, ocp1.read_u16, _nums(0x21F + n, 0x21D + n, 0x20F + n))
      for n in range(1, 9)),
)
_PRESET_NAME = {"dx": 0x1000, "dy": 0x1400}
MAX_PRESET = 15               # the record field addresses presets 1–15


def object_number(channel: int, obj: int, record: int = 0) -> int:
    """d&b's object addressing: node 1, record, channel (0 = device), object."""
    return (1 << 28) + (record << 20) + (channel << 15) + obj


# Input mode -> (connectors 1/2 are digital, connectors 3/4 are digital).
_INPUT_MODES = {1: (False, False), 2: (True, False), 3: (False, True),
                4: (True, True), 5: (True, True)}
_DIGITAL_PREFIX = {"5D": "DT", "5DM": "M"}      # Dante, Milan; else "D"


def active_inputs(values: dict[str, Any], ch: str, model: str | None) -> list[str] | None:
    """The inputs switched on for a channel, named as on the amp ("A1",
    "D2"). None if the amp doesn't say, as for the second of two combined
    channels."""
    mode = _INPUT_MODES.get(values.get("input_mode")) if model in ("D80", "D20") else None
    out, known = [], False
    for n in range(1, 9):
        on = values.get(f"input{n}.{ch}")
        if on is None:
            continue
        known = True
        digital, number = n > 4, (n - 1) % 4 + 1
        # Those amps keep a switch for both kinds, but only one kind is there.
        if mode is not None and mode[(number - 1) // 2] != digital:
            continue
        if on:
            out.append(f"{_DIGITAL_PREFIX.get(model, 'D') if digital else 'A'}{number}")
    return out if known else None


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Status:
    key: str
    code: int                # stored on the status monitor
    label: str


STATUSES: dict[str, Status] = {s.key: s for s in (
    Status("ok", 0, "OK"),
    Status("warning", 1, "Warning"),
    Status("compromised", 2, "Compromised"),
    Status("fault", 3, "Fault"),
    Status("offline", 4, "Offline"),
)}


# The states that uptime checks report as "up": a warning needs a look, but the
# amp works. Errors (compromised, fault) and offline are "down".
UP_STATES = ("ok", "warning")


def device_status(v: dict[str, Any], warn_preset: bool = False) -> tuple[str, str]:
    """(status key, text) from an online amp's values, most serious first."""
    if v.get("device_error"):
        return "fault", v.get("device_error_text") or "Unknown device error"
    for ch in CHANNELS:
        if v.get(f"error.{ch}"):
            return "compromised", f"Channel {ch}: {v.get(f'error_text.{ch}') or 'unknown error'}"
    if v.get("general_error"):
        return "fault", v.get("device_error_text") or "Unknown device error"
    if v.get("power_ok") is False:
        return "warning", "Amplifier in standby"
    if warn_preset and (v.get("preset_modified") or 0) > 0:
        return "warning", "AmpPreset modified"
    return "ok", "OK"


# ---------------------------------------------------------------------------
# Sub monitors
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    monitor: str             # monitor name: "<amp> Ch A <monitor>"
    unit: str
    decimals: int
    default: bool
    note: str


# Units avoid starting with "dB": those count as sound levels (Leq, L10…,
# show start detection), which an amplifier's headroom is not.
METRICS: tuple[Metric, ...] = (
    Metric("level", "Level (headroom)", "level", "headroom dB", 1, True,
           "the highest value in each interval, the same as on the amp's level meter"),
    Metric("clip", "Clips", "clips", "clips", 0, True,
           "the number of times that the overload (OVL) indicator came on in each interval"),
    Metric("gr", "Limiting", "limiting", "limiting", 0, True,
           "1 while the gain reduction (GR) indicator is on"),
    Metric("mute", "Mute", "mute", "muted", 0, True, "1 while muted"),
    Metric("signal", "Input signal", "signal", "signal", 0, True,
           "1 while the input signal (ISP) indicator is on"),
    Metric("gain", "Gain", "gain", "gain dB", 1, False, "the channel's gain setting"),
)
METRIC_MAP = {m.key: m for m in METRICS}
DEFAULT_METRICS = tuple(m.key for m in METRICS if m.default)


def parse_metrics(raw: str | Iterable[str] | None) -> tuple[str, ...]:
    wanted = set(raw.split(",") if isinstance(raw, str) else raw or ())
    return tuple(m.key for m in METRICS if m.key in wanted)


def field_label(field: str | None) -> str:
    if field == "events":
        return "Event log"
    if field == "status":
        return "Status"
    key, _, ch = (field or "").partition(".")
    m = METRIC_MAP.get(key)
    return f"Channel {ch} {m.label.lower()}" if m else (field or "")


def monitor_specs(amp_name: str, metrics: Iterable[str]) -> list[dict[str, Any]]:
    """The sub monitors an amp should have (without the shared settings)."""
    out = [
        {"dbamp_field": "events", "name": f"{amp_name} events", "unit": "lines", "kind": "log"},
        {"dbamp_field": "status", "name": f"{amp_name} status", "unit": "status",
         "decimal_places": 0,
         "description": "0 OK, 1 warning, 2 compromised, 3 fault, 4 offline"},
    ]
    for key in metrics:
        m = METRIC_MAP[key]
        for ch in CHANNELS:
            out.append({"dbamp_field": f"{key}.{ch}", "name": f"{amp_name} Ch {ch} {m.monitor}",
                        "unit": m.unit, "decimal_places": m.decimals})
    return out


def sync_monitors(amp: DbAmp, before: dict[str, Any] | None = None,
                  syslog_forward: bool | None = None) -> None:
    """Create the sub monitors `amp` lacks and carry its shared settings over.

    `before` holds an edited amp's previous `metrics`, `location` and
    `retention_days`. A metric that was just ticked is created or switched
    back on; one just unticked is switched off but keeps its history. What a
    person changed on a single sub monitor (deleted, disabled, moved to
    another location) is left alone.
    """
    before = before or {}
    new, old = set(parse_metrics(amp.metrics)), set(parse_metrics(before.get("metrics")))
    have = {m.dbamp_field: m for m in amp.monitors}
    for spec in monitor_specs(amp.name, parse_metrics(amp.metrics)):
        field = spec["dbamp_field"]
        metric = field.partition(".")[0]
        if field in have:
            if metric in new - old:
                have[field].enabled = True
            continue
        if "." in field and metric in old:
            continue
        amp.monitors.append(Monitor(
            listener_type="dbamp", enabled=True, category=CATEGORY,
            location=amp.location, retention_days=amp.retention_days,
            syslog_app_name="dbamp" if field == "events" else None, **spec))
    for m in amp.monitors:
        metric = (m.dbamp_field or "").partition(".")[0]
        if metric in old - new:
            m.enabled = False
        for shared in ("location", "retention_days"):
            if shared in before and getattr(m, shared) == before[shared]:
                setattr(m, shared, getattr(amp, shared))
        if m.dbamp_field == "events" and syslog_forward is not None:
            m.syslog_forward = syslog_forward


def rename_monitors(amp: DbAmp, old_name: str) -> None:
    """Sub monitors still named after the amp follow its new name."""
    for m in amp.monitors:
        if m.name.startswith(old_name + " "):
            m.name = amp.name + m.name[len(old_name):]


def name_taken(s: Session, name: str, amp_id: int | None) -> bool:
    """Whether an amp or any other monitor already uses names `name` needs."""
    if s.scalar(select(DbAmp.id).where(DbAmp.name == name, DbAmp.id != (amp_id or 0))):
        return True
    wanted = [spec["name"] for spec in monitor_specs(name, METRIC_MAP)]
    return s.scalar(select(Monitor.id).where(
        Monitor.name.in_(wanted),
        or_(Monitor.dbamp_id.is_(None), Monitor.dbamp_id != (amp_id or 0))).limit(1)) is not None


def adopt_name(s: Session, amp: DbAmp) -> bool:
    """Give `amp` the name set on the device itself, if it is known and free
    (else with the address added). Returns whether it has one now."""
    base = " ".join((amp.device_name or "").split())[:MAX_NAME]
    if not base:
        return False
    old, amp.auto_name = amp.name, False
    for name in (base, f"{base[:MAX_NAME - 20]} ({amp.host[:17]})"):
        if not name_taken(s, name, amp.id):
            amp.name = name
            rename_monitors(amp, old)
            return True
    return False


# ---------------------------------------------------------------------------
# Where each amplifier has been
# ---------------------------------------------------------------------------

_IDENTITY_LOCK = threading.Lock()


def _new_identity(s: Session, a: DbAmp, ip: str, channels: str | None, now: datetime) -> None:
    s.add(DbAmpIdentity(dbamp_id=a.id, amp_name=a.name, location=a.location, ip=ip,
                        model=a.model, device_name=a.device_name, channel_names=channels,
                        first_seen=now, last_seen=now))


def _touch_identity(s: Session, a: DbAmp, ip: str, channels: str | None, now: datetime) -> bool:
    """Extend the amp's newest history row to now. False if its name,
    address or its venue differ from it: that takes a new row."""
    row = s.scalars(select(DbAmpIdentity).where(DbAmpIdentity.dbamp_id == a.id)
                    .order_by(DbAmpIdentity.last_seen.desc(), DbAmpIdentity.id.desc())
                    .limit(1)).first()
    if row is None or (row.ip, row.model, row.device_name) != (
            ip, a.model, a.device_name):
        return False
    if row.location and row.location != a.location \
            and (now - row.first_seen).total_seconds() > SAME_PLACE_SECONDS:
        return False
    row.last_seen, row.amp_name, row.location = now, a.name, a.location
    row.channel_names = channels or row.channel_names
    return True


def moved_from(s: Session, a: DbAmp, ip: str, now: datetime) -> DbAmpIdentity | None:
    """Where an amp of this name and model was before, if it has left there.
    None while any amp of that name is still in use elsewhere: names needn't
    be unique, and then nothing can be said."""
    if not a.device_name:
        return None
    row = s.scalars(select(DbAmpIdentity).where(
        DbAmpIdentity.device_name == a.device_name, DbAmpIdentity.model == a.model,
        or_(DbAmpIdentity.dbamp_id.is_(None), DbAmpIdentity.dbamp_id != a.id,
            DbAmpIdentity.ip != ip))
        .order_by(DbAmpIdentity.last_seen.desc()).limit(1)).first()
    if row is None or (now - row.last_seen).total_seconds() < GONE_SECONDS:
        return None
    return row


# ---------------------------------------------------------------------------
# Identification
# ---------------------------------------------------------------------------

class NotAnAmp(Exception):
    """Something answered, but it isn't a d&b amplifier Spot knows."""


def identify(link: ocp1.Link) -> tuple[str, str, str]:
    """(model, object number set, GUID as hex) of the device on `link`."""
    r = link.call(ocp1.DEVICE_MANAGER, 3, 2, REQUEST_TIMEOUT)
    if not r.ok:
        raise ocp1.ProtocolError(f"the device did not accept the identification request (status {r.status})")
    # reserved byte, manufacturer (3), 0xDB, then version bytes and the model id
    if len(r.data) < 8 or r.data[1:5] != _DB_GUID:
        raise NotAnAmp("the device at this address is not a d&b amplifier")
    model = MODELS.get(r.data[7])
    if model is None:
        raise NotAnAmp(f"Spot cannot monitor d&b device type 0x{r.data[7]:02x}")
    return model[0], model[1], r.data[:8].hex()


def ports_to_try(port: int | None, found_port: int | None = None) -> tuple[int, ...]:
    if port:
        return (port,)
    if found_port in PORTS:
        return (found_port, *(p for p in PORTS if p != found_port))
    return PORTS


def probe(host: str, port: int | None = None, timeout: float = 1.5) -> tuple[int, str] | None:
    """(port, model) if a known d&b amp answers at `host`, else None."""
    for p in ports_to_try(port):
        link = None
        try:
            link = ocp1.Link(host, p, timeout)
            return p, identify(link)[0]
        except (OSError, NotAnAmp, ocp1.ProtocolError, ocp1.RequestTimeout):
            continue
        finally:
            if link:
                link.close()
    return None


# ---------------------------------------------------------------------------
# Bulk import
# ---------------------------------------------------------------------------

MAX_IMPORT = 256


@dataclass(frozen=True)
class ImportRow:
    host: str
    name: str | None
    location: str | None


def valid_host(host: str) -> bool:
    """An IP address, or a plausible host name."""
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    # All digits and dots but not an address: a typo such as 10.1.2.300.
    if not host or len(host) > 253 or host.replace(".", "").isdigit():
        return False
    return all(p and len(p) <= 63 and p.replace("-", "").replace("_", "").isalnum() and p.isascii()
               and p[0] != "-" and p[-1] != "-" for p in host.split("."))


def _expand(token: str) -> list[str]:
    """Addresses named by `10.1.2.3`, `10.1.2.10-20`, `10.1.2.10-10.1.2.20`,
    `10.1.2.0/24` or a host name. Raises ValueError with the reason."""
    too_many = f"more than {MAX_IMPORT} addresses"
    if "/" in token:
        try:
            net = ipaddress.IPv4Network(token, strict=False)
        except ValueError:
            raise ValueError("not an IPv4 network (for example, use 10.1.2.0/24)") from None
        if net.num_addresses > MAX_IMPORT:
            raise ValueError(too_many)
        return [str(a) for a in net.hosts()]
    first, dash, last = token.partition("-")
    if dash:
        try:
            a = ipaddress.IPv4Address(first.strip())
        except ValueError:
            a = None      # a host name with a dash in it
        if a is not None:
            last = last.strip()
            try:
                b = ipaddress.IPv4Address(
                    last if "." in last else f"{str(a).rpartition('.')[0]}.{int(last)}")
            except ValueError:
                raise ValueError("the end of the range is not correct") from None
            if b < a:
                raise ValueError("the end of the range is before its start")
            if int(b) - int(a) >= MAX_IMPORT:
                raise ValueError(too_many)
            return [str(ipaddress.IPv4Address(i)) for i in range(int(a), int(b) + 1)]
    if not valid_host(token):
        raise ValueError("not an IP address, range or host name")
    return [token]


def parse_import(text: str) -> tuple[list[ImportRow], list[str]]:
    """Rows from pasted lines `address[, name[, venue]]`, and what was wrong
    with the lines that couldn't be used. `#` starts a comment."""
    rows: dict[str, ImportRow] = {}
    errors: list[str] = []
    header = {"address", "addresses", "ip", "ip address", "host", "hostname", "host name"}
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.partition("#")[0].strip()
        if not line:
            continue
        cells = [c.strip() for c in line.replace("\t", ",").replace(";", ",").split(",")]
        if cells[0].lower() in header:
            continue                     # column titles pasted from a spreadsheet
        name = " ".join(cells[1].split())[:MAX_NAME] if len(cells) > 1 else ""
        location = cells[2][:120] if len(cells) > 2 else ""
        try:
            hosts = _expand(cells[0])
        except ValueError as e:
            errors.append(f"line {n}: “{cells[0][:60]}” — {e}")
            continue
        if name and len(hosts) > 1:
            errors.append(f"line {n}: you cannot give one name to a range. Each amp in the range gets its own name")
            name = ""
        for h in hosts:
            # Named again after a range that covers it: the details add up.
            known = rows.get(h)
            rows[h] = ImportRow(h, name or (known.name if known else None),
                                location or (known.location if known else None))
    if len(rows) > MAX_IMPORT:
        return [], [*errors, f"{len(rows)} addresses are too many for one import (the maximum is {MAX_IMPORT})"]
    return list(rows.values()), errors


def probe_many(hosts: list[str]) -> dict[str, tuple[int, str] | None]:
    if not hosts:
        return {}
    with ThreadPoolExecutor(max_workers=min(64, len(hosts)), thread_name_prefix="amp-probe") as ex:
        return dict(zip(hosts, ex.map(probe, hosts)))


# ---------------------------------------------------------------------------
# Client thread
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AmpSettings:
    """What a client needs from its DbAmp row; a change (other than of the
    name) restarts the client."""
    id: int
    name: str = dc_field(compare=False)
    host: str
    port: int | None
    interval: int
    warn_preset: bool

    @classmethod
    def of(cls, a: DbAmp) -> "AmpSettings":
        return cls(a.id, a.name, a.host, a.port, a.interval_seconds, a.warn_preset)


class AmpClient(threading.Thread):
    """Keeps one amplifier connected and stores what it reports."""

    def __init__(self, st: AmpSettings, start_delay: float = 0.0):
        super().__init__(daemon=True, name=f"dbamp-{st.id}")
        self.st = st
        self.amp_id = st.id
        self.amp_name = st.name
        self._start_delay = start_delay
        self._stop_event = threading.Event()
        self._refresh = threading.Event()
        self._lock = threading.Lock()
        self._link: ocp1.Link | None = None
        # Object number -> (value key, object); rebuilt for each connection.
        self._objects: dict[int, tuple[str, Obj]] = {}
        self._set = ""                 # object number set of the connected model
        self._port: int | None = None      # the one that worked last
        self._unanswered = 0
        self._unit: tuple | None = None    # (model, guid) of the last connection
        # Last known values; kept across reconnects so that a change made
        # while the amp was unreachable is still noticed.
        self.values: dict[str, Any] = {}
        self._preset_name: str | None = None
        self._preset_dirty = False
        self._preset_logged: tuple[int, str | None] | None = None
        self.ready = False             # connected, and every value read once
        self.connected_at: datetime | None = None
        self.last_error: str | None = None
        self.rtt_ms: float | None = None
        self.peer_ip: str | None = None
        self.notifications = 0
        self.reconnects = 0
        # Status: None until this run has found out for itself.
        self.status: str | None = None
        self.status_text = ""
        self.status_since: datetime | None = None
        self._stored_status: tuple[str | None, str | None] = (None, None)
        self._check_at: float | None = None
        self._errors_logged: dict[str, str] = {}
        self._inputs_at: float | None = None
        self._inputs_logged: dict[str, list[str] | None] = {}
        # Values gathered since the last flush.
        self._peak: dict[str, float] = {}
        self._seen: set[str] = set()
        self._onsets: collections.Counter = collections.Counter()
        self._clip_log: dict[str, dict[str, Any]] = {}
        self._next_flush = 0.0
        self._written: dict[str, tuple[float, float]] = {}   # field -> (value, monotonic)
        self._monitors: dict[str, dict[str, Any]] = {}
        self._monitors_loaded: float | None = None
        self._events: collections.deque = collections.deque(maxlen=MAX_PENDING_EVENTS)
        self.recent: collections.deque = collections.deque(maxlen=RECENT_EVENTS)
        self._last_seen_written = 0.0
        self._db_failing = False
        self._db_retry_at = 0.0
        # Database work to repeat until it succeeds.
        self._status_unsaved = False
        self._identity_unsaved: tuple[str, str] | None = None
        self._created = time.monotonic()

    # -- control (other threads) ---------------------------------------------

    def stop(self) -> None:
        self._stop_event.set()
        link = self._link
        if link:
            link.close()

    def heartbeat(self) -> None:
        """Called from the manager's heartbeat thread, so that a slow
        database, which this client waits for, can't silence the link."""
        link = self._link
        if link:
            try:
                link.keep_alive()
            except OSError:
                pass            # the client's own read finds out

    def refresh_monitors(self) -> None:
        self._refresh.set()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "age": time.monotonic() - self._created,
                "status": self.status, "status_text": self.status_text,
                "status_since": self.status_since,
                "ready": self.ready, "connected_at": self.connected_at,
                "last_error": self.last_error, "rtt_ms": self.rtt_ms,
                "ip": self.peer_ip, "notifications": self.notifications,
                "reconnects": self.reconnects, "values": dict(self.values),
                "preset_name": self._preset_name, "recent": list(self.recent),
            }

    # -- thread ----------------------------------------------------------------

    def run(self) -> None:
        if self._stop_event.wait(self._start_delay):
            return
        self._load_stored_state()
        failures = 0
        while not self._stop_event.is_set():
            try:
                failures = self._cycle(failures)
            except Exception:
                log.exception("amp client error amp=%s", self.amp_name)
                self._disconnect()
                self._stop_event.wait(RECONNECT_MAX)
        self._store_events()

    def _cycle(self, failures: int) -> int:
        """Connect, listen until the link is lost, wait. Returns the number
        of failures in a row."""
        pause = None
        try:
            self._session()
            reason = "connection closed"
        except NotAnAmp as e:
            reason, pause = str(e), UNSUPPORTED_RETRY
        except (OSError, ocp1.ProtocolError, ocp1.RequestTimeout) as e:
            # An OSError's own text starts with "[Errno 111]".
            reason = getattr(e, "strerror", None) or str(e) or e.__class__.__name__
        except Exception as e:
            log.exception("amp client error amp=%s", self.amp_name)
            reason = f"internal error: {e.__class__.__name__}"
        was_ready = self.ready
        self._disconnect()
        if self._stop_event.is_set():
            return failures
        failures = 1 if was_ready else failures + 1
        with self._lock:
            self.last_error = reason
            self.reconnects += was_ready
        if pause:
            self._set_status("fault", reason[:1].upper() + reason[1:])
        else:
            self._set_status("offline", f"No connection to {self.st.host}: {reason}")
        log.debug("amp %s: %s (attempt %d)", self.amp_name, reason, failures)
        self._idle(pause or min(RECONNECT_FIRST * failures, RECONNECT_MAX))
        return failures

    def _idle(self, seconds: float) -> None:
        """Wait before reconnecting; the offline status keeps being recorded."""
        until = time.monotonic() + seconds
        while not self._stop_event.is_set() and time.monotonic() < until:
            self._tick()
            self._stop_event.wait(min(1.0, max(0.0, until - time.monotonic())))

    def _disconnect(self) -> None:
        link, self._link = self._link, None
        if link:
            link.close()
        if self.ready:
            # What was gathered just before the loss matters most.
            for ch, ep in self._clip_log.items():
                self._clip_more(ch, ep["more"])
            self._flush(time.monotonic())
        with self._lock:
            self.ready = False
            self.connected_at = None
        self._check_at = self._inputs_at = None
        self._peak.clear()
        self._seen.clear()
        self._onsets.clear()
        self._clip_log.clear()

    def _connect(self) -> ocp1.Link:
        error: Exception = ConnectionError("there is no port to try")
        for port in ports_to_try(self.st.port, self._port):
            if self._stop_event.is_set():
                break
            try:
                link = ocp1.Link(self.st.host, port, CONNECT_TIMEOUT, self._on_notify)
            except (OSError, UnicodeError) as e:
                error = e if isinstance(e, OSError) else ConnectionError("the host name is not correct")
                continue
            self._trying = port
            return link
        raise error

    def _session(self) -> None:
        """One connection, from identifying the amp until the link is lost."""
        link = self._link = self._connect()
        self._objects.clear()
        self._preset_dirty = False
        if self._stop_event.is_set():
            return
        link.keep_alive()
        t0 = time.monotonic()
        model, self._set, guid = identify(link)
        self._port = self._trying
        with self._lock:
            self.rtt_ms = (time.monotonic() - t0) * 1000
            self.peer_ip = link.peer_ip
            self.connected_at = datetime.now(timezone.utc)

        if self._unit not in (None, (model, guid)):
            # Another amplifier: its values aren't changes of the old one's.
            with self._lock:
                self.values.clear()
            self._preset_logged = None
            self._errors_logged.clear()
            self._inputs_logged.clear()
        self._unit = (model, guid)

        self._unanswered = 0
        name_before = self.values.get("device_name")
        for obj in DEVICE_OBJECTS:
            self._watch(link, obj, None)
        if name_before and self.values.get("device_name") != name_before:
            # Perhaps another amplifier: read its channels as a fresh start.
            with self._lock:
                self.values = {k: v for k, v in self.values.items() if "." not in k}
            self._errors_logged.clear()
            self._inputs_logged.clear()
        # Look the preset's name up once per connection: it, or the preset,
        # may have changed meanwhile.
        self._preset_dirty = "active_preset" in self.values
        for i, ch in enumerate(CHANNELS, 1):
            for obj in CHANNEL_OBJECTS:
                self._watch(link, obj, ch, i)
        self._identity_unsaved = self._unit
        self._record_identity()
        with self._lock:
            self.ready = True
            self.last_error = None
        self._check_status()
        self._log_inputs()
        self._next_flush = time.monotonic() + self.st.interval
        while not self._stop_event.is_set():
            link.poll()
            link.keep_alive()
            if self._preset_dirty:
                self._update_preset(link)
            self._tick()

    def _watch(self, link: ocp1.Link, obj: Obj, ch: str | None, channel: int = 0) -> None:
        """Subscribe to one object, then read its present value.

        Channels that are combined (2-way active, bridged) answer with an
        error for the half that has no setting of its own; those values are
        simply absent.
        """
        number = obj.numbers.get(self._set)
        if number is None or self._stop_event.is_set():
            return
        ono = object_number(channel, number)
        key = f"{obj.key}.{ch}" if ch else obj.key
        self._objects[ono] = (key, obj)
        try:
            if not link.subscribe(ono, REQUEST_TIMEOUT).ok:
                log.debug("amp %s: subscribing to %s refused", self.amp_name, key)
            r = link.call(ono, obj.level, 1, REQUEST_TIMEOUT)
        except ocp1.RequestTimeout:
            # One object the amp won't talk about is skipped; silence on
            # several in a row means the connection is no good.
            self._unanswered += 1
            if self._unanswered >= 3:
                raise
            return
        self._unanswered = 0
        if r.ok:
            self._decode(key, obj, r.data)
        else:
            with self._lock:
                self.values.pop(key, None)

    def _decode(self, key: str, obj: Obj, data: bytes) -> None:
        try:
            value = obj.read(data)
        except ocp1.ProtocolError as e:
            log.debug("amp %s: unreadable value for %s: %s", self.amp_name, key, e)
            return
        if value is not None:
            self._on_value(key, value)

    def _on_notify(self, n: ocp1.Notification) -> None:
        self.notifications += 1
        known = self._objects.get(n.ono)
        if known is None:
            return
        key, obj = known
        # A property inherited from a base class (label, enabled…), or a
        # second one of the object's own: not the value.
        if 1 <= n.prop_level <= 3 or (n.prop_level == obj.level and n.prop_index > 1):
            return
        self._decode(key, obj, n.data)

    # -- values → events ---------------------------------------------------------

    def _on_value(self, key: str, new: Any) -> None:
        """A value was read or pushed. `old` is None the first time, which
        is a baseline and not an event."""
        old = self.values.get(key)
        with self._lock:
            self.values[key] = new
        metric, _, ch = key.partition(".")

        if metric == "level":
            self._peak[key] = max(self._peak.get(key, new), new)
            return
        if metric in ("clip", "gr", "signal"):
            if new:
                self._seen.add(key)
                if metric == "clip" and not old:
                    self._onsets[key] += 1
                    self._clipped(ch)
            return
        if metric in ("error", "error_text", "device_error", "device_error_text",
                      "general_error", "power_ok", "preset_modified"):
            if self._check_at is None:
                self._check_at = time.monotonic() + SETTLE_SECONDS
        if metric.startswith("input"):
            # One change of input is several switches: wait for them all.
            if new != old and self._inputs_at is None:
                self._inputs_at = time.monotonic() + SETTLE_SECONDS
            return
        if metric == "active_preset":
            if new != old:
                self._preset_dirty = True
            return
        if old is None or old == new:
            return
        if metric == "mute":
            self._event(f"{self._channel(ch)} {'muted' if new else 'unmuted'}")
        elif metric == "name":
            self._event(f"Channel {ch} renamed “{old}” → “{new}”")
        elif key == "device_name":
            if self.ready:       # otherwise _save_identity compares it
                self._event(f"Amp renamed “{old}” → “{new}”")
                self._save_device_name(new)
        elif key == "power_ok":
            self._event("Amp is on" if new else "Amp went to standby")
        elif key == "preset_modified" and bool(old) != bool(new):
            self._event("AmpPreset modified" if new else "AmpPreset is not modified")
        elif key in ("fallback_active", "override_active"):
            what = "Input fallback" if key == "fallback_active" else "Input override"
            self._event(f"{what} {'active' if new else 'ended'}")

    def _channel(self, ch: str) -> str:
        name = self.values.get(f"name.{ch}")
        return f"Channel {ch} “{name}”" if name else f"Channel {ch}"

    def _clipped(self, ch: str) -> None:
        """Log the first clip, then count the rest and sum them up."""
        episode = self._clip_log.get(ch)
        if episode is None:
            self._event(f"{self._channel(ch)} clip")
            self._clip_log[ch] = {"until": time.monotonic() + CLIP_LOG_SECONDS, "more": 0}
        else:
            episode["more"] += 1

    def _clip_summary(self, now: float) -> None:
        for ch, ep in list(self._clip_log.items()):
            if now < ep["until"]:
                continue
            if ep["more"]:
                self._clip_more(ch, ep["more"])
                ep.update(until=now + CLIP_LOG_SECONDS, more=0)
            else:
                del self._clip_log[ch]

    def _clip_more(self, ch: str, n: int) -> None:
        if n:
            self._event(f"{self._channel(ch)} clipped {n} more time{'' if n == 1 else 's'} "
                        f"in {CLIP_LOG_SECONDS} s")

    def _log_inputs(self) -> None:
        self._inputs_at = None
        for ch in CHANNELS:
            now = active_inputs(self.values, ch, self._unit[0] if self._unit else None)
            before = self._inputs_logged.get(ch)
            if now is not None and before is not None and now != before:
                self._event(f"{self._channel(ch)} active input {' + '.join(before) or 'none'}"
                            f" → {' + '.join(now) or 'none'}")
            if now is not None:
                self._inputs_logged[ch] = now

    def _update_preset(self, link: ocp1.Link) -> None:
        """The selected AmpPreset changed: look its name up, once."""
        self._preset_dirty = False
        number = self.values.get("active_preset") or 0
        name = None
        obj = _PRESET_NAME.get(self._set)
        if obj and 1 <= number <= MAX_PRESET:
            try:
                r = link.call(object_number(0, obj, number), 5, 1, REQUEST_TIMEOUT)
                name = (ocp1.read_string(r.data) or None) if r.ok else None
            except (ocp1.RequestTimeout, ocp1.ProtocolError):
                pass                    # logged by number instead
        with self._lock:
            self._preset_name = name
        before, self._preset_logged = self._preset_logged, (number, name)
        if before is not None and before[0] != number:
            self._event(f"AmpPreset {number}{f' “{name}”' if name else ''} selected" if number
                        else "No AmpPreset selected")

    # -- status --------------------------------------------------------------------

    def _load_stored_state(self) -> None:
        """Pick up where the last run left off, so that a restart of Spot
        doesn't log every amp's unchanged status again."""
        try:
            with session_scope() as s:
                a = s.get(DbAmp, self.amp_id)
                if a is not None:
                    self._stored_status = (a.status, a.status_text)
                    self.status_since = a.status_since
                    self._port = a.found_port
        except Exception:
            log.exception("could not read the stored state of amp %s", self.amp_name)

    def _check_status(self) -> None:
        """Work out the status from the values, and log channel errors (the
        status text names only the first)."""
        self._check_at = None
        v = self.values
        status = device_status(v, self.st.warn_preset)
        # After a restart of Spot, errors it had already logged aren't news.
        known = self.status is None and self._stored_status == status
        for ch in CHANNELS:
            text = (v.get(f"error_text.{ch}") or "error") if v.get(f"error.{ch}") else None
            if text != self._errors_logged.get(ch):
                if text:
                    self._errors_logged[ch] = text
                    if not known:
                        self._event(f"{self._channel(ch)} error: {text}")
                else:
                    self._errors_logged.pop(ch, None)
                    self._event(f"{self._channel(ch)} error cleared")
        self._set_status(*status)

    def _set_status(self, key: str, text: str) -> None:
        first = self.status is None
        if (self.status, self.status_text) == (key, text):
            return
        # A different reason for being offline (refused, then timed out) isn't news.
        same_offline = key == "offline" and self.status == "offline"
        previous = self._stored_status if first else (self.status, self.status_text)
        same_as_stored = first and (previous == (key, text)
                                    or key == "offline" == previous[0])
        now = datetime.now(timezone.utc)
        with self._lock:
            if self.status_since is None or previous[0] != key:
                self.status_since = now
            self.status, self.status_text = key, text
        if not (same_offline or same_as_stored):
            label = STATUSES[key].label
            line = f"Status {label.upper()}" + (f": {text}" if text != label else "")
            if key == "ok" and previous[0] == "offline":
                line += f" (connected again at {self.peer_ip})"
            self._event(line)
            log.log(logging.INFO if key == "ok" else logging.WARNING,
                    "amp %s [%s]: %s", self.amp_name, self.st.host, line)
        self._written.pop("status", None)      # store the new value on the next pass
        self._status_unsaved = True
        self._db("saving the status", self._save_status)

    def _save_status(self) -> None:
        key, text = self.status, self.status_text
        with session_scope() as s:
            a = s.get(DbAmp, self.amp_id)
            if a is not None:
                a.status, a.status_text, a.status_since = key, text, self.status_since
                if key != "offline":
                    a.last_seen_at = datetime.now(timezone.utc)
        self._status_unsaved = False

    # -- identity --------------------------------------------------------------------

    def _record_identity(self) -> None:
        """Remember which amplifier this is, and say so when it is another
        one than before or one Spot knows from somewhere else."""
        name = (self.values.get("device_name") or "")[:255] or None

        def save() -> list[str]:
            # One at a time: amps of the same name connecting together must
            # not both take that name.
            with _IDENTITY_LOCK:
                return self._save_identity(*self._identity_unsaved, name)
        lines = self._db("saving the identity", save)
        if lines is None:
            return                       # tried again by _tick
        self._identity_unsaved = None
        for line in lines:
            self._event(line)
            log.info("amp %s [%s]: %s", self.amp_name, self.st.host, line)

    def _channel_names(self) -> str | None:
        names = [(ch, self.values.get(f"name.{ch}")) for ch in CHANNELS]
        return ", ".join(f"{ch} {name}" for ch, name in names if name) or None

    def _save_identity(self, model: str, guid: str, device_name: str | None) -> list[str]:
        lines: list[str] = []
        adopted = None
        now = datetime.now(timezone.utc)
        ip = self.peer_ip or self.st.host
        with session_scope() as s:
            a = s.get(DbAmp, self.amp_id)
            if a is None:
                return []
            described = f"{model}" + (f" “{device_name}”" if device_name else "")
            channels = self._channel_names()
            replaced = a.model is not None and a.model != model
            if a.model is None:
                lines.append(f"Identified as {described} at {ip}")
            elif replaced:
                lines.append(f"Different amplifier at this address: {described}. Before: {a.model}"
                             + (f" “{a.device_name}”" if a.device_name else ""))
            elif a.device_name and device_name and a.device_name != device_name:
                lines.append(f"Amp name changed from “{a.device_name}” to “{device_name}”: "
                             "a new name, or a different amplifier at this address")
            a.model, a.guid = model, guid
            if device_name or replaced:
                a.device_name = device_name
            a.found_port, a.last_seen_at = self._port, now
            if a.auto_name and device_name:
                old = a.name
                if adopt_name(s, a):
                    adopted = a.name
                    log.info("amp %s is now called %s", old, a.name)
            if not _touch_identity(s, a, ip, channels, now):
                seen = moved_from(s, a, ip, now)
                if seen is not None:
                    where = f" ({seen.location})" if seen.location else ""
                    lines.append(f"A {model} with the name “{device_name}” was last seen as "
                                 f"{seen.amp_name}{where} at {seen.ip}")
                _new_identity(s, a, ip, channels, now)
        if adopted:                      # only once it is committed
            self.amp_name = adopted
            logforward.reload()
        return lines

    def _save_device_name(self, name: str) -> None:
        def save() -> None:
            with session_scope() as s:
                a = s.get(DbAmp, self.amp_id)
                if a is None:
                    return
                a.device_name = name[:255] or None
                _new_identity(s, a, self.peer_ip or self.st.host, self._channel_names(),
                              datetime.now(timezone.utc))
        self._db("saving the amp's name", save)

    # -- storing ---------------------------------------------------------------------

    def _db(self, what: str, fn: Callable, *args: Any) -> Any:
        """Run a database step. A database problem must not cost the amp its
        connection (every reconnect means another round of requests)."""
        try:
            out = fn(*args)
        except Exception as e:
            if not self._db_failing:
                log.error("amp %s: %s failed: %s", self.amp_name, what,
                          " ".join(str(e).split())[:300])
            self._db_failing = True
            self._db_retry_at = time.monotonic() + DB_RETRY_SECONDS
            return None
        self._db_failing = False
        return out

    def _event(self, line: str) -> None:
        now = datetime.now(timezone.utc)
        self._events.append((now, line))
        with self._lock:
            self.recent.append((now, line))

    def _tick(self) -> None:
        """Work between messages: settle the status, store what is due."""
        now = time.monotonic()
        if self.ready:
            if self._check_at is not None and now >= self._check_at:
                self._check_status()
            if self._inputs_at is not None and now >= self._inputs_at:
                self._log_inputs()
            self._clip_summary(now)
        # Everything below needs the database: one failure ends the pass, so a
        # database that hangs is waited for once and not at every step.
        for step in (self._load_monitors, self._save_unsaved, self._store_events,
                     self._store_values):
            if now < self._db_retry_at:
                return
            step()

    def _save_unsaved(self) -> None:
        if self._status_unsaved:
            self._db("saving the status", self._save_status)
        if self._identity_unsaved and self.ready:
            self._record_identity()

    def _store_values(self) -> None:
        now = time.monotonic()
        if self.status is not None and self._status_due(now):
            self._write([("status", float(STATUSES[self.status].code))], now)
        if not self.ready:
            return
        if now >= self._next_flush:
            self._next_flush = now + self.st.interval
            self._flush(now)
        if now - self._last_seen_written >= LAST_SEEN_SECONDS:
            self._last_seen_written = now
            self._db("saving last seen", self._save_last_seen)

    def _status_due(self, now: float) -> bool:
        last = self._written.get("status")
        return last is None or now - last[1] >= STATUS_HEARTBEAT

    def _save_last_seen(self) -> None:
        now = datetime.now(timezone.utc)
        with session_scope() as s:
            a = s.get(DbAmp, self.amp_id)
            if a is None:
                return
            a.last_seen_at = now
            if self._identity_unsaved is None and not _touch_identity(
                    s, a, self.peer_ip or self.st.host, self._channel_names(), now):
                _new_identity(s, a, self.peer_ip or self.st.host, self._channel_names(), now)

    def _load_monitors(self) -> None:
        now = time.monotonic()
        if not self._refresh.is_set() and self._monitors_loaded is not None \
                and now - self._monitors_loaded < MONITOR_CACHE_SECONDS:
            return
        self._refresh.clear()
        self._monitors_loaded = now

        def load() -> dict[str, dict[str, Any]]:
            with session_scope() as s:
                rows = s.execute(select(Monitor.id, Monitor.dbamp_field, Monitor.decimal_places)
                                 .where(Monitor.dbamp_id == self.amp_id,
                                        Monitor.enabled.is_(True))).all()
            return {f: {"id": mid, "decimals": dec} for mid, f, dec in rows}
        monitors = self._db("reading the monitors", load)
        if monitors is None:
            self._monitors_loaded = now - MONITOR_CACHE_SECONDS + 5   # try again soon
        else:
            self._monitors = monitors

    def _store_events(self) -> bool:
        """Write waiting event lines, oldest first. False = try again later."""
        mon = self._monitors.get("events")
        while self._events:
            if mon is None:
                if self._monitors_loaded is None or self._db_failing:
                    return False
                self._events.clear()     # the log monitor is disabled or deleted
                return True
            ts, line = self._events[0]
            try:
                store_reading(mon["id"], None, line, ts)
            except (MalformedData, IntegrityError):
                self._refresh.set()      # an unusable line, or the monitor is gone
            except Exception as e:
                self._db("storing an event", self._raise, e)
                return False
            self._events.popleft()
        return True

    @staticmethod
    def _raise(e: Exception) -> None:
        raise e

    def _sample(self) -> list[tuple[str, float]]:
        """The channel values for the interval that just ended."""
        out: list[tuple[str, float]] = []
        for field in self._monitors:
            metric, _, ch = field.partition(".")
            if metric not in METRIC_MAP or field not in self.values:
                continue
            now_value = self.values[field]
            if metric == "level":
                value = self._peak.get(field, now_value)
            elif metric == "clip":
                value = max(self._onsets[field], int(bool(now_value)))
            elif metric in ("gr", "signal"):
                value = int(field in self._seen or bool(now_value))
            else:
                value = now_value
            out.append((field, float(value)))
        self._peak.clear()
        self._seen.clear()
        self._onsets.clear()
        return out

    def _flush(self, now: float) -> None:
        """Store this interval's values. One that didn't change is repeated
        only every 4 intervals: often enough for charts not to show a gap,
        while an idle amp costs little storage."""
        repeat = max(20, 4 * self.st.interval) - 0.5
        rows = []
        for field, value in self._sample():
            decimals = self._monitors[field]["decimals"]
            if decimals is not None:
                value = round(value, decimals)
            last = self._written.get(field)
            if last is None or last[0] != value or now - last[1] >= repeat:
                rows.append((field, value))
        self._write(rows, now)

    def _write(self, rows: list[tuple[str, float]], now: float) -> None:
        rows = [(f, v) for f, v in rows if f in self._monitors]
        if not rows:
            return

        def store() -> bool:
            try:
                store_values([(self._monitors[f]["id"], v) for f, v in rows],
                             datetime.now(timezone.utc))
            except IntegrityError:       # a monitor was deleted a moment ago
                self._refresh.set()
                return False
            return True
        if self._db("storing readings", store):
            for f, v in rows:
                self._written[f] = (v, now)


# ---------------------------------------------------------------------------
# Uptime Kuma push
# ---------------------------------------------------------------------------

KUMA_INTERVAL = 30          # half of a Kuma push monitor's usual 60 s heartbeat
KUMA_TIMEOUT = 5
KUMA_MAX_MESSAGE = 1000      # keeps the URL below the usual 8 kB limit
VENUE_URLS_KEY = "kuma_venue_push"       # settings row: {venue: push URL}, "" = all venues

Target = tuple[str, Any]                 # ("amp", id) or ("venue", name)


def venue_push_urls(s: Session) -> dict[str, str]:
    row = s.get(Setting, VENUE_URLS_KEY)
    return json.loads(row.value) if row is not None else {}


def save_venue_push_urls(s: Session, urls: dict[str, str]) -> None:
    s.merge(Setting(key=VENUE_URLS_KEY, value=json.dumps(urls)))


def kuma_url(base: str, up: bool, msg: str, ping: float | None) -> str:
    """An Uptime Kuma push URL (as copied, query string or not) with this status."""
    parts = urlsplit(base)
    query = {"status": "up" if up else "down", "msg": msg[:KUMA_MAX_MESSAGE],
             "ping": f"{ping:.0f}" if ping is not None else ""}
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


class KumaPusher(threading.Thread):
    """Calls the Uptime Kuma push URLs of amps and venues every 30 seconds and as
    soon as their status changes. If Spot itself dies, the calls stop and Kuma
    reports it."""

    def __init__(self, manager: "AmpManager"):
        super().__init__(daemon=True, name="dbamp-kuma")
        self._manager = manager
        self._stop_event = threading.Event()
        self._urls: dict[Target, str] = {}
        self._rows: list[AmpRow] = []
        self._loaded = 0.0
        self._sent: dict[Target, tuple[float, str]] = {}   # target -> (when, state)
        self._busy: set[Target] = set()
        self._failing: set[Target] = set()

    def stop(self) -> None:
        self._stop_event.set()

    def reload(self) -> None:
        self._loaded = 0.0

    def run(self) -> None:
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="kuma") as pool:
            while not self._stop_event.wait(1.0):
                try:
                    self._pass(pool)
                except Exception:
                    log.exception("Uptime Kuma push failed")

    def _pass(self, pool: ThreadPoolExecutor) -> None:
        now = time.monotonic()
        if not self._loaded or now - self._loaded > 60:
            self._loaded = now
            with session_scope() as s:
                urls: dict[Target, str] = {("amp", i): url for i, url in s.execute(
                    select(DbAmp.id, DbAmp.kuma_push_url).where(
                        DbAmp.enabled.is_(True), DbAmp.kuma_push_url.is_not(None)))}
                venues = venue_push_urls(s)
                self._rows = amp_rows(s, DbAmp.enabled.is_(True)) if venues else []
            urls.update({("venue", v): url for v, url in venues.items()})
            self._urls = urls
        for target, url in self._urls.items():
            if target in self._busy:
                continue
            up, state, message, ping = self._read(target)
            if state is None:
                continue
            last = self._sent.get(target)
            if last and last[1] == state and now - last[0] < KUMA_INTERVAL:
                continue
            self._sent[target] = (now, state)
            self._busy.add(target)
            pool.submit(self._push, target, kuma_url(url, up, message, ping))

    def _read(self, target: Target) -> tuple[bool, str | None, str, float | None]:
        """(up, state, message, ping). A changed state is sent straight away;
        None means there is nothing to say yet."""
        kind, key = target
        if kind == "venue":
            rows = [r for r in self._rows if not key or r.location == key]
            g = group_health([amp_health(r, self._manager.snapshot(r.id)) for r in rows])
            return g["up"], g["message"], g["message"], None
        snap = self._manager.snapshot(key)
        if snap is None or snap["status"] is None:
            return False, None, "", None
        return snap["status"] in UP_STATES, snap["status"], snap["status_text"], snap["rtt_ms"]

    def _push(self, target: Target, url: str) -> None:
        name = f"{target[0]} {target[1] or '(all)'}"
        try:
            _status, err = http_request(url, "GET", None, timeout=KUMA_TIMEOUT)
            if err and target not in self._failing:
                self._failing.add(target)
                # Without the URL: its path holds the push token.
                if urlsplit(url).path in err:
                    err = "the push URL is not correct"
                log.warning("Uptime Kuma push for %s failed: %s", name, err)
            elif not err and target in self._failing:
                self._failing.discard(target)
                log.info("Uptime Kuma push for %s works again", name)
        finally:
            self._busy.discard(target)


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------

class Heartbeat(threading.Thread):
    """Sends every connected amp the heartbeat it expects."""

    def __init__(self, workers: WorkerRegistry[AmpClient]):
        super().__init__(daemon=True, name="dbamp-heartbeat")
        self._workers = workers
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        while not self._stop_event.wait(1.0):
            for amp_id in self._workers.status():
                client = self._workers.get(amp_id)
                if client is not None:
                    client.heartbeat()


class AmpManager:
    """One AmpClient thread per enabled amplifier."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._workers: WorkerRegistry[AmpClient] = WorkerRegistry()
        self._kuma = KumaPusher(self)
        self._heartbeat = Heartbeat(self._workers)

    def start_enabled(self) -> None:
        with session_scope() as s:
            settings = [AmpSettings.of(a) for a in
                        s.scalars(select(DbAmp).where(DbAmp.enabled.is_(True)))]
        self.start_many(settings)
        self._kuma.start()
        self._heartbeat.start()

    def start_many(self, settings: list[AmpSettings]) -> None:
        """Start several clients spread over a few seconds, not all at once
        (and not before the log forwarder knows their event logs)."""
        spread = min(10.0, 0.1 * len(settings))
        for st in settings:
            self.start(st, 1.0 + random.uniform(0, spread))

    def start(self, st: AmpSettings, delay: float = 0.0) -> None:
        self._workers.spawn(st.id, lambda: AmpClient(st, delay))

    def apply(self, st: AmpSettings, enabled: bool) -> None:
        """An amp was saved: restart its client only if that is needed."""
        client = self._workers.get(st.id)
        if enabled and client is not None and client.is_alive() and client.st == st:
            client.amp_name = st.name
            client.refresh_monitors()
        else:
            self.stop(st.id)
            if enabled:
                self.start(st, 1.0)
        self._kuma.reload()

    def stop(self, amp_id: int) -> None:
        self._workers.stop(amp_id)
        self._kuma.reload()

    def refresh(self, amp_id: int | None) -> None:
        """Tell an amp's client its monitors changed."""
        client = self._workers.get(amp_id) if amp_id is not None else None
        if client is not None:
            client.refresh_monitors()

    def reload_push(self) -> None:
        """The venue push URLs changed."""
        self._kuma.reload()

    def shutdown(self) -> None:
        self._kuma.stop()
        self._heartbeat.stop()
        self._workers.shutdown()

    def snapshot(self, amp_id: int) -> dict[str, Any] | None:
        """What the client knows now; None when no client is running."""
        client = self._workers.get(amp_id)
        return client.snapshot() if client is not None and client.is_alive() else None


# ---------------------------------------------------------------------------
# Views (web pages, API, health checks)
# ---------------------------------------------------------------------------

def current_state(enabled: bool, snap: dict[str, Any] | None) -> tuple[str, str]:
    """(state key, text): a STATUSES key, or "disabled" / "starting"."""
    if not enabled:
        return "disabled", "This amplifier is disabled in Spot"
    if snap is None or snap["status"] is None:
        return "starting", "Spot tries to connect to the amplifier"
    return snap["status"], snap["status_text"]


# While Spot connects (after a restart, or an amp's settings changed) the last
# known status stands in, so that Spot's own restarts don't look like failures.
STARTING_GRACE = 120


class AmpRow(NamedTuple):
    """What a health check needs from the database."""
    id: int
    name: str
    host: str
    location: str | None
    enabled: bool
    status: str | None
    status_text: str | None


def amp_rows(s: Session, *where: Any) -> list[AmpRow]:
    return [AmpRow(*r) for r in s.execute(
        select(DbAmp.id, DbAmp.name, DbAmp.host, DbAmp.location, DbAmp.enabled,
               DbAmp.status, DbAmp.status_text).where(*where).order_by(DbAmp.name))]


def _public_name(amp_id: int, name: str, host: str) -> str:
    """An amp's name without its address: Spot adds it to tell same-named
    amps apart, and uses it alone until an unnamed amp has answered."""
    name = name.replace(f"({host[:17]})", f"#{amp_id}")
    return f"Amplifier #{amp_id}" if host.lower() in name.lower() else name


def amp_health(r: AmpRow, snap: dict[str, Any] | None) -> dict[str, Any]:
    """One amp for a health check: names and states only, never its address."""
    state, message = current_state(r.enabled, snap)
    if state == "starting" and r.status and (snap is None or snap["age"] < STARTING_GRACE):
        state, message = r.status, r.status_text or ""
    if state == "offline":
        message = "No connection to the amplifier"     # the full text has its address
    return {"id": r.id, "name": _public_name(r.id, r.name, r.host), "location": r.location,
            "up": state in UP_STATES, "status": state.upper(), "message": message}


def group_health(amps: list[dict[str, Any]]) -> dict[str, Any]:
    """Several amps as one: down when one of them is offline or has an error.
    Warnings are named but leave it up."""
    if not amps:
        # A misspelt venue must not look healthy.
        return {"up": False, "status": "UNKNOWN", "total": 0, "problems": 0, "warnings": 0,
                "message": "There are no enabled amplifiers here"}

    def names(items: list[dict[str, Any]]) -> str:
        return "; ".join(f"{a['name']}: " + ("offline" if a["status"] == "OFFLINE" else a["message"])
                         for a in items[:20])

    # One just added, and not heard from yet, isn't a problem of its venue.
    down = [a for a in amps if not a["up"] and a["status"] != "STARTING"]
    warn = [a for a in amps if a["status"] == "WARNING"]
    ok = sum(a["status"] == "OK" for a in amps)
    parts = [f"{len(down)} of {len(amps)} down ({names(down)})"] if down else []
    parts.append(f"{ok} of {len(amps)} OK")
    if warn:
        parts.append(f"{len(warn)} warning{'' if len(warn) == 1 else 's'} ({names(warn)})")
    return {"up": not down, "status": "PROBLEM" if down else "WARNING" if warn else "OK",
            "message": ", ".join(parts), "total": len(amps), "problems": len(down),
            "warnings": len(warn)}


def amp_view(a: DbAmp, snap: dict[str, Any] | None) -> dict[str, Any]:
    """An amp's row and what its client knows right now, as plain data."""
    state, text = current_state(a.enabled, snap)
    # Values from before a lost connection are not shown as current.
    values = snap["values"] if snap and snap["ready"] else {}
    known = STATUSES.get(state)
    return {
        "id": a.id, "name": a.name, "description": a.description, "host": a.host,
        "port": a.port, "found_port": a.found_port, "location": a.location,
        "enabled": a.enabled, "auto_name": a.auto_name,
        "metrics": parse_metrics(a.metrics), "interval_seconds": a.interval_seconds,
        "retention_days": a.retention_days, "warn_preset": a.warn_preset,
        "kuma_push_url": a.kuma_push_url,
        "model": a.model, "device_name": a.device_name,
        "status": state, "status_label": known.label if known else state.capitalize(),
        "status_text": text,
        "status_since": snap["status_since"] if snap and known else None,
        "last_seen_at": datetime.now(timezone.utc) if values else a.last_seen_at,
        "connected": bool(values),
        "standby": values.get("power_ok") is False,
        "preset": values.get("active_preset") or None,
        "preset_name": snap["preset_name"] if values else None,
        "preset_modified": (values.get("preset_modified") or 0) > 0,
        "fallback_active": bool(values.get("fallback_active")),
        "override_active": bool(values.get("override_active")),
        "channels": [{
            "channel": ch,
            "name": values.get(f"name.{ch}") or None,
            "inputs": active_inputs(values, ch, a.model),
            "muted": values.get(f"mute.{ch}"),
            "gain": values.get(f"gain.{ch}"),
            "level": values.get(f"level.{ch}"),
            "signal": values.get(f"signal.{ch}"),
            "limiting": values.get(f"gr.{ch}"),
            "clip": values.get(f"clip.{ch}"),
            "error": ((values.get(f"error_text.{ch}") or "error")
                      if values.get(f"error.{ch}") else None),
        } for ch in CHANNELS],
    }

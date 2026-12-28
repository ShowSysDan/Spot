"""Fire alarm panels (Siemens), read through the monitoring company.

Spot does not talk to the panel. The company that monitors it offers its event
history as JSON behind a URL, and Spot reads that: once an hour, and after a
panel is added also the 12 months before, page by page.

What the service does (found by observation; it has no documentation):

  - `arguments` is a comma-separated list. Position 3 is a start date, which it
    ignores, position 4 the end date (inclusive), position 7 the account.
  - It returns the newest ~80 events up to the end date and does not say if
    there are more. Spot goes back by asking for the oldest date it received.
  - Events have no ID, and two can be the same in all fields.
  - A bad request can give no events and thousands of `categories` (the full
    table of event codes, normally 4).

Everything received is kept in `fire_events`. Two log monitors are made from
it: "log" has a line for each event, "events" only what changed: fire,
trouble, supervisory, test mode, normal mode. Log pages are readable without
sign-in, so these lines never contain the service's free-text fields, which
hold names, phone numbers and email addresses.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, NamedTuple
from urllib.parse import quote, unquote, urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from . import logforward
from .db import session_scope
from .ingest import MAX_LABEL_CHARS, clean_label
from .models import FireEvent, FirePanel, Monitor, Reading
from .notify import http_get
from .util import format_local
from .workers import WorkerRegistry

log = logging.getLogger("spot.firepanel")

CATEGORY = "Fire alarm"
MAX_NAME = 80
POLL_SECONDS = 3600
BACKFILL_DAYS = 366             # 12 months, leap years included
MIN_RETENTION = 400             # more than the past data, or it would be deleted at once
DEFAULT_RETENTION = 3650

HTTP_TIMEOUT = 60
MAX_RESPONSE = 16 * 1024 * 1024
WALK_PAUSE = 5                  # seconds between requests for past data
RETRY_SECONDS = (60, 300, 900, 3600)
MAX_CATEGORIES = 100            # more than this and no events: a refused request
REFUSED_TRIES = 5               # then past data ends where the service refuses to go on
FULL_PAGE = 70                  # the ~80 event limit, with some margin

# The service gives local times without a zone; the panel is in Florida. Not
# the display zone: changing how Spot shows times must not move the events.
EVENT_TZ = ZoneInfo("America/New_York")


# ---------------------------------------------------------------------------
# Event types
# ---------------------------------------------------------------------------

GROUPS = {
    "fire": "Fire", "supervisory": "Supervisory", "trouble": "Trouble",
    "test": "Test / normal mode", "operator": "Operator", "message": "Messages", "other": "Other",
}
# kind -> group. The kinds in _STATE_KINDS drive derive().
KINDS = {
    "fire": "fire", "fire_restore": "fire", "dispatch": "fire",
    "supervisory": "supervisory", "supervisory_restore": "supervisory",
    "trouble": "trouble", "trouble_restore": "trouble", "trouble_report": "trouble",
    "test_on": "test", "test_clear": "test", "test_expired": "test",
    "operator": "operator", "message": "message", "other": "other",
}
_STATE_KINDS = tuple(k for k, g in KINDS.items() if g in ("fire", "supervisory", "trouble", "test"))

_BY_ID = {
    "101": "fire", "CIR110": "fire_restore", "DISPFD": "dispatch", "DP": "dispatch",
    "955": "supervisory", "CIR200": "supervisory_restore",
    "545": "trouble", "CIR300": "trouble_restore", "P000": "trouble_report",
    "ONTEST": "test_on", "CLTEST": "test_clear", "TY105": "test_expired",
    "SENTXT": "message", "MSG101": "message", "CLK007": "message", "CLK101": "message",
    "CLACC": "operator", "AMM": "operator", "AMNM": "operator", "PC": "operator",
    "FC": "operator", "ACTKT": "operator", "MODEM": "operator", "VCTEL": "operator",
}
_CID = re.compile(r"\bCID,([ER])(\d{3})\b")     # Contact ID: E = event, R = restore
_CIR = re.compile(r"CIR(\d{3})")


def classify(event_id: str, match: str = "", state: str = "", key: str = "") -> str:
    """The kind of an event: by its code, and for a code that is not known by
    the Contact ID in `match` (110-118 fire, 200-206 supervisory, 3xx trouble)."""
    if event_id in _BY_ID:
        return _BY_ID[event_id]
    cid, cir = _CID.search(match), _CIR.fullmatch(event_id)
    if cid or cir:
        restore = cir is not None or cid[1] == "R"
        code = int(cir[1] if cir else cid[2])
        base = ("fire" if 110 <= code <= 118 else "supervisory" if 200 <= code <= 206
                else "trouble" if 300 <= code <= 399 else None)
        if base:
            return f"{base}_restore" if restore else base
    return "fire" if key == "F" and state == "A" else "other"


def zone_number(zone: str | None) -> str | None:
    """"2" from "2", or from a restore's "2E300" (zone 2, code 300)."""
    m = re.match(r"\s*(\d+)(?:[A-Z]\d+)?\s*$", zone or "")
    return m[1].lstrip("0") or "0" if m else None


# ---------------------------------------------------------------------------
# The service: request and response
# ---------------------------------------------------------------------------

class ServiceError(Exception):
    """The service did not give usable data. The text is shown to people."""


class Refused(ServiceError):
    """No events, but the full table of event codes. Seen once, for a range that
    has events; possibly also the answer for a time before the first event."""


def split_url(url: str, arguments: str = "") -> tuple[str, str]:
    """(URL without `arguments`, decoded arguments) from what a person pasted:
    a full request URL, or a URL and its arguments. ValueError if unusable."""
    url = url.strip()
    try:
        parts = urlsplit(url)
        ok = parts.scheme in ("http", "https") and bool(parts.hostname) and parts.port != 0
    except ValueError:
        ok = False
    if not ok or len(url) > 2000 or not all("!" <= c <= "~" for c in url):
        raise ValueError("The service URL must be an http(s) URL without spaces.")
    keep = []
    for item in parts.query.split("&"):
        name, _, value = item.partition("=")
        if name.lower() == "arguments":
            arguments = arguments.strip() or value
        elif item:
            keep.append(item)
    arguments = re.sub(r"^.*?arguments=", "", arguments.strip(), flags=re.IGNORECASE)
    if "%" in arguments:
        arguments = unquote(arguments)
    a = arguments.split(",")
    if (len(a) < 7 or not a[6].strip().isdigit() or len(arguments) > 500
            or not all("!" <= c <= "~" for c in arguments)):
        raise ValueError("The arguments must be a comma-separated list with the start date in position 3, "
                         "the end date in position 4 and the account number in position 7.")
    return parts._replace(query="&".join(keep), fragment="").geturl(), arguments


def account(arguments: str) -> str:
    return arguments.split(",")[6].strip()


def request_url(url: str, arguments: str, start: date, end: date) -> str:
    a = arguments.split(",")
    a[2], a[3] = f"{start:%m/%d/%Y}", f"{end:%m/%d/%Y}"
    return f"{url}{'&' if '?' in url else '?'}arguments={quote(','.join(a), safe='')}"


@dataclass(frozen=True)
class Event:
    ts: datetime
    key: str
    event_id: str
    name: str | None
    kind: str
    zone: str | None
    place: str | None
    expires_at: datetime | None
    placed_by: str | None
    raw: str

    @property
    def day(self) -> date:
        return self.ts.astimezone(EVENT_TZ).date()


def _text(value: Any) -> str:
    """On one line, without what PostgreSQL text can't hold (NUL, half characters)."""
    if value is None:
        return ""
    return " ".join(str(value).replace("\x00", " ").encode("utf-8", "replace").decode().split())


def _local(text: str, fmt: str) -> datetime:
    return datetime.strptime(text, fmt).replace(tzinfo=EVENT_TZ).astimezone(timezone.utc)


def _expiry(comment: str) -> datetime | None:
    m = re.search(r"Expires:\s*(\d{1,2}/\d{1,2}/\d{4} \d{1,2}:\d{2}:\d{2})", comment)
    try:
        return _local(m[1], "%m/%d/%Y %H:%M:%S") if m else None
    except (ValueError, OverflowError):     # e.g. 12/31/9999
        return None


def parse_event(e: dict[str, Any], seen: Counter) -> Event:
    """One entry of `eventHistory`. `seen` counts equal entries of a response,
    so that two identical events get two keys. ValueError if it has no time."""
    when, event_id = _text(e.get("eventTime")), _text(e.get("eventId"))[:64]
    comment, zone = _text(e.get("comment")), _text(e.get("zone"))
    ts = _local(when, "%I:%M:%S %p %b %d, %Y")
    ident = json.dumps([_text(e.get("csNo")), when, event_id, zone, comment])
    seen[ident] += 1
    kind = classify(event_id, _text(e.get("match")), _text(e.get("state")), _text(e.get("key")))
    by = re.search(r"\bBy\s+(.+?)\s+from\b", comment) if kind == "test_on" else None
    return Event(
        ts=ts, key=hashlib.sha256(f"{ident}#{seen[ident]}".encode()).hexdigest(),
        event_id=event_id, name=_text(e.get("eventName")) or None, kind=kind,
        zone=zone[:64] or None, place=_text(e.get("commentLocation")) or None,
        expires_at=_expiry(comment) if kind == "test_on" else None,
        placed_by=by[1] if by else None,
        raw=json.dumps(e))


def parse_response(body: bytes) -> list[Event]:
    """The events of a response, oldest first."""
    try:
        data = json.loads(body.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise ServiceError("The response is not JSON. Make sure that the URL is correct "
                           "and that it operates without a sign-in.") from None
    history = data.get("eventHistory") if isinstance(data, dict) else None
    if not isinstance(history, list):
        raise ServiceError("The response does not contain an event history.")
    categories = data.get("categories")
    if not history and isinstance(categories, list) and len(categories) > MAX_CATEGORIES:
        raise Refused("The service sent its table of event codes and no events. "
                           "Make sure that the arguments are correct.")
    seen: Counter = Counter()
    out, bad = [], 0
    for e in history:
        try:
            out.append(parse_event(e, seen))
        except (AttributeError, TypeError, ValueError, OverflowError):
            bad += 1
    if bad and not out:
        raise ServiceError("Spot cannot read the time of the events in the response.")
    if bad:
        log.warning("fire panel: %d event(s) in a response have no usable time and were skipped", bad)
    # Newest first in the response; the sort is stable, so equal times keep their order.
    return sorted(reversed(out), key=lambda ev: ev.ts)


def fetch(url: str, arguments: str, start: date, end: date) -> list[Event]:
    body, err = http_get(request_url(url, arguments, start, end), HTTP_TIMEOUT, MAX_RESPONSE)
    if err or body is None:
        raise ServiceError(f"The service did not answer correctly: {err}")
    return parse_response(body)


# ---------------------------------------------------------------------------
# What the events mean: alarms, tests and the present state
# ---------------------------------------------------------------------------

@dataclass
class Episode:
    """A fire alarm, a supervisory or a trouble: from its signal to its restore."""
    start: datetime
    what: str
    end: datetime | None = None
    lost_restore: bool = False              # a new alarm came, and no restore before it
    on_test: bool = False
    test_after: datetime | None = None      # fire: when a test was placed after it
    dispatched: datetime | None = None


@dataclass
class TestWindow:
    """Time on test. Placements that overlap make one window."""
    start: datetime
    end: datetime | None                    # None: the expiry could not be read
    ended: str = ""                         # "expired" / "cleared"; blank while it is on
    placed_by: list[str] = field(default_factory=list)


class Change(NamedTuple):
    ts: datetime
    text: str


@dataclass
class Derived:
    alarms: list[Episode] = field(default_factory=list)
    supervisories: list[Episode] = field(default_factory=list)
    troubles: dict[str, Episode] = field(default_factory=dict)      # present ones only
    tests: list[TestWindow] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)

    @property
    def test_now(self) -> TestWindow | None:
        return self.tests[-1] if self.tests and not self.tests[-1].ended else None

    def on_test(self, ts: datetime) -> bool:
        return any(w.start <= ts and (w.end is None or ts < w.end) for w in self.tests)


def duration_text(td: timedelta) -> str:
    sec = max(0, int(td.total_seconds()))
    if sec < 60:
        return f"{sec} s"
    if sec < 3600:
        return f"{sec // 60} min {sec % 60} s"
    return f"{sec // 3600} h {sec % 3600 // 60} min"


def _where(e: Any) -> str:
    zone = zone_number(e.zone)
    parts = [f"zone {zone}" if zone else "", e.place or ""]
    return ", ".join(p for p in parts if p)


# Zone descriptions for a trouble or restore that comes without one.
_TROUBLE_ZONES = {"2": "FIRE TROUBLE", "6": "SYSTEM TROUBLE"}
_EARLIER = "EARLIER TROUBLE"
_LATE_EXPIRY = timedelta(minutes=5)         # "test expired" arrives seconds after the expiry
_TEST_AFTER = _DISPATCH_AFTER = timedelta(hours=1)
_RESEND = timedelta(minutes=2)


def derive(events: Iterable[Any], now: datetime) -> Derived:
    """Follow the events (oldest first) and work out what was on when."""
    d = Derived()
    fires: dict[str, Episode] = {}
    supers: dict[str, Episode] = {}
    last_dispatch: datetime | None = None

    def say(ts: datetime, head: str, *details: str) -> None:
        d.changes.append(Change(ts, " — ".join([head, ", ".join(x for x in details if x)])
                                if any(details) else head))

    def end_test(ts: datetime, how: str) -> None:
        w = d.test_now
        if w:
            w.end, w.ended = ts, how
            say(ts, "NORMAL MODE", f"the test {'expired' if how == 'expired' else 'was cleared'}")

    def expire(until: datetime) -> None:
        w = d.test_now
        if w and w.end is not None and w.end <= until:
            end_test(w.end, "expired")

    def signal(e: Any, active: dict[str, Episode], done: list[Episode], head: str) -> None:
        zone = zone_number(e.zone) or ""
        old = active.get(zone)
        if old is not None:                 # sent again while it is on
            if e.ts - old.start <= _RESEND:
                return
            if done is not d.alarms:
                say(e.ts, f"{head} sent again", _where(e))
                return
            # All fire alarms use one zone. Never hide one because the restore
            # of the alarm before it is missing.
            old.lost_restore = True
        active[zone] = ep = Episode(e.ts, _where(e), on_test=d.test_now is not None)
        done.append(ep)
        say(e.ts, head, _where(e), "on test" if ep.on_test else "not on test")

    def restore(e: Any, active: dict[str, Episode], head: str) -> None:
        zone = zone_number(e.zone) or ""
        ep = active.pop(zone, None)
        if ep is None and len(active) == 1 and (not zone or "" in active):
            ep = active.popitem()[1]        # one of the two did not say its zone
        if ep:
            ep.end = e.ts
        say(e.ts, head, _where(e), f"after {duration_text(e.ts - ep.start)}" if ep else "")

    for e in events:
        expire(e.ts)
        if e.kind == "fire":
            signal(e, fires, d.alarms, "FIRE ALARM")
        elif e.kind == "fire_restore":
            restore(e, fires, "Fire alarm restored")
        elif e.kind == "dispatch":
            recent = [a for a in d.alarms[-1:] if e.ts - a.start <= _DISPATCH_AFTER]
            for ep in list(fires.values()) or recent:       # it can restore before the dispatch
                ep.dispatched = ep.dispatched or e.ts
            if last_dispatch is None or e.ts - last_dispatch > timedelta(minutes=10):
                say(e.ts, "DISPATCH", "the operator dispatched an agency")
            last_dispatch = e.ts
        elif e.kind == "supervisory":
            signal(e, supers, d.supervisories, "SUPERVISORY")
        elif e.kind == "supervisory_restore":
            restore(e, supers, "Supervisory restored")
        elif e.kind in ("trouble", "trouble_restore"):
            what = (e.place or _TROUBLE_ZONES.get(zone_number(e.zone) or "") or "TROUBLE").upper()
            if e.kind == "trouble":
                if what not in d.troubles:
                    if what != _TROUBLE_ZONES["6"]:     # that one is only the check-in
                        d.troubles.pop(_EARLIER, None)
                    d.troubles[what] = Episode(e.ts, what)
                    say(e.ts, "TROUBLE", what)
            else:
                ep = d.troubles.pop(what, None)
                if ep is None:              # what the panel reported before was this one
                    d.troubles.pop(_EARLIER, None)
                say(e.ts, "Trouble restored", what, f"after {duration_text(e.ts - ep.start)}" if ep else "")
        elif e.kind == "trouble_report":
            if not d.troubles:
                d.troubles[_EARLIER] = Episode(e.ts, _EARLIER)
                say(e.ts, "TROUBLE", "the panel reports that an earlier trouble is still present")
        elif e.kind == "test_on":
            until = e.expires_at if e.expires_at and e.expires_at > e.ts else None
            for ep in d.alarms:
                if not ep.on_test and ep.test_after is None and (
                        (ep.end is None and not ep.lost_restore) or e.ts - ep.start <= _TEST_AFTER):
                    ep.test_after = e.ts
            text = f"until {format_local(until, '%Y-%m-%d %H:%M')}" if until else "no end time"
            w = d.test_now
            if w is None:
                d.tests.append(w := TestWindow(e.ts, until))
                say(e.ts, "TEST MODE", text, "during an active fire alarm" if fires else "")
            elif w.end is not None and (until is None or until > w.end):
                w.end = until
                say(e.ts, "TEST MODE extended", text, "during an active fire alarm" if fires else "")
            if e.placed_by and e.placed_by not in w.placed_by:
                w.placed_by.append(e.placed_by)
        elif e.kind == "test_clear":
            end_test(e.ts, "cleared")
        elif e.kind == "test_expired":
            w = d.test_now
            if w is not None:
                if w.end is None:
                    end_test(e.ts, "expired")
            elif not d.tests or e.ts - d.tests[-1].end > _LATE_EXPIRY:
                # Its start is not in the data.
                say(e.ts, "NORMAL MODE", "the test expired")
    expire(now)
    d.changes.sort(key=lambda c: c.ts)
    return d


def log_line(e: Any) -> str:
    """An event as a line of the public log: no free text, thus no names."""
    details = [_where(e)]
    if e.expires_at:
        details.append(f"until {format_local(e.expires_at, '%Y-%m-%d %H:%M')}")
    details_text = ", ".join(x for x in details if x)
    head = e.name or f"Event {e.event_id}"
    line = f"{head} — {details_text}" if details_text else head
    return (clean_label(line) or "Event")[:MAX_LABEL_CHARS]


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

def sync_monitors(p: FirePanel, before: dict[str, Any] | None = None,
                  syslog_forward: bool | None = None) -> bool:
    """Create the log monitors `p` lacks, and carry its settings over to them
    except where a person changed the monitor itself (`before`: the panel's
    previous name, location and retention). True if one was created."""
    before = before or {}
    have = {m.fire_panel_field: m for m in p.monitors}
    created = False
    for fld, about in (("log", "All entries in the event history of the fire panel."),
                       ("events", "Fire, trouble, supervisory, test mode and normal mode.")):
        if fld not in have:
            created = True
            p.monitors.append(Monitor(
                name=f"{p.name} {fld}", description=about, listener_type="firepanel", kind="log",
                unit="lines", enabled=True, category=CATEGORY, location=p.location,
                retention_days=p.retention_days, fire_panel_field=fld,
                syslog_app_name="firepanel"))
        elif before and have[fld].name == f"{before['name']} {fld}":
            have[fld].name = f"{p.name} {fld}"
    for m in p.monitors:
        for shared in ("location", "retention_days"):
            if shared in before and getattr(m, shared) == before[shared]:
                setattr(m, shared, getattr(p, shared))
        if m.fire_panel_field == "events" and syslog_forward is not None:
            m.syslog_forward = syslog_forward
    return created


def store_events(s: Session, panel_id: int, events: list[Event]) -> list[datetime]:
    """Add the events that are not stored yet. Returns the times of the new ones."""
    if not events:
        return []
    rows = [{"panel_id": panel_id, **vars(e)} for e in events]
    stmt = pg_insert(FireEvent).on_conflict_do_nothing(
        index_elements=["panel_id", "key"]).returning(FireEvent.ts)
    return list(s.scalars(stmt, rows))


def state_events(s: Session, panel_id: int) -> list[Any]:
    """Every event that derive() needs, oldest first."""
    e = FireEvent
    return list(s.execute(
        select(e.ts, e.kind, e.zone, e.place, e.expires_at, e.placed_by)
        .where(e.panel_id == panel_id, e.kind.in_(_STATE_KINDS)).order_by(e.ts, e.id)))


Line = tuple[int, datetime, str]


def sync_lines(s: Session, p: FirePanel, since: datetime | None, now: datetime) -> list[Line]:
    """Make the panel's log monitors agree with its events from `since` on
    (None: all). Past data arrives newest first and can change what later
    events meant, so lines are compared, not only added. Returns the new ones."""
    added: list[Line] = []
    start = since
    for m in s.scalars(select(Monitor).where(Monitor.fire_panel_id == p.id, Monitor.enabled.is_(True))):
        oldest = now - timedelta(days=min(p.retention_days, m.retention_days or p.retention_days))
        since = max(start, oldest) if start else oldest
        if m.fire_panel_field == "log":
            e = FireEvent
            want = [(r.ts, log_line(r)) for r in s.execute(
                select(e.ts, e.event_id, e.name, e.zone, e.place, e.expires_at)
                .where(e.panel_id == p.id, e.ts >= since).order_by(e.ts, e.id))]
        else:
            want = [(c.ts, clean_label(c.text)[:MAX_LABEL_CHARS])
                    for c in derive(state_events(s, p.id), now).changes if c.ts >= since]
        missing = Counter(want)
        extra = []
        for rid, ts, label in s.execute(select(Reading.id, Reading.ts, Reading.label).where(
                Reading.monitor_id == m.id, Reading.ts >= since)):
            if missing[(ts, label)] > 0:
                missing[(ts, label)] -= 1
            else:
                extra.append(rid)
        if extra:
            s.execute(delete(Reading).where(Reading.id.in_(extra)))
        new = []
        for ts, label in want:
            if missing[(ts, label)] > 0:
                missing[(ts, label)] -= 1
                new.append((m.id, ts, label))
        if new:
            s.execute(insert(Reading), [{"monitor_id": mid, "ts": ts, "label": label}
                                        for mid, ts, label in new])
        added += new
    return added


def start_backfill(p: FirePanel, today: date) -> None:
    """Load the last 12 months (again): stored events are not added twice."""
    p.walk_next, p.walk_until = today, today - timedelta(days=BACKFILL_DAYS)
    p.walk_error = p.walk_note = None


def _note(p: FirePanel, text: str) -> None:
    if text not in (p.walk_note or ""):
        p.walk_note = f"{p.walk_note} {text}" if p.walk_note else text


def _day_has_older(s: Session, panel_id: int, day: date, ts: datetime) -> bool:
    """Whether events of `day` before `ts` are stored (from earlier polls)."""
    midnight = datetime(day.year, day.month, day.day, tzinfo=EVENT_TZ)
    return s.scalar(select(FireEvent.id).where(
        FireEvent.panel_id == panel_id, FireEvent.ts >= midnight, FireEvent.ts < ts).limit(1)) is not None


def today_local(now: datetime) -> date:
    return now.astimezone(EVENT_TZ).date()


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------

class FireClient(threading.Thread):
    """One panel: a poll each hour, and the past data in between."""

    def __init__(self, panel_id: int, name: str):
        super().__init__(daemon=True, name=f"firepanel-{panel_id}")
        self.panel_id = panel_id
        self.panel_name = name
        # Not `_stop`: that would shadow Thread._stop() on Python <= 3.12.
        self._stopping = False
        self._wake = threading.Event()
        self._poll_now = False
        self._polled_at: datetime | None = None     # also when it could not be saved
        self._poll_fails = 0
        self._walk_fails = 0
        self._walk_not_before: datetime | None = None
        self._empty_at: date | None = None
        self._refused = 0

    def stop(self) -> None:
        self._stopping = True
        self._wake.set()

    def poll_now(self) -> None:
        self._poll_now = True
        self._wake.set()

    def run(self) -> None:
        log.info("fire panel client started: %s id=%d", self.panel_name, self.panel_id)
        self._wake.wait(2)                          # let the log forwarder start first
        while not self._stopping:
            self._wake.clear()
            if self._stopping:
                break
            try:
                wait = self._step()
            except Exception as e:                  # mostly: no database
                log.error("fire panel %s: %s", self.panel_name, " ".join(str(e).split())[:300])
                wait = 60.0
            self._wake.wait(max(0.1, min(wait, 60.0)))
        log.info("fire panel client stopped: %s id=%d", self.panel_name, self.panel_id)

    def _step(self) -> float:
        """Do what is due. Returns the seconds until there can be more."""
        now = datetime.now(timezone.utc)
        with session_scope() as s:
            p = s.get(FirePanel, self.panel_id)
            if p is None or not p.enabled:
                return 60.0
            s.expunge(p)
        due = self.next_poll(p, now)
        if self._poll_now or due <= now:
            self._poll_now = False
            self._poll(p, now)
            return 0.0 if self._poll_fails == 0 else 60.0
        if p.walk_next is not None and (self._walk_not_before is None or self._walk_not_before <= now):
            self._walk(p, now)
        waits = [due]
        if p.walk_next is not None and self._walk_not_before is not None:
            waits.append(self._walk_not_before)
        return (min(waits) - datetime.now(timezone.utc)).total_seconds()

    def next_poll(self, p: FirePanel, now: datetime) -> datetime:
        last = max((t for t in (p.last_poll_at, self._polled_at) if t), default=None)
        if last is None or last > now:              # never, or the clock was set back
            return now
        # Until the first good answer (a new panel) try more often than hourly.
        wait = (POLL_SECONDS if p.last_ok_at else
                RETRY_SECONDS[min(max(self._poll_fails, 1), len(RETRY_SECONDS)) - 1])
        return last + timedelta(seconds=wait)

    def _locked(self, s: Session) -> FirePanel | None:
        """The panel's row, held until commit, so that a worker that is being
        replaced and its successor cannot write lines at the same time."""
        if self._stopping:
            return None
        return s.get(FirePanel, self.panel_id, with_for_update=True)

    def _poll(self, p: FirePanel, now: datetime) -> None:
        self._polled_at = now
        today = today_local(now)
        try:
            events = fetch(p.url, p.arguments, today - timedelta(days=30), today + timedelta(days=1))
            if not events:
                raise ServiceError("The service sent no events for this account.")
        except ServiceError as e:
            self._poll_fails += 1
            if self._poll_fails == 1:
                log.warning("fire panel %s: poll failed: %s", self.panel_name, e)
            with session_scope() as s:
                row = self._locked(s)
                if row is not None:
                    row.last_poll_at, row.last_error = now, str(e)
            return
        with session_scope() as s:
            row = self._locked(s)
            if row is None:
                return
            newest = s.scalar(select(func.max(FireEvent.ts)).where(FireEvent.panel_id == row.id))
            new = store_events(s, row.id, events)
            gap = newest is not None and len(new) == len(events)
            if newest is None:
                start_backfill(row, events[0].day)
                row.walk_until = today - timedelta(days=BACKFILL_DAYS)
            elif gap:
                # Nothing known in this page: events between it and the last
                # stored one are missing (Spot was off). Load them like past data.
                until = newest.astimezone(EVENT_TZ).date()
                row.walk_until = min(until, row.walk_until) if row.walk_next else until
                row.walk_next, row.walk_error, row.walk_note = events[0].day, None, None
            # From the last poll on, as a test can have expired without a new event.
            lines = sync_lines(s, row, min(new + [row.last_ok_at or now]), now)
            row.last_poll_at = row.last_ok_at = now
            row.last_error = None
            created_at = row.created_at
        if self._poll_fails:
            log.info("fire panel %s: the service answers again", self.panel_name)
        self._poll_fails = 0
        if self._walk_not_before is None or gap:
            self._walk_not_before = now + timedelta(seconds=WALK_PAUSE)
        if new:
            log.info("fire panel %s: %d new event(s)", self.panel_name, len(new))
        self._forward(lines, created_at)

    def _walk(self, p: FirePanel, now: datetime) -> None:
        """Load one page of past data."""
        end, until = p.walk_next, p.walk_until or p.walk_next
        try:
            events = fetch(p.url, p.arguments, until, end)
            if events and events[0].day > end:
                raise ServiceError("The service does not obey the end date, so Spot cannot load past data.")
        except ServiceError as e:
            self._walk_fails += 1
            if self._walk_fails == 1:
                log.warning("fire panel %s: loading past data up to %s failed: %s", self.panel_name, end, e)
            wait = RETRY_SECONDS[min(self._walk_fails, len(RETRY_SECONDS)) - 1]
            self._walk_not_before = now + timedelta(seconds=wait)
            self._refused = self._refused + 1 if isinstance(e, Refused) else 0
            with session_scope() as s:
                row = self._locked(s)
                if row is not None and row.walk_next == end:
                    row.walk_error = str(e)
                    if self._refused >= REFUSED_TRIES:
                        self._refused = 0
                        row.walk_next = row.walk_error = None
                        _note(row, f"The service gives no events up to {end}, so past data stops there.")
                        log.warning("fire panel %s: %s", self.panel_name, row.walk_note)
            return
        self._refused = 0
        self._walk_not_before = now + timedelta(seconds=WALK_PAUSE)
        if not events and self._empty_at != end:
            self._empty_at = end                    # ask again before believing it
            self._walk_not_before = now + timedelta(seconds=60)
            return
        with session_scope() as s:
            row = self._locked(s)
            if row is None or row.walk_next != end:
                return                              # started again meanwhile
            new = store_events(s, row.id, events)
            lines = sync_lines(s, row, events[0].ts, now) if events else []
            row.walk_error = None
            if not events:
                row.walk_next = None
                _note(row, f"The service has no events up to {end}.")
            else:
                oldest = events[0].day
                if (oldest == end and len(events) >= FULL_PAGE
                        and not _day_has_older(s, row.id, end, events[0].ts)):
                    _note(row, f"{end} has more events than the service sends in one response. "
                               "The first events of that day are missing.")
                    log.warning("fire panel %s: %s", self.panel_name, row.walk_note)
                following = oldest if oldest < end else end - timedelta(days=1)
                # The day to stop at must itself be complete.
                row.walk_next = following if following >= until and oldest >= until else None
            done, created_at = row.walk_next is None, row.created_at
        self._walk_fails = 0
        log.info("fire panel %s: past data up to %s: %d event(s), %d new%s", self.panel_name, end,
                 len(events), len(new), "; complete" if done else "")
        # Only with new events: a log that was cleared and filled again is not news.
        self._forward([x for x in lines if new and x[1] >= min(new)], created_at)

    @staticmethod
    def _forward(lines: list[Line], created_at: datetime) -> None:
        """To syslog, but not what happened before the panel was in Spot."""
        for mid, ts, label in lines:
            if ts >= created_at:
                logforward.submit(mid, ts, label)


class FireManager:
    """One FireClient thread per enabled panel."""

    def __init__(self) -> None:
        self._workers: WorkerRegistry[FireClient] = WorkerRegistry()

    def start_enabled(self) -> None:
        with session_scope() as s:
            rows = s.execute(select(FirePanel.id, FirePanel.name).where(FirePanel.enabled.is_(True))).all()
        for pid, name in rows:
            self._workers.spawn(pid, lambda pid=pid, name=name: FireClient(pid, name))

    def apply(self, panel_id: int, name: str, enabled: bool) -> None:
        """A panel was saved: start again with the new settings."""
        self._workers.stop(panel_id)
        if enabled:
            self._workers.spawn(panel_id, lambda: FireClient(panel_id, name))

    def stop(self, panel_id: int) -> None:
        self._workers.stop(panel_id)

    def poll_now(self, panel_id: int) -> bool:
        w = self._workers.get(panel_id)
        if w is None or not w.is_alive():
            return False
        w.poll_now()
        return True

    def next_poll(self, p: FirePanel) -> datetime | None:
        w = self._workers.get(p.id)
        return w.next_poll(p, datetime.now(timezone.utc)) if w is not None and w.is_alive() else None

    def shutdown(self) -> None:
        self._workers.shutdown()

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from flask import Blueprint, Response, abort, jsonify, request, stream_with_context
from sqlalchemy import func, select, true

from ..alerts import active_alerts_by_monitor
from ..db import session_scope
from ..detect import pdf_meta, resolve_range
from ..queries import (
    MAX_RANGE_SECONDS,
    PDF_MAX_POINTS,
    bucket_expr,
    collect_overlay,
    compute_summary,
    fetch_events,
    fetch_points,
    iso_points,
    range_clause,
)
from ..exports import iter_csv, render_overlay_pdf, render_pdf
from ..models import Monitor, Reading
from .. import qlab
from ..util import get_monitor_or_404, iso_local, monitor_color, parse_iso_ts, safe_filename, to_local
from .params import detect_arg, int_arg, max_points_arg, parse_ids, parse_range

bp = Blueprint("data", __name__)
log = logging.getLogger("spot.data")

# Rows fetched per round trip while streaming CSV exports.
CSV_BATCH = 5_000


# ---------------------------------------------------------------------------
# Single-monitor endpoints
# ---------------------------------------------------------------------------

@bp.route("/monitor/<int:mid>/series")
def series(mid: int):
    """Readings in [start, end]. Optional ?max_points=N downsamples long ranges."""
    start, end = parse_range()
    max_points = max_points_arg()
    with session_scope() as s:
        get_monitor_or_404(s, mid)
        points, bucket = fetch_points(s, mid, start, end, max_points)
        events = fetch_events(s, mid, start, end)
    return jsonify({
        "start": start.isoformat(),
        "end": end.isoformat(),
        "bucket_seconds": bucket,
        "points": [{"ts": p["ts"].isoformat(), "value": p["value"],
                    **({"min": p["min"], "max": p["max"]} if bucket else {})}
                   for p in points],
        "events": iso_points(events),
        "annotated": [{"ts": p["ts"].isoformat(), "value": p["value"], "label": p["label"]}
                      for p in points if p.get("label")],
    })


@bp.route("/monitor/<int:mid>/recent")
def recent(mid: int):
    """The last ?seconds=N (default 30, max 366 days) ending now.

    Optional ?max_points=N downsamples; ?stats=1 adds min/max/avg/count for
    the whole window (computed in SQL, so exact even when bucketed).
    """
    seconds = int_arg("seconds", 30, 1, MAX_RANGE_SECONDS)
    max_points = max_points_arg()
    end = datetime.now(timezone.utc)
    start = end - timedelta(seconds=seconds)
    with session_scope() as s:
        get_monitor_or_404(s, mid)
        points, bucket = fetch_points(s, mid, start, end, max_points)
        events = fetch_events(s, mid, start, end)
        stats = compute_summary(s, mid, start, end) if request.args.get("stats") else None
    body = {
        "now": end.isoformat(),
        "start": start.isoformat(),
        "bucket_seconds": bucket,
        "points": [{"ts": p["ts"].isoformat(), "value": p["value"],
                    **({"min": p["min"], "max": p["max"]} if bucket else {})}
                   for p in points],
        "events": iso_points(events),
    }
    if stats is not None:
        body["stats"] = stats
    body["alerts"] = active_alerts_by_monitor().get(mid, [])
    return jsonify(body)


@bp.route("/monitor/<int:mid>/latest")
def latest(mid: int):
    """Most recent reading with a non-null value, regardless of how old it is.

    Returns null fields if the monitor has no value-bearing readings yet.
    """
    with session_scope() as s:
        get_monitor_or_404(s, mid)
        row = s.execute(
            select(Reading.ts, Reading.value, Reading.label)
            .where(Reading.monitor_id == mid)
            .where(Reading.value.is_not(None))
            .order_by(Reading.ts.desc())
            .limit(1)
        ).first()
    if not row:
        return jsonify({"ts": None, "value": None, "label": None})
    return jsonify({
        "ts": row.ts.isoformat(),
        "value": row.value,
        "label": row.label,
    })


@bp.route("/monitor/<int:mid>/summary")
def summary(mid: int):
    start, end = parse_range()
    with session_scope() as s:
        get_monitor_or_404(s, mid)
        data = compute_summary(s, mid, start, end)
    data["start"] = start.isoformat()
    data["end"] = end.isoformat()
    return jsonify(data)


# ---------------------------------------------------------------------------
# Log monitors
# ---------------------------------------------------------------------------

LOG_PAGE_MAX = 500
LOG_QUERY_MAX = 200
# Histogram bucket widths (seconds); the smallest giving <= LOG_BUCKETS bars wins.
_LOG_BUCKET_STEPS = (1, 5, 10, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200,
                     10800, 21600, 43200, 86400)
LOG_BUCKETS = 120


def _log_type_clause(key: str):
    """SQL condition for one QLab event type, by its label at the line start."""
    ev = qlab.EVENT_MAP.get(key)
    if ev is None:
        return None
    if not ev.has_args:
        return Reading.label == ev.label
    no_arg = [e.label for e in qlab.EVENTS if not e.has_args]
    return Reading.label.startswith(ev.label + " ", autoescape=True) & Reading.label.notin_(no_arg)


@bp.route("/monitor/<int:mid>/log")
def log_entries(mid: int):
    """A log monitor's lines, newest first.

    Range: ?seconds=N ending now (default 1 day), or ?start=&end=.
    ?q=text (case-insensitive substring), ?type=<qlab event key>,
    ?limit=N (≤500), ?before_ts=&before_id= for the next (older) page, or
    ?after_ts=&after_id= for only the lines newer than those (live polling;
    returned oldest-first, `has_more` = there were more than `limit`).
    Unless ?aggregates=0, also returns how many lines match, per-type counts
    (QLab) and an activity histogram over the range — those scan the whole
    window, so live polls ask for them only now and then.
    """
    if request.args.get("start") or request.args.get("end") or request.args.get("minutes"):
        start, end = parse_range()
    else:
        seconds = int_arg("seconds", 86400, 1, MAX_RANGE_SECONDS)
        end = datetime.now(timezone.utc)
        start = end - timedelta(seconds=seconds)
    limit = int_arg("limit", 200, 1, LOG_PAGE_MAX)
    q = (request.args.get("q") or "").strip()[:LOG_QUERY_MAX]
    type_key = request.args.get("type") or ""
    before_id = request.args.get("before_id", "")
    before_ts = request.args.get("before_ts", "")
    after_id = request.args.get("after_id", "")
    after_ts = request.args.get("after_ts", "")
    aggregates = request.args.get("aggregates") != "0"

    base, where = _log_where(mid, start, end, q, type_key)
    page_where = where
    newer = False
    if before_id.isdigit() and before_ts:
        bts = _cursor_ts(before_ts)
        page_where = where & ((Reading.ts < bts) | ((Reading.ts == bts) & (Reading.id < int(before_id))))
    elif after_id.isdigit() and after_ts:
        ats = _cursor_ts(after_ts)
        page_where = where & ((Reading.ts > ats) | ((Reading.ts == ats) & (Reading.id > int(after_id))))
        newer = True

    span = max(1.0, (end - start).total_seconds())
    bucket = next((b for b in _LOG_BUCKET_STEPS if span / b <= LOG_BUCKETS), _LOG_BUCKET_STEPS[-1])
    bx = bucket_expr(bucket).label("b")
    with session_scope() as s:
        m = get_monitor_or_404(s, mid)
        is_qlab = m.listener_type == "qlab"
        order = ((Reading.ts.asc(), Reading.id.asc()) if newer
                 else (Reading.ts.desc(), Reading.id.desc()))
        rows = s.execute(
            select(Reading.id, Reading.ts, Reading.label).where(page_where)
            .order_by(*order).limit(limit + 1)
        ).all()
        total = hist = types = None
        if aggregates:
            total = s.execute(select(func.count()).where(where)).scalar_one()
            hist = s.execute(select(bx, func.count()).where(where).group_by(bx).order_by(bx)).all()
        if aggregates and is_qlab:
            text_where = base & Reading.label.icontains(q, autoescape=True) if q else base
            cols = [func.count().filter(_log_type_clause(e.key)) for e in qlab.EVENTS]
            counts = s.execute(select(*cols).where(text_where)).one()
            types = [{"key": e.key, "label": e.label, "count": int(n)}
                     for e, n in zip(qlab.EVENTS, counts) if n or e.default]
    more = len(rows) > limit
    rows = rows[:limit]
    return jsonify({
        "now": datetime.now(timezone.utc).isoformat(),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "total": total,
        "entries": [{"id": r.id, "ts": r.ts.isoformat(), "label": r.label} for r in rows],
        "has_more": more,
        "bucket_seconds": bucket,
        "histogram": ([[int(float(b) * 1000), int(n)] for b, n in hist]
                      if hist is not None else None),
        "types": types,
    })


def _cursor_ts(raw: str) -> datetime:
    try:
        return parse_iso_ts(raw)
    except ValueError:
        abort(400, description="bad cursor timestamp")


def _log_where(mid: int, start: datetime, end: datetime, q: str, type_key: str):
    """(all lines in range, lines matching the search / type filter)."""
    base = range_clause(mid, start, end) & Reading.label.is_not(None)
    where = base
    if q:
        where = where & Reading.label.icontains(q, autoescape=True)
    type_clause = _log_type_clause(type_key) if type_key else None
    if type_clause is not None:
        where = where & type_clause
    return base, where


# ---------------------------------------------------------------------------
# All-monitor live readout (home page tiles)
# ---------------------------------------------------------------------------

@bp.route("/latest")
def latest_all():
    """Latest value + a small sparkline for every monitor on the home page
    (or ?ids=1,2,3).

    One query for the latest readings (LATERAL join riding the
    (monitor_id, ts) index) and one for the sparklines, regardless of how
    many monitors exist. ?spark_minutes=N (default 60, max 1440) sets the
    sparkline window; it is drawn from up to 60 averaged buckets.
    """
    ids = parse_ids() if request.args.get("ids") else None
    spark_minutes = int_arg("spark_minutes", 60, 5, 1440)
    now = datetime.now(timezone.utc)
    spark_start = now - timedelta(minutes=spark_minutes)
    bucket = max(1, (spark_minutes * 60) // 60)

    last = (
        select(Reading.ts, Reading.value, Reading.label)
        .where(Reading.monitor_id == Monitor.id, Reading.value.is_not(None))
        .order_by(Reading.ts.desc())
        .limit(1)
        .correlate(Monitor)
        .lateral("last")
    )
    # Log monitors have no values: looking for one would walk their whole history.
    q = (select(Monitor.id, last.c.ts, last.c.value, last.c.label).outerjoin(last, true())
         .where(Monitor.kind != "log"))
    if ids is None:
        # Amplifier monitors aren't on the home page (they have the Amps pages).
        q = q.where(Monitor.dbamp_id.is_(None))
    b = bucket_expr(bucket).label("b")
    spark_q = (
        select(Reading.monitor_id, b, func.avg(Reading.value))
        .where(Reading.ts >= spark_start, Reading.value.is_not(None))
        .group_by(Reading.monitor_id, b)
        .order_by(Reading.monitor_id, b)
    )
    if ids is not None:
        q = q.where(Monitor.id.in_(ids))
        spark_q = spark_q.where(Reading.monitor_id.in_(ids))

    with session_scope() as s:
        latest_rows = s.execute(q).all()
        # Name the monitors so the (monitor_id, ts) index is used instead of a
        # scan of every reading in the hour (log lines included).
        numeric_ids = [r[0] for r in latest_rows]
        spark_rows = (s.execute(spark_q.where(Reading.monitor_id.in_(numeric_ids))).all()
                      if numeric_ids else [])
        log_q = select(Monitor.id).where(Monitor.kind == "log")
        if ids is None:
            log_q = log_q.where(Monitor.dbamp_id.is_(None))
        if ids is not None:
            log_q = log_q.where(Monitor.id.in_(ids))
        log_ids = [r[0] for r in s.execute(log_q).all()]
        log_latest: dict[int, tuple] = {}
        log_spark: dict[int, list] = {}
        if log_ids:
            # Logs: the newest line and lines-per-bucket instead of a value.
            last_line = (
                select(Reading.ts, Reading.label)
                .where(Reading.monitor_id == Monitor.id, Reading.label.is_not(None))
                .order_by(Reading.ts.desc()).limit(1)
                .correlate(Monitor).lateral("last_line")
            )
            for mid, ts, label in s.execute(
                    select(Monitor.id, last_line.c.ts, last_line.c.label)
                    .outerjoin(last_line, true()).where(Monitor.id.in_(log_ids))).all():
                log_latest[mid] = (ts, label)
            for mid, bstart, n in s.execute(
                    select(Reading.monitor_id, b, func.count())
                    .where(Reading.ts >= spark_start, Reading.monitor_id.in_(log_ids))
                    .group_by(Reading.monitor_id, b).order_by(Reading.monitor_id, b)).all():
                log_spark.setdefault(mid, []).append(
                    [int((float(bstart) + bucket / 2) * 1000), int(n)])
    alerts = active_alerts_by_monitor()

    sparks: dict[int, list] = {}
    for mid, bstart, avg in spark_rows:
        sparks.setdefault(mid, []).append(
            [int((float(bstart) + bucket / 2) * 1000), float(avg)])
    return jsonify({
        "now": now.isoformat(),
        "spark_start": spark_start.isoformat(),
        "monitors": [
            {"id": r[0],
             "ts": r[1].isoformat() if r[1] else None,
             "value": r[2],
             "label": r[3],
             "spark": sparks.get(r[0], []),
             "alerts": alerts.get(r[0], [])}
            for r in latest_rows if r[0] not in log_latest
        ] + [
            {"id": mid,
             "kind": "log",
             "ts": ts.isoformat() if ts else None,
             "value": None,
             "label": (label or "")[:300] if label else None,
             "count": sum(n for _, n in log_spark.get(mid, [])),
             "spark": log_spark.get(mid, []),
             "alerts": alerts.get(mid, [])}
            for mid, (ts, label) in log_latest.items()
        ],
    })


# ---------------------------------------------------------------------------
# Exports
# ---------------------------------------------------------------------------

def _stream_csv(stmt, include_monitor: bool, filename: str) -> Response:
    """Stream a CSV straight from a server-side cursor.

    Rows are fetched CSV_BATCH at a time and never all held in memory, so a
    year-long export costs the same RAM as a one-minute one.
    """
    def generate():
        with session_scope() as s:
            result = s.execute(stmt.execution_options(stream_results=True,
                                                      yield_per=CSV_BATCH))
            yield from iter_csv(result, include_monitor)

    return Response(stream_with_context(generate()), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@bp.route("/monitor/<int:mid>/export.csv")
def export_csv(mid: int):
    start, end = parse_range()
    with session_scope() as s:
        name = get_monitor_or_404(s, mid).name
    q = (request.args.get("q") or "").strip()[:LOG_QUERY_MAX]
    type_key = request.args.get("type") or ""
    if q or type_key:  # a log page's search / event-type filter
        _, where = _log_where(mid, start, end, q, type_key)
    else:
        where = range_clause(mid, start, end)
    stmt = (select(Reading.ts, Reading.value, Reading.label)
            .where(where)
            .order_by(Reading.ts.asc()))
    log.info("export csv monitor=%s range=%s..%s q=%r type=%s", name, iso_local(start),
             iso_local(end), q, type_key or "-")
    return _stream_csv(stmt, False, _filename(name, start, end, "csv"))


def _apply_colors(monitors: list[dict]) -> None:
    """Per-report colour overrides: ?colors=<id>:<rrggbb>,… (no leading #).

    They change this chart or PDF only; a monitor's own colour is set on its
    edit page. Anything malformed is ignored.
    """
    chosen = {}
    for part in (request.args.get("colors") or "").split(","):
        mid, _, hx = part.partition(":")
        if mid.isdigit() and re.fullmatch(r"[0-9a-fA-F]{6}", hx):
            chosen[int(mid)] = f"#{hx.lower()}"
    for m in monitors:
        if m["id"] in chosen:
            m["color"] = chosen[m["id"]]


@bp.route("/overlay")
def overlay():
    """Series for multiple monitors over a range. ?ids=1,2,3&start=...&end=...

    Optional ?max_points=N downsamples each series; ?summary=1 adds exact
    min/max/avg/count per monitor; ?events=1 adds each monitor's event
    markers (label-only readings).
    """
    ids = parse_ids()
    if not ids:
        return jsonify({"monitors": [], "start": None, "end": None})
    start, end = parse_range()
    opts = detect_arg()
    with session_scope() as s:
        r_start, r_end, detection = resolve_range(s, ids, start, end, opts)
        # With detection, chart the whole search area so the detected edges
        # can be checked by eye; statistics cover the detected range only.
        pad = timedelta(minutes=opts.window_minutes) if opts else timedelta(0)
        c_start, c_end = start - pad, end + pad
        out = collect_overlay(s, ids, c_start, c_end, max_points_arg(),
                              with_summary=bool(request.args.get("summary")), extended=True,
                              summary_range=(r_start, r_end),
                              with_events=request.args.get("events") == "1")
    _apply_colors(out)
    for m in out:
        if "events" in m:
            m["events"] = [{"ts": e["ts"].isoformat(), "label": e["label"]} for e in m["events"]]
        # Bucketed points keep their min/max: the chart draws them as a band
        # so peaks the averaged line flattens still show.
        m["points"] = [{"ts": p["ts"].isoformat(), "value": p["value"],
                        **({"min": p["min"], "max": p["max"]} if "min" in p else {})}
                       for p in m["points"]]
    return jsonify({"start": c_start.isoformat(), "end": c_end.isoformat(),
                    "range_start": r_start.isoformat(), "range_end": r_end.isoformat(),
                    "detection": detection, "monitors": out})


@bp.route("/overlay/export.pdf")
def overlay_export_pdf():
    ids = parse_ids()
    if not ids:
        abort(400, description="ids required")
    start, end = parse_range()
    with session_scope() as s:
        start, end, detection = resolve_range(s, ids, start, end, detect_arg())
        # ?events=0 leaves the event markers off the chart (a sensor that
        # tags every reading would otherwise bury it in lines).
        monitors = collect_overlay(s, ids, start, end, PDF_MAX_POINTS,
                                   with_summary=True, extended=True,
                                   with_events=request.args.get("events") != "0")
    _apply_colors(monitors)
    body = render_overlay_pdf(start, end, monitors, extra_meta=pdf_meta(detection))
    fname = _filename("report", start, end, "pdf")
    log.info("export pdf report monitors=%s range=%s..%s detect=%s bytes=%d",
             [m["name"] for m in monitors], iso_local(start), iso_local(end), bool(detection), len(body))
    return Response(body, mimetype="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@bp.route("/overlay/export.csv")
def overlay_export_csv():
    """One combined CSV (long format: timestamp, monitor, unit, value, label)."""
    ids = parse_ids()
    if not ids:
        abort(400, description="ids required")
    start, end = parse_range()
    opts = detect_arg()
    if opts:
        with session_scope() as s:
            start, end, _ = resolve_range(s, ids, start, end, opts)
    stmt = (select(Reading.ts, Monitor.name, Monitor.unit, Reading.value, Reading.label)
            .join(Monitor, Monitor.id == Reading.monitor_id)
            .where(Reading.monitor_id.in_(ids))
            .where(Reading.ts >= start, Reading.ts <= end)
            .order_by(Reading.ts.asc(), Monitor.name.asc()))
    fname = _filename("report", start, end, "csv")
    log.info("export csv report monitor_ids=%s range=%s..%s", ids, iso_local(start), iso_local(end))
    return _stream_csv(stmt, True, fname)


@bp.route("/monitor/<int:mid>/export.pdf")
def export_pdf(mid: int):
    start, end = parse_range()
    with session_scope() as s:
        m = get_monitor_or_404(s, mid)
        points, bucket = fetch_points(s, mid, start, end, PDF_MAX_POINTS)
        events = fetch_events(s, mid, start, end, limit=200)
        summary_data = compute_summary(s, mid, start, end, extended=True, unit=m.unit)
        name, unit, color = m.name, m.unit, monitor_color(m.id, m.color)
    body = render_pdf(name, unit, start, end, points,
                      [(e["ts"], e["label"]) for e in events], summary_data, color=color)
    log.info("export pdf monitor=%s range=%s..%s bytes=%d", name, iso_local(start), iso_local(end), len(body))
    return Response(body, mimetype="application/pdf",
                    headers={"Content-Disposition":
                             f'attachment; filename="{_filename(name, start, end, "pdf")}"'})


def _filename(name: str, start: datetime, end: datetime, ext: str) -> str:
    """spot_<name>_<start>_<end>.<ext>, times in the display zone (no 'Z')."""
    fmt = "%Y%m%dT%H%M%S"
    return (f"spot_{safe_filename(name)}_"
            f"{to_local(start).strftime(fmt)}_{to_local(end).strftime(fmt)}.{ext}")

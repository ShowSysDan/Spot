from __future__ import annotations

import functools
import logging
import math
import re
import secrets
from datetime import datetime, timezone
from urllib.parse import urlsplit
from flask import (Blueprint, Response, abort, current_app, flash, jsonify, redirect,
                   render_template, request, url_for)
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from ..db import session_scope
from ..janitor import clear_monitor, effective_retention, purge_monitor
from ..listeners import ListenerManager
from ..modbus import (
    DATA_TYPE_REGS,
    DATA_TYPES,
    DEFAULT_PORT as MODBUS_DEFAULT_PORT,
    MIN_POLL_INTERVAL,
    ModbusManager,
    WORD_ORDERS,
    poll_now,
)
from .. import alert_actions
from .. import tempest
from .. import logforward
from .. import qlab
from .. import firepanel
from ..qlab import QLabManager
from ..dbamp import AmpManager, field_label
from ..tempest import TempestManager
from ..alerts import KINDS as ALERT_KINDS, active_alerts_by_monitor
from .. import logging_config as logcfg
from .. import units
from ..models import Alert, AlertAction, ApiKey, DbAmp, FirePanel, ModbusDevice, Monitor, Reading, Show, TempestStation
from ..notify import callback_url_problem, one_line, post_json
from ..shows import (
    MAX_SHOW_SECONDS,
    deliver_show,
    report_filename,
    show_range,
    show_report_pdf,
    show_stats,
    show_view,
)
from ..portalloc import PORT_RANGE_END, PORT_RANGE_START, allocate_port, can_bind
from ..storage import storage_overview
from ..util import (
    PALETTE,
    format_bytes,
    format_local,
    get_modbus_device_or_404,
    get_tempest_station_or_404,
    local_naive_to_utc,
    now_local,
    get_monitor_or_404,
    modbus_device_view,
    monitor_view,
    parse_iso_ts,
    tempest_station_view,
)
from .v1 import hash_key

bp = Blueprint("web", __name__)
log = logging.getLogger("spot.web")
security_log = logging.getLogger("spot.security")
export_log = logging.getLogger("spot.data")


@bp.before_request
def _same_origin_posts():
    """Cross-site request forgery guard for the web UI (with or without sign-in).

    Browsers attach Origin (or at least Referer) to form POSTs. A POST whose
    Origin/Referer names another site is refused, so a page elsewhere can't
    make an operator's browser create API keys, delete monitors, etc.
    Requests with neither header (curl, scripts) are allowed — they aren't
    a forged browser request.
    """
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    # Modern browsers say outright where a request came from.
    if request.headers.get("Sec-Fetch-Site", "").lower() == "cross-site":
        security_log.warning("refused cross-site %s %s (Sec-Fetch-Site)", request.method, request.path)
        abort(403, description="Spot does not accept forms from a different site.")
    source = request.headers.get("Origin") or request.headers.get("Referer")
    if not source:
        return None
    if source == "null" or urlsplit(source).netloc.lower() != request.host.lower():
        security_log.warning("refused cross-site %s %s from origin=%s", request.method, request.path, source)
        abort(403, description="Spot does not accept forms from a different site.")
    return None


VALID_LISTENER_TYPES = ("http", "tcp", "udp", "modbus", "tempest", "qlab", "dbamp", "firepanel")
# Monitors that come with a device from its own page. What they record is fixed;
# the monitor form changes only the rest (name, location, alerts…).
DEVICE_TYPES = {"dbamp": ("dbamp_id", "dbamp_field"),
                "firepanel": ("fire_panel_id", "fire_panel_field")}
# Listener types whose messages may be stored as a log (text) instead of numbers.
LOG_CAPABLE_TYPES = ("http", "tcp", "udp", "qlab")


# ---------------------------------------------------------------------------
# Form helpers
# ---------------------------------------------------------------------------

class _FormError(Exception):
    """Validation failure: flashed to the user, who is sent back to the form."""


def _form_view(fn):
    """Form POST handler: a `_FormError` (failed validation) or a database
    uniqueness clash (e.g. a name already taken, or two saves racing for one
    port) is flashed and the user is sent back to the form, instead of a 500."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except _FormError as e:
            flash(str(e), "error")
        except IntegrityError as e:
            log.warning("form save refused by database constraint path=%s: %s",
                        request.path, one_line(str(e.orig) if e.orig else str(e))[:300])
            flash("Some of this data is the same as the data of a different item "
                  "(each name must be different). Spot did not save the changes.", "error")
        return redirect(request.url)
    return wrapper


def _form_str(name: str, default: str = "") -> str:
    return (request.form.get(name) or default).strip()


def _form_int(name: str, default: str | None, error: str) -> int | None:
    """Integer field. A missing/empty field falls back to `default`; with no
    default the field is optional and blank means None."""
    raw = _form_str(name, default or "")
    if raw == "":
        if default is None:
            return None
        raise _FormError(error)  # whitespace-only value for a required field
    try:
        return int(raw)
    except ValueError:
        raise _FormError(error) from None


def _form_float(name: str, error: str) -> float | None:
    """Optional decimal field; blank means None."""
    raw = _form_str(name)
    if raw == "":
        return None
    try:
        v = float(raw)
    except ValueError:
        raise _FormError(error) from None
    _check(math.isfinite(v), error)
    return v


def _check(ok: bool, error: str) -> None:
    if not ok:
        raise _FormError(error)


def _safe_next() -> str | None:
    """Same-site redirect target from a form's hidden `next` field, if any."""
    nxt = request.form.get("next") or ""
    # Browsers treat "/\host" like "//host", so refuse backslashes as well.
    parts = urlsplit(nxt)
    if not nxt.startswith("/") or "\\" in nxt or parts.scheme or parts.netloc or nxt.startswith("//"):
        return None
    return nxt


def _manager() -> ListenerManager:
    return current_app.config["SPOT_LISTENERS"]


def _modbus() -> ModbusManager:
    return current_app.config["SPOT_MODBUS"]


def _tempest() -> TempestManager:
    return current_app.config["SPOT_TEMPEST"]


def _qlab() -> QLabManager:
    return current_app.config["SPOT_QLAB"]


def _amps() -> AmpManager:
    return current_app.config["SPOT_AMPS"]


# A monitor whose newest reading is older than this is shown as "stale" on
# the home page. Modbus monitors use 3x their device's poll interval instead,
# since Spot knows exactly how often those should report; Tempest monitors
# 3x their message's interval, and Tempest events (a lightning strike, rain
# starting) may be weeks apart, so they never count as stale.
STALE_AFTER_SECONDS = 300
NEVER_STALE_SECONDS = 10 * 365 * 86400

# Offered in the Category box on the monitor form, alongside ones in use.
SUGGESTED_CATEGORIES = ("Audio", "Weather", "Room Temps")
GROUP_BY = ("location", "category")


@bp.route("/")
def index():
    # ?group=location|category switches the tile grouping; remembered in a
    # cookie so the Monitors link keeps the last choice.
    group_by = request.args.get("group")
    if group_by not in GROUP_BY:
        group_by = request.cookies.get("spot_group")
    if group_by not in GROUP_BY:
        group_by = "location"
    with session_scope() as s:
        rows = []
        hidden = 0
        for m in s.query(Monitor).order_by(Monitor.name).all():
            v = monitor_view(m)
            if v["dbamp_id"]:
                # Dozens per rack: they have their own pages (Amps).
                hidden += 1
                continue
            if m.modbus_device is not None:
                v["stale_after"] = max(30, 3 * m.modbus_device.poll_interval_seconds)
            elif m.listener_type == "tempest":
                v["stale_after"] = _tempest_stale_after(m.tempest_field)
            elif v["is_log"]:
                # Logs are bursty (a show, then silence for days): only a
                # no-data alert says how quiet is too quiet.
                v["stale_after"] = m.alert_stale_seconds or NEVER_STALE_SECONDS
            else:
                v["stale_after"] = STALE_AFTER_SECONDS
            # Sort key for grouping tiles: named groups A-Z, unassigned last.
            v["group_key"] = (m.category if group_by == "category" else m.location) or ""
            rows.append(v)
    rows.sort(key=lambda r: (r["group_key"] == "", r["group_key"].lower(), r["name"].lower()))
    statuses = _manager().status()
    statuses.update(_qlab().status())
    for r in rows:
        r["listener_alive"] = statuses.get(r["id"], False)
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(r["group_key"], []).append(r)
    resp = current_app.make_response(render_template(
        "index.html", monitors=rows, groups=list(groups.items()), group_by=group_by,
        amp_monitors_hidden=hidden,
        has_categories=any(r["category"] for r in rows)))
    if request.args.get("group") == group_by:
        resp.set_cookie("spot_group", group_by, max_age=365 * 86400, samesite="Lax")
    return resp


@bp.route("/monitors/new", methods=["GET", "POST"])
def monitor_new():
    if request.method == "POST":
        return _save_monitor(None)
    return _monitor_form(None)


@bp.route("/monitors/<int:mid>/edit", methods=["GET", "POST"])
def monitor_edit(mid: int):
    if request.method == "POST":
        return _save_monitor(mid)
    return _monitor_form(mid)


def _tempest_stale_after(field_key: str | None) -> int:
    field = tempest.FIELD_MAP.get(field_key or "")
    if field is None or field.interval is None:
        return NEVER_STALE_SECONDS
    return max(STALE_AFTER_SECONDS, 3 * field.interval)


def _tempest_prefill(s) -> dict | None:
    """A new-monitor form opened from a station page's *Add monitor* link
    (`?station=<id>&field=<key>`) starts filled in for that sensor."""
    sid = request.args.get("station", "")
    field = tempest.FIELD_MAP.get(request.args.get("field", ""))
    st = s.get(TempestStation, int(sid)) if sid.isdigit() else None
    if st is None or field is None:
        return None
    return {
        "name": f"{st.name} {field.label.replace(' (calculated)', '')}",
        "unit": field.units[0],
        "listener_type": "tempest",
        "tempest_station_id": st.id,
        "tempest_field": field.key,
        "category": "Weather",
        "decimal_places": 1 if field.kind else None,
        "enabled": True,
    }


def _monitor_form(mid: int | None):
    with session_scope() as s:
        data = monitor_view(get_monitor_or_404(s, mid)) if mid is not None else _tempest_prefill(s)
        devices = [modbus_device_view(d) for d in
                   s.query(ModbusDevice).order_by(ModbusDevice.name).all()]
        stations = [tempest_station_view(st) for st in
                    s.query(TempestStation).order_by(TempestStation.name).all()]
        locations = sorted({loc for (loc,) in s.execute(
            select(Monitor.location).where(Monitor.location.is_not(None))).all()})
        categories = sorted({c for (c,) in s.execute(
            select(Monitor.category).where(Monitor.category.is_not(None))).all()}
            | set(SUGGESTED_CATEGORIES), key=str.lower)
    return render_template("monitor_form.html", monitor=data, is_new=mid is None,
                           listener_types=((data["listener_type"],) if data and data["listener_type"] in DEVICE_TYPES
                                           else [t for t in VALID_LISTENER_TYPES if t not in DEVICE_TYPES]),
                           device_types=list(DEVICE_TYPES),
                           default_retention=current_app.config["SPOT"].default_retention_days,
                           modbus_devices=devices,
                           modbus_data_types=DATA_TYPES,
                           tempest_stations=stations,
                           tempest_groups=tempest.fields_by_message(),
                           tempest_catalogue=tempest.catalogue(),
                           log_capable_types=LOG_CAPABLE_TYPES,
                           qlab_events=qlab.EVENTS, qlab_default_port=qlab.DEFAULT_PORT,
                           qlab_selected=qlab.parse_events(data.get("qlab_events") if data else None),
                           forward_address=logforward.ForwardSettings.load().address,
                           locations=locations, categories=categories, palette=PALETTE)


@bp.route("/monitors/<int:mid>/delete", methods=["POST"])
def monitor_delete(mid: int):
    _manager().stop_monitor(mid)
    _qlab().stop(mid)
    station_id = amp_id = None
    with session_scope() as s:
        m = s.get(Monitor, mid)
        if m:
            station_id, amp_id = m.tempest_station_id, m.dbamp_id
            log.info("monitor deleted: %s id=%d", m.name, mid)
            s.delete(m)
    _tempest().refresh(station_id)
    _amps().refresh(amp_id)
    logforward.reload()
    flash("Spot deleted the monitor.", "success")
    return redirect(url_for("web.index"))


def _fill_fire_log(s, m: Monitor) -> None:
    """Add the lines a fire panel's log missed while it was disabled."""
    if m.enabled and m.fire_panel_id is not None:
        s.flush()
        # Locked, so that the panel's worker does not add the same lines.
        panel = s.get(FirePanel, m.fire_panel_id, with_for_update=True)
        firepanel.sync_lines(s, panel, None, datetime.now(timezone.utc))


@bp.route("/monitors/<int:mid>/toggle", methods=["POST"])
def monitor_toggle(mid: int):
    with session_scope() as s:
        m = get_monitor_or_404(s, mid)
        m.enabled = not m.enabled
        _fill_fire_log(s, m)
        info = monitor_view(m)
    if info["enabled"]:
        _manager().start_monitor(info["id"], info["name"], info["listener_type"],
                                 info["port"], info["value_regex"], info["kind"])
        _qlab().start(info)
        log.info("monitor enabled: %s id=%d", info["name"], info["id"])
    else:
        _manager().stop_monitor(info["id"])
        _qlab().stop(info["id"])
        log.info("monitor disabled: %s id=%d", info["name"], info["id"])
    _tempest().refresh(info["tempest_station_id"])
    _amps().refresh(info["dbamp_id"])
    logforward.reload()
    flash(f"{info['name']} is {'enabled' if info['enabled'] else 'disabled'}.", "success")
    return redirect(_safe_next() or url_for("web.index"))


@bp.route("/monitors/<int:mid>")
def monitor_detail(mid: int):
    cfg = current_app.config["SPOT"]
    with session_scope() as s:
        data = monitor_view(get_monitor_or_404(s, mid))
    data["listener_alive"] = (_qlab().status() if data["listener_type"] == "qlab"
                              else _manager().status()).get(mid, False)
    data["effective_retention_days"] = effective_retention(
        data["retention_days"], cfg.default_retention_days
    )
    data["default_retention_days"] = cfg.default_retention_days
    alerts = active_alerts_by_monitor().get(mid, [])
    qlab_live = _qlab_live(mid) if data["listener_type"] == "qlab" else None
    fwd = logforward.ForwardSettings.load() if data["is_log"] else None
    data["dbamp_field_label"] = field_label(data["dbamp_field"])
    return render_template("monitor_detail.html", monitor=data, alerts=alerts,
                           qlab_live=qlab_live, qlab_events=qlab.EVENTS,
                           forward_address=fwd.address if fwd else None)


def _qlab_live(mid: int) -> dict | None:
    snap = _qlab().snapshot(mid)
    if snap is None:
        return None
    snap["last_packet"] = _ago_text(snap["last_packet_at"])
    snap["last_event"] = _ago_text(snap["last_event_at"])
    snap["recent"] = [{"ts": format_local(ts, "%m-%d %H:%M:%S"), "line": line}
                      for ts, line in reversed(snap["recent"])]
    for k in ("started_at", "last_packet_at", "last_event_at"):
        snap[k] = format_local(snap[k]) if snap[k] else None
    return snap


@bp.route("/monitors/<int:mid>/qlab.json")
def monitor_qlab_live(mid: int):
    """What the QLab client has seen; polled by the monitor page."""
    with session_scope() as s:
        get_monitor_or_404(s, mid)
    return jsonify(_qlab_live(mid) or {"alive": False})


@bp.route("/monitors/<int:mid>/qlab/traffic.json")
def monitor_qlab_traffic(mid: int):
    """Raw OSC sent to / received from QLab since ?after=<seq>; polled by the OSC view."""
    with session_scope() as s:
        get_monitor_or_404(s, mid)
    try:
        after = max(0, int(request.args.get("after", "0")))
    except ValueError:
        after = 0
    t = _qlab().traffic(mid, after)
    if t is None:
        return jsonify({"alive": False})
    for r in t["rows"]:
        r["at"] = format_local(r["at"], "%H:%M:%S") + f".{r['at'].microsecond // 1000:03d}"
    t["alive"] = True
    return jsonify(t)


@bp.route("/monitors/<int:mid>/qlab/ping", methods=["POST"])
def monitor_qlab_ping(mid: int):
    """Send /version and /workspaces to QLab; the answers appear in the OSC view."""
    with session_scope() as s:
        get_monitor_or_404(s, mid)
    ok = _qlab().probe(mid)
    return jsonify({"ok": ok}), (200 if ok else 409)


@bp.route("/monitors/<int:mid>/dashboard")
def monitor_dashboard(mid: int):
    with session_scope() as s:
        data = monitor_view(get_monitor_or_404(s, mid))
    if data["is_log"]:
        return render_template("log_dashboard.html", monitor=data)
    return render_template("dashboard.html", monitor=data)


# ---------------------------------------------------------------------------
# Wall display
# ---------------------------------------------------------------------------

@bp.route("/wall")
def wall():
    """Full-screen kiosk view. ?location=Name, ?category=Name and/or
    ?ids=1,2 narrow it."""
    location = request.args.get("location") or None
    category = request.args.get("category") or None
    ids = {int(x) for x in request.args.get("ids", "").split(",") if x.isdigit()}
    with session_scope() as s:
        all_monitors = [monitor_view(m) for m in s.scalars(
            select(Monitor).where(Monitor.enabled.is_(True)).order_by(Monitor.name))]
    # Amplifier monitors only when asked for by id: there are dozens per rack.
    all_monitors = [m for m in all_monitors if m["id"] in ids or not m["dbamp_id"]]
    locations = sorted({m["location"] for m in all_monitors if m["location"]})
    categories = sorted({m["category"] for m in all_monitors if m["category"]}, key=str.lower)
    shown = [m for m in all_monitors
             if not m["is_log"]  # text lines aren't a big number; see the monitor's log
             and (not location or m["location"] == location)
             and (not category or m["category"] == category)
             and (not ids or m["id"] in ids)]
    title = " · ".join(x for x in (location, category) if x) or "All monitors"
    return render_template("wall.html", monitors=shown, locations=locations,
                           categories=categories, location=location,
                           category=category, title=title)


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------

@bp.route("/alerts")
def alerts():
    with session_scope() as s:
        def rows(q):
            return [{
                "id": a.id, "kind": a.kind, "message": a.message,
                "monitor_id": a.monitor_id, "monitor_name": a.monitor.name,
                "unit": a.monitor.unit,
                "location": a.monitor.location,
                "started": format_local(a.started_at),
                "cleared": format_local(a.cleared_at) if a.cleared_at else None,
                "duration": _duration_text((a.cleared_at or datetime.now(timezone.utc)) - a.started_at),
                "acknowledged": a.acknowledged_at is not None,
                "peak_value": a.peak_value,
            } for a in s.scalars(q)]
        active = rows(select(Alert).where(Alert.cleared_at.is_(None))
                      .order_by(Alert.started_at.desc()))
        history = rows(select(Alert).where(Alert.cleared_at.is_not(None))
                       .order_by(Alert.started_at.desc()).limit(200))
        configured = [monitor_view(m) for m in s.scalars(
            select(Monitor).order_by(Monitor.name)) if
            m.alert_high is not None or m.alert_low is not None or m.alert_stale_seconds]
        actions = [_alert_action_view(a) for a in s.scalars(
            select(AlertAction).order_by(AlertAction.name, AlertAction.id))]
    cfg = current_app.config["SPOT"]
    return render_template("alerts.html", active=active, history=history,
                           configured=configured, actions=actions,
                           webhook_on=bool(cfg.alert_webhook_url),
                           interval=cfg.alert_interval_seconds)


@bp.route("/alerts/<int:aid>/ack", methods=["POST"])
def alert_ack(aid: int):
    with session_scope() as s:
        a = s.get(Alert, aid)
        if a and a.acknowledged_at is None:
            a.acknowledged_at = datetime.now(timezone.utc)
            log.info("alert acknowledged id=%d monitor_id=%d kind=%s", aid, a.monitor_id, a.kind)
    return redirect(_safe_next() or url_for("web.alerts"))


# ---------------------------------------------------------------------------
# Alert actions (UDP / TCP / HTTP request on raise and on clear)
# ---------------------------------------------------------------------------

def _alert_action_view(a: AlertAction) -> dict:
    return {
        "id": a.id, "name": a.name, "enabled": a.enabled,
        "monitor_id": a.monitor_id, "monitor_name": a.monitor.name if a.monitor else None,
        "kind": a.kind, "protocol": a.protocol, "host": a.host, "port": a.port,
        "http_method": a.http_method, "raise_url": a.raise_url, "clear_url": a.clear_url,
        "raise_payload": a.raise_payload, "clear_payload": a.clear_payload,
        "retries": a.retries, "retry_delay_seconds": a.retry_delay_seconds,
        "target": alert_actions.target(a),
        "sends_clear": bool(a.clear_url if a.protocol == "http" else a.clear_payload),
        "last_sent": format_local(a.last_sent_at) if a.last_sent_at else None,
        "last_status": a.last_status,
        "last_ok": bool(a.last_status) and "failed" not in a.last_status,
    }


def _get_alert_action_or_404(s, aid: int) -> AlertAction:
    a = s.get(AlertAction, aid)
    if a is None:
        abort(404)
    return a


@bp.route("/alerts/actions/new", methods=["GET", "POST"])
def alert_action_new():
    if request.method == "POST":
        return _save_alert_action(None)
    return _alert_action_form(None)


@bp.route("/alerts/actions/<int:aid>/edit", methods=["GET", "POST"])
def alert_action_edit(aid: int):
    if request.method == "POST":
        return _save_alert_action(aid)
    return _alert_action_form(aid)


def _alert_action_form(aid: int | None):
    data = None
    with session_scope() as s:
        if aid is not None:
            data = _alert_action_view(_get_alert_action_or_404(s, aid))
        monitors = [{"id": m.id, "name": m.name} for m in s.scalars(
            select(Monitor).where(or_(_pickable([data["monitor_id"]] if data and data["monitor_id"] else ()),
                                      Monitor.dbamp_field == "status")).order_by(Monitor.name))]
    return render_template("alert_action_form.html", action=data, monitors=monitors,
                           kinds=ALERT_KINDS, protocols=alert_actions.PROTOCOLS,
                           methods=alert_actions.HTTP_METHODS,
                           placeholders=alert_actions.PLACEHOLDERS)


@_form_view
def _save_alert_action(aid: int | None):
    name = _form_str("name")[:120]
    protocol = _form_str("protocol", "http")
    kind = _form_str("kind") or None
    monitor_id = _form_int("monitor_id", None, "The selected monitor is not correct.")
    _check(bool(name), "Type a name.")
    _check(protocol in alert_actions.PROTOCOLS, "The protocol must be HTTP, TCP or UDP.")
    _check(kind is None or kind in ALERT_KINDS, "The alert type is not correct.")
    retries_err = "The number of retries must be 0–10."
    retries = _form_int("retries", "0", retries_err)
    _check(0 <= retries <= 10, retries_err)
    delay_err = "The time between tries must be 1–3600 seconds."
    retry_delay = _form_int("retry_delay_seconds", "10", delay_err)
    _check(1 <= retry_delay <= 3600, delay_err)

    raise_payload = request.form.get("raise_payload") or None
    clear_payload = request.form.get("clear_payload") or None
    host = port = raise_url = clear_url = None
    http_method = _form_str("http_method", "POST").upper()
    if protocol == "http":
        _check(http_method in alert_actions.HTTP_METHODS, "The HTTP method is not correct.")
        raise_url = _form_str("raise_url") or None
        clear_url = _form_str("clear_url") or None
        _check(bool(raise_url), "Type a URL in “URL when raised”.")
        for url in (raise_url, clear_url):
            parts = urlsplit(url or "http://x")
            _check(parts.scheme in ("http", "https") and bool(parts.hostname),
                   f"{url} is not an http(s) URL with a host.")
    else:
        host = _form_str("host") or None
        port_err = "The port must be 1–65535."
        port = _form_int("port", "", port_err)
        _check(bool(host), "Type a host.")
        _check(1 <= port <= 65535, port_err)
        _check(bool(raise_payload), "Type a message in “Message when raised”.")

    fields = dict(name=name, protocol=protocol, kind=kind, monitor_id=monitor_id or None,
                  host=host, port=port, http_method=http_method,
                  raise_url=raise_url, clear_url=clear_url,
                  raise_payload=raise_payload, clear_payload=clear_payload,
                  retries=retries, retry_delay_seconds=retry_delay,
                  enabled=bool(request.form.get("enabled")))
    with session_scope() as s:
        _check(not monitor_id or s.get(Monitor, monitor_id) is not None, "The selected monitor is not correct.")
        if aid is None:
            a = AlertAction(**fields)
            s.add(a)
            s.flush()
        else:
            a = _get_alert_action_or_404(s, aid)
            for k, v in fields.items():
                setattr(a, k, v)
        log.info("alert action %s: %s id=%d %s", "created" if aid is None else "updated",
                 a.name, a.id, alert_actions.target(a))
    flash("Spot saved the alert action.", "success")
    return redirect(url_for("web.alerts") + "#actions")


@bp.route("/alerts/actions/<int:aid>/toggle", methods=["POST"])
def alert_action_toggle(aid: int):
    with session_scope() as s:
        a = _get_alert_action_or_404(s, aid)
        a.enabled = not a.enabled
        log.info("alert action %s: %s id=%d", "enabled" if a.enabled else "disabled", a.name, aid)
    return redirect(url_for("web.alerts") + "#actions")


@bp.route("/alerts/actions/<int:aid>/delete", methods=["POST"])
def alert_action_delete(aid: int):
    with session_scope() as s:
        a = s.get(AlertAction, aid)
        if a:
            log.info("alert action deleted: %s id=%d", a.name, aid)
            s.delete(a)
    flash("Spot deleted the alert action.", "success")
    return redirect(url_for("web.alerts") + "#actions")


@bp.route("/alerts/actions/<int:aid>/test", methods=["POST"])
def alert_action_test(aid: int):
    """Send the raise or clear request once, now, with made-up values."""
    state = "cleared" if request.form.get("state") == "cleared" else "raised"
    with session_scope() as s:
        a = _get_alert_action_or_404(s, aid)
        ctx = alert_actions.sample_context(a, state)
        s.expunge(a)
    res = alert_actions.send(a, state, ctx)
    if res.skipped:
        flash(f"{a.name} has no {'clear' if state == 'cleared' else 'raise'} request.", "error")
    else:
        alert_actions.record(a.id, f"test {state}: {res.detail if res.ok else 'failed — ' + res.detail}")
        log.info("alert action test %s: %s %s → %s", a.name, state,
                 alert_actions.target(a, state), res.detail)
        flash(f"Test {state} to {alert_actions.target(a, state)}: {res.detail}",
              "success" if res.ok else "error")
    return redirect(url_for("web.alerts") + "#actions")


def _duration_text(td) -> str:
    sec = int(td.total_seconds())
    if sec < 60:
        return f"{sec}s"
    if sec < 3600:
        return f"{sec // 60}m {sec % 60:02d}s"
    if sec < 86400:
        return f"{sec // 3600}h {sec % 3600 // 60:02d}m"
    return f"{sec // 86400}d {sec % 86400 // 3600}h"


# ---------------------------------------------------------------------------
# Shows
# ---------------------------------------------------------------------------

@bp.route("/shows")
def shows():
    now = datetime.now(timezone.utc)
    with session_scope() as s:
        current = [show_view(x) for x in s.scalars(
            select(Show).where(Show.ends_at >= now).order_by(Show.starts_at).limit(200))]
        past = [show_view(x) for x in s.scalars(
            select(Show).where(Show.ends_at < now).order_by(Show.starts_at.desc()).limit(100))]
    return render_template("shows.html", current=current, past=past)


@bp.route("/shows/new", methods=["GET", "POST"])
def show_new():
    if request.method == "POST":
        return _save_show(None)
    prefill = {
        "monitor_ids": [int(x) for x in request.args.get("ids", "").split(",") if x.isdigit()],
        "starts_at": request.args.get("start"),
        "ends_at": request.args.get("end"),
        "name": request.args.get("name", ""),
    }
    return _show_form(None, prefill)


@bp.route("/shows/<int:sid>/edit", methods=["GET", "POST"])
def show_edit(sid: int):
    if request.method == "POST":
        return _save_show(sid)
    return _show_form(sid, None)


def _pickable(ids):
    """Monitors offered in a picker: all but those of amplifiers (some 20 per
    amp would bury the rest), except the ones already chosen in `ids`."""
    return or_(Monitor.dbamp_id.is_(None), Monitor.id.in_(list(ids or ())))


def _show_form(sid: int | None, prefill: dict | None):
    with session_scope() as s:
        show = show_view(_get_show_or_404(s, sid)) if sid is not None else prefill
        # Shows chart and summarise values; log monitors have none.
        monitors = [monitor_view(m) for m in s.scalars(
            select(Monitor).where(Monitor.kind != "log", _pickable((show or {}).get("monitor_ids")))
            .order_by(Monitor.name))]
    for m in monitors:
        m["location_key"] = m["location"] or ""
    return render_template("show_form.html", show=show, is_new=sid is None,
                           monitors=monitors)


def _get_show_or_404(s, sid: int) -> Show:
    show = s.get(Show, sid)
    if show is None:
        abort(404)
    return show


def _form_ts(name: str, label: str) -> datetime:
    """The browser sends `<name>_iso` (UTC, set by JS); without JS fall back to
    the raw datetime-local value read as server-local time."""
    raw_iso = _form_str(f"{name}_iso")
    raw = raw_iso or _form_str(name)
    _check(bool(raw), f"Set the date and time in “{label}”.")
    try:
        if raw_iso:
            return parse_iso_ts(raw_iso)
        return local_naive_to_utc(datetime.fromisoformat(raw).replace(tzinfo=None))
    except ValueError:
        raise _FormError(f"“{label}” is not a correct date and time.") from None


@_form_view
def _save_show(sid: int | None):
    name = one_line(_form_str("name"))
    _check(bool(name), "Type a name.")
    starts_at = _form_ts("start", "Start")
    ends_at = _form_ts("end", "End")
    _check(ends_at > starts_at, "The end must be after the start.")
    _check((ends_at - starts_at).total_seconds() <= MAX_SHOW_SECONDS,
           "The maximum length of a show is 7 days.")
    ids = [int(x) for x in request.form.getlist("ids") if x.isdigit()]
    _check(bool(ids), "Select a minimum of one monitor.")
    callback = _form_str("callback_url") or None
    window = _form_int("detect_window_minutes", "15", "The search window must be an integer (minutes).")
    _check(1 <= window <= 60, "The search window must be 1–60 minutes.")
    min_step = _form_float("detect_min_step", "The minimum level change must be a number.") or 6.0
    _check(0.5 <= min_step <= 60, "The minimum level change must be 0.5–60 dB.")
    ref = _form_int("detect_monitor_id", None, "The monitor in “Listen to” is not correct.")
    problem = callback_url_problem(callback, current_app.config["SPOT"]) if callback else None
    _check(problem is None, (problem or "").replace("callback_url", "Callback URL"))
    with session_scope() as s:
        show = Show(source="ui") if sid is None else _get_show_or_404(s, sid)
        show.name = name[:200]
        show.starts_at, show.ends_at = starts_at, ends_at
        show.notes = _form_str("notes") or None
        show.callback_url = callback
        show.auto_detect = bool(request.form.get("auto_detect"))
        show.detect_window_minutes = window
        show.detect_min_step = min_step
        show.detect_monitor_id = ref if ref in ids else None
        show.monitors = list(s.scalars(select(Monitor).where(Monitor.id.in_(ids))))
        # Any edit re-arms report delivery for after the show ends.
        show.delivered_at = None
        show.delivery_attempts = 0
        show.delivery_status = None
        show.next_attempt_at = None
        s.add(show)
        s.flush()
        new_id = show.id
        log.info("show %s: %s id=%d %s → %s monitors=%s",
                 "created" if sid is None else "updated", show.name, show.id,
                 starts_at.isoformat(), ends_at.isoformat(), ids)
    flash("Spot saved the show.", "success")
    return redirect(url_for("web.show_detail", sid=new_id))


@bp.route("/shows/<int:sid>")
def show_detail(sid: int):
    with session_scope() as s:
        show = _get_show_or_404(s, sid)
        view = show_view(show)
        rng = show_range(s, show) if view["status"] != "upcoming" else None
        stats = show_stats(s, show, rng) if rng else []
    detection = rng[2] if rng else None
    report = {"start": rng[0].isoformat(), "end": rng[1].isoformat()} if rng else None
    return render_template("show_detail.html", show=view, stats=stats,
                           detection=detection, report=report)


@bp.route("/shows/<int:sid>/report.pdf")
def show_report(sid: int):
    with session_scope() as s:
        show = _get_show_or_404(s, sid)
        body = show_report_pdf(s, show)
        fname = report_filename(show)
        export_log.info("export pdf show=%s id=%d bytes=%d", show.name, sid, len(body))
    return Response(body, mimetype="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@bp.route("/shows/<int:sid>/deliver", methods=["POST"])
def show_deliver(sid: int):
    err = deliver_show(current_app.config["SPOT"], sid, manual=True)
    flash(f"Spot did not send the report: {err}" if err else "Spot sent the report.",
          "error" if err else "success")
    return redirect(url_for("web.show_detail", sid=sid))


@bp.route("/shows/<int:sid>/delete", methods=["POST"])
def show_delete(sid: int):
    with session_scope() as s:
        show = s.get(Show, sid)
        if show:
            log.info("show deleted: %s id=%d", show.name, sid)
            s.delete(show)
    flash("Spot deleted the show.", "success")
    return redirect(url_for("web.shows"))


# ---------------------------------------------------------------------------
# API keys
# ---------------------------------------------------------------------------

@bp.route("/setup/api-keys", methods=["GET", "POST"])
def api_keys():
    new_key = None
    if request.method == "POST":
        name = _form_str("name")[:120]
        if not name:
            flash("Give the key a name, for example, the name of the system that will use it.", "error")
            return redirect(url_for("web.api_keys"))
        # Shown exactly once, in this response — never flashed, because flash
        # messages live in the (signed, not encrypted) session cookie.
        new_key = "spot_" + secrets.token_urlsafe(32)
        with session_scope() as s:
            s.add(ApiKey(name=name, key_hash=hash_key(new_key), prefix=new_key[:10]))
        log.info("API key created: %s", name)
    with session_scope() as s:
        keys = [{"id": k.id, "name": k.name, "prefix": k.prefix, "enabled": k.enabled,
                 "created": format_local(k.created_at),
                 "last_used": format_local(k.last_used_at) if k.last_used_at else "never"}
                for k in s.scalars(select(ApiKey).order_by(ApiKey.created_at))]
    return render_template("api_keys.html", keys=keys, new_key=new_key,
                           new_key_name=_form_str("name") if new_key else None)


@bp.route("/setup/api-keys/<int:kid>/toggle", methods=["POST"])
def api_key_toggle(kid: int):
    with session_scope() as s:
        k = s.get(ApiKey, kid)
        if k:
            k.enabled = not k.enabled
            log.info("API key %s: %s", "enabled" if k.enabled else "disabled", k.name)
    return redirect(url_for("web.api_keys"))


@bp.route("/setup/api-keys/<int:kid>/delete", methods=["POST"])
def api_key_delete(kid: int):
    with session_scope() as s:
        k = s.get(ApiKey, kid)
        if k:
            log.info("API key deleted: %s", k.name)
            s.delete(k)
    flash("Spot deleted the API key.", "success")
    return redirect(url_for("web.api_keys"))


# ---------------------------------------------------------------------------
# Logging & syslog
# ---------------------------------------------------------------------------

@bp.route("/setup/logging", methods=["GET", "POST"])
def logging_settings():
    cfg = current_app.config["SPOT"]
    if request.method == "POST":
        try:
            settings = _logging_form()
        except _FormError as e:
            flash(str(e), "error")
            return redirect(url_for("web.logging_settings"))
        err = logcfg.save_settings(settings)
        log.info("logging settings changed: syslog=%s %s %s facility=%s app=%s levels=%s",
                 "on" if settings.syslog_enabled else "off", settings.syslog_protocol,
                 settings.syslog_address, settings.syslog_facility, settings.syslog_tag,
                 ",".join(f"{k}={v}" for k, v in settings.levels.items()))
        if err:
            flash(f"Spot saved the settings, but syslog does not operate: {err}", "error")
        else:
            flash("Spot saved and applied the logging settings.", "success")
        return redirect(url_for("web.logging_settings"))

    level = request.args.get("level", "debug")
    category = request.args.get("category", "")
    entries = logcfg.recent(limit=300, min_level=level if level in logcfg.LEVELS else "debug",
                            category=category if category in logcfg.CATEGORY_KEYS else "")
    for e in entries:
        e["local"] = format_local(e["ts"], "%m-%d %H:%M:%S")
    st = logcfg.status()
    for k in ("error_at", "last_sent_at"):
        st[k + "_local"] = format_local(st[k], "%Y-%m-%d %H:%M:%S") if st[k] else None
    return render_template("logging.html", settings=logcfg.current_settings(), status=st,
                           categories=logcfg.CATEGORIES, levels=list(logcfg.LEVELS),
                           facilities=logcfg.FACILITIES, entries=entries,
                           env=logcfg.env_settings(cfg), level=level, category=category,
                           forward=logforward.ForwardSettings.load(),
                           forward_status=(logforward.get().status() if logforward.get() else None))


@bp.route("/setup/logging/forward", methods=["POST"])
def logging_forward():
    """Where log monitors with "forward to syslog" send their lines."""
    address = _form_str("forward_address")
    protocol = _form_str("forward_protocol", "udp").lower()
    facility = _form_str("forward_facility", "local1").lower()
    if protocol not in ("udp", "tcp") or facility not in logcfg.FACILITIES:
        flash("The transport or the facility is unknown.", "error")
    elif address and (re.fullmatch(r"\[?[A-Za-z0-9_.:-]+\]?:\d{1,5}", address) is None
                      or logforward.address_problem(address)):
        flash("The syslog server must have the format host:port (for example, fetchlog:514), or be empty"
              + (f": {logforward.address_problem(address)}." if logforward.address_problem(address) else "."),
              "error")
    else:
        logforward.ForwardSettings(address=address, protocol=protocol, facility=facility).save()
        logforward.reload()
        log.info("log forwarding changed: %s %s facility=%s",
                 protocol, address or "(off)", facility)
        flash("Spot saved the log forwarding settings." if address else "Log forwarding is off.", "success")
    return redirect(url_for("web.logging_settings") + "#forward")


def _logging_form() -> "logcfg.LogSettings":
    enabled = bool(request.form.get("syslog_enabled"))
    address = _form_str("syslog_address")
    protocol = _form_str("syslog_protocol", "udp").lower()
    facility = _form_str("syslog_facility", "local0").lower()
    tag = _form_str("syslog_tag", "spot")
    _check(protocol in ("udp", "tcp"), "The transport must be UDP or TCP.")
    _check(facility in logcfg.FACILITIES, "The syslog facility is unknown.")
    _check(re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", tag) is not None,
           "The app name must have 1–32 letters, digits, '.', '_' or '-' (no spaces).")
    _check(not enabled or bool(address), "Type a syslog destination, or disable syslog.")
    _check(not address or address.startswith("/") or re.fullmatch(r"\[?[A-Za-z0-9_.:-]+\]?:\d{1,5}", address) is not None,
           "The destination must be a local socket path (/dev/log) or host:port (loghost:514).")
    levels = {}
    for c in logcfg.CATEGORIES:
        v = _form_str(f"level_{c.key}", c.default)
        _check(v in logcfg.LEVELS, f"The level for {c.label} is unknown.")
        levels[c.key] = v
    return logcfg.LogSettings(syslog_enabled=enabled, syslog_address=address,
                              syslog_protocol=protocol, syslog_facility=facility,
                              syslog_tag=tag, levels=levels)


@bp.route("/setup/logging/test", methods=["POST"])
def logging_test():
    err = logcfg.send_test_message()
    flash(f"Test message error: {err}" if err else
          "Spot sent a test message to syslog. Look for “Spot syslog test message”.",
          "error" if err else "success")
    return redirect(url_for("web.logging_settings"))


@bp.route("/setup/logging/reset", methods=["POST"])
def logging_reset():
    err = logcfg.reset_to_env(current_app.config["SPOT"])
    log.info("logging settings reset to .env defaults")
    flash(f"Spot uses the .env settings again, but syslog does not operate: {err}" if err
          else "Spot uses the .env settings again.", "error" if err else "success")
    return redirect(url_for("web.logging_settings"))


# ---------------------------------------------------------------------------
# Units (which ones are sound levels)
# ---------------------------------------------------------------------------

@bp.route("/setup/units", methods=["GET", "POST"])
def units_settings():
    if request.method == "POST":
        chosen = request.form.getlist("sound")
        chosen += [u.strip() for u in request.form.get("add", "").split(",")]
        units.save([u for u in chosen if u and len(u) <= 32])
        log.info("sound units changed: %s", ", ".join(units.saved_units()) or "(none)")
        flash("Spot saved the sound units.", "success")
        return redirect(url_for("web.units_settings"))
    with session_scope() as s:
        in_use = dict(s.execute(
            select(Monitor.unit, func.count()).group_by(Monitor.unit)).all())
    # Every unit monitors use, plus saved and suggested sound units not used yet.
    names = {u.lower(): u for u in [*units.SUGGESTED, *(units.saved_units() or []), *in_use]}
    rows = [{"unit": u, "monitors": in_use.get(u, 0), "sound": units.is_sound_unit(u)}
            for u in sorted(names.values(), key=str.lower)]
    return render_template("units.html", rows=rows, saved=units.saved_units() is not None)


@bp.route("/setup/units/reset", methods=["POST"])
def units_reset():
    units.reset()
    log.info("sound units reset to default (units starting with dB)")
    flash("Spot uses the default again: all units that start with “dB” are sound units.", "success")
    return redirect(url_for("web.units_settings"))


# ---------------------------------------------------------------------------
# Setup hub + notification tests
# ---------------------------------------------------------------------------

@bp.route("/setup")
def setup():
    cfg = current_app.config["SPOT"]
    with session_scope() as s:
        counts = {
            "modbus": s.query(ModbusDevice).count(),
            "tempest": s.query(TempestStation).count(),
            "amps": s.query(DbAmp).count(),
            "fire": s.query(FirePanel).count(),
            "monitors": s.query(Monitor).count(),
            "api_keys": s.query(ApiKey).filter(ApiKey.enabled.is_(True)).count(),
        }
    server_now = datetime.now().astimezone()
    display_now = now_local()
    clock = {
        "display_zone": cfg.timezone,
        "display_now": display_now.strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)"),
        "server_zone": server_now.tzname(),
        "server_now": server_now.strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)"),
        "differs": server_now.utcoffset() != display_now.utcoffset(),
    }
    return render_template("setup.html", cfg=cfg, counts=counts, clock=clock,
                           log_status=logcfg.status())


@bp.route("/setup/test-webhook", methods=["POST"])
def setup_test_webhook():
    cfg = current_app.config["SPOT"]
    if not cfg.alert_webhook_url:
        flash("There is no alert webhook. Set SPOT_ALERT_WEBHOOK_URL.", "error")
    else:
        err = post_json(cfg.alert_webhook_url, {"event": "test", "message": "Test from Spot"})
        log.info("test webhook sent to %s: %s", cfg.alert_webhook_url, err or "ok")
        flash(f"Webhook error: {err}" if err else "Spot sent the test webhook.",
              "error" if err else "success")
    return redirect(url_for("web.setup"))


@bp.route("/monitors/<int:mid>/query")
def monitor_query(mid: int):
    with session_scope() as s:
        data = monitor_view(get_monitor_or_404(s, mid))
    if data["is_log"]:
        return redirect(url_for("web.monitor_dashboard", mid=mid))  # the log view has search & export
    return render_template("query.html", monitor=data)


@bp.route("/monitors/<int:mid>/purge", methods=["POST"])
def monitor_purge(mid: int):
    cfg = current_app.config["SPOT"]
    with session_scope() as s:
        m = get_monitor_or_404(s, mid)
        name = m.name
        eff = effective_retention(m.retention_days, cfg.default_retention_days)
    if not eff:
        flash("No retention applies to this monitor. Set the days for the monitor, or set SPOT_DEFAULT_RETENTION_DAYS.", "error")
        return redirect(url_for("web.monitor_detail", mid=mid))
    deleted = purge_monitor(mid, name, eff)
    flash(f"Spot deleted {deleted} reading(s) from before the last {eff} day(s).", "success")
    return redirect(url_for("web.monitor_detail", mid=mid))


@bp.route("/monitors/<int:mid>/clear-data", methods=["POST"])
def monitor_clear_data(mid: int):
    with session_scope() as s:
        m = get_monitor_or_404(s, mid)
        name = m.name
    deleted = clear_monitor(mid, name)
    flash(f"Spot deleted all {deleted} reading(s) for {name}. Spot kept the monitor.", "success")
    return redirect(url_for("web.monitor_detail", mid=mid))


@bp.route("/storage")
def storage():
    cfg = current_app.config["SPOT"]
    with session_scope() as s:
        overview = storage_overview(s, cfg.db_schema)
    overview["schema_human"] = format_bytes(overview["schema_bytes"])
    overview["readings_human"] = format_bytes(overview["readings_bytes"])
    overview["monitors_human"] = format_bytes(overview["monitors_bytes"])
    overview["default_retention_days"] = cfg.default_retention_days
    for m in overview["monitors"]:
        m["estimated_human"] = format_bytes(m["estimated_bytes"])
        m["effective_retention_days"] = effective_retention(
            m["retention_days"], cfg.default_retention_days
        )
        m["oldest_local"] = format_local(m["oldest"])
        m["newest_local"] = format_local(m["newest"])
    return render_template("storage.html", overview=overview)


@bp.route("/reports")
def reports():
    """Compare monitors on one chart and export PDF/CSV reports."""
    with session_scope() as s:
        recent_shows = [show_view(x) for x in s.scalars(
            select(Show).where(Show.starts_at <= datetime.now(timezone.utc))
            .order_by(Show.starts_at.desc()).limit(50))]
        wanted = {int(x) for x in request.args.get("ids", "").split(",")
                  if x.isascii() and x.isdigit() and len(x) < 10}
        for x in recent_shows:
            wanted.update(x["monitor_ids"])
        rows = [monitor_view(m) for m in s.scalars(
            select(Monitor).where(Monitor.kind != "log", _pickable(wanted)).order_by(Monitor.name))]
    return render_template("reports.html", monitors=rows, shows=recent_shows)


@bp.route("/overlay")
def overlay():
    """Old name for /reports; kept so bookmarks keep working."""
    qs = request.query_string.decode()
    return redirect(url_for("web.reports") + (f"?{qs}" if qs else ""), code=301)


# ---------------------------------------------------------------------------
# Modbus device CRUD
# ---------------------------------------------------------------------------

@bp.route("/modbus")
def modbus_list():
    with session_scope() as s:
        devices = [modbus_device_view(d) for d in
                   s.query(ModbusDevice).order_by(ModbusDevice.name).all()]
    statuses = _modbus().status()
    for d in devices:
        d["alive"] = statuses.get(d["id"], False)
    return render_template("modbus_list.html", devices=devices)


@bp.route("/modbus/new", methods=["GET", "POST"])
def modbus_new():
    if request.method == "POST":
        return _save_modbus_device(None)
    return _modbus_form(None)


@bp.route("/modbus/<int:did>")
def modbus_detail(did: int):
    with session_scope() as s:
        dev = get_modbus_device_or_404(s, did)
        data = modbus_device_view(dev)
        bound = [monitor_view(m) for m in
                 sorted(dev.monitors, key=lambda m: m.modbus_register_address or 0)]
    data["alive"] = _modbus().status().get(did, False)
    return render_template("modbus_detail.html", device=data, monitors=bound)


@bp.route("/modbus/<int:did>/edit", methods=["GET", "POST"])
def modbus_edit(did: int):
    if request.method == "POST":
        return _save_modbus_device(did)
    return _modbus_form(did)


def _modbus_form(did: int | None):
    data = None
    if did is not None:
        with session_scope() as s:
            data = modbus_device_view(get_modbus_device_or_404(s, did))
    return render_template("modbus_form.html", device=data,
                           word_orders=WORD_ORDERS,
                           default_port=MODBUS_DEFAULT_PORT,
                           min_poll_interval=MIN_POLL_INTERVAL,
                           is_new=did is None)


@bp.route("/modbus/<int:did>/delete", methods=["POST"])
def modbus_delete(did: int):
    _modbus().stop_device(did)
    with session_scope() as s:
        d = s.get(ModbusDevice, did)
        if d:
            log.info("modbus device deleted: %s id=%d (cascaded %d monitor(s))",
                     d.name, did, len(d.monitors))
            s.delete(d)
    flash("Spot deleted the Modbus device.", "success")
    return redirect(url_for("web.modbus_list"))


@bp.route("/modbus/<int:did>/toggle", methods=["POST"])
def modbus_toggle(did: int):
    with session_scope() as s:
        d = get_modbus_device_or_404(s, did)
        d.enabled = not d.enabled
        info = modbus_device_view(d)
    if info["enabled"]:
        _modbus().start_device(info["id"], info["name"])
        log.info("modbus device enabled: %s id=%d", info["name"], info["id"])
    else:
        _modbus().stop_device(info["id"])
        log.info("modbus device disabled: %s id=%d", info["name"], info["id"])
    return redirect(url_for("web.modbus_detail", did=info["id"]))


@bp.route("/modbus/<int:did>/poll-now", methods=["POST"])
def modbus_poll_now(did: int):
    regs, err = poll_now(did)
    if err:
        flash(f"Poll error: {err}", "error")
    else:
        flash(f"Spot read {len(regs)} register(s): {regs}", "success")
    return redirect(url_for("web.modbus_detail", did=did))


# ---------------------------------------------------------------------------
# Tempest weather station CRUD
# ---------------------------------------------------------------------------

@bp.route("/tempest")
def tempest_list():
    with session_scope() as s:
        stations = [tempest_station_view(st) for st in
                    s.query(TempestStation).order_by(TempestStation.name).all()]
    statuses = _tempest().status()
    for st in stations:
        st["alive"] = statuses.get(st["id"], False)
        snap = _tempest().snapshot(st["id"])
        st["packets"] = snap["packets"] if snap else 0
        st["last_packet"] = _ago_text(snap["last_packet_at"]) if snap else None
    return render_template("tempest_list.html", stations=stations,
                           default_port=tempest.DEFAULT_PORT)


@bp.route("/tempest/new", methods=["GET", "POST"])
def tempest_new():
    if request.method == "POST":
        return _save_tempest_station(None)
    return _tempest_form(None)


@bp.route("/tempest/<int:sid>")
def tempest_detail(sid: int):
    with session_scope() as s:
        st = get_tempest_station_or_404(s, sid)
        data = tempest_station_view(st)
        bound = [monitor_view(m) for m in sorted(st.monitors, key=lambda m: m.name.lower())]
    data["alive"] = _tempest().status().get(sid, False)
    data["serial_list"] = sorted(tempest.parse_serials(data["serials"]))
    live = _tempest_live(sid)
    by_field: dict[str, list[dict]] = {}
    for m in bound:
        by_field.setdefault(m["tempest_field"] or "", []).append(m)
    groups = []
    for mt, fields in tempest.fields_by_message():
        rows = []
        for f in fields:
            latest = live["latest"].get(f.key) if live else None
            rows.append({"key": f.key, "label": f.label, "unit": f.unit,
                         "units": f.units, "note": f.note,
                         "value": latest["value"] if latest else None,
                         "ago": latest["ago"] if latest else None,
                         "monitors": by_field.get(f.key, [])})
        groups.append({"type": mt.key, "title": mt.title,
                       "count": (live["by_type"].get(mt.key, 0) if live else 0),
                       "fields": rows})
    return render_template("tempest_detail.html", station=data, monitors=bound,
                           live=live, groups=groups,
                           field_units={f.key: f.unit for f in tempest.FIELDS})


@bp.route("/tempest/<int:sid>/live.json")
def tempest_live(sid: int):
    """What the station's listener has seen; polled by the station page."""
    with session_scope() as s:
        get_tempest_station_or_404(s, sid)
    live = _tempest_live(sid)
    return jsonify(live or {"alive": False})


def _ago_text(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    secs = max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
    if secs < 90:
        return f"{secs} s ago"
    if secs < 5400:
        return f"{secs // 60} min ago"
    if secs < 172800:
        return f"{secs // 3600} h ago"
    return f"{secs // 86400} d ago"


def _tempest_live(sid: int) -> dict | None:
    snap = _tempest().snapshot(sid)
    if snap is None:
        return None
    latest = {}
    for key, (value, ts) in snap["latest"].items():
        latest[key] = {"value": (round(value, 3) if value is not None else None),
                       "ts": format_local(ts), "ago": _ago_text(ts)}
    return {
        "alive": True,
        "started": format_local(snap["started_at"]),
        "packets": snap["packets"],
        "ignored": snap["ignored"],
        "last_packet": format_local(snap["last_packet_at"]) if snap["last_packet_at"] else None,
        "last_packet_ago": _ago_text(snap["last_packet_at"]),
        "last_from": snap["last_from"],
        "by_type": snap["by_type"],
        "devices": [{"serial": k, "type": v["type"], "hub": v.get("hub"),
                     "ago": _ago_text(v["last"])}
                    for k, v in sorted(snap["devices"].items())],
        "latest": latest,
    }


@bp.route("/tempest/<int:sid>/edit", methods=["GET", "POST"])
def tempest_edit(sid: int):
    if request.method == "POST":
        return _save_tempest_station(sid)
    return _tempest_form(sid)


def _tempest_form(sid: int | None):
    data = None
    if sid is not None:
        with session_scope() as s:
            data = tempest_station_view(get_tempest_station_or_404(s, sid))
    return render_template("tempest_form.html", station=data,
                           default_port=tempest.DEFAULT_PORT, is_new=sid is None)


@bp.route("/tempest/<int:sid>/delete", methods=["POST"])
def tempest_delete(sid: int):
    _tempest().stop_station(sid)
    with session_scope() as s:
        st = s.get(TempestStation, sid)
        if st:
            log.info("tempest station deleted: %s id=%d (cascaded %d monitor(s))",
                     st.name, sid, len(st.monitors))
            s.delete(st)
    flash("Spot deleted the Tempest station.", "success")
    return redirect(url_for("web.tempest_list"))


@bp.route("/tempest/<int:sid>/toggle", methods=["POST"])
def tempest_toggle(sid: int):
    with session_scope() as s:
        st = get_tempest_station_or_404(s, sid)
        st.enabled = not st.enabled
        info = tempest_station_view(st)
    if info["enabled"]:
        _tempest().start_station(info["id"], info["name"], info["port"], info["serials"])
        log.info("tempest station enabled: %s id=%d", info["name"], info["id"])
    else:
        _tempest().stop_station(info["id"])
        log.info("tempest station disabled: %s id=%d", info["name"], info["id"])
    return redirect(url_for("web.tempest_detail", sid=info["id"]))


@_form_view
def _save_tempest_station(sid: int | None):
    cfg = current_app.config["SPOT"]
    name = _form_str("name")[:120]
    description = _form_str("description") or None
    serials = ", ".join(sorted(tempest.parse_serials(_form_str("serials")))) or None
    enabled = bool(request.form.get("enabled"))
    port_err = "The UDP port must be an integer from 1 to 65535."
    port = _form_int("port", str(tempest.DEFAULT_PORT), port_err)
    _check(bool(name), "Type a name.")
    _check(1 <= port <= 65535, port_err)
    _check(port != cfg.web_port, f"Port {port} is the web port of Spot.")
    _check(not (PORT_RANGE_START <= port <= PORT_RANGE_END),
           f"Spot keeps ports {PORT_RANGE_START}–{PORT_RANGE_END} for TCP/UDP monitors.")

    with session_scope() as s:
        clash = s.scalar(select(TempestStation).where(
            TempestStation.port == port, TempestStation.id != (sid or 0)))
        _check(clash is None, f"Tempest station “{clash.name}” uses port {port}."
               if clash else "")
        taken = s.scalar(select(Monitor).where(
            Monitor.listener_type == "udp", Monitor.port == port))
        _check(taken is None, f"UDP monitor “{taken.name}” uses port {port}."
               if taken else "")
        old = tempest_station_view(get_tempest_station_or_404(s, sid)) if sid is not None else None

    # Stop the old listener before checking the port, so a station keeping
    # its port isn't refused because it holds the port itself.
    if old is not None:
        _tempest().stop_station(old["id"])
    if not can_bind(port, "udp"):
        if old is not None and old["enabled"]:
            _tempest().start_station(old["id"], old["name"], old["port"], old["serials"])
        raise _FormError(f"Different software on this server uses UDP port {port}.")

    fields = dict(name=name, description=description, port=port, serials=serials,
                  enabled=enabled)
    try:
        with session_scope() as s:
            if sid is None:
                st = TempestStation(**fields)
                s.add(st)
                s.flush()
            else:
                st = get_tempest_station_or_404(s, sid)
                for k, v in fields.items():
                    setattr(st, k, v)
            info = tempest_station_view(st)
    except Exception:
        # Nothing was saved: put the old listener back the way it was.
        if old is not None and old["enabled"]:
            _tempest().start_station(old["id"], old["name"], old["port"], old["serials"])
        raise
    log.info("tempest station %s: %s id=%d port=%d serials=%s",
             "created" if sid is None else "updated", info["name"], info["id"],
             info["port"], info["serials"] or "any")
    if info["enabled"]:
        _tempest().start_station(info["id"], info["name"], info["port"], info["serials"])
    flash("Spot saved the Tempest station.", "success")
    return redirect(url_for("web.tempest_detail", sid=info["id"]))


def _validate_tempest_monitor(s, station_id: int | None, field_key: str | None,
                              unit: str) -> str:
    """Validate a Tempest monitor's binding. Returns "" on success or a
    flashable error message."""
    if not station_id:
        return "Select a Tempest station for the Tempest monitor."
    if s.get(TempestStation, station_id) is None:
        return "The selected Tempest station is not in Spot."
    field = tempest.FIELD_MAP.get(field_key or "")
    if field is None:
        return "Select the sensor value that this monitor records."
    if unit not in field.units:
        return f"You can store {field.label} in {', '.join(field.units)}, but not in “{unit}”."
    return ""


@_form_view
def _save_modbus_device(did: int | None):
    name = _form_str("name")
    description = _form_str("description") or None
    host = _form_str("host")
    word_order = _form_str("word_order", "CDAB").upper()
    enabled = bool(request.form.get("enabled"))
    auto_create = bool(request.form.get("auto_create_temp_humidity"))

    _check(bool(name), "Type a name.")
    _check(bool(host), "Type a host.")
    _check(word_order in WORD_ORDERS, f"The word order must be one of these: {', '.join(WORD_ORDERS)}.")
    int_err = "The port, slave ID, intervals and registers must be integers."
    port = _form_int("port", str(MODBUS_DEFAULT_PORT), int_err)
    slave_id = _form_int("slave_id", "0", int_err)
    poll_interval = _form_int("poll_interval_seconds", "10", int_err)
    timeout = _form_int("timeout_seconds", "5", int_err)
    register_start = _form_int("register_start", "0", int_err)
    register_count = _form_int("register_count", "4", int_err)
    _check(1 <= port <= 65535, "The port must be 1-65535.")
    _check(0 <= slave_id <= 255, "The slave ID must be 0-255.")
    _check(poll_interval >= MIN_POLL_INTERVAL,
           f"The minimum poll interval is {MIN_POLL_INTERVAL}s.")
    _check(timeout >= 1, "The minimum timeout is 1 second.")
    _check(0 <= register_start <= 0xFFFF, "The register start must be 0-65535.")
    _check(1 <= register_count <= 125, "The register count must be 1-125 (Modbus specification).")

    fields = dict(name=name, description=description, host=host, port=port,
                  slave_id=slave_id, poll_interval_seconds=poll_interval,
                  timeout_seconds=timeout, word_order=word_order,
                  register_start=register_start, register_count=register_count,
                  enabled=enabled)
    with session_scope() as s:
        if did is None:
            d = ModbusDevice(**fields)
            s.add(d)
            s.flush()
            if auto_create:
                _create_temp_humidity_monitors(s, d)
        else:
            d = get_modbus_device_or_404(s, did)
            for k, v in fields.items():
                setattr(d, k, v)
        info = modbus_device_view(d)
        action = "created" if did is None else "updated"
        log.info("modbus device %s: %s id=%d host=%s:%d interval=%ds",
                 action, info["name"], info["id"], info["host"], info["port"],
                 info["poll_interval_seconds"])

    # Restart the poller so config changes (host, interval, register window)
    # take effect immediately rather than after the next cycle.
    if did is not None:
        _modbus().stop_device(info["id"])
    if info["enabled"]:
        _modbus().start_device(info["id"], info["name"])

    flash("Spot saved the Modbus device.", "success")
    return redirect(url_for("web.modbus_detail", did=info["id"]))


def _create_temp_humidity_monitors(s, device: ModbusDevice) -> None:
    """Default Monigear-style binding: temperature at register_start (°F)
    and humidity at register_start+2 (%). Two registers each, float32 CDAB."""
    base = device.register_start
    monitors = [
        {
            "name": f"{device.name} Temperature",
            "unit": "°F",
            "address": base,
        },
        {
            "name": f"{device.name} Humidity",
            "unit": "%",
            "address": base + 2,
        },
    ]
    for spec in monitors:
        s.add(Monitor(
            name=spec["name"],
            unit=spec["unit"],
            listener_type="modbus",
            enabled=True,
            modbus_device_id=device.id,
            modbus_register_address=spec["address"],
            modbus_data_type="float32",
            decimal_places=1,
        ))
        log.info("modbus auto-created monitor: %s (device=%s, register=%d)",
                 spec["name"], device.name, spec["address"])


def _validate_modbus_monitor(s, device_id: int | None, address: int | None,
                             data_type: str | None) -> str:
    """Validate a Modbus monitor's binding against its device. Returns ""
    on success or a flashable error message."""
    if not device_id:
        return "Select a Modbus device for the Modbus monitor."
    dev = s.get(ModbusDevice, device_id)
    if not dev:
        return "The selected Modbus device is not in Spot."
    if address is None:
        return "Type a register address."
    if data_type not in DATA_TYPES:
        return f"The data type is unknown: {data_type}"
    n = DATA_TYPE_REGS[data_type]
    end = dev.register_start + dev.register_count
    if address < dev.register_start or address + n > end:
        plural = "s" if n > 1 else ""
        return (f"Register address {address} ({n} register{plural}) is not "
                f"fully in the read window of the device "
                f"[{dev.register_start}, {end - 1}].")
    return ""


@_form_view
def _save_monitor(mid: int | None):
    cfg = current_app.config["SPOT"]
    name = _form_str("name")
    description = _form_str("description") or None
    unit = _form_str("unit", "value") or "value"
    listener_type = _form_str("listener_type", "http")
    value_regex = _form_str("value_regex") or None
    enabled = bool(request.form.get("enabled"))

    if value_regex:
        try:
            re.compile(value_regex)
        except re.error as e:
            raise _FormError(f"The regex is not correct: {e}") from None
    _check(bool(name), "Type a name.")
    _check(listener_type in VALID_LISTENER_TYPES, "The listener type is not correct.")

    modbus_device_id: int | None = None
    modbus_register_address: int | None = None
    modbus_data_type: str | None = None
    if listener_type == "modbus":
        modbus_device_id = _form_int("modbus_device_id", None, "The Modbus device is not correct.")
        modbus_register_address = _form_int("modbus_register_address", None,
                                            "The register address must be an integer.")
        modbus_data_type = _form_str("modbus_data_type", "float32")

    tempest_station_id: int | None = None
    tempest_field: str | None = None
    if listener_type == "tempest":
        tempest_station_id = _form_int("tempest_station_id", None, "The Tempest station is not correct.")
        tempest_field = _form_str("tempest_field") or None
        # The unit comes from the sensor's own list (°C or °F, m/s or mph, …).
        unit = _form_str("tempest_unit") or unit

    device_binding: dict = {}
    with session_scope() as s:
        current = get_monitor_or_404(s, mid) if mid is not None else None
        is_device = current is not None and current.listener_type in DEVICE_TYPES
        _check(listener_type == current.listener_type if is_device else listener_type not in DEVICE_TYPES,
               "The monitor of an amplifier or a fire panel comes with that device. You cannot change its type.")
        if is_device:
            device_binding = {k: getattr(current, k) for k in DEVICE_TYPES[listener_type]}
            device_kind, unit = current.kind, current.unit

    # QLab is always a log; Modbus and Tempest are always numbers.
    kind = "log" if listener_type == "qlab" else _form_str("kind", "numeric")
    if is_device:
        kind, value_regex = device_kind, None
    _check(kind in ("numeric", "log"), "The selection in “Records” is not correct.")
    _check(is_device or kind == "numeric" or listener_type in LOG_CAPABLE_TYPES,
           "Only HTTP, TCP, UDP and QLab monitors can record a log.")
    qlab_host = qlab_passcode = qlab_workspace = qlab_events = None
    qlab_port: int | None = None
    if listener_type == "qlab":
        qlab_host = _form_str("qlab_host")[:255] or None
        _check(bool(qlab_host) and re.fullmatch(r"[A-Za-z0-9_.-]+", qlab_host) is not None
               and ".." not in qlab_host and all(len(p) <= 63 for p in qlab_host.split(".")),
               "The QLab host must be the IPv4 address or the host name of the QLab Mac. You cannot use IPv6.")
        port_err = "The QLab port must be 1–65535 (QLab listens on 53000)."
        qlab_port = _form_int("qlab_port", str(qlab.DEFAULT_PORT), port_err)
        _check(1 <= qlab_port <= 65535, port_err)
        qlab_passcode = _form_str("qlab_passcode")[:64] or None
        qlab_workspace = _form_str("qlab_workspace")[:128] or None
        _check(qlab_workspace is None or re.fullmatch(r"[A-Za-z0-9_.-]+", qlab_workspace) is not None,
               "The workspace ID must have only letters, digits, '-', '_' or '.' (or be empty for the front workspace).")
        chosen = [k for k in request.form.getlist("qlab_events") if k in qlab.EVENT_MAP]
        _check(bool(chosen), "Select a minimum of one QLab event to record.")
        qlab_events = ",".join(chosen)
        unit = "events"
    if kind == "log":
        value_regex = None
        if listener_type != "qlab":
            unit = "lines"
    syslog_forward = kind == "log" and bool(request.form.get("syslog_forward"))
    syslog_app_name = _form_str("syslog_app_name")[:48] or None
    _check(syslog_app_name is None or re.fullmatch(r"[A-Za-z0-9_.-]{1,48}", syslog_app_name) is not None,
           "The syslog app name must have only letters, digits, '.', '_' or '-' (no spaces).")

    retention_err = "The retention must be a positive integer (days), or empty for the default."
    retention_days = _form_int("retention_days", None, retention_err)
    _check(retention_days is None or retention_days >= 1, retention_err)

    decimals_err = "The decimal places must be 0–10, or empty for full precision."
    decimal_places = _form_int("decimal_places", None, decimals_err)
    _check(decimal_places is None or 0 <= decimal_places <= 10, decimals_err)

    location = _form_str("location")[:120] or None
    category = _form_str("category")[:60] or None
    color = _form_str("color") or None
    _check(color is None or re.fullmatch(r"#[0-9a-fA-F]{6}", color) is not None,
           "The color must be a #rrggbb value.")

    alert_high = _form_float("alert_high", "The high alert threshold must be a number.")
    alert_low = _form_float("alert_low", "The low alert threshold must be a number.")
    if kind == "log":  # nothing to compare: only the no-data alert applies
        alert_high = alert_low = None
        decimal_places = None
    _check(alert_high is None or alert_low is None or alert_low < alert_high,
           "The low alert threshold must be less than the high alert threshold.")
    window_err = "The time for the alert average must be 0–86400 seconds."
    alert_window = _form_int("alert_window_seconds", None, window_err)
    _check(alert_window is None or 0 <= alert_window <= 86400, window_err)
    stale_err = "The no-data alert time must be a minimum of 10 seconds, or empty for off."
    alert_stale = _form_int("alert_stale_seconds", None, stale_err)
    _check(alert_stale is None or alert_stale >= 10, stale_err)

    with session_scope() as s:
        if listener_type == "modbus":
            err = _validate_modbus_monitor(
                s, modbus_device_id, modbus_register_address, modbus_data_type)
            _check(not err, err)
        if listener_type == "tempest":
            err = _validate_tempest_monitor(s, tempest_station_id, tempest_field, unit)
            _check(not err, err)

        existing = get_monitor_or_404(s, mid) if mid is not None else None
        existing_port = existing.port if existing is not None else None
        old_station_id = existing.tempest_station_id if existing is not None else None
        if existing is not None and existing.kind != kind:
            has_data = s.scalar(select(func.count()).select_from(
                select(Reading.id).where(Reading.monitor_id == mid).limit(1).subquery()))
            _check(not has_data, "This monitor has readings, so you cannot change it between "
                   "numbers and a log. Delete its data first, or make a new monitor.")
        port = _assign_port(s, mid, listener_type, existing_port, cfg.web_port)

        fields = dict(name=name, description=description, unit=unit,
                      listener_type=listener_type, port=port, enabled=enabled,
                      retention_days=retention_days, value_regex=value_regex,
                      modbus_device_id=modbus_device_id,
                      modbus_register_address=modbus_register_address,
                      modbus_data_type=modbus_data_type,
                      tempest_station_id=tempest_station_id,
                      tempest_field=tempest_field,
                      decimal_places=decimal_places,
                      location=location, category=category, color=color,
                      alert_high=alert_high, alert_low=alert_low,
                      alert_window_seconds=alert_window or None,
                      alert_stale_seconds=alert_stale,
                      kind=kind, qlab_host=qlab_host, qlab_port=qlab_port,
                      qlab_passcode=qlab_passcode, qlab_workspace=qlab_workspace,
                      qlab_events=qlab_events, syslog_forward=syslog_forward,
                      syslog_app_name=syslog_app_name, **device_binding)
        if mid is None:
            m = Monitor(**fields)
            s.add(m)
            s.flush()
        else:
            m = get_monitor_or_404(s, mid)
            for k, v in fields.items():
                setattr(m, k, v)
        _fill_fire_log(s, m)
        info = monitor_view(m)
        action = "created" if mid is None else "updated"
        log.info("monitor %s: %s id=%d type=%s port=%s decimals=%s retention=%s",
                 action, info["name"], info["id"], info["listener_type"], info["port"],
                 info["decimal_places"], info["retention_days"])

    if mid is not None:
        _manager().stop_monitor(info["id"])
        _qlab().stop(info["id"])
    if info["enabled"]:
        _manager().start_monitor(info["id"], info["name"], info["listener_type"],
                                 info["port"], info["value_regex"], info["kind"])
        _qlab().start(info)
    for station_id in {old_station_id, info["tempest_station_id"]}:
        _tempest().refresh(station_id)
    _amps().refresh(info["dbamp_id"])
    logforward.reload()

    flash("Spot saved the monitor.", "success")
    return redirect(url_for("web.monitor_detail", mid=info["id"]))


def _assign_port(s, mid: int | None, listener_type: str,
                 existing_port: int | None, web_port: int) -> int | None:
    """TCP/UDP monitors keep their current port if it's still in range,
    otherwise get the next free one. Other listener types have no port."""
    if listener_type not in ("tcp", "udp"):
        return None
    if existing_port is not None and PORT_RANGE_START <= existing_port <= PORT_RANGE_END:
        return existing_port
    taken = {p for (p,) in s.execute(
        select(Monitor.port).where(
            Monitor.port.is_not(None),
            Monitor.id != (mid or 0),
        )
    ).all() if p is not None}
    taken.add(web_port)
    port = allocate_port(listener_type, taken)
    _check(port is not None,
           f"No port is available in {PORT_RANGE_START}-{PORT_RANGE_END}. First delete a monitor that uses a port.")
    return port

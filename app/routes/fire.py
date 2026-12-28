"""Fire panel pages. They are part of the `web` blueprint (same form helpers,
same cross-site guard), like the amplifier pages."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from flask import abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy import func, select

from .. import auth, firepanel, logforward
from ..db import session_scope
from ..models import FireEvent, FirePanel, Monitor
from ..util import format_local, monitor_view
from .web import _ago_text, _check, _form_int, _form_str, _form_view, _FormError, bp

log = logging.getLogger("spot.web")

PAGE = 100


def _fire() -> firepanel.FireManager:
    return current_app.config["SPOT_FIRE"]


def _get_panel_or_404(s, pid: int) -> FirePanel:
    p = s.get(FirePanel, pid)
    if p is None:
        abort(404)
    return p


def _sees_details() -> bool:
    """Who may read the names, phone numbers and email addresses in the events:
    administrators (without sign-in Spot has no other kind of user)."""
    if not current_app.config["SPOT"].auth_db_schema:
        return True
    user = auth.current_user()
    return bool(user and user["is_admin"])


def _short(ts: datetime | None) -> str | None:
    return format_local(ts, "%Y-%m-%d %H:%M:%S") if ts else None


def _view(s, p: FirePanel, d: firepanel.Derived) -> dict:
    """The panel and its state at the last poll."""
    walking = p.enabled and p.walk_next is not None
    total, oldest = s.execute(select(func.count(FireEvent.id), func.min(FireEvent.ts))
                              .where(FireEvent.panel_id == p.id)).one()
    test = d.test_now
    fires = [a for a in d.alarms if a.end is None and not a.lost_restore]
    supers = [a for a in d.supervisories if a.end is None]
    due = _fire().next_poll(p)
    return {
        "id": p.id, "name": p.name, "description": p.description, "location": p.location,
        "enabled": p.enabled, "retention_days": p.retention_days,
        "total": total, "oldest": _short(oldest),
        "known": total > 0,
        "test_until": (format_local(test.end, "%Y-%m-%d %H:%M") if test.end else "an unknown time") if test else None,
        "test_since": _short(test.start) if test else None,
        "fires": [{"what": a.what, "since": _short(a.start)} for a in fires],
        "supervisories": [{"what": a.what, "since": _short(a.start)} for a in supers],
        "troubles": [{"what": t.what.capitalize(), "since": _short(t.start)} for t in d.troubles.values()],
        "last_ok": _short(p.last_ok_at), "last_ok_ago": _ago_text(p.last_ok_at) if p.last_ok_at else None,
        "last_error": p.last_error,
        "next_poll": format_local(due, "%H:%M") if due else None,
        "walking": walking, "walk_next": p.walk_next.isoformat() if p.walk_next else None,
        "walk_until": p.walk_until.isoformat() if p.walk_until else None,
        "walk_error": p.walk_error, "walk_note": p.walk_note,
    }


@bp.route("/fire")
def fire_list():
    now = datetime.now(timezone.utc)
    with session_scope() as s:
        panels = [_view(s, p, firepanel.derive(firepanel.state_events(s, p.id), now))
                  for p in s.scalars(select(FirePanel).order_by(FirePanel.name))]
    return render_template("fire_list.html", panels=panels)


@bp.route("/fire/<int:pid>")
def fire_detail(pid: int):
    now = datetime.now(timezone.utc)
    group = request.args.get("group", "")
    if group not in firepanel.GROUPS:
        group = ""
    details = _sees_details()
    with session_scope() as s:
        p = _get_panel_or_404(s, pid)
        d = firepanel.derive(firepanel.state_events(s, pid), now)
        panel = _view(s, p, d)
        panel["account"] = firepanel.account(p.arguments) if details else None
        monitors = {m.fire_panel_field: monitor_view(m) for m in p.monitors}
        where = [FireEvent.panel_id == pid]
        counts = dict(s.execute(select(FireEvent.kind, func.count()).where(*where)
                                .group_by(FireEvent.kind)).all())
        if group:
            where.append(FireEvent.kind.in_([k for k, grp in firepanel.KINDS.items() if grp == group]))
        before = request.args.get("before", "")
        if before.isdigit() and len(before) < 19:
            at = s.scalar(select(FireEvent.ts).where(FireEvent.id == int(before), FireEvent.panel_id == pid))
            if at is not None:
                where.append((FireEvent.ts < at) | ((FireEvent.ts == at) & (FireEvent.id < int(before))))
        rows = list(s.scalars(select(FireEvent).where(*where)
                              .order_by(FireEvent.ts.desc(), FireEvent.id.desc()).limit(PAGE + 1)))
        events = [{
            "id": e.id, "at": _short(e.ts), "on_test": d.on_test(e.ts), "group": firepanel.KINDS.get(e.kind, "other"),
            "line": firepanel.log_line(e), "details": _details(e) if details else None,
        } for e in rows[:PAGE]]
    groups = [(key, label, sum(n for k, n in counts.items() if firepanel.KINDS.get(k, "other") == key))
              for key, label in firepanel.GROUPS.items()]
    alarms = [{
        "at": _short(a.start), "what": a.what, "on_test": a.on_test, "lost_restore": a.lost_restore,
        "duration": firepanel.duration_text(a.end - a.start) if a.end else None,
        "dispatched": firepanel.duration_text(a.dispatched - a.start) if a.dispatched else None,
        "test_after": firepanel.duration_text(a.test_after - a.start) if a.test_after else None,
        "test_during": bool(a.test_after and (a.end is None or a.test_after < a.end)),
    } for a in reversed(d.alarms)]
    tests = [{
        "start": _short(w.start), "end": _short(w.end), "ended": w.ended,
        "duration": firepanel.duration_text((w.end or now) - w.start),
        "placed_by": ", ".join(w.placed_by) if details else None,
    } for w in reversed(d.tests[-50:])]
    return render_template(
        "fire_detail.html", panel=panel, monitors=monitors, group=group, groups=groups,
        events=events, older=events[-1]["id"] if len(rows) > PAGE else None, paged=bool(before),
        alarms=alarms[:50], tests=tests, tests_total=len(d.tests), details=details)


def _details(e: FireEvent) -> str:
    raw = json.loads(e.raw)
    return " · ".join(str(raw[k]) for k in ("comment", "additionalInfo") if raw.get(k))


@bp.route("/fire/<int:pid>/live.json")
def fire_live(pid: int):
    """The status part of the panel page, polled while past data is loading."""
    now = datetime.now(timezone.utc)
    with session_scope() as s:
        p = _get_panel_or_404(s, pid)
        v = _view(s, p, firepanel.derive(firepanel.state_events(s, pid), now))
    return jsonify(v)


# ---------------------------------------------------------------------------
# Add, edit, delete
# ---------------------------------------------------------------------------

@bp.route("/fire/new", methods=["GET", "POST"])
def fire_new():
    return _save_panel(None) if request.method == "POST" else _panel_form(None)


@bp.route("/fire/<int:pid>/edit", methods=["GET", "POST"])
def fire_edit(pid: int):
    return _save_panel(pid) if request.method == "POST" else _panel_form(pid)


def _panel_form(pid: int | None):
    data = None
    with session_scope() as s:
        if pid is not None:
            p = _get_panel_or_404(s, pid)
            events = next((m for m in p.monitors if m.fire_panel_field == "events"), None)
            data = {k: getattr(p, k) for k in ("id", "name", "description", "location", "url", "arguments",
                                               "enabled", "retention_days")}
            data["syslog_forward"] = bool(events and events.syslog_forward)
        locations = sorted(set(s.scalars(
            select(Monitor.location).where(Monitor.location.is_not(None)).distinct())), key=str.lower)
    return render_template("fire_form.html", panel=data, locations=locations,
                           default_retention=firepanel.DEFAULT_RETENTION,
                           min_retention=firepanel.MIN_RETENTION,
                           forward_address=logforward.ForwardSettings.load().address)


@_form_view
def _save_panel(pid: int | None):
    name = " ".join(_form_str("name").split())
    _check(bool(name), "Type a name.")
    _check(len(name) <= firepanel.MAX_NAME, f"The name must have a maximum of {firepanel.MAX_NAME} characters.")
    try:
        url, arguments = firepanel.split_url(_form_str("url"), _form_str("arguments"))
    except ValueError as e:
        raise _FormError(str(e)) from None
    retention_err = f"The retention must be {firepanel.MIN_RETENTION}–36500 days."
    retention = _form_int("retention_days", str(firepanel.DEFAULT_RETENTION), retention_err)
    _check(firepanel.MIN_RETENTION <= retention <= 36500, retention_err)
    fields = dict(name=name, url=url, arguments=arguments, retention_days=retention,
                  location=_form_str("location")[:120] or None,
                  description=_form_str("description") or None,
                  enabled=bool(request.form.get("enabled")))
    with session_scope() as s:
        p = FirePanel() if pid is None else _get_panel_or_404(s, pid)
        before = None
        if pid is not None:
            before = {k: getattr(p, k) for k in ("name", "location", "retention_days")}
            _check(firepanel.account(p.arguments) == firepanel.account(arguments),
                   "A different account number is a different fire panel. Add a new fire panel for it.")
            if (p.url, p.arguments) != (url, arguments):
                p.last_error = p.walk_error = None
        for k, v in fields.items():
            setattr(p, k, v)
        if pid is None:
            s.add(p)
        created = firepanel.sync_monitors(p, before, syslog_forward=bool(request.form.get("syslog_forward")))
        s.flush()
        if created and pid is not None:     # a log that was deleted: fill it again
            firepanel.sync_lines(s, p, None, datetime.now(timezone.utc))
        info = (p.id, p.name, p.enabled)
        # Without the URL: it can contain credentials.
        log.info("fire panel %s: %s id=%d", "created" if pid is None else "updated", p.name, p.id)
    logforward.reload()         # before the client starts to log events
    _fire().apply(*info)
    flash("Spot saved the fire panel." + (" It loads the events of the last 12 months now."
                                          if pid is None and info[2] else ""), "success")
    return redirect(url_for("web.fire_detail", pid=info[0]))


@bp.route("/fire/<int:pid>/toggle", methods=["POST"])
def fire_toggle(pid: int):
    with session_scope() as s:
        p = _get_panel_or_404(s, pid)
        p.enabled = not p.enabled
        info = (p.id, p.name, p.enabled)
        log.info("fire panel %s: %s id=%d", "enabled" if p.enabled else "disabled", p.name, pid)
    _fire().apply(*info)
    flash(f"{info[1]} is {'enabled' if info[2] else 'disabled'}.", "success")
    return redirect(url_for("web.fire_detail", pid=pid))


@bp.route("/fire/<int:pid>/poll", methods=["POST"])
def fire_poll(pid: int):
    with session_scope() as s:
        _get_panel_or_404(s, pid)
    if _fire().poll_now(pid):
        flash("Spot polls the service now.", "success")
    else:
        flash("The fire panel is disabled.", "error")
    return redirect(url_for("web.fire_detail", pid=pid))


@bp.route("/fire/<int:pid>/backfill", methods=["POST"])
def fire_backfill(pid: int):
    """Load the last 12 months again (stored events are not added twice)."""
    with session_scope() as s:
        p = _get_panel_or_404(s, pid)
        if not p.enabled:
            flash("The fire panel is disabled.", "error")
            return redirect(url_for("web.fire_detail", pid=pid))
        firepanel.start_backfill(p, firepanel.today_local(datetime.now(timezone.utc)))
        info = (p.id, p.name, p.enabled)
        log.info("fire panel past data requested again: %s id=%d", p.name, pid)
    _fire().apply(*info)
    flash("Spot loads the events of the last 12 months again.", "success")
    return redirect(url_for("web.fire_detail", pid=pid))


@bp.route("/fire/<int:pid>/delete", methods=["POST"])
def fire_delete(pid: int):
    _fire().stop(pid)
    with session_scope() as s:
        p = s.get(FirePanel, pid)
        if p:
            log.info("fire panel deleted: %s id=%d (with %d monitor(s))", p.name, pid, len(p.monitors))
            s.delete(p)
    logforward.reload()
    flash("Spot deleted the fire panel, its events and its logs.", "success")
    return redirect(url_for("web.fire_list"))

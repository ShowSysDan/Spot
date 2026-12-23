"""d&b amplifier pages. They are part of the `web` blueprint (same form
helpers, same cross-site guard); kept in their own file for size."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from flask import abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy import or_, select

from .. import dbamp, logforward
from ..db import session_scope
from ..models import DbAmp, DbAmpIdentity, Monitor
from ..util import format_local, monitor_view
from .web import (_ago_text, _check, _form_int, _form_str, _form_view, _FormError,
                  _duration_text, bp)

log = logging.getLogger("spot.web")


def _amps() -> dbamp.AmpManager:
    return current_app.config["SPOT_AMPS"]


def _get_amp_or_404(s, aid: int) -> DbAmp:
    a = s.get(DbAmp, aid)
    if a is None:
        abort(404)
    return a


def _view(a: DbAmp) -> dict:
    v = dbamp.amp_view(a, _amps().snapshot(a.id))
    v["last_seen"] = _ago_text(v.pop("last_seen_at"))
    since = v.pop("status_since")
    v["since"] = format_local(since) if since else None
    v["since_for"] = _duration_text(datetime.now(timezone.utc) - since) if since else None
    return v


def _natural(name: str) -> list:
    """Sort key that puts "Amp 2" before "Amp 10"."""
    return [(int(p), "") if p.isdigit() and p.isascii() else (-1, p)
            for p in re.split(r"(\d+)", name.lower())]


def _live(a: DbAmp) -> dict:
    """The parts of a view that change by themselves, for the pages' polling."""
    v = _view(a)
    return {k: v[k] for k in (
        "id", "name", "model", "device_name", "status", "status_label", "status_text",
        "since", "since_for", "last_seen", "connected", "standby", "preset", "preset_name",
        "preset_modified", "fallback_active", "override_active", "channels")}


@bp.route("/amps")
def amp_list():
    with session_scope() as s:
        amps = [_view(a) for a in s.scalars(select(DbAmp))]
    amps.sort(key=lambda a: (not a["location"], (a["location"] or "").lower(), _natural(a["name"])))
    groups: dict[str, list[dict]] = {}
    for a in amps:
        groups.setdefault(a["location"] or "", []).append(a)
    return render_template("amp_list.html", amps=amps, groups=list(groups.items()))


@bp.route("/amps/live.json")
def amp_list_live():
    with session_scope() as s:
        return jsonify({"amps": [_live(a) for a in s.scalars(select(DbAmp))]})


@bp.route("/amps/<int:aid>")
def amp_detail(aid: int):
    with session_scope() as s:
        a = _get_amp_or_404(s, aid)
        data = _view(a)
        order = {f["dbamp_field"]: i for i, f in enumerate(dbamp.monitor_specs("", dbamp.METRIC_MAP))}
        monitors = [monitor_view(m) for m in
                    sorted(a.monitors, key=lambda m: order.get(m.dbamp_field, len(order)))]
        # This amp's history, and other places an amp of its name and model was
        # in use before (not where one is now: that is a namesake).
        same = [DbAmpIdentity.dbamp_id == aid]
        if a.device_name and a.model:
            gone = datetime.now(timezone.utc) - timedelta(seconds=dbamp.GONE_SECONDS)
            same.append((DbAmpIdentity.device_name == a.device_name)
                        & (DbAmpIdentity.model == a.model) & (DbAmpIdentity.last_seen < gone))
        history = [{
            "here": h.dbamp_id == aid, "amp_name": h.amp_name, "location": h.location, "ip": h.ip,
            "model": h.model, "device_name": h.device_name, "channel_names": h.channel_names,
            "first": format_local(h.first_seen, "%Y-%m-%d %H:%M"),
            "last": format_local(h.last_seen, "%Y-%m-%d %H:%M"),
        } for h in s.scalars(select(DbAmpIdentity).where(or_(*same))
                             .order_by(DbAmpIdentity.last_seen.desc()).limit(50))]
    for m in monitors:
        m["field_label"] = dbamp.field_label(m["dbamp_field"])
    events = next((m for m in monitors if m["dbamp_field"] == "events"), None)
    return render_template("amp_detail.html", amp=data, monitors=monitors, events=events,
                           history=history, link=_link_info(aid),
                           forward_address=logforward.ForwardSettings.load().address)


def _link_info(aid: int) -> dict | None:
    snap = _amps().snapshot(aid)
    if snap is None:
        return None
    return {
        "ready": snap["ready"], "ip": snap["ip"], "last_error": snap["last_error"],
        "connected_since": format_local(snap["connected_at"]) if snap["connected_at"] else None,
        "rtt_ms": round(snap["rtt_ms"], 1) if snap["rtt_ms"] is not None else None,
        "notifications": snap["notifications"], "reconnects": snap["reconnects"],
        "recent": [{"ts": format_local(ts, "%m-%d %H:%M:%S"), "line": line}
                   for ts, line in reversed(snap["recent"])],
    }


@bp.route("/amps/<int:aid>/live.json")
def amp_live(aid: int):
    with session_scope() as s:
        body = _live(_get_amp_or_404(s, aid))
    body["link"] = _link_info(aid)
    return jsonify(body)


# ---------------------------------------------------------------------------
# Add, edit, import, delete
# ---------------------------------------------------------------------------

def _locations(s) -> list[str]:
    found = set(s.scalars(select(Monitor.location).where(Monitor.location.is_not(None)).distinct()))
    found |= set(s.scalars(select(DbAmp.location).where(DbAmp.location.is_not(None)).distinct()))
    return sorted(found, key=str.lower)


def _form_context(s) -> dict:
    return {
        "locations": _locations(s), "all_metrics": dbamp.METRICS, "channels": dbamp.CHANNELS,
        "default_metrics": dbamp.DEFAULT_METRICS, "default_interval": dbamp.DEFAULT_INTERVAL,
        "min_interval": dbamp.MIN_INTERVAL, "max_interval": dbamp.MAX_INTERVAL,
        "default_retention": current_app.config["SPOT"].default_retention_days,
        "forward_address": logforward.ForwardSettings.load().address,
    }


def _shared_fields() -> dict:
    """The settings the amp form and the bulk import have in common."""
    interval_err = (f"The interval to store channel values must be {dbamp.MIN_INTERVAL}–{dbamp.MAX_INTERVAL} seconds.")
    interval = _form_int("interval_seconds", str(dbamp.DEFAULT_INTERVAL), interval_err)
    _check(dbamp.MIN_INTERVAL <= interval <= dbamp.MAX_INTERVAL, interval_err)
    retention_err = "The retention must be 1–36500 days, or empty for the default."
    retention = _form_int("retention_days", None, retention_err)
    _check(retention is None or 1 <= retention <= 36500, retention_err)
    return dict(
        location=_form_str("location")[:120] or None,
        metrics=",".join(dbamp.parse_metrics(request.form.getlist("metrics"))),
        interval_seconds=interval, retention_days=retention,
        warn_preset=bool(request.form.get("warn_preset")),
        enabled=bool(request.form.get("enabled")))


@bp.route("/amps/new", methods=["GET", "POST"])
def amp_new():
    return _save_amp(None) if request.method == "POST" else _amp_form(None)


@bp.route("/amps/<int:aid>/edit", methods=["GET", "POST"])
def amp_edit(aid: int):
    return _save_amp(aid) if request.method == "POST" else _amp_form(aid)


def _amp_form(aid: int | None):
    with session_scope() as s:
        data = None
        if aid is not None:
            a = _get_amp_or_404(s, aid)
            data = _view(a)
            events = next((m for m in a.monitors if m.dbamp_field == "events"), None)
            data["syslog_forward"] = bool(events and events.syslog_forward)
        ctx = _form_context(s)
    return render_template("amp_form.html", amp=data, is_new=aid is None, **ctx)


@_form_view
def _save_amp(aid: int | None):
    name = " ".join(_form_str("name").split())
    host = _form_str("host")
    port = _form_int("port", None, "The port must be 1–65535, or empty.")
    _check(len(name) <= dbamp.MAX_NAME, f"The name must have a maximum of {dbamp.MAX_NAME} characters.")
    _check(dbamp.valid_host(host), "The address must be the IP address or the host name of the amp.")
    _check(port is None or 1 <= port <= 65535, "The port must be 1–65535, or empty.")
    kuma = _form_str("kuma_push_url") or None
    _check(kuma is None or _push_url_ok(kuma), "The Uptime Kuma push URL must be an http(s) URL.")
    fields = dict(_shared_fields(), host=host, port=port, kuma_push_url=kuma,
                  description=_form_str("description") or None)
    with session_scope() as s:
        a = DbAmp() if aid is None else _get_amp_or_404(s, aid)
        clash = _amp_at(s, host, port, aid)
        _check(clash is None, f"“{clash.name}” uses this address." if clash else "")
        before = (None if aid is None else
                  {k: getattr(a, k) for k in ("metrics", "location", "retention_days")})
        old_name = a.name
        a.auto_name = not name
        # Blank: a stand-in until the amp says its name (if it hasn't yet).
        by_itself = not name and aid is not None and bool(a.device_name)
        # An amp still named after its address follows the new address.
        by_address = aid is not None and old_name == a.host[:dbamp.MAX_NAME]
        name = name or (old_name if not by_address else None) or host[:dbamp.MAX_NAME]
        _check(not dbamp.name_taken(s, name, aid),
               f"A different amplifier or its monitors use the name “{name}”.")
        a.name = name
        if aid is not None and fields["enabled"] and not a.enabled:
            a.status = a.status_text = None
        for k, v in fields.items():
            setattr(a, k, v)
        if aid is None:
            s.add(a)
        elif old_name != name:
            dbamp.rename_monitors(a, old_name)
        if by_itself:
            dbamp.adopt_name(s, a)
        dbamp.sync_monitors(a, before, syslog_forward=bool(request.form.get("syslog_forward")))
        s.flush()
        settings, enabled = dbamp.AmpSettings.of(a), a.enabled
        log.info("amplifier %s: %s id=%d host=%s location=%s metrics=%s every %ds",
                 "created" if aid is None else "updated", a.name, a.id, a.host, a.location,
                 a.metrics or "none", a.interval_seconds)
    logforward.reload()         # before the client starts logging events
    _amps().apply(settings, enabled)
    flash("Spot saved the amplifier.", "success")
    return redirect(url_for("web.amp_detail", aid=settings.id))


def _amp_at(s, host: str, port: int | None, aid: int | None = None) -> DbAmp | None:
    """Another amp entry with the same address: two would mean two
    connections to one amplifier. Ports only tell apart when both are set."""
    for a in s.scalars(select(DbAmp).where(DbAmp.id != (aid or 0))):
        if a.host.lower() == host.lower() and (port is None or a.port is None or a.port == port):
            return a
    return None


def _push_url_ok(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return (parts.scheme in ("http", "https") and bool(parts.hostname) and len(url) <= 1000
                and all("!" <= c <= "~" for c in url))
    except ValueError:
        return False


@bp.route("/amps/kuma", methods=["GET", "POST"])
def amp_kuma():
    """One Uptime Kuma monitor for each venue: the address to poll, or a push URL."""
    return _save_kuma() if request.method == "POST" else _kuma_page()


def _kuma_page():
    with session_scope() as s:
        rows = dbamp.amp_rows(s, DbAmp.enabled.is_(True))
        urls = dbamp.venue_push_urls(s)
    states = [dbamp.amp_health(r, _amps().snapshot(r.id)) for r in rows]
    # A venue whose amps are gone stays listed while it has a push URL.
    names = sorted({x["location"] for x in states if x["location"]} | {v for v in urls if v},
                   key=str.lower)
    venues = [{
        "name": v, "push_url": urls.get(v, ""),
        "health": dbamp.group_health([x for x in states if not v or x["location"] == v]),
        "address": url_for("health.amps", location=v or None, _external=True),
    } for v in ["", *names]]
    return render_template("amp_kuma.html", venues=venues,
                           no_venue=sum(not x["location"] for x in states))


@_form_view
def _save_kuma():
    names, given = request.form.getlist("venue"), request.form.getlist("push_url")
    urls = {v.strip()[:120]: u.strip() for v, u in zip(names, given)}
    for v, u in urls.items():
        _check(not u or _push_url_ok(u), f"The push URL of “{v or 'All amplifiers'}” must be an http(s) URL.")
    with session_scope() as s:
        # Venues that came up after this page was opened keep their URL.
        merged = {**dbamp.venue_push_urls(s), **urls}
        dbamp.save_venue_push_urls(s, {v: u for v, u in merged.items() if u})
    log.info("Uptime Kuma push URLs saved for %d venue(s)", sum(bool(u) for u in merged.values()))
    _amps().reload_push()
    flash("Spot saved the Uptime Kuma settings.", "success")
    return redirect(url_for("web.amp_kuma"))


@bp.route("/amps/import", methods=["GET", "POST"])
def amp_import():
    result, text = None, ""
    if request.method == "POST":
        text = request.form.get("addresses") or ""
        try:
            result = _import_amps(text)
        except _FormError as e:
            flash(str(e), "error")
    with session_scope() as s:
        ctx = _form_context(s)
    return render_template("amp_import.html", result=result, text=text, form=request.form,
                           max_import=dbamp.MAX_IMPORT, **ctx)


def _import_amps(text: str) -> dict:
    rows, errors = dbamp.parse_import(text)
    _check(bool(rows) or bool(errors), "Type a minimum of one address.")
    shared = _shared_fields()
    forward = bool(request.form.get("syslog_forward"))
    skipped: list[str] = []
    with session_scope() as s:
        taken = {h.lower(): n for h, n in s.execute(select(DbAmp.host, DbAmp.name))}
    todo = []
    for r in rows:
        if r.host.lower() in taken:
            skipped.append(f"{r.host} — Spot has this address as “{taken[r.host.lower()]}”")
        else:
            todo.append(r)
    found: dict[str, tuple[int, str] | None] = {}
    if request.form.get("only_answering"):
        found = dbamp.probe_many([r.host for r in todo])
        skipped += [f"{r.host} — no response from a d&b amplifier" for r in todo if not found[r.host]]
        todo = [r for r in todo if found[r.host]]

    added, settings = [], []
    for r in todo:
        # One transaction each, so that one bad row can't undo the others.
        try:
            with session_scope() as s:
                name = r.name or r.host[:dbamp.MAX_NAME]
                _check(_amp_at(s, r.host, None) is None, "Spot has this address")
                _check(not dbamp.name_taken(s, name, None), f"the name “{name}” is not available")
                a = DbAmp(**dict(shared, location=r.location or shared["location"]),
                          name=name, host=r.host, auto_name=r.name is None)
                if found.get(r.host):
                    a.found_port = found[r.host][0]
                s.add(a)
                dbamp.sync_monitors(a, syslog_forward=forward)
                s.flush()
                st = dbamp.AmpSettings.of(a)
                row = {"id": a.id, "name": a.name, "host": a.host, "location": a.location,
                       "model": found[r.host][1] if found.get(r.host) else None}
        except _FormError as e:
            skipped.append(f"{r.host} — {e}")
            continue
        except Exception:
            log.exception("amplifier import failed host=%s", r.host)
            skipped.append(f"{r.host} — Spot did not save it (see the log)")
            continue
        added.append(row)
        settings.append(st)
    if added:
        log.info("amplifiers imported: %d (%s)", len(added), ", ".join(x["host"] for x in added)[:500])
        logforward.reload()
        if shared["enabled"]:
            _amps().start_many(settings)
    return {"added": added, "skipped": skipped, "errors": errors}


@bp.route("/amps/<int:aid>/toggle", methods=["POST"])
def amp_toggle(aid: int):
    with session_scope() as s:
        a = _get_amp_or_404(s, aid)
        a.enabled = not a.enabled
        if a.enabled:       # what it was before it was disabled says nothing now
            a.status = a.status_text = None
        settings, enabled = dbamp.AmpSettings.of(a), a.enabled
        log.info("amplifier %s: %s id=%d", "enabled" if enabled else "disabled", a.name, aid)
    _amps().apply(settings, enabled)
    flash(f"{settings.name} is {'enabled' if enabled else 'disabled'}.", "success")
    return redirect(url_for("web.amp_detail", aid=aid))


@bp.route("/amps/<int:aid>/delete", methods=["POST"])
def amp_delete(aid: int):
    _amps().stop(aid)
    with session_scope() as s:
        a = s.get(DbAmp, aid)
        if a:
            log.info("amplifier deleted: %s id=%d (with %d monitor(s))", a.name, aid, len(a.monitors))
            s.delete(a)
    logforward.reload()
    flash("Spot deleted the amplifier. Spot keeps the record of where the amplifier was.", "success")
    return redirect(url_for("web.amp_list"))

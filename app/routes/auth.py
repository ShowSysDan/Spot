"""Sign-in pages and the per-request access check (only when sign-in is on).

Who may reach what is decided here, by endpoint, so the policy is one list
(who is allowed in and who is an administrator: auth.py):

  public      machine endpoints with their own auth (ingest tokens, /api/v1
              API keys), health checks, static files, and the signage pages that players
              show without anyone signing in (wall display, monitor live
              dashboards) plus the read-only data those pages poll
  admin       Setup (logging, units, storage, API keys, webhook test),
              creating / editing / deleting monitors, Modbus devices, Tempest
              stations, amplifiers, fire panels and alert actions, purging or clearing a monitor's data
  operate     every other POST (toggle, acknowledge, shows, poll now...):
              signed in and not read-only
  view        every other page: signed in
"""
from __future__ import annotations

import logging
from urllib.parse import urlsplit

from flask import (Blueprint, jsonify, redirect, render_template, request,
                   session, url_for)

from .. import auth

bp = Blueprint("auth", __name__)
security_log = logging.getLogger("spot.security")

PUBLIC_BLUEPRINTS = {"api", "v1", "health"}
PUBLIC_ENDPOINTS = {
    "static", "auth.login", "auth.logout",
    # Signage: wall / dashboard players can't sign in. They only display data.
    "web.wall", "web.monitor_dashboard",
    # ...and the read-only JSON those pages poll.
    "data.latest_all", "data.recent", "data.latest", "data.log_entries",
}
ADMIN_ENDPOINTS = {
    "web.setup", "web.setup_test_webhook",
    "web.api_keys", "web.api_key_toggle", "web.api_key_delete",
    "web.logging_settings", "web.logging_forward", "web.logging_test", "web.logging_reset",
    "web.units_settings", "web.units_reset", "web.storage",
    "web.monitor_new", "web.monitor_edit", "web.monitor_delete",
    "web.monitor_purge", "web.monitor_clear_data",
    "web.modbus_new", "web.modbus_edit", "web.modbus_delete",
    "web.tempest_new", "web.tempest_edit", "web.tempest_delete",
    "web.amp_new", "web.amp_edit", "web.amp_import", "web.amp_delete", "web.amp_kuma",
    "web.fire_new", "web.fire_edit", "web.fire_delete", "web.fire_backfill",
    "web.alert_action_new", "web.alert_action_edit", "web.alert_action_delete",
}
_SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


def _wants_json() -> bool:
    return (request.blueprint == "data" or request.path.endswith(".json")
            or request.accept_mimetypes.best == "application/json")


def _message(status: int, title: str, message: str):
    if _wants_json():
        return jsonify({"error": message}), status
    return render_template("auth_message.html", title=title, message=message), status


def _safe_next(nxt: str | None) -> str | None:
    if not nxt or not nxt.startswith("/") or nxt.startswith("//") or "\\" in nxt:
        return None
    parts = urlsplit(nxt)
    return None if parts.scheme or parts.netloc else nxt


def _cross_site() -> bool:
    """Login / logout CSRF: refuse a POST another site's page sent."""
    if request.headers.get("Sec-Fetch-Site", "").lower() == "cross-site":
        return True
    source = request.headers.get("Origin") or request.headers.get("Referer")
    return bool(source) and (source == "null" or urlsplit(source).netloc.lower() != request.host.lower())


def _refused(user: dict, reason: str) -> None:
    security_log.warning("access refused user=%s ip=%s %s %s reason=%s", user["username"],
                         request.remote_addr, request.method, request.path, reason)


def check_access():
    """before_request (app-wide) while sign-in is on."""
    ep = request.endpoint
    if ep is None or ep in PUBLIC_ENDPOINTS or request.blueprint in PUBLIC_BLUEPRINTS:
        return None   # unknown URL / wrong method: normal 404 / 405
    problem = getattr(session, "problem", None)
    if problem:
        return _message(503, "Sign-in unavailable", problem)
    try:
        user = auth.current_user()
    except auth.AuthUnavailable as exc:
        return _message(503, "Sign-in unavailable", str(exc))
    if user is None:
        if _wants_json():
            return jsonify({"error": "sign in required"}), 401
        nxt = request.full_path.rstrip("?") if request.method in _SAFE_METHODS else None
        return redirect(url_for("auth.login", next=nxt) if nxt and nxt != "/" else url_for("auth.login"))
    if user["deny"]:
        _refused(user, "no access")
        return _message(403, "No access", user["deny"])
    if ep in ADMIN_ENDPOINTS and not user["is_admin"]:
        _refused(user, "administrators only")
        return _message(403, "Administrators only",
                        "Only Spot administrators can open this page or make this change.")
    if request.method not in _SAFE_METHODS and not user["can_operate"]:
        _refused(user, "read-only account")
        return _message(403, "Read-only account",
                        "Your account is read-only. You can see all data, but you cannot make changes.")
    return None


def inject_user():
    """Template globals: who is signed in (None on public pages for visitors)."""
    try:
        user = auth.current_user()
    except auth.AuthUnavailable:
        user = None
    return {"spot_auth": True, "spot_user": user}


def install(app, schema: str) -> None:
    auth.configure(app, schema)
    app.register_blueprint(bp)
    app.before_request(check_access)
    app.context_processor(inject_user)


@bp.route("/login", methods=["GET", "POST"])
def login():
    nxt = _safe_next(request.values.get("next")) or url_for("web.index")
    error, status, username = None, 200, ""
    if request.method == "POST":
        ip = request.remote_addr or "-"
        if _cross_site():
            security_log.warning("refused cross-site login POST ip=%s", ip)
            return _message(403, "Refused", "Spot does not accept forms from a different site.")
        username = (request.form.get("username") or "").strip()[:150]
        password = request.form.get("password") or ""
        ok, error, status = auth.attempt_login(username, password, ip)
        if ok:
            return redirect(nxt)
    else:
        try:
            user = auth.current_user()
        except auth.AuthUnavailable:
            user = None
        if user and not user["deny"]:
            return redirect(nxt)
    return render_template("login.html", error=error, username=username,
                           next=request.values.get("next") or ""), status


@bp.route("/logout", methods=["GET", "POST"])
def logout():
    if _cross_site():   # another site can't sign people out of every family app
        security_log.warning("refused cross-site logout ip=%s", request.remote_addr)
        return _message(403, "Refused", "Spot does not accept forms from a different site.")
    auth.logout(request.remote_addr or "-")
    return redirect(url_for("auth.login"))

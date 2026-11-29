from __future__ import annotations

import logging
from datetime import datetime
from flask import Blueprint, abort, current_app, jsonify, request

from ..db import session_scope
from ..ingest import MalformedData, ingest_raw, store_reading
from ..models import Monitor
from ..util import parse_iso_ts

bp = Blueprint("api", __name__)
log = logging.getLogger("spot.api")
security_log = logging.getLogger("spot.security")


@bp.before_request
def _allowlist():
    cfg = current_app.config["SPOT"]
    if not cfg.ingest_allow:
        return
    src = request.remote_addr or ""
    if src not in cfg.ingest_allow:
        security_log.warning("rejected ingest from %s (not in SPOT_INGEST_ALLOW) path=%s", src, request.path)
        abort(403)


def _resolve_monitor(token: str) -> tuple[int, str, str | None, str]:
    with session_scope() as s:
        m = s.query(Monitor).filter(
            Monitor.auth_token == token,
            Monitor.enabled.is_(True),
        ).one_or_none()
        if not m:
            abort(404, description="unknown or disabled monitor")
        return m.id, m.name, m.value_regex, m.kind or "numeric"


@bp.route("/ingest/<token>", methods=["POST"])
def ingest(token: str):
    """Ingest a single reading or event for the monitor identified by token."""
    monitor_id, monitor_name, regex, kind = _resolve_monitor(token)

    ts: datetime | None = None
    value: float | None = None
    label: str | None = None
    raw_text: str | None = None
    src = request.remote_addr or "http"

    ctype = (request.content_type or "").lower()
    try:
        if "application/json" in ctype:
            fields = request.get_json(silent=True) or {}
            if not isinstance(fields, dict):
                raise ValueError("JSON body must be an object")
        elif "application/x-www-form-urlencoded" in ctype or request.form:
            # Empty form fields mean "not given", like absent JSON keys.
            fields = {k: v for k, v in request.form.items() if v != ""}
        else:
            fields = None
            raw_text = request.get_data(as_text=True)
        if fields is not None and kind == "log":
            # A log monitor keeps text only: "label" or "message", never a value.
            msg = fields.get("label", fields.get("message"))
            label = str(msg).strip() if msg is not None else None
            if fields.get("ts"):
                ts = parse_iso_ts(str(fields["ts"]))
        elif fields is not None:
            if fields.get("value") is not None:
                value = float(fields["value"])
            if fields.get("label") is not None:
                label = str(fields["label"])
            if fields.get("ts"):
                ts = parse_iso_ts(str(fields["ts"]))
    except (ValueError, TypeError) as e:
        log.warning("malformed ingest monitor=%s err=%s", monitor_name, e)
        return jsonify({"ok": False, "error": "malformed payload"}), 400

    try:
        if raw_text is not None:
            rid = ingest_raw(monitor_id, monitor_name, raw_text, f"http:{src}",
                             regex=regex, kind=kind)
        else:
            if value is None and not label:
                raise MalformedData("must provide value or label")
            rid = store_reading(monitor_id, value, label, ts)
            log.debug("ingest ok monitor=%s src=http:%s id=%s", monitor_name, src, rid)
        return jsonify({"ok": True, "id": rid})
    except MalformedData as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@bp.route("/event/<token>", methods=["POST"])
def event(token: str):
    """Convenience endpoint: post a label-only event marker."""
    monitor_id, monitor_name, _, _ = _resolve_monitor(token)
    ctype = (request.content_type or "").lower()
    if "application/json" in ctype:
        data = request.get_json(silent=True)
        raw = data.get("label") if isinstance(data, dict) else None
    elif request.form.get("label"):
        raw = request.form["label"]
    else:
        raw = request.get_data(as_text=True)
    label = str(raw).strip() if raw is not None else ""
    if not label:
        return jsonify({"ok": False, "error": "label required"}), 400

    try:
        rid = store_reading(monitor_id, None, label)
    except MalformedData as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    log.info("event monitor=%s label=%r id=%s", monitor_name, label[:200], rid)
    return jsonify({"ok": True, "id": rid})

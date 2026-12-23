"""Health checks for monitoring tools such as Uptime Kuma.

    GET /health              Spot itself (web server and database)
    GET /health/amps         every enabled amplifier, or ?location=Venue
    GET /health/amps/<id>    one amplifier

200 means up (OK or a warning such as standby) and 503 means down (offline,
or an amp or channel error), so a plain HTTP(s) check is enough; the JSON
body also carries `"up": true` for JSON-query checks. No sign-in (these tools can't): the answers hold names and states
only, never addresses or settings.
"""
from __future__ import annotations

import logging

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import text

from .. import dbamp
from ..db import session_scope
from ..models import DbAmp

bp = Blueprint("health", __name__)
log = logging.getLogger("spot.api")


def _answer(ok: bool, body: dict):
    resp = jsonify(body)
    resp.status_code = 200 if ok else 503
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.errorhandler(Exception)
def _broken(e: Exception):
    """Whatever stops the check from being made is itself "not healthy"."""
    log.error("health check failed: %s", " ".join(str(e).split())[:300])
    return _answer(False, {"up": False, "status": "FAULT", "message": "Spot cannot connect to its database"})


@bp.route("")
def spot():
    with session_scope() as s:
        s.execute(text("SELECT 1"))
    return _answer(True, {"up": True, "status": "OK", "service": "spot"})


@bp.route("/amps")
def amps():
    where = [DbAmp.enabled.is_(True)]
    location = request.args.get("location", "").strip()
    if location:
        where.append(DbAmp.location == location)
    with session_scope() as s:
        rows = dbamp.amp_rows(s, *where)
    states = [_health(r) for r in rows]
    body = dbamp.group_health(states)
    if not states:
        return jsonify(body), 404
    return _answer(body["up"], {**body, "amps": states})


@bp.route("/amps/<int:amp_id>")
def amp(amp_id: int):
    with session_scope() as s:
        rows = dbamp.amp_rows(s, DbAmp.id == amp_id)
    if not rows:
        return jsonify({"up": False, "status": "UNKNOWN",
                        "message": "There is no amplifier with this ID"}), 404
    state = _health(rows[0])
    return _answer(state["up"], state)


def _health(r: dbamp.AmpRow) -> dict:
    return dbamp.amp_health(r, current_app.config["SPOT_AMPS"].snapshot(r.id))

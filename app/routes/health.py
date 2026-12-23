"""Health checks for monitoring tools such as Uptime Kuma.

    GET /health              Spot itself (web server and database)
    GET /health/amps         every enabled amplifier, or ?location=Venue
    GET /health/amps/<id>    one amplifier

200 means healthy and 503 means not, so a plain HTTP(s) check is enough;
the JSON body also carries `"status": "OK"` for keyword and JSON-query
checks. No sign-in (these tools can't): the answers hold names and states
only, never addresses or settings.
"""
from __future__ import annotations

import logging

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import select, text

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
    return _answer(False, {"status": "FAULT", "message": "Spot cannot connect to its database"})


@bp.route("")
def spot():
    with session_scope() as s:
        s.execute(text("SELECT 1"))
    return _answer(True, {"status": "OK", "service": "spot"})


# While Spot connects (after a restart, or an amp's settings changed) the last
# known status stands in, so that Spot's own restarts don't look like failures.
STARTING_GRACE = 120


def _public_name(amp_id: int, name: str, host: str) -> str:
    """An amp's name without its address: Spot adds it to tell same-named
    amps apart, and uses it alone until an unnamed amp has answered."""
    name = name.replace(f"({host[:17]})", f"#{amp_id}")
    return f"Amplifier #{amp_id}" if host.lower() in name.lower() else name


def _state(amp_id: int, name: str, host: str, location: str | None, enabled: bool,
           last_status: str | None, last_text: str | None) -> dict:
    snap = current_app.config["SPOT_AMPS"].snapshot(amp_id)
    state, message = dbamp.current_state(enabled, snap)
    if state == "starting" and last_status and (snap is None or snap["age"] < STARTING_GRACE):
        state, message = last_status, last_text or ""
    if state == "offline":
        message = "No connection to the amplifier"     # the full text has its address
    return {"id": amp_id, "name": _public_name(amp_id, name, host), "location": location,
            "status": state.upper(), "message": message}


def _rows(*where):
    with session_scope() as s:
        return s.execute(select(DbAmp.id, DbAmp.name, DbAmp.host, DbAmp.location, DbAmp.enabled,
                                DbAmp.status, DbAmp.status_text)
                         .where(*where).order_by(DbAmp.name)).all()


@bp.route("/amps")
def amps():
    where = [DbAmp.enabled.is_(True)]
    location = request.args.get("location", "").strip()
    if location:
        where.append(DbAmp.location == location)
    states = [_state(*r) for r in _rows(*where)]
    if not states:
        # A misspelt venue must not look healthy.
        body = jsonify({"status": "UNKNOWN", "message": "There are no enabled amplifiers here"})
        return body, 404
    # One just added, and not heard from yet, isn't a problem of its venue.
    bad = [x for x in states if x["status"] not in ("OK", "STARTING")]
    ok = sum(x["status"] == "OK" for x in states)
    message = (f"{ok} of {len(states)} amplifiers OK" if not bad else
               f"{len(bad)} of {len(states)} not OK: "
               + "; ".join(f"{x['name']} {x['status']}" for x in bad[:20]))
    return _answer(not bad, {"status": "PROBLEM" if bad else "OK", "message": message,
                             "total": len(states), "problems": len(bad), "amps": states})


@bp.route("/amps/<int:amp_id>")
def amp(amp_id: int):
    rows = _rows(DbAmp.id == amp_id)
    if not rows:
        return jsonify({"status": "UNKNOWN", "message": "There is no amplifier with this ID"}), 404
    state = _state(*rows[0])
    return _answer(state["status"] == "OK", state)

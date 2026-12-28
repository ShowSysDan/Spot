"""Family sign-in, shared with 321Theater, QSYSRadio, Leash and the other apps.

Off unless SPOT_AUTH_DB_SCHEMA is set (normally `shared`). When on, the
`session` cookie holds only a random id; the session itself is a row in
"<schema>".app_sessions, so signing in to any family app on the same host
signs you in here, and signing out here signs you out of all of them.

Spot only READS "<schema>".users (321Theater owns it) and reads/writes rows
of "<schema>".app_sessions. It never creates or alters anything in that
schema. If the tables are missing or not granted, sign-in answers 503 and
the log names the missing GRANT.

A session may have been made by a sister app, so Spot never trusts its
flags: it re-reads the user and keeps its own verdict under the session key
'spot', refreshed every 5 minutes.

  sign in   is_app_user OR is_app_admin OR role 'admin' (no pending password change)
  view      everyone allowed in
  operate   allowed in and not is_readonly   (every POST)
  admin     is_app_admin OR role 'admin'     (Setup, API keys, monitor and device config)

That is the old rule. With SPOT_APP_ACCESS_ENFORCE=1, 321Theater's answer for
Spot ("<schema>".app_access_check, see app_access.py) replaces it for "sign in"
and "admin", at sign-in and on each request; is_readonly still applies. With 0
(the default) the old rule decides and the log says who would be refused.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from flask import g, session
from flask.sessions import SessionInterface, SessionMixin
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.datastructures import CallbackDict
from werkzeug.security import check_password_hash

from .app_access import AccessUnavailable, AppAccess, parse_enforce
from .db import get_engine
from .version import __version__

# Sign-in events go to the Security category, which reaches syslog (Setup → Logging).
log = logging.getLogger("spot.security")

_SID_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
_DOMAIN_RE = re.compile(r"^\.?[A-Za-z0-9.-]{1,253}$")
# Same work as a real check, so unknown user names take as long as wrong passwords.
_DUMMY_HASH = "scrypt:32768:8:1$dummy$" + "0" * 64
SESSION_LIFETIME = timedelta(hours=12)
RECHECK_S = 300
LOGIN_LIMIT, LOGIN_WINDOW_S = 15, 60
VERDICT_KEY = "spot"
APP_KEY = "spot"           # Spot's id in 321Theater. Permanent: a new key is a new app with no users
APP_DESCRIPTION = ("Receives readings and events from audio processors, sensors and other equipment, "
                   "and stores, graphs and exports them.")
# Paths that never need a session: no database lookup at all.
NO_SESSION_PATHS = ("/static/", "/api/")
_USER_COLS = ("id, username, password_hash, display_name, role, must_change_password, "
              "is_readonly, is_app_user, is_app_admin")
# What the app's database role needs in the shared schema.
_SHARED_NEEDS = {"users": ("SELECT",), "app_sessions": ("SELECT", "INSERT", "UPDATE", "DELETE")}

SIGNIN_UNAVAILABLE = ("Sign-in is not available, because Spot cannot use the shared user tables. "
                      "Tell an administrator to look at the server log.")
DB_UNAVAILABLE = "Sign-in is not available, because Spot cannot connect to the database. Try again after a short time."

_schema: str = ""          # set by configure(); "" = sign-in off
gate: AppAccess | None = None   # 321Theater's answer; set by configure()


class AuthUnavailable(RuntimeError):
    """The shared tables can't be used (database down, missing, not granted)."""


def enabled() -> bool:
    return bool(_schema)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)   # app_sessions stores naive UTC


def _q(sql: str) -> str:
    """Schema-qualify: {s} becomes the quoted shared schema (validated)."""
    return sql.replace("{s}", f'"{_schema}"')


class _Conn:
    """A short transaction on its own pooled connection, separate from the
    request's session_scope(). Database errors become AuthUnavailable."""

    def __enter__(self):
        try:
            self.conn = get_engine().connect()
            self.tx = self.conn.begin()
            self.conn.exec_driver_sql("SET LOCAL statement_timeout = 5000")
        except SQLAlchemyError as exc:
            self._close()
            raise _unavailable(exc) from None
        return self.conn

    def __exit__(self, et, ev, tb):
        try:
            if et is None:
                self.tx.commit()
            else:
                self.tx.rollback()
        except SQLAlchemyError:
            pass
        finally:
            self._close()
        if isinstance(ev, SQLAlchemyError):
            raise _unavailable(ev) from None
        return False

    def _close(self):
        conn = getattr(self, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except SQLAlchemyError:
                pass


def _unavailable(exc: Exception) -> AuthUnavailable:
    orig = getattr(exc, "orig", None)
    pgcode = getattr(orig, "pgcode", None)
    first = (str(orig or exc).strip().splitlines() or ["?"])[0]
    if pgcode in ("42P01", "42501", "3F000"):   # undefined table, insufficient privilege, no schema
        log.error("sign-in unavailable: %s", first)
        _shared_check["at"] = -1e9                # re-check (and log the GRANT) on the next sign-in
        return AuthUnavailable(SIGNIN_UNAVAILABLE)
    log.error("sign-in unavailable: database error: %s", first)
    return AuthUnavailable(DB_UNAVAILABLE)


_shared_check = {"at": -1e9, "problems": []}


def shared_problems() -> list[str]:
    """What is missing in the shared schema for sign-in, as readable lines with
    the GRANT to run (re-checked at most once a minute). Never changes anything."""
    if time.monotonic() - _shared_check["at"] <= 60:
        return _shared_check["problems"]
    problems: list[str] = []
    with _Conn() as c:
        role = c.execute(text("SELECT current_user")).scalar_one()
        if not c.execute(text("SELECT 1 FROM pg_namespace WHERE nspname = :s"), {"s": _schema}).first():
            problems.append(f'schema "{_schema}" does not exist (321Theater creates it; '
                            f'check SPOT_AUTH_DB_SCHEMA)')
        elif not c.execute(text("SELECT has_schema_privilege(:r, :s, 'USAGE')"),
                           {"r": role, "s": _schema}).scalar_one():
            problems.append(f'GRANT USAGE ON SCHEMA "{_schema}" TO "{role}";')
        else:
            for table, privs in _SHARED_NEEDS.items():
                name = f'"{_schema}".{table}'
                if c.execute(text("SELECT to_regclass(:n)"), {"n": name}).scalar_one() is None:
                    problems.append(f"{name} does not exist (321Theater creates it on start)")
                    continue
                missing = [p for p in privs if not c.execute(
                    text("SELECT has_table_privilege(:r, :n, :p)"), {"r": role, "n": name, "p": p}).scalar_one()]
                if missing:
                    problems.append(f'GRANT {", ".join(missing)} ON {name} TO "{role}";')
    if problems:
        log.error("sign-in will not work: %s", "; ".join(problems))
    _shared_check.update(at=time.monotonic(), problems=problems)
    return problems


def _env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


def _access_connection():
    """A pooled connection for app_access.py; its close() gives it back to the pool."""
    conn = get_engine().raw_connection()
    try:
        conn.cursor().execute("SET LOCAL statement_timeout = 5000")
    except Exception:
        conn.close()
        raise
    return conn


def _access_event(event: str, **fields) -> None:
    """app_access.py's events, as lines in the Security category."""
    if event == "access_mode":
        level = logging.INFO
    elif event in ("access_unavailable", "access_not_registered") and gate is not None and gate.enforce:
        level = logging.ERROR
    else:
        level = logging.WARNING
    log.log(level, "%s %s", event, " ".join(
        f"{k}={_printable(str(v)) if k == 'user' else v}" for k, v in fields.items()))


def configure(app, schema: str) -> None:
    """Turn sign-in on: cookie settings, the database-backed session, and
    Spot's row in 321Theater's list of apps."""
    global _schema, gate
    _schema = schema
    domain = os.getenv("SESSION_COOKIE_DOMAIN", "").strip() or None
    if domain and not _DOMAIN_RE.match(domain):
        raise ValueError("SESSION_COOKIE_DOMAIN must be a host name such as .example.org")
    app.config.update(
        SESSION_COOKIE_NAME="session", SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_PATH="/", PERMANENT_SESSION_LIFETIME=SESSION_LIFETIME,
        SESSION_COOKIE_SECURE=_env_flag("SESSION_COOKIE_SECURE"), SESSION_COOKIE_DOMAIN=domain)
    # Replaces Flask's signed cookie, so Spot never writes a competing `session`.
    app.session_interface = DBSessionInterface()
    try:
        shared_problems()        # log a missing GRANT at start-up, not only at the first sign-in
    except AuthUnavailable:
        pass
    log.info('sign-in on: users and sessions in schema "%s"', schema)
    cfg = app.config["SPOT"]
    enforce, problem = parse_enforce(cfg.app_access_enforce)
    if problem:
        log.warning("SPOT_%s", problem)
    gate = AppAccess(_access_connection, APP_KEY, "Spot", APP_DESCRIPTION, url=cfg.public_url,
                     version=__version__, shared_schema=schema, enforce=enforce, notify=_access_event)
    gate.start()


# ── Server-side sessions in "<schema>".app_sessions ──────────────────────────

class DBSession(CallbackDict, SessionMixin):
    def __init__(self, initial=None, sid=None, new=False, skip=False, problem=None):
        def _on_update(s):
            s.modified = True
        CallbackDict.__init__(self, initial, _on_update)
        self.sid, self.new, self.modified = sid, new, False
        self.skip = skip          # nothing is read or written (static, machine APIs, DB down)
        self.problem = problem    # why the session couldn't be read: protected pages answer 503


class DBSessionInterface(SessionInterface):
    def open_session(self, app, request):
        if request.path.startswith(NO_SESSION_PATHS):
            return DBSession(skip=True)
        sid = request.cookies.get(app.config["SESSION_COOKIE_NAME"])
        if not sid or not _SID_RE.match(sid):
            return DBSession(sid=secrets.token_urlsafe(32), new=True)
        try:
            with _Conn() as c:
                row = c.execute(text(_q("SELECT data, expires_at FROM {s}.app_sessions WHERE sid = :sid")),
                                {"sid": sid}).first()
                if row is not None and row.expires_at < utcnow():
                    c.execute(text(_q("DELETE FROM {s}.app_sessions WHERE sid = :sid")), {"sid": sid})
                    row = None
        except AuthUnavailable as exc:
            return DBSession(skip=True, problem=str(exc))
        if row is None:     # never adopt an unknown client-supplied sid (session fixation)
            return DBSession(sid=secrets.token_urlsafe(32), new=True)
        try:
            data = json.loads(row.data or "{}")
        except ValueError:
            data = {}
        return DBSession(data if isinstance(data, dict) else {}, sid=sid)

    def save_session(self, app, sess, response):
        if sess is None or getattr(sess, "skip", True):
            return
        name = app.config["SESSION_COOKIE_NAME"]
        domain, path = self.get_cookie_domain(app), self.get_cookie_path(app)
        try:
            if not sess:
                if sess.modified:     # cleared (sign out, account gone): drop the shared row + cookie
                    with _Conn() as c:
                        c.execute(text(_q("DELETE FROM {s}.app_sessions WHERE sid = :sid")), {"sid": sess.sid})
                    response.delete_cookie(name, domain=domain, path=path)
                return
            if not sess.modified and not sess.new:
                return
            now = utcnow()
            expires = now + SESSION_LIFETIME
            with _Conn() as c:
                c.execute(text(_q(
                    "INSERT INTO {s}.app_sessions (sid, user_id, data, created_at, last_seen, expires_at) "
                    "VALUES (:sid, :uid, :data, :now, :now, :exp) "
                    "ON CONFLICT (sid) DO UPDATE SET user_id = EXCLUDED.user_id, data = EXCLUDED.data, "
                    "last_seen = EXCLUDED.last_seen, expires_at = EXCLUDED.expires_at")),
                    {"sid": sess.sid, "uid": sess.get("user_id"),
                     "data": json.dumps(dict(sess), default=str), "now": now, "exp": expires})
        except AuthUnavailable:
            log.error("session not saved: shared session table unavailable")
            return
        response.set_cookie(name, sess.sid, expires=expires.replace(tzinfo=timezone.utc),
                            httponly=self.get_cookie_httponly(app), domain=domain, path=path,
                            secure=self.get_cookie_secure(app), samesite=self.get_cookie_samesite(app))


# ── Users and Spot's own verdict ─────────────────────────────────────────────

def _get_user(column: str, value) -> dict | None:
    assert column in ("id", "username")
    with _Conn() as c:
        row = c.execute(text(_q(f"SELECT {_USER_COLS} FROM {{s}}.users WHERE {column} = :v LIMIT 1")),
                        {"v": value}).mappings().first()
    return dict(row) if row else None


NO_ACCESS = "Your account does not have access to Spot. Tell an administrator to enable it."
CHANGE_PASSWORD = "You must change your password in 321Theater before you use Spot."


def _verdict(u: dict) -> dict:
    """The old rule (see the top of this file)."""
    allowed = bool(u.get("is_app_user") or u.get("is_app_admin") or u.get("role") == "admin")
    deny = None
    if not allowed:
        deny = NO_ACCESS
    elif u.get("must_change_password"):
        deny = CHANGE_PASSWORD
    return {"uid": u["id"], "at": time.time(), "deny": deny,
            "name": u.get("display_name") or u["username"],
            "operate": allowed and not u.get("is_readonly"), "readonly": bool(u.get("is_readonly")),
            "admin": bool(u.get("is_app_admin") or u.get("role") == "admin")}


def _decide(uid: int, username, verdict: dict, fresh: bool = False) -> tuple[str | None, bool, bool]:
    """(why refused or None, administrator?, may operate?): 321Theater's answer in enforce mode,
    else the old rule's verdict. Raises AuthUnavailable without an answer."""
    if gate.enforce or not verdict["deny"]:
        try:
            answer = gate.decide(uid, username or "", old_admin=verdict["admin"], fresh=fresh)
        except AccessUnavailable:
            raise AuthUnavailable(SIGNIN_UNAVAILABLE) from None
        if answer is not None:
            deny = CHANGE_PASSWORD if answer.reason == "must_change_password" else NO_ACCESS
            return (None if answer.allowed else deny), answer.is_admin, not verdict["readonly"]
    return verdict["deny"], bool(verdict["admin"]), bool(verdict["operate"])


def current_user() -> dict | None:
    """The signed-in user with Spot's permissions, or None. Cached per request.
    Raises AuthUnavailable when the user has to be re-read and can't be."""
    if "spot_user" in g:
        return g.spot_user
    user = None
    if not getattr(session, "skip", False) and "user_id" in session:
        v = session.get(VERDICT_KEY)
        if (not isinstance(v, dict) or v.get("uid") != session["user_id"]
                or not isinstance(v.get("at"), (int, float)) or time.time() - v["at"] > RECHECK_S
                or (gate.enforce and "readonly" not in v)):   # kept by a version before 1.20.0
            u = _get_user("id", session["user_id"])
            if u is None:               # account deleted: the shared session is void everywhere
                log.info("session of deleted user id=%s cleared", session.get("user_id"))
                session.clear()
            else:
                v = session[VERDICT_KEY] = _verdict(u)
        if "user_id" in session:
            g.spot_user = None          # no answer: the 503 page must not ask again
            deny, is_admin, can_operate = _decide(v["uid"], session.get("username"), v)
            user = {"user_id": session["user_id"], "username": session.get("username"),
                    "display_name": v["name"], "deny": deny,
                    "can_operate": can_operate, "is_admin": is_admin}
    g.spot_user = user
    return user


_attempts: dict[str, list[float]] = {}
_attempts_lock = threading.Lock()


def _printable(value: str) -> str:
    """A user-typed name, safe for one log line."""
    return "".join(ch if ch.isprintable() else "?" for ch in value[:100])


def _rate_limited(ip: str) -> bool:
    t = time.monotonic()
    with _attempts_lock:
        if len(_attempts) > 5000:
            _attempts.clear()
        recent = [x for x in _attempts.get(ip, []) if t - x < LOGIN_WINDOW_S] + [t]
        _attempts[ip] = recent
        return len(recent) > LOGIN_LIMIT


def attempt_login(username: str, password: str, ip: str) -> tuple[bool, str, int]:
    """(ok, message, http status). On success the session holds the user."""
    if _rate_limited(ip):
        log.warning("login rate-limited ip=%s", ip)
        return False, "There were too many tries to sign in. Wait one minute and try again.", 429
    if getattr(session, "problem", None):
        return False, session.problem, 503
    try:
        if shared_problems():
            return False, SIGNIN_UNAVAILABLE, 503
        user = _get_user("username", username)
    except AuthUnavailable as exc:
        return False, str(exc), 503
    ok = check_password_hash(user["password_hash"] if user else _DUMMY_HASH, password) and user is not None
    if not ok:
        log.warning("login failed user=%s ip=%s", _printable(username), ip)
        return False, "The username or the password is not correct.", 200
    verdict = _verdict(user)
    try:
        deny, _, _ = _decide(user["id"], user["username"], verdict, fresh=True)
    except AuthUnavailable as exc:
        return False, str(exc), 503
    if deny:
        log.warning("login refused user=%s ip=%s reason=%s", user["username"], ip, deny)
        return False, deny, 403 if gate.enforce else 200
    session.clear()                             # session fixation: fresh sid on every sign-in
    session.sid, session.new = secrets.token_urlsafe(32), True
    session.update(user_id=user["id"], username=user["username"], display_name=verdict["name"],
                   user_role=user["role"], role=user["role"],     # the family reads either key
                   is_readonly=bool(user.get("is_readonly")), is_app_user=bool(user.get("is_app_user")),
                   is_app_admin=bool(user.get("is_app_admin")), _role_checked_at=utcnow().timestamp())
    session[VERDICT_KEY] = verdict
    session.permanent = True
    g.pop("spot_user", None)
    log.info("login ok user=%s ip=%s", user["username"], ip)
    return True, "", 200


def logout(ip: str) -> None:
    if getattr(session, "skip", False):
        return
    if "user_id" in session:
        log.info("logout user=%s ip=%s", session.get("username"), ip)
    session.clear()
    session.modified = True          # deletes the shared row and the cookie
    g.pop("spot_user", None)

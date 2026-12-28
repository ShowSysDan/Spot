"""Add settings introduced by an update to an existing .env, so that an
update stays `git pull` + restart.

Append-only: a key already in the file (even blank) or already set in the
process environment is left alone; existing lines are never changed; the
file keeps its owner and permissions (it is opened for appending, never
rewritten). Runs before .env is loaded, so the new value applies at once.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"

# (key, value, comment lines). Append new settings here; never remove one.
NEW_KEYS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("SPOT_AUTH_DB_SCHEMA", "shared", (
        "Added by Spot 1.17.0: family sign-in (same accounts as 321Theater).",
        "Schema holding the shared users / app_sessions tables in this database.",
        "Blank = no sign-in (the web UI is open to anyone who can reach it).",
    )),
    ("SPOT_APP_ACCESS_ENFORCE", "0", (
        "Added by Spot 1.20.0: who can open Spot is selected in 321Theater (3.110.0 or",
        "later), Settings -> Connected Apps. 0 = the old rule decides and the log shows",
        "who 321Theater would refuse. 1 = 321Theater decides. Select the users first.",
    )),
)

# What happened, for create_app to log once logging is set up.
added: list[str] = []
problems: list[str] = []


def _present(content: str, key: str) -> bool:
    return re.search(rf"^\s*(export\s+)?{re.escape(key)}\s*=", content, re.MULTILINE) is not None


def add_missing_keys(path: Path = ENV_PATH) -> list[str]:
    """Append NEW_KEYS missing from `path`. Returns the keys added."""
    if not path.is_file():
        return []          # no .env (development, or everything set by the environment)
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        problems.append(f"could not read {path}: {exc}")
        return []
    missing = [(k, v, c) for k, v, c in NEW_KEYS if not _present(content, k) and k not in os.environ]
    if not missing:
        return []
    lines = ["" if content.endswith("\n") or not content else "\n"]
    for key, value, comments in missing:
        lines.append("\n" + "".join(f"# {c}\n" for c in comments) + f"{key}={value}\n")
    try:
        with path.open("a", encoding="utf-8") as fh:
            fh.write("".join(lines))
    except OSError as exc:
        problems.append(f"could not add {', '.join(k for k, _, _ in missing)} to {path}: {exc}")
        return []
    keys = [k for k, _, _ in missing]
    added.extend(keys)
    return keys

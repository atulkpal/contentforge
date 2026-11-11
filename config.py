"""Local configuration in ``data/config.json`` (Git-ignored).

    {
      "spreadsheet_id": "<the ID from your Google Sheet's URL>",
      "bridge_token": "<generated: paste into the Chrome extension>"
    }

Every value is read at call time, so a change saved from Settings takes
effect in the UI and the running worker without a restart. The file is
re-read only when its modification time changes.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_FILE = Path(os.environ.get("CONTENTFORGE_CONFIG") or ROOT / "data" / "config.json")
SPREADSHEET_ID_RE = re.compile(r"[A-Za-z0-9_-]{25,100}")
_URL_RE = re.compile(r"/spreadsheets/d/([A-Za-z0-9_-]+)")
_lock = threading.Lock()
_cache: dict = {"stamp": None, "values": {}}


def _stamp():
    try:
        st = CONFIG_FILE.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def load() -> dict:
    """The whole config; ``{}`` when the file is missing or unreadable."""
    stamp = _stamp()
    with _lock:
        if stamp != _cache["stamp"]:
            try:
                values = json.loads(CONFIG_FILE.read_text(encoding="utf-8")) if stamp else {}
            except (OSError, ValueError):
                values = {}
            _cache.update(stamp=stamp, values=values if isinstance(values, dict) else {})
        return dict(_cache["values"])


def save(**updates) -> dict:
    """Merge ``updates`` into the file atomically and return the new config."""
    with _lock:
        current = {}
        try:
            current = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        if not isinstance(current, dict):
            current = {}
        current.update({k: v for k, v in updates.items() if v is not None})
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_FILE.with_name(f"{CONFIG_FILE.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(current, indent=2), encoding="utf-8")
        os.replace(tmp, CONFIG_FILE)
        _cache["stamp"] = None
    return load()


# -- spreadsheet ---------------------------------------------------------------

def parse_spreadsheet_id(value) -> str:
    """Accept an ID or a full Google Sheets URL; return the ID or ``""``."""
    text = str(value or "").strip()
    match = _URL_RE.search(text)
    if match:
        text = match.group(1)
    return text if SPREADSHEET_ID_RE.fullmatch(text) else ""


def spreadsheet_id() -> str:
    env = os.environ.get("CONTENTFORGE_SPREADSHEET_ID", "").strip()
    if env:
        return env
    return str(load().get("spreadsheet_id") or "").strip()


# -- Chrome extension bridge --------------------------------------------------------

def bridge_token(create=True) -> str:
    """The shared secret the Chrome extension must send; generated on first use."""
    token = str(load().get("bridge_token") or "").strip()
    if not token and create:
        token = secrets.token_urlsafe(24)
        save(bridge_token=token)
    return token


def regenerate_bridge_token() -> str:
    token = secrets.token_urlsafe(24)
    save(bridge_token=token)
    return token

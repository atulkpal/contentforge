"""Local hand-off files between the UI and the worker.

The UI never calls Google (plan Task 19). When it needs something from the
Sheet it leaves a small request here; the worker, which owns every Sheets call,
picks it up on its next pass and leaves its answers here for the UI to read.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from core.osutil import write_json_atomic

DATA = Path(__file__).resolve().parent.parent / "data"
FULL_SYNC_REQUEST = DATA / "catalogue_sync_request.json"


def _read(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(path, payload) -> None:
    write_json_atomic(path, payload, fsync=False)


# -- full catalogue sync ------------------------------------------------------

def request_full_sync(reason="") -> None:
    """Ask the worker to mirror the whole catalogue (after a delete, an import…)."""
    _write(FULL_SYNC_REQUEST, {"requested_at": time.time(), "reason": str(reason)})


def full_sync_requested():
    """The pending request, or ``None``."""
    payload = _read(FULL_SYNC_REQUEST, None)
    return payload if isinstance(payload, dict) else None


def clear_full_sync(handled_at) -> None:
    """Remove the request unless a newer one arrived while the sync ran."""
    current = full_sync_requested()
    if current is None:
        return
    if float(current.get("requested_at") or 0) <= float(handled_at):
        try:
            FULL_SYNC_REQUEST.unlink()
        except FileNotFoundError:
            pass

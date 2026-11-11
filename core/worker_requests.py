"""Local hand-off files between the UI and the worker.

The UI never calls Google (plan Task 19). When it needs something from the
Sheet it leaves a small request here; the worker, which owns every Sheets call,
picks it up on its next pass and leaves its answers here for the UI to read.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
FULL_SYNC_REQUEST = DATA / "catalogue_sync_request.json"
DELETE_REQUESTS = DATA / "sheet_delete_requests.json"
DELETE_DECISIONS = DATA / "sheet_delete_decisions.json"


def _read(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(path, payload) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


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


# -- Sheet deletion requests ------------------------------------------------------

def save_delete_requests(requests) -> None:
    """Worker side: the DELETE REQUESTED rows it last read from ALL CONTENT."""
    _write(DELETE_REQUESTS, {"checked_at": time.time(), "requests": list(requests)})


def delete_requests() -> dict:
    """UI side: ``{"checked_at": epoch|None, "requests": [...]}``, minus decided ones."""
    payload = _read(DELETE_REQUESTS, {})
    decided = {str(d.get("content_id")) for d in pending_decisions()}
    requests = [r for r in payload.get("requests") or [] if str(r.get("content_id")) not in decided]
    return {"checked_at": payload.get("checked_at"), "requests": requests}


def decide_delete(content_id, outcome) -> None:
    """UI side: queue the Sheet Action text the worker should write for this row."""
    decisions = [d for d in pending_decisions() if str(d.get("content_id")) != str(content_id)]
    decisions.append({"content_id": str(content_id), "outcome": str(outcome), "decided_at": time.time()})
    _write(DELETE_DECISIONS, decisions)


def pending_decisions() -> list[dict]:
    payload = _read(DELETE_DECISIONS, [])
    return payload if isinstance(payload, list) else []


def finish_decisions(content_ids) -> None:
    """Worker side: drop decisions it has written to the Sheet."""
    done = {str(value) for value in content_ids}
    remaining = [d for d in pending_decisions() if str(d.get("content_id")) not in done]
    if remaining:
        _write(DELETE_DECISIONS, remaining)
    else:
        try:
            DELETE_DECISIONS.unlink()
        except FileNotFoundError:
            pass

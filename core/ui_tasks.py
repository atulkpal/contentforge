"""What the UI may do with acquisition work: queue it and watch it.

The worker runs every discovery and download, so closing the browser never
interrupts one. Everything here reads or writes SQLite only; no Google call.
"""
from __future__ import annotations

import task_store
from database import get_assets
from sheets_sync import _content_id, _metadata

UI_SOURCE = "ContentForge UI"
ACTIVE = ("RECEIVED", "QUEUED", "RUNNING", "STALLED")


def content_ids_for(asset_ids) -> list[str]:
    """Content IDs for catalogue rows, in the form the worker selects by."""
    wanted = {int(value) for value in asset_ids}
    return [
        str(_content_id(asset, _metadata(asset)))
        for asset in get_assets()
        if int(asset["id"]) in wanted
    ]


def _enqueue(command, source, *, content_ids="", batch_size=None) -> str:
    task_id = task_store.new_task_id()
    task_store.create_task(
        task_id, source, command, content_ids=content_ids,
        batch_size=batch_size, sheet_row=None,
    )
    task_store.enqueue(task_id)
    return task_id


def enqueue_download(asset_ids) -> str | None:
    ids = content_ids_for(asset_ids)
    if not ids:
        return None
    return _enqueue("DOWNLOAD", f"{UI_SOURCE}: download {len(ids)} item(s)", content_ids=", ".join(ids))


def enqueue_retry(asset_ids) -> str | None:
    ids = content_ids_for(asset_ids)
    if not ids:
        return None
    return _enqueue("RETRY", f"{UI_SOURCE}: retry {len(ids)} failed item(s)", content_ids=", ".join(ids))


def enqueue_discover(url, limit=500) -> str:
    """``limit`` is the maximum number of items to catalogue for this source."""
    return _enqueue("DISCOVER", str(url).strip(), batch_size=int(limit))


def recent_tasks(limit=15) -> list[dict]:
    """Newest first: what the UI shows in its task list."""
    return task_store.recent(limit)


def active_count() -> int:
    return len(task_store.list_tasks(list(ACTIVE), limit=10000))

"""Tasks 18-19: the UI queues work and leaves Sheet requests; the worker acts.

The UI must never run a download or call Google. These tests drive the same
functions the pages call and check what lands in the queue and on the Sheet.
"""
from __future__ import annotations

import pytest

import sheets_sync
import task_store
from core import acquisition, ui_tasks, worker_requests
from test_worker_execution import Env, fake_downloads


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name, value in (
        ("FULL_SYNC_REQUEST", tmp_path / "sync.json"),
        ("DELETE_REQUESTS", tmp_path / "deletes.json"),
        ("DELETE_DECISIONS", tmp_path / "decisions.json"),
    ):
        monkeypatch.setattr(worker_requests, name, value)
    return Env(tmp_path, monkeypatch)


def remote_worker(env, monkeypatch, **overrides):
    monkeypatch.setattr("sheet_tasks.reconcile", lambda dry_run=False: {})
    monkeypatch.setattr(sheets_sync, "set_control_status", lambda *a, **k: None)
    w = env.worker(remote_enabled=True, **overrides)
    monkeypatch.setattr(w, "control", lambda: "RUN")
    return w


# -- Task 18: the UI queues, the worker downloads --------------------------------


def test_a_ui_download_becomes_a_task_the_worker_completes(env, monkeypatch):
    first, second = env.asset("V1"), env.asset("V2")
    env.asset("V3")  # not selected
    calls = fake_downloads(monkeypatch)

    task_id = ui_tasks.enqueue_download([first["id"], second["id"]])

    task = task_store.get_task(task_id)
    assert task["command"] == "DOWNLOAD" and task["sheet_row"] is None
    assert task["status"] == "QUEUED"
    env.worker().tick()
    assert sorted(calls) == ["V1", "V2"]
    done = task_store.get_task(task_id)
    assert done["status"] == "DONE"
    assert "Downloaded 2/2" in done["result"]


def test_a_ui_task_never_touches_the_sheet(env, monkeypatch):
    env.asset("V1")
    fake_downloads(monkeypatch)
    writes = []
    monkeypatch.setattr("sheet_tasks.write_status", lambda *a, **k: writes.append(a))

    task_id = ui_tasks.enqueue_download([env_asset_id("V1")])
    env.worker().tick()

    assert writes == []
    assert task_store.get_task(task_id)["status"] == "DONE"


def env_asset_id(extractor_id):
    from database import get_assets
    return next(a["id"] for a in get_assets() if a["extractor_id"] == extractor_id)


def test_a_ui_retry_requeues_only_the_failed_items(env, monkeypatch):
    env.asset("OK", status="Downloaded")
    bad = env.asset("BAD", status="Failed")
    calls = fake_downloads(monkeypatch)

    ui_tasks.enqueue_retry([bad["id"]])
    env.worker().tick()

    assert calls == ["BAD"]


def test_a_ui_discovery_uses_its_own_limit(env, monkeypatch):
    seen = []

    def discover(source, limit=500):
        seen.append(limit)
        return [{"platform": "YouTube", "creator": "Chan", "title": "One",
                 "source_url": source, "extractor_id": "D1"}]

    monkeypatch.setattr(acquisition, "discover_source", discover)
    task_id = ui_tasks.enqueue_discover("https://www.youtube.com/@chan/shorts", 25)
    env.worker().tick()

    assert seen == [25]
    assert task_store.get_task(task_id)["status"] == "DONE"


def test_recent_tasks_are_newest_first(env):
    first = ui_tasks.enqueue_discover("https://example.com/1", 5)
    second = ui_tasks.enqueue_discover("https://example.com/2", 5)
    ids = [t["task_id"] for t in ui_tasks.recent_tasks(5)]
    assert ids.index(second) < ids.index(first)


# -- Task 19: Sheet work requested by the UI, done by the worker --------------------


def test_a_full_sync_request_is_served_once_when_idle(env, monkeypatch):
    synced = []
    w = remote_worker(env, monkeypatch, catalogue_sync=lambda assets, **kw: synced.append(kw))
    monkeypatch.setattr(sheets_sync, "get_delete_requests", lambda: [])

    worker_requests.request_full_sync("test")
    w.tick()
    w.tick()

    assert synced == [{}], "one full sync (no only_content_ids), then the request is gone"
    assert worker_requests.full_sync_requested() is None


def test_delete_decisions_are_written_by_content_id_on_a_fresh_read(env, monkeypatch):
    sheet = [
        {"row": 7, "content_id": "KEEP", "title": "a", "creator": "c", "url": "u"},
        {"row": 9, "content_id": "GONE", "title": "b", "creator": "c", "url": "u"},
    ]
    marked = []

    def mark(row, status):
        marked.append((row, status))
        sheet[:] = [r for r in sheet if r["row"] != row]

    monkeypatch.setattr(sheets_sync, "get_delete_requests", lambda: list(sheet))
    monkeypatch.setattr(sheets_sync, "mark_delete_request", mark)
    w = remote_worker(env, monkeypatch, catalogue_sync=lambda assets, **kw: None)

    w.tick()  # first idle pass reads the Sheet for the UI
    assert [r["content_id"] for r in worker_requests.delete_requests()["requests"]] == ["KEEP", "GONE"]

    # The row moved between the UI's view and the worker's write.
    sheet[1]["row"] = 4
    worker_requests.decide_delete("GONE", "CONFIRMED DELETED")
    assert [r["content_id"] for r in worker_requests.delete_requests()["requests"]] == ["KEEP"]
    w.tick()

    assert marked == [(4, "CONFIRMED DELETED")], "written to where the row is now, not where it was"
    assert worker_requests.pending_decisions() == []
    assert [r["content_id"] for r in worker_requests.delete_requests()["requests"]] == ["KEEP"]


def test_the_heartbeat_carries_the_settings_the_ui_shows(env, monkeypatch):
    import json

    monkeypatch.setattr(sheets_sync, "get_delete_requests", lambda: [])
    monkeypatch.setattr(sheets_sync, "get_settings", lambda: {"batch_size": 25})
    monkeypatch.setattr(sheets_sync, "get_control", lambda: {"Global Command": "PAUSE"})
    monkeypatch.setattr("sheet_tasks.reconcile", lambda dry_run=False: {})
    monkeypatch.setattr(sheets_sync, "set_control_status", lambda *a, **k: None)
    w = env.worker(remote_enabled=True, batch_size=None, catalogue_sync=lambda assets, **kw: None)

    w.batch_size_for_tasks()
    w.tick()

    beat = json.loads((env.tmp_path / "heartbeat.json").read_text(encoding="utf-8"))
    assert beat["batch_size"] == 25
    assert beat["global_command"] == "PAUSE"

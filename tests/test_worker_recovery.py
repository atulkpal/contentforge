"""Task 16: a stopped worker's rows say so, a restart resumes, errors stay put.

The "killed" worker is simulated by a lease held under another worker ID that
never finishes: exactly what ``taskkill /F`` leaves behind in the queue.
"""
from __future__ import annotations

import pytest

import sheet_tasks
import sheets_sync
import task_store
from core import acquisition
from test_worker_execution import Env, fake_downloads


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


@pytest.fixture
def sheet_log(monkeypatch):
    """Every status written to the sheet, in order, per task."""
    log = []
    original = sheet_tasks.write_status

    def spy(task_id, status=None, result=None, content_ids=None, command=None, **kwargs):
        log.append((task_id, status, result))
        return original(task_id, status, result=result, content_ids=content_ids, command=command,
                        **kwargs)

    monkeypatch.setattr(sheet_tasks, "write_status", spy)
    return log


def discover_returns(monkeypatch, by_url):
    def discover(source, limit=500):
        value = by_url[source]
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(acquisition, "discover_source", discover)


def item(code, url):
    return {"platform": "YouTube", "creator": "Chan", "title": code,
            "source_url": url, "extractor_id": code}


def test_a_killed_worker_s_row_shows_stalled_then_the_restart_finishes_it(env, monkeypatch, sheet_log):
    url = "https://example.com/a"
    env.task("t1", url, "DISCOVER")
    discover_returns(monkeypatch, {url: [item("AAA", url)]})
    # The old worker claimed the task with a long lease, then was killed.
    assert task_store.claim("worker-dead", ttl=3600)["task_id"] == "t1"

    summary = env.worker().tick()

    assert summary["reaped"] == ["t1"], "an orphaned lease is reclaimed on the first pass, not after it expires"
    statuses = [status for task_id, status, _ in sheet_log if task_id == "t1"]
    assert statuses[0] == "STALLED"
    assert statuses[-1] == "IMPORTED"
    assert task_store.get_task("t1")["status"] == "DONE"


def test_only_the_first_pass_reclaims_unexpired_leases(env, monkeypatch):
    env.task("t1", "https://example.com/a", "DISCOVER")
    w = env.worker()
    w.tick()  # first pass: nothing running yet
    env.task("t2", "https://example.com/b", "DISCOVER")
    assert task_store.claim("worker-other", ttl=3600)["task_id"] == "t2"

    assert w.tick()["reaped"] == [], "a live lease is never taken mid-run"


def test_a_resumed_download_does_not_repeat_finished_files(env, monkeypatch):
    done = env.asset("D1", status="Downloaded")
    env.asset("Q1")
    env.asset("Q2")
    env.task("t1", "https://example.com/batch", "DOWNLOAD", content_ids="D1, Q1, Q2")
    assert task_store.claim("worker-dead", ttl=3600)
    calls = fake_downloads(monkeypatch)

    env.worker().tick()

    assert sorted(calls) == ["Q1", "Q2"], "the file finished before the kill is not downloaded again"
    assert task_store.get_task("t1")["status"] == "DONE"
    assert done["extractor_id"] not in calls


def test_the_error_lands_on_the_failing_row_and_nowhere_else(env, monkeypatch):
    urls = [f"https://example.com/{n}" for n in (1, 2, 3)]
    for n, url in enumerate(urls, 1):
        env.task(f"t{n}", url, "DISCOVER")
    discover_returns(monkeypatch, {
        urls[0]: [item("ONE", urls[0])],
        urls[1]: [item("TWO", urls[1])],
        urls[2]: RuntimeError("HTTP 404: this video is unavailable"),
    })

    w = env.worker()
    for _ in range(3):
        w.tick()

    assert env.status_of(urls[0]) == "IMPORTED"
    assert env.status_of(urls[1]) == "IMPORTED"
    assert env.status_of(urls[2]) == "FAILED"
    assert "HTTP 404" in env.row_of(urls[2])["Result"]
    for url in urls[:2]:
        assert "404" not in env.row_of(url)["Result"]


def test_worker_status_cells_change_only_when_the_state_changes(env, monkeypatch):
    published = []
    monkeypatch.setattr(sheets_sync, "set_control_status", lambda s, m="": published.append((s, m)))
    monkeypatch.setattr(sheet_tasks, "reconcile", lambda dry_run=False: {})
    url = "https://example.com/a"
    discover_returns(monkeypatch, {url: [item("AAA", url)]})
    w = env.worker(remote_enabled=True)
    monkeypatch.setattr(w, "control", lambda: "RUN")

    w.tick()
    w.tick()
    assert published == [("IDLE", "Queue empty. Waiting for INBOX commands.")], "idle costs one write"

    env.task("t1", url, "DISCOVER", row=None)
    w.tick()
    assert [status for status, _ in published] == ["IDLE", "RUNNING", "IDLE"]
    assert url in published[1][1]


def test_a_failing_status_cell_write_does_not_stop_the_task(env, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("quota")

    monkeypatch.setattr(sheets_sync, "set_control_status", broken)
    monkeypatch.setattr(sheet_tasks, "reconcile", lambda dry_run=False: {})
    url = "https://example.com/a"
    env.task("t1", url, "DISCOVER")
    discover_returns(monkeypatch, {url: [item("AAA", url)]})
    w = env.worker(remote_enabled=True, catalogue_sync=lambda assets, **kw: None)
    monkeypatch.setattr(w, "control", lambda: "RUN")

    w.tick()

    assert task_store.get_task("t1")["status"] == "DONE"


def test_the_ui_poller_steps_aside_only_for_a_live_fresh_worker(tmp_path):
    import json
    import os
    import time

    import worker

    beat = tmp_path / "heartbeat.json"

    def write(**fields):
        payload = {"pid": os.getpid(), "status": "IDLE", "updated_at_epoch": time.time()}
        payload.update(fields)
        beat.write_text(json.dumps(payload), encoding="utf-8")

    assert not worker.worker_alive(beat), "no heartbeat file"
    write()
    assert worker.worker_alive(beat)
    write(updated_at_epoch=time.time() - 3600)
    assert not worker.worker_alive(beat), "a stale heartbeat is a dead worker"
    write(status="STOPPED")
    assert not worker.worker_alive(beat)
    write(pid=999_999_99)
    assert not worker.worker_alive(beat), "the PID is gone"


def test_a_file_interrupted_by_a_crash_is_downloaded_after_restart(env, monkeypatch):
    """Review #6: the In Progress file is requeued, not skipped as done."""
    from test_worker_execution import fake_downloads

    url = "https://example.com/crash"
    done = env.asset("AAA", status="Downloaded")
    cut = env.asset("BBB", status="In Progress")  # power cut mid-file
    env.task("t1", url, "DOWNLOAD", content_ids="AAA, BBB")
    assert task_store.claim("worker-dead", ttl=3600)
    calls = fake_downloads(monkeypatch)

    w = env.worker()
    assert w.start()
    try:
        w.tick()
    finally:
        w.stop()

    assert calls == ["BBB"]
    assert task_store.get_task("t1")["status"] == "DONE"
    assert env.row_of(url)["Result"] == "Downloaded 2/2 successfully"
    assert done["id"] != cut["id"]

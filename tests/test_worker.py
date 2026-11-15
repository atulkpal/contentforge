"""Task 13: one worker, a heartbeat, a rotating log, and a truthful dry run."""
from __future__ import annotations

import json
import logging
import os
import time

import pytest

import database
import sheet_tasks
import sheets_sync
import task_store
import worker

HEADER = ["Source URL", "Platform", "Command", "Status", "Result", "Content IDs", "Submitted At", "Updated At"]
ROW = ["https://example.com/a", "YouTube", "DISCOVER", "", "", "", "", ""]
WRITE_CALLS = {"update", "append", "clear", "batchUpdate"}


def quiet_logger():
    logger = logging.getLogger("contentforge.worker.test")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


@pytest.fixture
def sheet(tmp_path, monkeypatch):
    from fake_sheets import FakeSheets

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "contentforge.db")
    database.initialize()
    fake = FakeSheets().add_tab("INBOX", [HEADER, ROW])
    monkeypatch.setattr(sheets_sync, "ensure_inbox", lambda: fake)
    monkeypatch.setattr(
        sheets_sync, "_cached_values", lambda range_name, ttl=5: fake.read_range(range_name)
    )
    monkeypatch.setattr(sheets_sync, "_invalidate_reads", lambda *args, **kwargs: None)
    return fake


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "contentforge.db")
    database.initialize()
    return {
        "lock_path": tmp_path / "worker.lock",
        "heartbeat_path": tmp_path / "worker_heartbeat.json",
    }


def make_worker(state, **overrides):
    options = {"remote_enabled": False, "logger": quiet_logger(), **state, **overrides}
    return worker.Worker(**options)


# -- lock ------------------------------------------------------------------


def test_second_worker_is_refused(state):
    first = worker.WorkerLock(state["lock_path"])
    second = worker.WorkerLock(state["lock_path"])

    assert first.acquire() is True
    try:
        assert second.acquire() is False, "only one worker may own the queue"
        assert second.read()["pid"] == os.getpid()
    finally:
        assert first.release() is True
    assert not state["lock_path"].exists()


def test_stale_lock_from_a_dead_process_is_reclaimed(state):
    state["lock_path"].write_text(json.dumps({"pid": 424242}), encoding="utf-8")
    lock = worker.WorkerLock(state["lock_path"], pid_checker=lambda pid, started=None: False)

    assert lock.acquire() is True

    assert json.loads(state["lock_path"].read_text(encoding="utf-8"))["pid"] == os.getpid()
    lock.release()
    assert not state["lock_path"].exists()


def test_release_never_removes_someone_elses_lock(state):
    state["lock_path"].write_text(json.dumps({"pid": 424242}), encoding="utf-8")
    lock = worker.WorkerLock(state["lock_path"], pid_checker=lambda pid, started=None: True)

    assert lock.acquire() is False
    assert lock.release() is False
    assert state["lock_path"].exists()


def test_pid_alive_answers_for_real_processes():
    assert worker.pid_alive(os.getpid()) is True
    assert worker.pid_alive(0) is False
    assert worker.pid_alive(None) is False


def test_reused_pid_does_not_count_as_the_worker():
    """After a crash Windows can hand the worker's PID to another program."""
    if os.name != "nt":
        pytest.skip("process start times are read on Windows only")
    me = os.getpid()
    assert worker.pid_alive(me, time.time()) is True
    # A lock written long before this process started belongs to someone else.
    assert worker.pid_alive(me, time.time() - 86_400) is False


def test_lock_held_by_a_reused_pid_is_reclaimed(state):
    if os.name != "nt":
        pytest.skip("process start times are read on Windows only")
    state["lock_path"].write_text(
        json.dumps({"pid": os.getpid(), "started_at_epoch": time.time() - 86_400}),
        encoding="utf-8",
    )
    lock = worker.WorkerLock(state["lock_path"])
    assert lock.acquire() is True
    lock.release()


# -- heartbeat and lifecycle ----------------------------------------------


def test_start_writes_a_heartbeat_and_stop_removes_the_lock(state):
    w = make_worker(state)
    assert w.start() is True

    payload = json.loads(state["heartbeat_path"].read_text(encoding="utf-8"))
    assert payload["pid"] == os.getpid()
    assert payload["status"] == "STARTING"
    assert payload["remote_enabled"] is False
    assert abs(payload["updated_at_epoch"] - time.time()) < 5

    w.stop()
    assert state["heartbeat_path"].exists()
    assert json.loads(state["heartbeat_path"].read_text(encoding="utf-8"))["status"] == "STOPPED"
    assert not state["lock_path"].exists()


def test_a_refused_worker_does_not_touch_the_holder(state):
    holder = worker.WorkerLock(state["lock_path"])
    assert holder.acquire() is True
    try:
        refused = make_worker(state)
        assert refused.start() is False
        refused.stop()
        assert state["lock_path"].exists(), "a refused worker must not remove the holder's lock"
        assert not state["heartbeat_path"].exists()
    finally:
        holder.release()


def test_tick_reports_an_idle_heartbeat(state):
    w = make_worker(state)
    assert w.start() is True
    summary = w.tick()
    try:
        payload = json.loads(state["heartbeat_path"].read_text(encoding="utf-8"))
        assert payload["status"] == "IDLE"
        assert payload["queue_depth"] == 0
        assert summary["queue_depth"] == 0
    finally:
        w.stop()


# -- dry run ---------------------------------------------------------------


def test_dry_run_writes_nothing_to_the_sheet_or_the_queue(sheet, state):
    w = make_worker(state, remote_enabled=True, dry_run=True)
    assert w.start() is True
    try:
        summary = w.tick()
    finally:
        w.stop()

    reconcile = summary["reconcile"]
    assert reconcile["dry_run"] is True
    assert reconcile["assigned"] == ["dry-2"], "the plan is reported without a sheet write"
    assert reconcile["created"] == ["dry-2"]
    assert [call for call in sheet.calls if call[0] in WRITE_CALLS] == []
    assert sheet_tasks.read_inbox(ensure=False)[0]["Task ID"] == ""
    assert task_store.list_tasks() == [], "a dry run must not create queue rows"


def test_tick_without_remote_config_still_reports(state):
    w = make_worker(state, remote_enabled=False)
    assert w.start() is True
    try:
        summary = w.tick()
    finally:
        w.stop()
    assert summary["reconcile"] == {}
    assert summary["queue_depth"] == 0


def test_a_failed_reconcile_does_not_kill_the_worker(sheet, state, monkeypatch):
    def boom(dry_run=False):
        raise RuntimeError("network down")

    monkeypatch.setattr(sheet_tasks, "reconcile", boom)
    w = make_worker(state, remote_enabled=True)
    assert w.start() is True
    try:
        summary = w.tick()
    finally:
        w.stop()

    assert summary["queue_depth"] == 0
    assert w.last_error is not None and "reconcile failed" in w.last_error
    payload = json.loads(state["heartbeat_path"].read_text(encoding="utf-8"))
    assert payload["status"] == "STOPPED"


def test_stop_event_interrupts_the_wait(state):
    w = make_worker(state)
    w.stop_event.set()
    started = time.monotonic()
    w._wait(30)
    assert time.monotonic() - started < 1


# -- logging and CLI -------------------------------------------------------


def test_logging_writes_to_a_rotating_file(tmp_path):
    log_path = tmp_path / "logs" / "worker.log"
    logger = worker.configure_logging(log_path, console=False)
    logger.info("hello from the worker")
    for handler in logger.handlers:
        handler.flush()

    assert log_path.exists()
    assert "hello from the worker" in log_path.read_text(encoding="utf-8")
    assert any(isinstance(h, worker.RotatingFileHandler) for h in logger.handlers)


def test_cli_defaults():
    args = worker.build_parser().parse_args([])
    assert args.once is False
    assert args.dry_run is False
    assert args.poll == worker.DEFAULT_POLL
    dry = worker.build_parser().parse_args(["--once", "--dry-run", "--poll", "5"])
    assert dry.once and dry.dry_run and dry.poll == 5

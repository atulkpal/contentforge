"""Contract §3–§4: one claim per task, leases expire, results need the lease."""
from __future__ import annotations

import threading
import time

import pytest

import database
import task_store


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "contentforge.db")
    database.initialize()
    return task_store


def queued(store, task_id="t1", url="https://example.com/a", command="DOWNLOAD"):
    store.create_task(task_id, url, command)
    assert store.enqueue(task_id) is True
    return task_id


def expire(store, task_id):
    with database.connect() as conn:
        conn.execute("UPDATE inbox_tasks SET lease_expires=? WHERE task_id=?", (time.time() - 1, task_id))


def test_create_is_idempotent(store):
    assert store.create_task("t1", "https://example.com/a", "DOWNLOAD") is True
    assert store.create_task("t1", "https://example.com/a", "DOWNLOAD") is False
    assert [e["event"] for e in store.events("t1")] == ["RECEIVED"]


def test_claim_marks_running_and_counts_attempt(store):
    queued(store)
    task = store.claim("worker-1")
    assert task["task_id"] == "t1"
    assert task["status"] == "RUNNING"
    assert task["attempt"] == 1
    assert task["lease_id"] == "worker-1"
    assert task["lease_expires"] > time.time()


def test_a_task_cannot_be_claimed_twice(store):
    queued(store)
    assert store.claim("worker-1") is not None
    assert store.claim("worker-2") is None


def test_concurrent_claims_never_share_a_task(store):
    for index in range(3):
        queued(store, f"t{index}", f"https://example.com/{index}")
    barrier = threading.Barrier(4)
    results = []
    lock = threading.Lock()

    def worker(name):
        barrier.wait()
        task = store.claim(name, ttl=60)
        with lock:
            results.append(task["task_id"] if task else None)

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    claimed = [task_id for task_id in results if task_id]
    assert len(claimed) == 3
    assert len(set(claimed)) == 3


def test_live_lease_is_not_reclaimable(store):
    queued(store)
    first = store.claim("worker-1", ttl=60)
    assert store.reap_expired() == []
    assert store.claim("worker-2") is None
    assert store.get_task(first["task_id"])["status"] == "RUNNING"


def test_claim_can_skip_work_this_worker_cannot_run(store):
    queued(store, "browser", "https://www.instagram.com/someone/", "DISCOVER")
    queued(store, "single", "https://example.com/a", "DISCOVER")

    task = store.claim("worker-1", exclude=["browser"])

    assert task["task_id"] == "single"
    assert store.get_task("browser")["status"] == "QUEUED", "a skipped task is untouched"


def test_release_returns_the_task_without_counting_an_attempt(store):
    queued(store)
    task = store.claim("worker-1")
    assert task["attempt"] == 1

    assert store.release("t1", "worker-1", reason="paused", event="PAUSED") is True

    reopened = store.get_task("t1")
    assert reopened["status"] == "QUEUED"
    assert reopened["attempt"] == 0
    assert reopened["lease_id"] is None
    assert store.complete("t1", "worker-1") is False, "a released lease cannot write a result"
    assert store.events("t1")[-1]["event"] == "PAUSED"


def test_release_refuses_a_lease_it_does_not_hold(store):
    queued(store)
    store.claim("worker-1")
    assert store.release("t1", "worker-2", reason="nope") is False
    assert store.get_task("t1")["status"] == "RUNNING"


def test_expired_lease_is_marked_stalled_and_claimable(store):
    queued(store)
    first = store.claim("worker-1", ttl=60)
    expire(store, "t1")
    assert store.reap_expired() == ["t1"]
    assert store.get_task("t1")["status"] == "STALLED"
    second = store.claim("worker-2")
    assert second["task_id"] == "t1"
    assert second["attempt"] == first["attempt"] + 1


def test_repeated_expiry_fails_after_max_attempts(store):
    queued(store)
    for _ in range(3):
        assert store.claim("worker") is not None
        expire(store, "t1")
        store.reap_expired()
    assert store.get_task("t1")["status"] == "FAILED"
    assert "Lease expired" in store.get_task("t1")["error"]
    events = [e["event"] for e in store.events("t1")]
    assert events.count("STALLED") == 3


def test_complete_requires_the_lease(store):
    queued(store)
    store.claim("worker-1")
    assert store.complete("t1", "someone-else") is False
    assert store.get_task("t1")["status"] == "RUNNING"
    assert store.complete("t1", "worker-1", result="ok", content_ids="AAA,BBB") is True
    task = store.get_task("t1")
    assert task["status"] == "DONE"
    assert task["result"] == "ok"
    assert task["content_ids"] == "AAA,BBB"
    assert task["lease_id"] is None


def test_fail_keeps_the_error(store):
    queued(store)
    store.claim("worker-1")
    assert store.fail("t1", "worker-1", "boom") is True
    task = store.get_task("t1")
    assert task["status"] == "FAILED"
    assert task["error"] == "boom"


def test_cancel_stops_a_running_task_and_blocks_completion(store):
    queued(store)
    store.claim("worker-1")
    assert store.cancel("t1") is True
    assert store.get_task("t1")["status"] == "CANCELLED"
    assert store.complete("t1", "worker-1") is False
    assert store.renew_lease("t1", "worker-1") is False


def test_terminal_tasks_cannot_be_requeued(store):
    queued(store)
    store.claim("worker-1")
    store.complete("t1", "worker-1")
    assert store.enqueue("t1") is False
    assert store.claim("worker-2") is None


def test_park_and_supersede_are_terminal(store):
    queued(store, "dup")
    assert store.park("dup", "Duplicate Task ID") is True
    assert store.get_task("dup")["status"] == "FAILED"
    assert store.get_task("dup")["result"] == "Duplicate Task ID"

    queued(store, "moved")
    assert store.supersede("moved") is True
    assert store.get_task("moved")["status"] == "SUPERSEDED"
    assert store.enqueue("moved") is False


def test_events_are_ordered(store):
    queued(store)
    store.claim("worker-1")
    store.renew_lease("t1", "worker-1")
    store.complete("t1", "worker-1")
    assert [e["event"] for e in store.events("t1")] == ["RECEIVED", "QUEUED", "RUNNING", "DONE"]


def test_list_tasks_filters_by_status(store):
    queued(store, "a")
    queued(store, "b")
    store.claim("worker")
    assert [t["task_id"] for t in store.list_tasks("RUNNING")] == ["a"]
    assert [t["task_id"] for t in store.list_tasks(["QUEUED"])] == ["b"]
    assert len(store.list_tasks()) == 2


def test_new_task_id_is_a_uuid4_hex(store):
    value = store.new_task_id()
    assert len(value) == 32
    assert value == value.lower()
    assert all(char in "0123456789abcdef" for char in value)


def test_sheet_row_hint_is_refreshed_only_when_it_moves(store):
    queued(store)
    assert store.set_sheet_row("t1", 7) is True
    assert store.get_task("t1")["sheet_row"] == 7
    assert store.set_sheet_row("t1", 7) is False
    assert store.set_sheet_row("t1", 9) is True
    assert store.get_task("t1")["sheet_row"] == 9


def test_command_can_change_before_the_task_starts(store):
    queued(store, "t1", command="DISCOVER")
    assert store.set_command("t1", "DOWNLOAD") is True
    assert store.get_task("t1")["command"] == "DOWNLOAD"
    assert store.set_command("t1", "DOWNLOAD") is False
    assert store.events("t1")[-1]["event"] == "COMMAND_CHANGED"


def test_a_running_task_keeps_its_command(store):
    queued(store, "t1", command="DISCOVER")
    store.claim("worker-1")
    assert store.set_command("t1", "DOWNLOAD") is False
    assert store.get_task("t1")["command"] == "DISCOVER"


def test_a_finished_task_can_be_reopened_under_the_same_id(store):
    queued(store)
    store.claim("worker-1")
    store.complete("t1", "worker-1", result="4 links", content_ids="AAA,BBB")

    assert store.reopen("t1", "DOWNLOAD") is True
    task = store.get_task("t1")
    assert task["status"] == "QUEUED"
    assert task["command"] == "DOWNLOAD"
    assert task["content_ids"] == "AAA,BBB"
    assert task["attempt"] == 0
    assert store.events("t1")[-1]["event"] == "REOPENED"


def test_reopen_clears_the_old_lease(store):
    queued(store)
    store.claim("worker-1")
    store.complete("t1", "worker-1")
    store.reopen("t1", "DOWNLOAD")
    assert store.complete("t1", "worker-1") is False, "a stale lease must not write into a reopened task"


def test_reopen_refuses_a_superseded_or_live_task(store):
    queued(store, "live")
    assert store.reopen("live", "DOWNLOAD") is False
    queued(store, "moved")
    store.supersede("moved")
    assert store.reopen("moved", "DOWNLOAD") is False


def test_has_event(store):
    queued(store)
    assert store.has_event("t1", "QUEUED") is True
    assert store.has_event("t1", "ROW_LOST") is False
    store.record_event("t1", "ROW_LOST", "row deleted")
    assert store.has_event("t1", "ROW_LOST") is True
    assert store.get_task("t1")["status"] == "QUEUED", "record_event must not change status"

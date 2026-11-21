"""Task 15: one scan request and one result per task (contract §6).

The browser is faked: it serves the oldest request file exactly the way
``instagram_worker.py`` does, so the queue files, the ordering and the
task-ID matching are exercised for real without Chrome.
"""
from __future__ import annotations

import time

import pytest

import database
import instagram
import task_store
from test_worker_execution import Env

ALICE = "https://www.instagram.com/alice/"
BOB = "https://www.instagram.com/bob/"


def media(username, *shortcodes):
    return [
        {
            "platform": "Instagram", "creator": username,
            "title": f"Instagram Reel {code}",
            "source_url": f"https://www.instagram.com/reel/{code}/",
            "extractor_id": code, "requested_creator": username,
        }
        for code in shortcodes
    ]


class FakeBrowser:
    """Answers queued requests oldest-first, one per poll, like the real one."""

    def __init__(self, monkeypatch, profiles):
        self.profiles = profiles
        self.served = []
        self.requested = []
        self.serving = True
        self.down = False
        self.on_poll = None
        monkeypatch.setattr(instagram, "request_automatic_profile_scan", self.request)
        monkeypatch.setattr(instagram, "browser_is_down", self.poll)

    def request(self, url, limit=50, task_id=None):
        self.requested.append(task_id)
        instagram.request_scan(task_id, url=url, limit=limit)
        return {"status": "scanning"}

    def serve_one(self):
        request = instagram.next_scan_request()
        if request is None:
            return None
        username = instagram.profile_username(request["url"])
        items = self.profiles.get(username, [])
        message = f"Profile scan: {len(items)} new links from @{username}"
        instagram.write_scan_result(request["task_id"], "scanned", message, items)
        instagram.finish_scan_request(request["task_id"])
        self.served.append(request["task_id"])
        return request

    def poll(self):
        if self.on_poll is not None:
            self.on_poll()
        if self.serving:
            self.serve_one()
        return self.down


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def scan_worker(env, **overrides):
    return env.worker(**{"scan_poll": 0, "scan_timeout": 5, **overrides})


def catalogued(creator):
    return sorted(
        a["extractor_id"] for a in database.get_assets()
        if (a.get("requested_creator") or a.get("creator")) == creator
    )


# -- the queue files ---------------------------------------------------------


def test_each_task_gets_its_own_request_file_and_the_oldest_comes_first():
    instagram.request_scan("first", url=ALICE)
    time.sleep(0.01)
    instagram.request_scan("second", url=BOB)

    assert [r["task_id"] for r in instagram.read_scan_requests()] == ["first", "second"]
    assert instagram.next_scan_request()["task_id"] == "first"


def test_requesting_again_keeps_the_task_s_place_in_the_queue():
    instagram.request_scan("first", url=ALICE)
    time.sleep(0.01)
    instagram.request_scan("second", url=BOB)
    time.sleep(0.01)
    instagram.request_scan("first", url=ALICE)

    assert [r["task_id"] for r in instagram.read_scan_requests()] == ["first", "second"]


def test_an_answered_request_is_retired_and_not_served_twice():
    instagram.request_scan("first", url=ALICE)
    instagram.write_scan_result("first", "scanned", "done", [])

    assert instagram.next_scan_request() is None
    assert instagram.read_scan_requests() == []


def test_a_result_is_only_read_back_by_its_own_task(_isolate_instagram_browser):
    instagram.write_scan_result("first", "scanned", "done", media("alice", "A1"))
    stray = _isolate_instagram_browser / "scan_results" / "second.json"
    stray.write_text(
        (_isolate_instagram_browser / "scan_results" / "first.json").read_text("utf-8"),
        encoding="utf-8",
    )

    assert instagram.read_scan_result("first")["task_id"] == "first"
    assert instagram.read_scan_result("second") is None, "the ID inside must match the file"


def test_a_result_older_than_thirty_minutes_is_expired():
    fresh = {"completed_at": time.time()}
    old = {"completed_at": time.time() - instagram.SCAN_RESULT_TTL - 1}

    assert not instagram.scan_result_expired(fresh)
    assert instagram.scan_result_expired(old)
    assert instagram.scan_result_expired({}), "an undated result is never trusted"


def test_a_scan_error_alone_does_not_mean_the_browser_is_down(monkeypatch):
    state_path, _, _ = instagram._worker_paths()
    instagram._write_browser_state(state_path, {"status": "error", "message": "Scan failed"})

    monkeypatch.setattr(instagram, "_worker_is_alive", lambda state: True)
    assert not instagram.browser_is_down()

    monkeypatch.setattr(instagram, "_worker_is_alive", lambda state: False)
    assert instagram.browser_is_down()


# -- the worker --------------------------------------------------------------


def test_two_profile_discovers_both_complete_in_order_with_their_own_links(env, monkeypatch):
    browser = FakeBrowser(monkeypatch, {
        "alice": media("alice", "A1", "A2"),
        "bob": media("bob", "B1"),
    })
    env.task("alice-task", ALICE, "DISCOVER")
    env.task("bob-task", BOB, "DISCOVER")

    w = scan_worker(env)
    assert w.tick()["executed"] == "alice-task"
    assert w.tick()["executed"] == "bob-task"

    assert browser.served == ["alice-task", "bob-task"]
    for task_id, url in (("alice-task", ALICE), ("bob-task", BOB)):
        assert task_store.get_task(task_id)["status"] == "DONE"
        assert env.status_of(url) == "IMPORTED"
    assert catalogued("alice") == ["A1", "A2"]
    assert catalogued("bob") == ["B1"]
    assert instagram.read_scan_requests() == []


def test_a_worker_stopped_mid_scan_keeps_the_request_and_the_next_one_finishes_it(env, monkeypatch):
    browser = FakeBrowser(monkeypatch, {"alice": media("alice", "A1")})
    browser.serving = False
    env.task("alice-task", ALICE, "DISCOVER")

    first = scan_worker(env)
    browser.on_poll = first.stop_event.set
    first.tick()

    assert task_store.get_task("alice-task")["status"] == "QUEUED"
    assert [r["task_id"] for r in instagram.read_scan_requests()] == ["alice-task"]

    browser.on_poll = None
    browser.serving = True
    scan_worker(env).tick()

    assert task_store.get_task("alice-task")["status"] == "DONE"
    assert browser.served == ["alice-task"], "the kept request is served exactly once"
    assert catalogued("alice") == ["A1"]


def test_a_killed_worker_s_scan_is_reclaimed_after_its_lease_expires(env, monkeypatch):
    browser = FakeBrowser(monkeypatch, {"alice": media("alice", "A1")})
    env.task("alice-task", ALICE, "DISCOVER")
    # A worker claims the task, queues the browser request, then dies.
    assert task_store.claim("dead-worker", ttl=-1)["task_id"] == "alice-task"
    instagram.request_scan("alice-task", url=ALICE, limit=500)

    summary = scan_worker(env).tick()

    assert summary["executed"] == "alice-task"
    assert task_store.get_task("alice-task")["status"] == "DONE"
    assert browser.served == ["alice-task"]
    assert catalogued("alice") == ["A1"]


def test_a_stale_result_from_a_previous_run_is_never_applied(env, monkeypatch):
    browser = FakeBrowser(monkeypatch, {"alice": media("alice", "NEW")})
    env.task("alice-task", ALICE, "DISCOVER")
    instagram.write_scan_result("other-task", "scanned", "old", media("alice", "OLD"))

    scan_worker(env).tick()

    assert browser.served == ["alice-task"]
    assert catalogued("alice") == ["NEW"]
    assert instagram.read_scan_result("other-task") is not None, "another task's file is left alone"


def test_a_result_that_lands_after_a_cancel_is_not_applied_to_the_reopened_task(env, monkeypatch):
    browser = FakeBrowser(monkeypatch, {"alice": media("alice", "NEW")})
    env.task("alice-task", ALICE, "DISCOVER")
    # An earlier run asked for a scan, then the row was cancelled; the browser
    # answered afterwards and the row now carries a fresh DISCOVER.
    task_store.record_event("alice-task", "SCAN_REQUESTED", ALICE)
    assert task_store.cancel("alice-task")
    instagram.write_scan_result("alice-task", "scanned", "late", media("alice", "OLD"))
    assert task_store.reopen("alice-task", "DISCOVER")

    scan_worker(env).tick()

    assert browser.served == ["alice-task"], "a fresh scan was requested"
    assert catalogued("alice") == ["NEW"]


def test_an_expired_result_fails_the_task_unread(env, monkeypatch):
    FakeBrowser(monkeypatch, {})
    env.task("alice-task", ALICE, "DISCOVER")
    task_store.record_event("alice-task", "SCAN_REQUESTED", ALICE)
    instagram.write_scan_result("alice-task", "scanned", "late", media("alice", "LATE"))
    _, result_dir = instagram._scan_paths()
    path = result_dir / "alice-task.json"
    payload = instagram.read_scan_result("alice-task")
    payload["completed_at"] = time.time() - instagram.SCAN_RESULT_TTL - 60
    instagram._write_browser_state(path, payload)

    scan_worker(env).tick()

    assert task_store.get_task("alice-task")["status"] == "FAILED"
    assert env.row_of(ALICE)["Result"] == "scan result expired"
    assert catalogued("alice") == []
    assert not path.exists()


def test_a_fully_scanned_profile_completes_instead_of_failing(env, monkeypatch):
    FakeBrowser(monkeypatch, {"alice": []})
    env.task("alice-task", ALICE, "DISCOVER")

    scan_worker(env).tick()

    assert task_store.get_task("alice-task")["status"] == "DONE"
    assert env.status_of(ALICE) == "IMPORTED"


def test_a_dead_browser_fails_only_the_running_scan(env, monkeypatch):
    browser = FakeBrowser(monkeypatch, {})
    browser.serving = False
    browser.down = True
    env.task("alice-task", ALICE, "DISCOVER")
    env.task("bob-task", BOB, "DISCOVER")

    scan_worker(env).tick()

    assert task_store.get_task("alice-task")["status"] == "FAILED"
    assert task_store.get_task("bob-task")["status"] == "QUEUED"


def test_a_browser_that_quits_between_scans_is_relaunched_and_the_queue_continues(env, monkeypatch):
    """Live run 2026-11-12: Chrome exited after the first scan closed its last
    tab, and the second queued scan failed instead of being served."""
    browser = FakeBrowser(monkeypatch, {"alice": media("alice", "A1"), "bob": media("bob", "B1")})
    env.task("alice-task", ALICE, "DISCOVER")
    env.task("bob-task", BOB, "DISCOVER")
    w = scan_worker(env)
    assert w.tick()["executed"] == "alice-task"

    # The browser is gone when the second scan starts; the relaunch revives it.
    browser.serving = False
    browser.down = True

    def relaunch(url, limit=50, task_id=None):
        browser.down = False
        browser.serving = True
        browser.requested.append(task_id)
        instagram.request_scan(task_id, url=url, limit=limit)

    calls = iter([None])

    def request(url, limit=50, task_id=None):
        if next(calls, "again") is None:
            return FakeBrowser.request(browser, url, limit, task_id)
        return relaunch(url, limit, task_id)

    monkeypatch.setattr(instagram, "request_automatic_profile_scan", request)
    assert w.tick()["executed"] == "bob-task"

    assert task_store.get_task("bob-task")["status"] == "DONE"
    assert browser.requested.count("bob-task") == 2, "one relaunch, same request"
    assert catalogued("bob") == ["B1"]


# -- browser idle close ---------------------------------------------------------


def test_the_browser_closes_only_after_a_successful_scan_and_an_idle_minute():
    import instagram_worker as bw

    due = bw.idle_close_due
    assert not due(False, 0, 999, 60, pending=False), "a fresh launch (sign-in) never auto-closes"
    assert not due(True, 100, 159, 60, pending=False), "not idle long enough"
    assert due(True, 100, 160, 60, pending=False)
    assert not due(True, 100, 500, 60, pending=True), "a queued scan keeps it open"
    assert not due(True, 100, 500, 0, pending=False), "--idle-close 0 keeps it open"


def test_a_closing_browser_is_not_launched_twice(monkeypatch):
    state_path, _, _ = instagram._worker_paths()
    instagram._write_browser_state(state_path, {"status": "closing", "worker_pid": 1})
    monkeypatch.setattr(instagram, "_worker_is_alive", lambda state: True)
    monkeypatch.undo()  # drop the suite guard so the real reuse check runs
    monkeypatch.setattr(instagram, "_worker_paths", lambda: (state_path, state_path.with_name("c.json"), state_path.with_name("l.log")))
    monkeypatch.setattr(instagram, "_worker_is_alive", lambda state: True)

    assert instagram.start_browser_session()["status"] == "closing"


# -- review #1: a scan the browser never finishes ----------------------------


def test_a_stuck_profile_scan_does_not_hold_up_the_rows_after_it(env, monkeypatch):
    browser = FakeBrowser(monkeypatch, {})
    browser.serving = False  # the browser never answers (e.g. logged out)
    env.task("alice-task", ALICE, "DISCOVER")
    env.asset("V1")
    env.task("dl-task", "https://example.com/V1", "DOWNLOAD", content_ids="V1")
    from test_worker_execution import fake_downloads
    fake_downloads(monkeypatch)

    w = scan_worker(env, scan_timeout=0)
    assert w.tick()["executed"] == "alice-task"
    assert task_store.get_task("alice-task")["status"] == "QUEUED"

    assert w.tick()["executed"] == "dl-task", "the row behind the stuck scan runs"
    assert task_store.get_task("dl-task")["status"] == "DONE"


def test_a_scan_the_browser_never_finishes_fails_after_three_waits(env, monkeypatch):
    browser = FakeBrowser(monkeypatch, {})
    browser.serving = False
    env.task("alice-task", ALICE, "DISCOVER")

    w = scan_worker(env, scan_timeout=0, scan_retry_after=0)
    for _ in range(3):
        assert w.tick()["executed"] == "alice-task"

    task = task_store.get_task("alice-task")
    assert task["status"] == "FAILED"
    assert "did not finish this scan after 3 waits" in task["error"]
    assert env.status_of(ALICE) == "FAILED"
    assert instagram.read_scan_requests() == [], "the abandoned request is withdrawn"
    assert w.tick()["executed"] is None


def test_a_late_result_is_picked_up_even_while_the_scan_is_backed_off(env, monkeypatch):
    browser = FakeBrowser(monkeypatch, {"alice": media("alice", "A1")})
    browser.serving = False
    env.task("alice-task", ALICE, "DISCOVER")

    w = scan_worker(env, scan_timeout=0)  # long back-off by default
    w.tick()
    browser.serve_one()  # the browser finishes after the wait gave up

    assert w.tick()["executed"] == "alice-task"
    assert task_store.get_task("alice-task")["status"] == "DONE"
    assert catalogued("alice") == ["A1"]


def test_a_cancel_typed_while_waiting_for_the_browser_stops_the_scan(env, monkeypatch):
    browser = FakeBrowser(monkeypatch, {"alice": media("alice", "A1")})
    browser.serving = False
    env.task("alice-task", ALICE, "DISCOVER")
    browser.on_poll = lambda: env.sheet.update(
        range="'INBOX'!C2", body={"values": [["CANCEL"]]})

    scan_worker(env, scan_timeout=30).tick()

    assert task_store.get_task("alice-task")["status"] == "CANCELLED"
    row = env.row_of(ALICE)
    assert (row["Status"], row["Command"]) == ("CANCELLED", "")
    assert instagram.read_scan_requests() == []


# -- review #8: a second DISCOVER keeps what the row still has to download ---


def _discover_again(env, task_id):
    env.sheet.update(range="'INBOX'!C2", body={"values": [["DISCOVER"]]})
    import sheet_tasks
    assert task_id in sheet_tasks.reconcile()["reopened"]


def test_discover_twice_before_downloading_keeps_the_first_links(env, monkeypatch):
    browser = FakeBrowser(monkeypatch, {"alice": media("alice", "A1", "A2")})
    env.task("alice-task", ALICE, "DISCOVER")
    w = scan_worker(env)
    w.tick()
    assert env.row_of(ALICE)["Content IDs"] == "A1, A2"

    browser.profiles["alice"] = media("alice", "A3")
    _discover_again(env, "alice-task")
    w.tick()
    assert env.row_of(ALICE)["Content IDs"] == "A1, A2, A3"

    browser.profiles["alice"] = []
    _discover_again(env, "alice-task")
    w.tick()
    assert env.row_of(ALICE)["Content IDs"] == "A1, A2, A3", "no new links must not wipe the row"
    assert task_store.get_task("alice-task")["content_ids"] == "A1, A2, A3"


def test_discover_after_downloading_lists_only_the_new_links(env, monkeypatch):
    browser = FakeBrowser(monkeypatch, {"alice": media("alice", "A1")})
    env.task("alice-task", ALICE, "DISCOVER")
    w = scan_worker(env)
    w.tick()
    for asset in database.get_assets():
        database.update_asset_status(asset["id"], "Downloaded")

    browser.profiles["alice"] = media("alice", "A2")
    _discover_again(env, "alice-task")
    w.tick()
    assert env.row_of(ALICE)["Content IDs"] == "A2"

"""Task 14: the worker executes DISCOVER and DOWNLOAD without the UI.

Each task runs against a throwaway database and the in-memory Sheets fake, so
the queue, the status writes and the batch boundaries are all visible without
touching a real download or the live spreadsheet.
"""
from __future__ import annotations

import logging

import pytest

import database
import sheet_tasks
import sheets_sync
import task_store
import worker
from core import acquisition

HEADER = [
    "Source URL", "Platform", "Command", "Status", "Result",
    "Content IDs", "Submitted At", "Updated At", "Task ID",
]


def quiet_logger():
    logger = logging.getLogger("contentforge.worker.execution")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


class Env:
    """A fake INBOX, a throwaway database and a worker built on both."""

    def __init__(self, tmp_path, monkeypatch):
        from fake_sheets import FakeSheets

        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        monkeypatch.setattr(database, "DB_PATH", tmp_path / "contentforge.db")
        database.initialize()
        self.sheet = FakeSheets().add_tab("INBOX", [HEADER])
        self.rows = 1
        monkeypatch.setattr(sheets_sync, "ensure_inbox", lambda: self.sheet)
        monkeypatch.setattr(
            sheets_sync, "_cached_values", lambda range_name, ttl=5: self.sheet.read_range(range_name)
        )
        monkeypatch.setattr(sheets_sync, "_invalidate_reads", lambda *args, **kwargs: None)
        monkeypatch.setattr(sheets_sync, "get_settings", lambda: {"batch_size": 10})

    def add_row(self, url, command, content_ids="", task_id=""):
        self.rows += 1
        self.sheet.insert_row(
            "INBOX", 10 ** 6,
            [url, "YouTube", command, "", "", content_ids, "", "", task_id],
        )
        return self.rows

    def task(self, task_id, url, command, content_ids="", row=None):
        row = self.add_row(url, command, content_ids, task_id) if row is None else row
        assert task_store.create_task(
            task_id, url, command, content_ids=content_ids, sheet_row=row
        )
        assert task_store.enqueue(task_id)
        return row

    def asset(self, extractor_id, status="Queued"):
        assert database.add_asset({
            "platform": "YouTube",
            "creator": "Chan",
            "title": extractor_id,
            "source_url": f"https://example.com/{extractor_id}",
            "extractor_id": extractor_id,
        })
        asset = next(a for a in database.get_assets() if a["extractor_id"] == extractor_id)
        if status != "Queued":
            database.update_asset_status(asset["id"], status)
        return asset

    def worker(self, **overrides):
        options = {
            "remote_enabled": False,
            "batch_size": 10,
            "catalogue_sync": lambda assets, **kwargs: None,
            "logger": quiet_logger(),
            "lock_path": self.tmp_path / "worker.lock",
            "heartbeat_path": self.tmp_path / "heartbeat.json",
        }
        options.update(overrides)
        return worker.Worker(**options)

    def status_of(self, url):
        row = next(r for r in sheet_tasks.read_inbox() if r["Source URL"] == url)
        return row["Status"]

    def row_of(self, url):
        return next(r for r in sheet_tasks.read_inbox() if r["Source URL"] == url)


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def fake_downloads(monkeypatch, *, after_first=None):
    """Mark assets Downloaded instead of touching the network or the disk."""
    calls = []

    def download_one(asset):
        calls.append(asset["extractor_id"])
        database.update_asset_status(asset["id"], "Downloaded", file_path=f"downloads/{asset['id']}.mp4")
        if after_first is not None and len(calls) == 1:
            after_first()
        return f"downloads/{asset['id']}.mp4", None

    def run_batch(assets, should_stop=None, on_file=None, pause=0.0):
        results = []
        for index, asset in enumerate(assets, 1):
            if should_stop is not None and should_stop():
                break
            path, error = acquisition.download_one(asset)
            results.append((asset, path, error))
            if on_file is not None:
                on_file(index, len(assets), asset, path, error)
        return results

    monkeypatch.setattr(acquisition, "download_one", download_one)
    monkeypatch.setattr(acquisition, "run_batch", run_batch)
    return calls


# -- DISCOVER --------------------------------------------------------------


def test_discover_imports_and_writes_imported(env, monkeypatch):
    url = "https://example.com/post/1"
    env.task("t1", url, "DISCOVER")
    monkeypatch.setattr(acquisition, "discover_source", lambda source, limit=500: [
        {"platform": "YouTube", "creator": "Chan", "title": "One",
         "source_url": "https://example.com/post/1", "extractor_id": "AAA"},
        {"platform": "YouTube", "creator": "Chan", "title": "Two",
         "source_url": "https://example.com/post/2", "extractor_id": "BBB"},
    ])

    w = env.worker()
    w.tick()

    task = task_store.get_task("t1")
    assert task["status"] == "DONE"
    assert task["content_ids"] == "AAA, BBB"
    assert len(database.get_assets()) == 2

    row = env.row_of(url)
    assert row["Status"] == "IMPORTED"
    assert row["Command"] == ""
    assert row["Content IDs"] == "AAA, BBB"
    assert "Discovered 2" in row["Result"]


def test_a_discovery_error_fails_the_task_not_the_worker(env, monkeypatch):
    url = "https://example.com/post/err"
    env.task("t1", url, "DISCOVER")

    def boom(source, limit=500):
        raise RuntimeError("source blocked")

    monkeypatch.setattr(acquisition, "discover_source", boom)

    w = env.worker()
    w.tick()

    assert task_store.get_task("t1")["status"] == "FAILED"
    row = env.row_of(url)
    assert row["Status"] == "FAILED"
    assert "source blocked" in row["Result"]
    assert w.current_task is None


def test_profile_discover_goes_to_the_browser_queue_and_an_individual_url_does_not(env, monkeypatch):
    """Task 15 replaced the Task 14 deferral: a profile scan now runs through
    its own browser request file, while an individual URL never touches it."""
    import instagram

    profile = "https://www.instagram.com/someone/"
    single = "https://example.com/post/2"
    env.task("profile", profile, "DISCOVER")
    env.task("single", single, "DISCOVER")
    monkeypatch.setattr(acquisition, "discover_source", lambda source, limit=500: [
        {"platform": "YouTube", "creator": "Chan", "title": "One",
         "source_url": single, "extractor_id": "AAA"},
    ])
    requested = []

    def request(url, limit=50, task_id=None):
        requested.append(task_id)
        instagram.request_scan(task_id, url=url, limit=limit)
        instagram.write_scan_result(task_id, "scanned", "Profile scan: 0 new links", [])

    monkeypatch.setattr(instagram, "request_automatic_profile_scan", request)
    monkeypatch.setattr(instagram, "browser_is_down", lambda: False)

    w = env.worker(scan_poll=0, scan_timeout=5)
    assert w.tick()["executed"] == "profile"
    assert w.tick()["executed"] == "single"

    assert requested == ["profile"]
    assert task_store.get_task("profile")["status"] == "DONE"
    assert task_store.get_task("single")["status"] == "DONE"


# -- DOWNLOAD --------------------------------------------------------------


def test_download_runs_one_batch_then_releases_the_task(env, monkeypatch):
    url = "https://example.com/post/batch"
    env.task("t1", url, "DOWNLOAD", content_ids="AAA, BBB, CCC, DDD, EEE")
    for name in ("AAA", "BBB", "CCC", "DDD", "EEE"):
        env.asset(name)
    fake_downloads(monkeypatch)

    w = env.worker(batch_size=2)
    w.tick()

    assert len(database.get_assets()) == 5
    assert task_store.get_task("t1")["status"] == "QUEUED"
    assert task_store.get_task("t1")["attempt"] == 0, "a finished batch is not a failed attempt"
    assert task_store.has_event("t1", "BATCHED")
    downloaded = [a["extractor_id"] for a in database.get_assets() if a["status"] == "Downloaded"]
    assert len(downloaded) == 2

    row = env.row_of(url)
    assert row["Status"] == "DOWNLOADING"
    assert "3 remaining" in row["Result"]
    assert row["Command"] == "DOWNLOAD"

    w.tick()
    w.tick()
    assert task_store.get_task("t1")["status"] == "DONE"
    assert all(a["status"] == "Downloaded" for a in database.get_assets())
    assert env.row_of(url)["Status"] == "DOWNLOADED"


def test_pause_between_files_keeps_the_remaining_items_queued(env, monkeypatch):
    url = "https://example.com/post/pause"
    env.task("t1", url, "DOWNLOAD", content_ids="AAA, BBB, CCC")
    for name in ("AAA", "BBB", "CCC"):
        env.asset(name)
    fake_downloads(monkeypatch)

    controls = iter(["RUN", "RUN", "PAUSE"])
    monkeypatch.setattr(
        sheets_sync, "get_control", lambda: {"Global Command": next(controls)}
    )

    w = env.worker(remote_enabled=True, batch_size=3)
    w.tick()

    task = task_store.get_task("t1")
    assert task["status"] == "QUEUED", "PAUSE returns the task to the queue"
    assert task["attempt"] == 0, "a cooperative pause is not a failed attempt"
    assert task_store.has_event("t1", "PAUSED")
    statuses = [a["status"] for a in database.get_assets()]
    assert statuses.count("Downloaded") == 1, "one file finished before the pause"
    assert statuses.count("Queued") == 2

    row = env.row_of(url)
    assert row["Status"] == "PAUSED"
    assert row["Command"] == "DOWNLOAD"


def test_cancel_between_files_stops_the_batch_and_keeps_finished_files(env, monkeypatch):
    url = "https://example.com/post/cancel"
    env.task("t1", url, "DOWNLOAD", content_ids="AAA, BBB, CCC")
    for name in ("AAA", "BBB", "CCC"):
        env.asset(name)

    def cancel_on_the_sheet():
        env.sheet.update(range="'INBOX'!C2", body={"values": [["CANCEL"]]})

    fake_downloads(monkeypatch, after_first=cancel_on_the_sheet)

    w = env.worker(batch_size=3)
    w.tick()

    assert task_store.get_task("t1")["status"] == "CANCELLED"
    statuses = [a["status"] for a in database.get_assets()]
    assert statuses.count("Downloaded") == 1, "completed files survive a cancel"
    assert statuses.count("Queued") == 2
    row = env.row_of(url)
    assert row["Status"] == "CANCELLED"
    assert row["Command"] == ""
    assert "Cancelled between files" in row["Result"]


def test_retry_requeues_only_this_tasks_failed_assets(env, monkeypatch):
    url = "https://example.com/post/retry"
    env.asset("AAA", "Failed")
    env.asset("BBB", "Failed")
    env.asset("OTHER", "Failed")
    env.task("t1", url, "RETRY", content_ids="AAA, BBB")
    calls = fake_downloads(monkeypatch)

    w = env.worker(batch_size=10)
    w.tick()

    refreshed = {a["extractor_id"]: a["status"] for a in database.get_assets()}
    assert refreshed == {"AAA": "Downloaded", "BBB": "Downloaded", "OTHER": "Failed"}
    assert sorted(calls) == ["AAA", "BBB"]
    assert task_store.get_task("t1")["status"] == "DONE"
    assert env.row_of(url)["Status"] == "DOWNLOADED"


def test_download_without_content_ids_fails_without_discovery(env, monkeypatch):
    url = "https://example.com/post/empty"
    env.task("t1", url, "DOWNLOAD", content_ids="")

    def unexpected(*args, **kwargs):
        raise AssertionError("a DOWNLOAD row must never re-discover")

    monkeypatch.setattr(acquisition, "discover_source", unexpected)

    w = env.worker()
    w.tick()

    assert task_store.get_task("t1")["status"] == "FAILED"
    row = env.row_of(url)
    assert row["Status"] == "FAILED"
    assert "Run DISCOVER first" in row["Result"]
    assert database.get_assets() == []


def test_a_task_whose_items_are_already_downloaded_completes(env, monkeypatch):
    url = "https://example.com/post/done"
    env.task("t1", url, "DOWNLOAD", content_ids="AAA, BBB")
    env.asset("AAA", "Downloaded")
    env.asset("BBB", "Downloaded")

    def unexpected(*args, **kwargs):
        raise AssertionError("nothing is queued, so nothing may be downloaded")

    monkeypatch.setattr(acquisition, "download_one", unexpected)

    w = env.worker()
    w.tick()

    assert task_store.get_task("t1")["status"] == "DONE"
    row = env.row_of(url)
    assert row["Status"] == "DOWNLOADED"
    assert "already downloaded" in row["Result"]


def test_a_sheet_write_failure_does_not_lose_the_download(env, monkeypatch):
    url = "https://example.com/post/flaky-sheet"
    env.task("t1", url, "DOWNLOAD", content_ids="AAA, BBB")
    env.asset("AAA")
    env.asset("BBB")
    fake_downloads(monkeypatch)

    def offline(*args, **kwargs):
        raise RuntimeError("Sheets is unreachable")

    monkeypatch.setattr(sheet_tasks, "write_status", offline)

    w = env.worker()
    w.tick()

    assert all(a["status"] == "Downloaded" for a in database.get_assets())
    assert task_store.get_task("t1")["status"] == "DONE", "the queue records the work even when the Sheet is down"
    assert w.last_error and "Sheets is unreachable" in w.last_error


# -- review #3, #4, #5, #10: the row and the queue stay in step ---------------


def test_a_cancel_read_by_reconcile_shows_on_the_row_and_clears_the_command(env):
    url = "https://example.com/queued"
    env.task("t1", url, "DOWNLOAD", content_ids="AAA")
    env.sheet.update(range="'INBOX'!C2:D2", body={"values": [["CANCEL", "DOWNLOADING"]]})

    summary = sheet_tasks.reconcile()

    assert summary["cancelled"] == ["t1"]
    row = env.row_of(url)
    assert (row["Status"], row["Command"]) == ("CANCELLED", "")
    env.sheet.update(range="'INBOX'!C2", body={"values": [["DOWNLOAD"]]})
    assert sheet_tasks.reconcile()["reopened"] == ["t1"], "the row takes new commands again"


def test_a_stalled_task_can_be_cancelled(env):
    url = "https://example.com/stalled"
    env.task("t1", url, "DOWNLOAD", content_ids="AAA")
    assert task_store.claim("dead", ttl=-1)
    assert task_store.reap_expired() == ["t1"]
    env.sheet.update(range="'INBOX'!C2", body={"values": [["CANCEL"]]})

    sheet_tasks.reconcile()

    assert task_store.get_task("t1")["status"] == "CANCELLED"
    assert env.row_of(url)["Status"] == "CANCELLED"


def test_a_missed_final_write_is_repaired_and_the_row_takes_commands_again(env, monkeypatch):
    url = "https://example.com/missed"
    env.asset("AAA")
    env.task("t1", url, "DOWNLOAD", content_ids="AAA")
    fake_downloads(monkeypatch)
    real = sheets_sync.write_task_row

    def drop_the_final_write(task_id, status, *args, **kwargs):
        if status == "DOWNLOADED":
            raise RuntimeError("Sheets 503")
        return real(task_id, status, *args, **kwargs)

    monkeypatch.setattr(sheets_sync, "write_task_row", drop_the_final_write)
    env.worker().tick()
    monkeypatch.setattr(sheets_sync, "write_task_row", real)
    assert task_store.get_task("t1")["status"] == "DONE"
    assert env.row_of(url)["Status"] == "DOWNLOADING", "the final write was lost"

    assert sheet_tasks.reconcile()["repaired"] == ["t1"]
    row = env.row_of(url)
    assert row["Status"] == "DOWNLOADED"
    assert row["Result"] == "Downloaded 1/1 successfully"

    env.sheet.update(range="'INBOX'!C2", body={"values": [["DISCOVER"]]})
    assert sheet_tasks.reconcile()["reopened"] == ["t1"]


def test_a_cancel_typed_during_the_last_file_is_not_erased(env, monkeypatch):
    url = "https://example.com/last-file"
    env.asset("AAA")
    env.task("t1", url, "DOWNLOAD", content_ids="AAA")
    fake_downloads(monkeypatch, after_first=lambda: env.sheet.update(
        range="'INBOX'!C2", body={"values": [["CANCEL"]]}))

    env.worker().tick()

    row = env.row_of(url)
    assert row["Status"] == "DOWNLOADED"
    assert row["Command"] == "CANCEL", "the typed command survives the final write"
    sheet_tasks.reconcile()
    assert env.row_of(url)["Command"] == "", "a CANCEL on a finished row is cleared"


def test_a_cancel_typed_during_a_batch_stops_the_next_batch(env, monkeypatch):
    url = "https://example.com/batches"
    for name in ("AAA", "BBB"):
        env.asset(name)
    env.task("t1", url, "DOWNLOAD", content_ids="AAA, BBB")
    fake_downloads(monkeypatch, after_first=lambda: env.sheet.update(
        range="'INBOX'!C2", body={"values": [["CANCEL"]]}))

    w = env.worker(batch_size=1)
    w.tick()
    assert env.row_of(url)["Command"] == "CANCEL"

    w.tick()  # reconcile reads the CANCEL before the next batch is claimed

    assert task_store.get_task("t1")["status"] == "CANCELLED"
    assert [a["status"] for a in database.get_assets()].count("Queued") == 1
    assert env.row_of(url)["Status"] == "CANCELLED"


def test_a_profile_row_downloads_every_post_of_that_creator_not_only_its_listed_ids(env, monkeypatch):
    url = "https://www.youtube.com/@chan"
    env.task("t1", url, "DOWNLOAD", content_ids="AAA, BBB")
    for name in ("AAA", "BBB", "CCC", "DDD", "EEE"):
        env.asset(name)
    fake_downloads(monkeypatch)

    w = env.worker(batch_size=10)
    w.tick()
    w.tick()

    assert all(a["status"] == "Downloaded" for a in database.get_assets()), \
        "posts not listed in the row's Content IDs were left behind"
    assert task_store.get_task("t1")["status"] == "DONE"

def test_download_tries_again_when_everything_left_has_failed(env, monkeypatch):
    env.asset("AAA", status="Failed")
    env.asset("BBB", status="Downloaded")
    calls = fake_downloads(monkeypatch)
    env.task("t1", "https://example.com/list", "DOWNLOAD", content_ids="AAA, BBB")

    env.worker().tick()

    assert calls == ["AAA"]
    assert task_store.get_task("t1")["status"] == "DONE"


def test_download_leaves_failures_alone_while_posts_are_still_queued(env, monkeypatch):
    env.asset("AAA", status="Failed")
    env.asset("BBB")
    calls = fake_downloads(monkeypatch)
    env.task("t1", "https://example.com/list", "DOWNLOAD", content_ids="AAA, BBB")

    env.worker().tick()

    assert calls == ["BBB"]
    assert task_store.get_task("t1")["status"] == "FAILED"

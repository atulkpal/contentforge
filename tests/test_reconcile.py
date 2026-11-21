"""Contract §1, §3 and §7: reconcile the INBOX with the local task queue.

Every test runs against the in-memory Sheets fake and a throwaway SQLite file,
so the suite needs no network, credentials or live spreadsheet.
"""
from __future__ import annotations

import pytest

import database
import sheet_tasks
import sheets_sync
import task_store

HEADER = ["Source URL", "Platform", "Command", "Status", "Result", "Content IDs", "Submitted At", "Updated At"]
ROW_A = ["https://example.com/a", "YouTube", "DISCOVER", "", "", "", "", ""]
ROW_B = ["https://example.com/b", "YouTube", "DOWNLOAD", "", "", "", "", ""]

WRITE_CALLS = {"update", "append", "clear", "batchUpdate"}


@pytest.fixture
def sheet(tmp_path, monkeypatch):
    from fake_sheets import FakeSheets

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "contentforge.db")
    database.initialize()
    fake = FakeSheets().add_tab("INBOX", [HEADER, ROW_A, ROW_B])
    monkeypatch.setattr(sheets_sync, "ensure_inbox", lambda: fake)
    monkeypatch.setattr(
        sheets_sync, "_cached_values", lambda range_name, ttl=5: fake.read_range(range_name)
    )
    monkeypatch.setattr(sheets_sync, "_invalidate_reads", lambda *args, **kwargs: None)
    return fake


def writes(sheet):
    return [call for call in sheet.calls if call[0] in WRITE_CALLS]


def task_for(url):
    return next(t for t in task_store.list_tasks() if t["source_url"] == url)


def test_first_pass_assigns_ids_and_queues_tasks(sheet):
    summary = sheet_tasks.reconcile()

    rows = sheet_tasks.read_inbox()
    assert len(summary["assigned"]) == 2
    assert all(row["Task ID"] for row in rows)
    assert len({row["Task ID"] for row in rows}) == 2
    assert task_for("https://example.com/a")["status"] == "QUEUED"
    assert task_for("https://example.com/a")["command"] == "DISCOVER"
    assert task_for("https://example.com/b")["command"] == "DOWNLOAD"


def test_second_pass_is_a_noop(sheet):
    sheet_tasks.reconcile()
    sheet.calls.clear()

    summary = sheet_tasks.reconcile()

    assert writes(sheet) == [], "an unchanged sheet must receive no writes"
    assert summary["assigned"] == []
    assert summary["created"] == []
    assert summary["queued"] == []
    assert summary["parked"] == []


def test_ids_are_not_regenerated_for_existing_rows(sheet):
    sheet_tasks.reconcile()
    before = [row["Task ID"] for row in sheet_tasks.read_inbox()]
    sheet_tasks.reconcile()
    after = [row["Task ID"] for row in sheet_tasks.read_inbox()]
    assert before == after


def test_duplicate_id_is_parked(sheet):
    sheet_tasks.reconcile()
    original = sheet_tasks.read_inbox()[1]["Task ID"]  # row /b
    sheet.insert_row("INBOX", 3, [*ROW_B, original])

    sheet_tasks.reconcile()

    duplicate = 3  # zero-based index of sheet row 4
    assert sheet.cell("INBOX", duplicate, 8) == original
    assert sheet.cell("INBOX", duplicate, 4) == sheet_tasks.DUPLICATE_MESSAGE
    assert sheet.cell("INBOX", duplicate, 3) == "", "a duplicate must not receive a status"
    assert len([t for t in task_store.list_tasks() if t["task_id"] == original]) == 1

    sheet.calls.clear()
    sheet_tasks.reconcile()
    assert writes(sheet) == [], "the duplicate message is written once"


def test_duplicate_id_never_receives_a_status_write(sheet):
    sheet_tasks.reconcile()
    rows = sheet_tasks.read_inbox()
    task_id = rows[0]["Task ID"]
    sheet.insert_row("INBOX", 3, [*ROW_A, task_id])  # unmarked copy of /a
    task_store.enqueue(task_id)

    assert sheet_tasks.write_status(task_id, "IMPORTED", result="ok") is False

    owner = sheet.find_row("INBOX", 8, task_id)
    assert owner == 1
    assert sheet.cell("INBOX", 3, 3) == "", "no write may hit an ambiguous row"
    assert task_store.get_task(task_id)["status"] == "FAILED"
    assert task_store.has_event(task_id, "ROW_AMBIGUOUS")


def test_url_change_supersedes_and_issues_a_new_id(sheet):
    sheet_tasks.reconcile()
    old_id = sheet_tasks.read_inbox()[0]["Task ID"]

    sheet.update(range="'INBOX'!A2", body={"values": [["https://example.com/a2"]]})
    summary = sheet_tasks.reconcile()

    assert old_id in summary["superseded"]
    old = task_store.get_task(old_id)
    assert old["status"] == "SUPERSEDED"
    assert old["source_url"] == "https://example.com/a"

    row = sheet_tasks.read_inbox()[0]
    assert row["Task ID"] and row["Task ID"] != old_id
    new = task_store.get_task(row["Task ID"])
    assert new["source_url"] == "https://example.com/a2"
    assert new["status"] == "QUEUED"
    assert task_store.has_event(old_id, "ROW_LOST") is False


def test_status_write_follows_the_id_after_a_row_is_inserted(sheet):
    sheet_tasks.reconcile()
    task_id = sheet_tasks.read_inbox()[1]["Task ID"]  # /b

    sheet.insert_row("INBOX", 1, ["https://example.com/new", "YouTube", "", "", "", "", "", ""])

    assert sheet_tasks.write_status(task_id, "DOWNLOADED", result="ok", content_ids="abc") is True

    assert sheet.cell("INBOX", sheet.find_row("INBOX", 8, task_id), 3) == "DOWNLOADED"
    assert sheet.cell("INBOX", 1, 3) == "", "the inserted row must not receive another task's status"
    assert sheet.cell("INBOX", 2, 3) == "", "the stale row number must not be used"


def test_missing_row_is_recorded_once(sheet):
    sheet_tasks.reconcile()
    task_id = sheet_tasks.read_inbox()[0]["Task ID"]

    sheet.delete_row("INBOX", 1)
    first = sheet_tasks.reconcile()
    second = sheet_tasks.reconcile()

    assert task_id in first["lost"]
    assert second["lost"] == []
    lost = [e for e in task_store.events(task_id) if e["event"] == "ROW_LOST"]
    assert len(lost) == 1


def test_download_does_not_rediscover(sheet, monkeypatch):
    calls = []

    def unexpected(*args, **kwargs):
        calls.append(args)
        raise AssertionError("reconciliation must never discover a DOWNLOAD URL")

    monkeypatch.setattr("core.acquisition.discover_source", unexpected)

    sheet_tasks.reconcile()

    task = task_for("https://example.com/b")
    assert task["command"] == "DOWNLOAD"
    assert task["content_ids"] == ""
    assert calls == []


def test_a_new_command_reopens_a_finished_task(sheet):
    sheet_tasks.reconcile()
    task_id = task_for("https://example.com/a")["task_id"]
    assert task_store.claim("worker")["task_id"] == task_id
    task_store.complete(task_id, "worker", result="found 4 links", content_ids="AAA,BBB")

    sheet.update(range="'INBOX'!C2", body={"values": [["DOWNLOAD"]]})
    summary = sheet_tasks.reconcile()

    assert task_id in summary["reopened"]
    task = task_store.get_task(task_id)
    assert task["status"] == "QUEUED"
    assert task["command"] == "DOWNLOAD"
    assert task["content_ids"] == "AAA,BBB", "the discovered IDs survive the new phase"
    assert task_store.has_event(task_id, "REOPENED")


def test_the_same_command_again_reopens_a_finished_task(sheet):
    """DISCOVER, finish, DISCOVER again on the same row must run again."""
    sheet_tasks.reconcile()
    task_id = task_for("https://example.com/a")["task_id"]
    assert task_store.claim("worker")["task_id"] == task_id
    task_store.complete(task_id, "worker", result="no unseen links")
    # The worker's final write: outcome recorded, Command cleared.
    sheet.update(range="'INBOX'!C2:D2", body={"values": [["", "IMPORTED"]]})
    assert task_id not in sheet_tasks.reconcile()["reopened"]

    sheet.update(range="'INBOX'!C2", body={"values": [["DISCOVER"]]})
    summary = sheet_tasks.reconcile()

    assert task_id in summary["reopened"]
    task = task_store.get_task(task_id)
    assert task["status"] == "QUEUED"
    assert task["command"] == "DISCOVER"


def test_a_leftover_command_does_not_reopen_before_the_final_write(sheet):
    """Finished locally, but the sheet still shows the run: not a new request."""
    sheet_tasks.reconcile()
    task_id = task_for("https://example.com/a")["task_id"]
    assert task_store.claim("worker")["task_id"] == task_id
    sheet.update(range="'INBOX'!D2", body={"values": [["DISCOVERING"]]})
    task_store.complete(task_id, "worker", result="found 4 links")

    summary = sheet_tasks.reconcile()

    assert task_id not in summary["reopened"]
    assert task_store.get_task(task_id)["status"] == "DONE"


def test_cancel_stops_a_queued_task(sheet):
    sheet_tasks.reconcile()
    task_id = task_for("https://example.com/a")["task_id"]

    sheet.update(range="'INBOX'!C2", body={"values": [["CANCEL"]]})
    summary = sheet_tasks.reconcile()

    assert task_id in summary["cancelled"]
    assert task_store.get_task(task_id)["status"] == "CANCELLED"


def test_write_status_is_a_noop_when_nothing_changes(sheet):
    sheet_tasks.reconcile()
    task_id = sheet_tasks.read_inbox()[0]["Task ID"]
    sheet.calls.clear()

    assert sheet_tasks.write_status(task_id) is True

    assert writes(sheet) == []


def test_write_status_keeps_identical_content_ids(sheet):
    sheet_tasks.reconcile()
    task_id = sheet_tasks.read_inbox()[0]["Task ID"]

    sheet_tasks.write_status(task_id, "IMPORTED", result="4 links", content_ids="AAA,BBB")
    sheet_tasks.write_status(task_id, "DOWNLOADED", result="2 files")

    row = sheet.find_row("INBOX", 8, task_id)
    assert sheet.cell("INBOX", row, 3) == "DOWNLOADED"
    assert sheet.cell("INBOX", row, 4) == "2 files"
    assert sheet.cell("INBOX", row, 5) == "AAA,BBB"


def test_write_status_reports_a_missing_row(sheet):
    sheet_tasks.reconcile()
    task_id = sheet_tasks.read_inbox()[0]["Task ID"]

    sheet.delete_row("INBOX", 1)

    assert sheet_tasks.write_status(task_id, "IMPORTED") is False
    assert task_store.has_event(task_id, "ROW_LOST")


def test_empty_rows_are_ignored(sheet):
    sheet.insert_row("INBOX", 3, ["", "", "", "", "", "", "", ""])
    summary = sheet_tasks.reconcile()
    assert len(summary["assigned"]) == 2
    assert len(task_store.list_tasks()) == 2


def test_sheet_status_vocabulary():
    assert sheet_tasks.sheet_status("QUEUED", "DOWNLOAD") == "QUEUED"
    assert sheet_tasks.sheet_status("RUNNING", "DISCOVER") == "DISCOVERING"
    assert sheet_tasks.sheet_status("RUNNING", "DOWNLOAD") == "DOWNLOADING"
    assert sheet_tasks.sheet_status("DONE", "DISCOVER") == "IMPORTED"
    assert sheet_tasks.sheet_status("DONE", "DOWNLOAD") == "DOWNLOADED"
    assert sheet_tasks.sheet_status("DONE", "CANCEL") == "CANCELLED"
    assert sheet_tasks.sheet_status("FAILED", "DOWNLOAD") == "FAILED"
    assert sheet_tasks.sheet_status("STALLED", "DOWNLOAD") == "STALLED"
    assert sheet_tasks.sheet_status("SUPERSEDED", "DOWNLOAD") == "IMPORTED"


def test_dry_run_plans_without_writing(sheet):
    summary = sheet_tasks.reconcile(dry_run=True)

    assert summary["dry_run"] is True
    assert summary["assigned"] == ["dry-2", "dry-3"]
    assert summary["created"] == ["dry-2", "dry-3"]
    assert writes(sheet) == []
    assert task_store.list_tasks() == []
    assert [row["Task ID"] for row in sheet_tasks.read_inbox(ensure=False)] == ["", ""]

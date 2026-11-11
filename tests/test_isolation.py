"""Red tests for the row-isolation defects described in docs/sheets-audit.md.

The first two now describe implemented behaviour; the scan-slot test stays red
until Task 15 replaces the single control file.

Run every test for real with::

    python -m pytest tests/test_isolation.py --runxfail -q
"""
from __future__ import annotations


import pytest

import database
import sheet_tasks
import sheets_sync

HEADER = ["Source URL", "Platform", "Command", "Status", "Result", "Content IDs", "Submitted At", "Updated At"]
ROW_A = ["https://example.com/a", "YouTube", "DOWNLOAD", "QUEUED", "", "", "", ""]
ROW_B = ["https://example.com/b", "YouTube", "DOWNLOAD", "QUEUED", "", "", "", ""]


@pytest.fixture
def sheet(tmp_path, monkeypatch):
    from fake_sheets import FakeSheets

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "contentforge.db")
    database.initialize()
    fake = FakeSheets().add_tab("INBOX", [HEADER, ROW_A, ROW_B])
    monkeypatch.setattr(sheets_sync, "ensure_inbox", lambda: fake)
    monkeypatch.setattr(sheets_sync, "_cached_values", lambda range_name, ttl=5: fake.read_range(range_name))
    monkeypatch.setattr(sheets_sync, "_invalidate_reads", lambda *args, **kwargs: None)
    return fake


def test_inbox_row_exposes_stable_task_id(sheet):
    """Every inbox row must expose a Task ID that survives reordering."""
    sheet_tasks.assign_missing_ids()
    rows = sheets_sync.get_inbox_rows()

    assert rows, "the fixture must contain inbox rows"
    assert all(row["Task ID"] for row in rows), "INBOX rows must carry a stable Task ID"
    assert len({row["Task ID"] for row in rows}) == len(rows)


def test_status_write_follows_the_task_when_rows_shift(sheet):
    """A status update must reach its task even if a row was inserted above it."""
    sheet_tasks.assign_missing_ids()
    rows = sheets_sync.get_inbox_rows()
    target = next(row for row in rows if str(row["Source URL"]).endswith("/b"))
    task_id = target["Task ID"]

    # Meanwhile the user inserts a row above, pushing /b down by one.
    sheet.insert_row("INBOX", 1, ["https://example.com/new", "YouTube", "", "", "", "", "", ""])

    assert sheet_tasks.write_status(task_id, "DOWNLOADED", result="ok", content_ids="abc") is True

    moved_row = sheet.find_row("INBOX", 0, "https://example.com/b")
    assert sheet.cell("INBOX", moved_row, 3) == "DOWNLOADED", "status must follow the task, not the stale row number"
    assert sheet.cell("INBOX", 1, 3) == "", "the inserted row must not receive another task's status"
    assert sheet.cell("INBOX", 2, 3) == "QUEUED", "the /a row kept its own status"



def test_second_scan_request_does_not_destroy_the_first(monkeypatch, tmp_path):
    """Two queued profile scans must both remain recoverable (F1, fixed by Task 15)."""
    import instagram

    state_path = tmp_path / "state.json"
    control_path = tmp_path / "control.json"
    log_path = tmp_path / "worker.log"
    monkeypatch.setattr(instagram, "_worker_paths", lambda: (state_path, control_path, log_path))

    instagram.send_browser_action("scan_profile", "https://www.instagram.com/alpha/", task_id="t-alpha")
    instagram.send_browser_action("scan_profile", "https://www.instagram.com/beta/", task_id="t-beta")

    pending = [request["url"] for request in instagram.read_scan_requests()]

    assert pending == [
        "https://www.instagram.com/alpha/",
        "https://www.instagram.com/beta/",
    ], "each request keeps its own file, oldest first"
    assert not control_path.exists(), "scans no longer use the single control slot"

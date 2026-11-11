"""Red tests for the row-isolation defects described in docs/sheets-audit.md.

The first two now describe implemented behaviour; the scan-slot test stays red
until Task 15 replaces the single control file.

Run every test for real with::

    python -m pytest tests/test_isolation.py --runxfail -q
"""
from __future__ import annotations

import json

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



@pytest.mark.xfail(strict=True, reason="F1: one global scan slot loses the earlier request (contract §6, Task 15)")
def test_second_scan_request_does_not_destroy_the_first(monkeypatch, tmp_path):
    """Two queued profile scans must both remain recoverable."""
    import instagram

    state_path = tmp_path / "state.json"
    control_path = tmp_path / "control.json"
    log_path = tmp_path / "worker.log"
    monkeypatch.setattr(instagram, "_worker_paths", lambda: (state_path, control_path, log_path))

    instagram.send_browser_action("scan_profile", "https://www.instagram.com/alpha/")
    instagram.send_browser_action("scan_profile", "https://www.instagram.com/beta/")

    pending = control_path.read_text(encoding="utf-8") if control_path.exists() else ""
    request_dir = tmp_path / "scan_requests"
    if request_dir.is_dir():
        pending += "".join(path.read_text(encoding="utf-8") for path in request_dir.glob("*.json"))

    payload = json.loads(pending) if pending.strip().startswith("{") else {"raw": pending}
    if isinstance(payload, dict) and "requests" in payload:
        pending = json.dumps(payload["requests"])

    assert "alpha" in pending, "the first scan request must not be overwritten by the second"
    assert "beta" in pending, "the second scan request must be queued as well"

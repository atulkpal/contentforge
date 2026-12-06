"""A brand-new spreadsheet gets a working INBOX on the first pass.

Found while recording the launch reel (7 Dec 2026): every new tab got the
catalogue's 22 headings, the INBOX then overwrote only A:H, "Duration
(seconds)" was left in I1, the layout read as unknown, and the worker logged
"could not update the Worker Status cells" on every pass. Existing users'
sheets were older than that code, so only new users hit it.
"""
from __future__ import annotations

import config
import inbox_layout
import sheets_sync
from fake_sheets import FakeSheets

SHEET = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abc"


def _fresh(monkeypatch):
    fake = FakeSheets().add_tab("Sheet1", [])
    config.save(spreadsheet_id=SHEET)
    monkeypatch.setattr(sheets_sync, "_service", lambda *a, **k: fake)
    monkeypatch.setattr(sheets_sync, "_SCHEMA_READY", False)
    sheets_sync._READ_CACHE.clear()
    return fake


def test_a_new_spreadsheet_gets_the_new_inbox_layout(monkeypatch):
    fake = _fresh(monkeypatch)
    sheets_sync.ensure_inbox()
    grid = fake.read_range("'INBOX'!A1:O9")
    layout, reason = inbox_layout.classify(grid)
    assert layout == inbox_layout.NEW, reason
    assert grid[0][8] == inbox_layout.TASK_ID_HEADER
    assert "Duration (seconds)" not in grid[0]


def test_the_worker_status_cells_can_be_written_on_a_new_spreadsheet(monkeypatch):
    fake = _fresh(monkeypatch)
    sheets_sync.ensure_inbox()
    sheets_sync._READ_CACHE.clear()
    sheets_sync.set_control_status("IDLE", "Queue empty.")
    assert "IDLE" in str(fake.read_range("'INBOX'!K5:L8"))


def test_catalogue_tabs_still_get_the_catalogue_headings(monkeypatch):
    fake = _fresh(monkeypatch)
    sheets_sync._ensure_tab(fake, sheets_sync._sheet_map(fake), "ALL CONTENT")
    assert fake.read_range("'ALL CONTENT'!A1:V1")[0] == sheets_sync.HEADERS

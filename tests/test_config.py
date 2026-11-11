"""Task 24: configuration lives in data/config.json and applies without a restart."""
from __future__ import annotations

import os
import time

import config
import sheets_sync

SHEET = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abc"


def test_a_sheet_link_or_a_bare_id_is_accepted():
    url = f"https://docs.google.com/spreadsheets/d/{SHEET}/edit#gid=0"
    assert config.parse_spreadsheet_id(url) == SHEET
    assert config.parse_spreadsheet_id(f"  {SHEET}  ") == SHEET
    for bad in ("", "hello", "https://example.com/x", "short-id", "has spaces in it but is long enough ok"):
        assert config.parse_spreadsheet_id(bad) == ""


def test_nothing_configured_is_an_empty_value_not_a_crash():
    assert not config.CONFIG_FILE.exists()
    assert config.load() == {}
    assert config.spreadsheet_id() == ""


def test_saving_merges_and_is_picked_up_without_a_restart():
    config.save(spreadsheet_id=SHEET)
    assert config.spreadsheet_id() == SHEET
    config.save(other="kept")
    assert config.load() == {"spreadsheet_id": SHEET, "other": "kept"}
    # Another process (the UI) rewrites the file; this process sees it.
    time.sleep(0.01)
    config.CONFIG_FILE.write_text('{"spreadsheet_id": "%s"}' % ("Z" * 44), encoding="utf-8")
    os.utime(config.CONFIG_FILE, None)
    assert config.spreadsheet_id() == "Z" * 44


def test_the_environment_wins(monkeypatch):
    config.save(spreadsheet_id=SHEET)
    monkeypatch.setenv("CONTENTFORGE_SPREADSHEET_ID", "E" * 44)
    assert config.spreadsheet_id() == "E" * 44


def test_the_bridge_token_is_generated_once_and_kept():
    first = config.bridge_token()
    assert len(first) >= 30
    assert config.bridge_token() == first
    assert config.load()["bridge_token"] == first
    assert config.regenerate_bridge_token() != first


def test_switching_spreadsheet_drops_the_previous_sheets_cache():
    config.save(spreadsheet_id=SHEET)
    sheets_sync.spreadsheet_id()
    sheets_sync._READ_CACHE["'INBOX'!A:I"] = (time.monotonic(), [["old sheet"]])
    sheets_sync._SCHEMA_READY = True
    config.save(spreadsheet_id="Q" * 44)
    assert sheets_sync.spreadsheet_id() == "Q" * 44
    assert sheets_sync._READ_CACHE == {}
    assert sheets_sync._SCHEMA_READY is False


def test_the_worker_follows_the_configuration_each_pass(tmp_path, monkeypatch):
    import worker

    token = tmp_path / "token.json"
    monkeypatch.setattr(sheets_sync, "TOKEN_FILE", token)
    w = worker.Worker(lock_path=tmp_path / "w.lock", heartbeat_path=tmp_path / "hb.json")
    assert w.remote_enabled is False, "fresh install: no token, no sheet"
    token.write_text("{}", encoding="utf-8")
    assert w.remote_enabled is False, "signed in but no spreadsheet chosen"
    config.save(spreadsheet_id=SHEET)
    assert w.remote_enabled is True, "picked up without restarting the worker"

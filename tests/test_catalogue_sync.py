"""Catalogue mirroring: only changed creators, once per burst of tasks.

A full sync rewrote every creator tab after every task (two minutes on the
live library, 2026-11-12). These tests pin the partial sync and the deferral.
"""
from __future__ import annotations

import pytest

import database
import sheets_sync
import task_store
from core import acquisition
from test_worker_execution import Env


def asset(creator, code, platform="Instagram"):
    return {
        "platform": platform, "creator": creator, "requested_creator": creator,
        "title": code, "source_url": f"https://www.instagram.com/reel/{code}/",
        "extractor_id": code, "status": "Queued",
    }


@pytest.fixture
def sheet_calls(monkeypatch):
    calls = {"synced": [], "deleted": []}

    class Batch:
        def __init__(self, body):
            self.body = body

        def execute(self):
            calls["deleted"].extend(
                r["deleteSheet"]["sheetId"] for r in self.body["requests"] if "deleteSheet" in r
            )
            return {}

    headers = {"gone": sheets_sync.HEADERS, "my notes": ["Idea", "Date"]}

    class Got:
        def __init__(self, payload):
            self.payload = payload

        def execute(self):
            return self.payload

    class Values:
        def batchGet(self, spreadsheetId, ranges):  # noqa: N802
            titles = [r.split("'")[1] for r in ranges]
            return Got({"valueRanges": [{"values": [headers[t]]} if headers.get(t) else {} for t in titles]})

    class Spreadsheets:
        def batchUpdate(self, spreadsheetId, body):  # noqa: N802 - Google API name
            return Batch(body)

        def values(self):
            return Values()

    class Service:
        def spreadsheets(self):
            return Spreadsheets()

    tabs = {sheets_sync.MASTER_TAB: 0, sheets_sync.INBOX_TAB: 1, "alice": 2, "bob": 3, "gone": 4, "my notes": 5, "empty": 6}
    monkeypatch.setattr(sheets_sync, "_service", lambda: Service())
    monkeypatch.setattr(sheets_sync, "_sheet_map", lambda service: dict(tabs))
    monkeypatch.setattr(sheets_sync, "_ensure_tab", lambda service, tabs, title: tabs.get(title, 99))
    monkeypatch.setattr(sheets_sync, "ensure_inbox", lambda service=None: service)

    def sync_tab(service, title, rows):
        calls["synced"].append((title, sorted(r[0] for r in rows)))
        return 0, len(rows)

    monkeypatch.setattr(sheets_sync, "_sync_tab", sync_tab)
    return calls


LIBRARY = [asset("alice", "A1"), asset("alice", "A2"), asset("bob", "B1")]


def test_a_full_sync_rewrites_every_creator_and_removes_stale_tabs(sheet_calls):
    sheets_sync.sync_catalogue(LIBRARY)

    titles = [title for title, _ in sheet_calls["synced"]]
    assert titles == [sheets_sync.MASTER_TAB, "alice", "bob"]
    assert sheet_calls["deleted"] == [4], "only the emptied creator tab goes; the user's own tabs stay"


def test_a_partial_sync_touches_only_the_changed_creator(sheet_calls):
    sheets_sync.sync_catalogue(LIBRARY, only_content_ids={"B1"})

    assert sheet_calls["synced"] == [
        (sheets_sync.MASTER_TAB, ["A1", "A2", "B1"]),
        ("bob", ["B1"]),
    ]
    assert sheet_calls["deleted"] == [], "a partial sync never deletes a tab"


def test_a_partial_sync_with_nothing_changed_skips_every_creator_tab(sheet_calls):
    sheets_sync.sync_catalogue(LIBRARY, only_content_ids=set())

    assert [title for title, _ in sheet_calls["synced"]] == [sheets_sync.MASTER_TAB]


# -- the worker defers the sync until the queue drains ---------------------------


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def test_the_worker_syncs_once_after_the_burst_with_every_changed_id(env, monkeypatch):
    for n, code in enumerate(("AAA", "BBB"), 1):
        env.task(f"t{n}", f"https://example.com/{code}", "DISCOVER")
    monkeypatch.setattr(acquisition, "discover_source", lambda source, limit=500: [
        {"platform": "YouTube", "creator": "Chan", "title": source[-3:],
         "source_url": source, "extractor_id": source[-3:]},
    ])
    syncs = []
    w = env.worker(
        remote_enabled=True,
        catalogue_sync=lambda assets, only_content_ids=None: syncs.append(set(only_content_ids)),
    )
    monkeypatch.setattr(w, "control", lambda: "RUN")
    monkeypatch.setattr("sheet_tasks.reconcile", lambda dry_run=False: {})

    w.tick()
    assert syncs == [], "the second task must not wait for a catalogue write"
    w.tick()

    assert syncs == [{"AAA", "BBB"}]
    assert task_store.get_task("t2")["status"] == "DONE"


def test_a_failed_sync_is_retried_and_stopping_flushes(env, monkeypatch):
    env.task("t1", "https://example.com/AAA", "DISCOVER")
    monkeypatch.setattr(acquisition, "discover_source", lambda source, limit=500: [
        {"platform": "YouTube", "creator": "Chan", "title": "AAA",
         "source_url": source, "extractor_id": "AAA"},
    ])
    attempts = []

    def flaky(assets, only_content_ids=None):
        attempts.append(set(only_content_ids))
        if len(attempts) == 1:
            raise RuntimeError("Sheets quota")

    w = env.worker(remote_enabled=True, catalogue_sync=flaky)
    monkeypatch.setattr(w, "control", lambda: "RUN")
    monkeypatch.setattr("sheet_tasks.reconcile", lambda dry_run=False: {})

    w.tick()
    assert attempts == [{"AAA"}]
    assert w._dirty_content_ids == {"AAA"}, "a failed write is kept for the next try"

    w.started = True
    w.lock.acquired = False
    w.stop()
    assert attempts == [{"AAA"}, {"AAA"}]
    assert w._dirty_content_ids == set()
    assert database.get_assets()


def test_unchanged_rows_are_not_rewritten():
    new = ["ID1", "Instagram", "alice", "Reel", "u", "t", "", "", 82.0, 1500, "", "", "",
           "", "", "Queued", "", "2026-11-12T10:00:00+05:30", "", 1, 0, ""]
    shown = ["ID1", "Instagram", "alice", "Reel", "u", "t", "", "", "82", "1,500", "", "", "",
             "", "", "Queued", "", "2026-11-11T09:00:00+05:30", "", "1", "0"]

    assert not sheets_sync._row_changed(shown, new), "format, trimming and Last Synced are ignored"
    assert sheets_sync._row_changed(shown, new[:15] + ["Downloaded"] + new[16:])

"""Task 22: no status lands on the wrong row, even if the sheet is sorted mid-write.

The fake sheet is re-ordered at the worst moment: after the row was located
and written, before the write is confirmed. That is the only window left once
every write starts from a fresh read.
"""
from __future__ import annotations

import pytest

import sheet_tasks
import sheets_sync
import task_store
from test_worker_execution import HEADER, Env

A, B, C = (f"{n:032x}" for n in (0xA, 0xB, 0xC))


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    monkeypatch.setattr(sheets_sync, "ensure_inbox", lambda service=None: e.sheet)
    return e


def put(env, url, task_id, status="", command=""):
    env.sheet.insert_row("INBOX", 10 ** 6, [url, "YouTube", command, status, "", "", "2026-11-01", "", task_id])


def rows(env):
    return env.sheet._tabs["INBOX"]


def by_url(env, url):
    return next(r for r in rows(env)[1:] if r[0] == url)


def sort_once_during_write(monkeypatch, env, order):
    """Re-order the data rows the first time a write is being confirmed."""
    original = sheets_sync._inbox_row
    done = {}

    def confirm(service, row_number):
        if not done:
            done["sorted"] = True
            data = rows(env)[1:]
            data.sort(key=lambda r: order.index(r[0]))
            rows(env)[1:] = data
        return original(service, row_number)

    monkeypatch.setattr(sheets_sync, "_inbox_row", confirm)
    return done


def test_a_status_write_lands_on_the_task_s_row(env):
    put(env, "u/a", A, "QUEUED")
    put(env, "u/b", B, "QUEUED")
    assert sheet_tasks.write_status(B, "IMPORTED", result="done", content_ids="X1")
    assert by_url(env, "u/b")[3:6] == ["IMPORTED", "done", "X1"]
    assert by_url(env, "u/a")[3] == "QUEUED"


def test_a_sort_during_the_write_is_undone_and_the_right_row_updated(env, monkeypatch):
    put(env, "u/a", A, "QUEUED")
    put(env, "u/b", B, "DOWNLOADING", command="")
    put(env, "u/c", C, "QUEUED")
    before_a = list(by_url(env, "u/a"))
    before_c = list(by_url(env, "u/c"))
    sorted_ = sort_once_during_write(monkeypatch, env, ["u/c", "u/b", "u/a"])

    assert sheet_tasks.write_status(A, "FAILED", result="HTTP 404")

    assert sorted_, "the sort really happened mid-write"
    assert by_url(env, "u/a")[3:5] == ["FAILED", "HTTP 404"]
    assert by_url(env, "u/c") == before_c, "the row that moved into place got its values back"
    assert by_url(env, "u/b")[3] == "DOWNLOADING"
    assert before_a[6] == by_url(env, "u/a")[6], "Submitted At preserved"


def test_a_task_id_is_never_left_on_a_row_that_moved_in(env, monkeypatch):
    put(env, "u/a", "", command="DISCOVER")
    put(env, "u/b", B, "QUEUED")
    put(env, "u/c", "", command="DISCOVER")
    sort_once_during_write(monkeypatch, env, ["u/c", "u/b", "u/a"])

    assert sheets_sync.set_task_id(2, A, "u/a")

    assert by_url(env, "u/a")[8] == A
    assert by_url(env, "u/c")[8] == "", "the row sorted into row 2 keeps an empty ID"
    assert by_url(env, "u/b")[8] == B


def test_an_id_hint_pointing_at_a_moved_row_finds_the_row_by_url(env):
    put(env, "u/b", B, "QUEUED")
    put(env, "u/a", "", command="DISCOVER")
    assert sheets_sync.set_task_id(2, A, "u/a"), "row 2 is u/b now; u/a is found at row 3"
    assert by_url(env, "u/a")[8] == A
    assert by_url(env, "u/b")[8] == B


def test_duplicate_ids_never_receive_a_status(env):
    put(env, "u/a", A, "QUEUED")
    put(env, "u/a-copy", A, "QUEUED")
    task_store.create_task(A, "u/a", "DISCOVER", sheet_row=2)

    assert not sheet_tasks.write_status(A, "IMPORTED", result="x")
    assert by_url(env, "u/a")[3] == "QUEUED"
    assert by_url(env, "u/a-copy")[3] == "QUEUED"


def test_a_missing_row_is_reported_not_guessed(env):
    put(env, "u/a", A, "QUEUED")
    assert not sheet_tasks.write_status(C, "IMPORTED")
    assert by_url(env, "u/a")[3] == "QUEUED"


def test_an_unchanged_row_is_not_rewritten(env):
    put(env, "u/a", A, "IMPORTED")
    by_url(env, "u/a")[4] = "done"
    writes_before = sum(1 for c in env.sheet.calls if c[0] == "update")
    assert sheet_tasks.write_status(A, "IMPORTED", result="done", content_ids="")
    assert sum(1 for c in env.sheet.calls if c[0] == "update") == writes_before


def test_no_code_writes_inbox_status_by_a_remembered_row_number():
    import inspect

    assert not hasattr(sheets_sync, "update_inbox_row")
    source = inspect.getsource(sheet_tasks)
    assert "update_inbox_row" not in source
    assert HEADER[8] == "Task ID"


def test_a_write_that_landed_before_the_sort_is_kept_not_retried(env, monkeypatch):
    put(env, "u/a", A, "QUEUED")
    put(env, "u/b", B, "QUEUED")
    sort_once_during_write(monkeypatch, env, ["u/b", "u/a"])
    writes = []
    original = env.sheet.values().update

    def count(**kwargs):
        writes.append(kwargs["range"])
        return original(**kwargs)

    monkeypatch.setattr(env.sheet.values().__class__, "update", lambda self, **kw: count(**kw))
    assert sheet_tasks.write_status(A, "IMPORTED", result="ok")
    assert by_url(env, "u/a")[3:5] == ["IMPORTED", "ok"]
    assert by_url(env, "u/b")[3] == "QUEUED"
    assert len(writes) == 1, "u/b was never touched, so nothing was put back or rewritten"

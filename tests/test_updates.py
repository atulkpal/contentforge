"""The worker finds downloader updates itself and installs them only after a yes."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

import config
import sheets_sync
import worker
from core import updates
from test_worker import make_worker, state  # noqa: F401

HAVE = {"yt-dlp": "2026.10.26", "gallery-dl": "1.32.19"}
NEW = {"yt-dlp": "2026.12.12", "gallery-dl": "1.32.19"}
FOUND = {"yt-dlp": ("2026.10.26", "2026.12.12")}


@pytest.fixture
def pypi(monkeypatch):
    asked = []
    monkeypatch.setattr(updates, "installed_version", HAVE.get)
    monkeypatch.setattr(updates, "latest_version", lambda name: asked.append(name) or NEW[name])
    return asked


@pytest.fixture
def installed(monkeypatch):
    calls = []
    monkeypatch.setattr(updates, "install", calls.append)
    return calls


@pytest.fixture
def panel(monkeypatch):
    """The Sheet's control panel, without a Sheet."""
    cells = {"Global Command": "RUN", "status": None}
    monkeypatch.setattr("sheet_tasks.reconcile", lambda dry_run=False: {})
    monkeypatch.setattr(sheets_sync, "get_sheet_actions", lambda: [])
    monkeypatch.setattr(sheets_sync, "get_settings", lambda: {"batch_size": 10})
    monkeypatch.setattr(sheets_sync, "get_control", lambda: dict(cells))
    monkeypatch.setattr(sheets_sync, "set_global_command", lambda v: cells.update({"Global Command": v}))
    monkeypatch.setattr(sheets_sync, "set_control_status", lambda *v: cells.update(status=v))
    return cells


def test_it_looks_once_a_day_and_installs_nothing_by_itself(state, pypi, installed):  # noqa: F811
    w = make_worker(state)
    w.tick()
    w.tick()
    assert pypi == ["yt-dlp", "gallery-dl"]
    assert updates.available() == FOUND
    assert installed == [] and not w.restart_requested


def test_the_sheet_asks_and_update_is_the_yes(state, panel, pypi, installed):  # noqa: F811
    w = make_worker(state, remote_enabled=True)
    w.tick()
    assert "yt-dlp 2026.10.26 → 2026.12.12" in panel["status"][1]
    assert "Set Global Command to UPDATE" in panel["status"][1]
    assert installed == []

    panel["Global Command"] = "UPDATE"
    w._last_update_look = float("-inf")
    w.tick()
    assert installed == [FOUND]
    assert panel["Global Command"] == "RUN"
    assert w.restart_requested and w.stop_event.is_set()


def test_a_paused_worker_is_paused_again_after_the_update(state, panel, pypi, installed):  # noqa: F811
    panel["Global Command"] = "PAUSE"
    w = make_worker(state, remote_enabled=True)
    w.tick()
    panel["Global Command"] = "UPDATE"
    w._last_update_look = float("-inf")
    w.tick()
    assert installed == [FOUND] and panel["Global Command"] == "PAUSE"


def test_the_button_in_the_app_is_a_yes_too(state, pypi, installed):  # noqa: F811
    updates.request_install()
    w = make_worker(state)
    w.tick()
    assert installed == [FOUND] and w.restart_requested
    assert not updates.install_requested()


def test_a_failed_update_is_reported_once_and_the_worker_carries_on(state, pypi, monkeypatch):  # noqa: F811
    tries = []

    def broken(found):
        tries.append(found)
        raise RuntimeError("no disk space")

    monkeypatch.setattr(updates, "install", broken)
    updates.request_install()
    w = make_worker(state)
    w.tick()
    w.tick()
    assert len(tries) == 1 and not w.restart_requested
    assert "no disk space" in updates.last_result()


def test_offline_is_quiet_and_tried_again_after_an_hour(state):  # noqa: F811
    make_worker(state).tick()
    assert updates.available() == {} and not updates.check_due()
    updates.write_json_atomic(updates.STATE_FILE, {"checked_at": time.time() - 3700, "check_failed": True})
    assert updates.check_due()


def test_a_batch_that_failed_completely_brings_the_look_forward():
    updates.write_json_atomic(updates.STATE_FILE, {"checked_at": time.time() - 3700})
    assert not updates.check_due()
    assert updates.check_due(urgent=True)


def test_the_daily_look_can_be_turned_off(state, pypi):  # noqa: F811
    config.save(update_check=False)
    make_worker(state).tick()
    assert pypi == []


def test_a_dry_run_neither_looks_nor_installs(state, pypi, installed):  # noqa: F811
    updates.request_install()
    make_worker(state, dry_run=True).tick()
    assert pypi == [] and installed == []


def test_versions_are_compared_as_numbers_not_text(monkeypatch):
    monkeypatch.setattr(updates, "installed_version", {"yt-dlp": "2026.9.30", "gallery-dl": "1.33.0"}.get)
    updates.write_json_atomic(updates.STATE_FILE, {"latest": {"yt-dlp": "2026.12.12", "gallery-dl": "1.32.23"}})
    assert updates.available() == {"yt-dlp": ("2026.9.30", "2026.12.12")}


def test_a_broken_new_version_is_rolled_back(monkeypatch):
    pinned = []

    def run(*args):
        if "pip" in args:
            pinned.append(args[-1])
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if pinned[-1].endswith("2026.12.12"):
            return SimpleNamespace(returncode=1, stdout="", stderr="ImportError: boom")
        return SimpleNamespace(returncode=0, stderr="",
                               stdout='{"yt-dlp": "2026.10.26", "gallery-dl": "1.32.19"}')

    monkeypatch.setattr(updates, "_run", run)
    with pytest.raises(RuntimeError, match="boom"):
        updates.install(FOUND)
    assert pinned == ["yt-dlp[default]==2026.12.12", "yt-dlp[default]==2026.10.26"]


@pytest.mark.parametrize("code, alive, taken", [(0, True, True), (1, True, False), (0, False, False)])
def test_the_logon_task_restarts_the_worker_when_there_is_one(monkeypatch, code, alive, taken):
    monkeypatch.setattr(updates.os, "name", "nt")
    monkeypatch.setattr(updates, "pid_alive", lambda pid: False)
    monkeypatch.setattr(updates.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=code))
    assert updates.hand_over(1, lambda: alive, grace=0.05, sleep=lambda s: time.sleep(0.01)) is taken


def test_the_successor_steps_aside_when_the_task_took_over(monkeypatch):
    monkeypatch.setattr(worker, "configure_logging", lambda **k: None)
    monkeypatch.setattr(updates, "hand_over", lambda pid, alive: True)
    monkeypatch.setattr(worker, "Worker", lambda **k: pytest.fail("a second worker was created"))
    assert worker.main(["--replace", "1"]) == 0

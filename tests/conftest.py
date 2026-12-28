"""Suite-wide guards.

No test may launch the real Instagram browser or touch the scan queue under
the live ``data/`` folder. Tests that need a browser use a fake instead.
"""
from __future__ import annotations

import pytest

import instagram


@pytest.fixture(autouse=True)
def _isolate_instagram_browser(tmp_path, monkeypatch):
    browser_dir = tmp_path / "browser"
    browser_dir.mkdir()
    paths = (
        browser_dir / "instagram_browser_state.json",
        browser_dir / "instagram_browser_control.json",
        browser_dir / "instagram_browser_worker.log",
    )
    monkeypatch.setattr(instagram, "_worker_paths", lambda: paths)

    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to launch the real Instagram browser")

    monkeypatch.setattr(instagram, "start_browser_session", refuse)
    return browser_dir


@pytest.fixture(autouse=True)
def _isolate_updates(tmp_path, monkeypatch):
    """No test asks PyPI, runs pip, or restarts a worker."""
    from core import updates

    monkeypatch.setattr(updates, "STATE_FILE", tmp_path / "updates.json")
    monkeypatch.setattr(updates, "REQUEST_FILE", tmp_path / "update_request.json")

    def offline(name):
        raise OSError("offline in tests")

    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to change this PC's installation")

    monkeypatch.setattr(updates, "latest_version", offline)
    monkeypatch.setattr(updates, "_run", refuse)
    monkeypatch.setattr(updates, "spawn_successor", refuse)


@pytest.fixture(autouse=True)
def _isolate_config(tmp_path, monkeypatch):
    """No test reads or writes the real data/config.json."""
    import config

    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.delenv("CONTENTFORGE_SPREADSHEET_ID", raising=False)
    config._cache.update(stamp=None, values={})
    yield
    config._cache.update(stamp=None, values={})

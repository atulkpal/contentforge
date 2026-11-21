"""Task 11: the acquisition core runs without Streamlit and keeps the old rules."""
from __future__ import annotations

import json

import pytest

import core.acquisition as acquisition
import database


@pytest.fixture
def catalogue(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "contentforge.db")
    database.initialize()
    return database


def make_asset(catalogue, **overrides):
    item = {
        "platform": "YouTube",
        "creator": "channel",
        "title": "A video",
        "source_url": "https://www.youtube.com/watch?v=AAA",
        "extractor_id": "AAA",
        "metadata_json": json.dumps({"id": "AAA"}),
    }
    item.update(overrides)
    assert catalogue.add_asset(item) is True
    return catalogue.get_assets()[0]


def test_select_assets_matches_each_identifier(catalogue):
    asset = make_asset(catalogue)
    assert acquisition.select_assets([asset], ["AAA"]) == [asset]
    assert acquisition.select_assets([asset], ["https://www.youtube.com/watch?v=AAA"]) == [asset]


def test_select_assets_with_no_ids_selects_nothing(catalogue):
    asset = make_asset(catalogue)
    assert acquisition.select_assets([asset], []) == []
    assert acquisition.select_assets([asset], ["", "  "]) == []


def test_select_assets_ignores_unrelated_rows(catalogue):
    asset = make_asset(catalogue)
    assert acquisition.select_assets([asset], ["ZZZ"]) == []


def test_import_items_reports_counts_and_ids(catalogue):
    items = [
        {"platform": "Instagram", "creator": "a", "source_url": "https://www.instagram.com/reel/AAA/", "extractor_id": "AAA"},
        {"platform": "Instagram", "creator": "a", "source_url": "https://www.instagram.com/reel/BBB/", "extractor_id": "BBB"},
    ]
    first = acquisition.import_items(items)
    assert first == {"added": 2, "skipped": 0, "ids": ["AAA", "BBB"]}
    second = acquisition.import_items(items)
    assert second == {"added": 0, "skipped": 2, "ids": ["AAA", "BBB"]}


def test_import_items_skips_duplicate_url_routes(catalogue):
    base = {"platform": "Instagram", "creator": "a", "extractor_id": "XYZ"}
    first = acquisition.import_items([{**base, "source_url": "https://www.instagram.com/p/XYZ/"}])
    second = acquisition.import_items([{**base, "source_url": "https://www.instagram.com/reel/XYZ/"}])
    assert first["added"] == 1
    assert second["added"] == 0
    assert len(catalogue.get_assets()) == 1


def test_discover_source_uses_a_single_discovery_call(monkeypatch):
    calls = []

    def fake(url, limit, browser_cookies, cookies_file):
        calls.append((url, limit, browser_cookies, cookies_file))
        return [{"source_url": url}]

    monkeypatch.setattr(acquisition, "discover_url", fake)
    result = acquisition.discover_source("https://example.com/x", 25)
    assert result == [{"source_url": "https://example.com/x"}]
    assert calls == [("https://example.com/x", 25, False, None)]


def test_download_one_marks_downloaded(catalogue, tmp_path, monkeypatch):
    asset = make_asset(catalogue)
    media = tmp_path / "video.mp4"
    media.write_bytes(b"data")
    monkeypatch.setattr(acquisition, "download_asset", lambda *args, **kwargs: str(media))

    path, error = acquisition.download_one(asset)
    assert error is None
    assert path == str(media)
    stored = catalogue.get_assets()[0]
    assert stored["status"] == "Downloaded"
    assert stored["file_path"] == str(media)
    assert stored["error"] is None


def test_download_one_records_failure_and_continues(catalogue, monkeypatch):
    asset = make_asset(catalogue)

    def boom(*args, **kwargs):
        raise RuntimeError("network down")

    monkeypatch.setattr(acquisition, "download_asset", boom)
    path, error = acquisition.download_one(asset)
    assert path is None
    assert isinstance(error, RuntimeError)
    stored = catalogue.get_assets()[0]
    assert stored["status"] == "Failed"
    assert "network down" in stored["error"]


def test_download_one_rejects_a_missing_file(catalogue, monkeypatch):
    asset = make_asset(catalogue)
    monkeypatch.setattr(acquisition, "download_asset", lambda *args, **kwargs: "C:/does/not/exist.mp4")
    path, error = acquisition.download_one(asset)
    assert path is None
    assert "verifiable media file" in str(error)
    assert catalogue.get_assets()[0]["status"] == "Failed"


def test_run_batch_stops_between_files(catalogue, monkeypatch):
    assets = [
        make_asset(catalogue, source_url="https://www.youtube.com/watch?v=A1", extractor_id="A1"),
        make_asset(catalogue, source_url="https://www.youtube.com/watch?v=A2", extractor_id="A2"),
    ]
    asset = assets[0]
    seen = []

    def fake_download(row):
        seen.append(row["extractor_id"])
        return "path", None

    monkeypatch.setattr(acquisition, "download_one", fake_download)
    calls = {"n": 0}

    def should_stop():
        calls["n"] += 1
        return calls["n"] > 1

    results = acquisition.run_batch(assets, should_stop=should_stop, pause=0)
    assert len(results) == 1
    assert seen == [asset["extractor_id"]]


def test_arrange_batch_is_sequential(catalogue, monkeypatch):
    assets = [
        make_asset(catalogue, source_url="https://www.youtube.com/watch?v=B1", extractor_id="B1"),
        make_asset(catalogue, source_url="https://www.youtube.com/watch?v=B2", extractor_id="B2"),
    ]
    order = []
    monkeypatch.setattr(acquisition, "download_one", lambda row: (order.append(row["extractor_id"]) or ("p", None)))
    progress = []
    results = acquisition.run_batch(assets, on_file=lambda i, n, a, p, e: progress.append((i, n)), pause=0)
    assert order == ["B1", "B2"]
    assert progress == [(1, 2), (2, 2)]
    assert len(results) == 2


def test_one_youtube_video_under_two_urls_is_catalogued_once(tmp_path, monkeypatch):
    import database
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "yt.db")
    database.initialize()
    base = {"platform": "YouTube", "creator": "Chan", "title": "Clip"}
    assert database.add_asset({**base, "source_url": "https://www.youtube.com/shorts/AbC123", "extractor_id": "AbC123"})
    assert not database.add_asset({**base, "source_url": "https://www.youtube.com/watch?v=AbC123", "extractor_id": "AbC123"})
    assert database.add_asset({**base, "source_url": "https://www.youtube.com/watch?v=abc123", "extractor_id": "abc123"}), \
        "YouTube IDs differ by case"
    assert len(database.get_assets()) == 2

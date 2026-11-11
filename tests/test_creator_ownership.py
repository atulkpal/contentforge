"""Contract §10: the requested creator owns the asset; coauthors stay metadata."""
from __future__ import annotations

import json
import sqlite3

import pytest

import database
from creator_identity import coauthor_names, owner_of, should_reown


@pytest.fixture
def catalogue(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "contentforge.db")
    database.initialize()
    return database


def item(**overrides):
    base = {
        "platform": "Instagram",
        "creator": "author_account",
        "requested_creator": "requested_account",
        "title": "Instagram Reel XYZ",
        "source_url": "https://www.instagram.com/reel/XYZ/",
        "extractor_id": "XYZ",
        "metadata_json": json.dumps({"shortcode": "XYZ", "username": "author_account"}),
    }
    base.update(overrides)
    return base


def rows(catalogue):
    with catalogue.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM assets ORDER BY id")]


def test_owner_prefers_the_requested_creator():
    assert owner_of({"requested_creator": "asked_for", "creator": "author"}) == "asked_for"
    assert owner_of({"requested_creator": None, "creator": "author"}) == "author"
    assert owner_of({"creator": ""}) == "Unknown Creator"
    assert owner_of({}) == "Unknown Creator"


def test_repair_only_runs_without_a_requested_creator():
    assert should_reown({"requested_creator": None, "creator": "author"}) is True
    assert should_reown({"creator": "author"}) is True
    assert should_reown({"requested_creator": "asked_for", "creator": "author"}) is False


def test_coauthors_are_deduplicated():
    meta = {"coauthors": [{"username": "a"}, {"username": "A"}, {"username": ""}, "b", {"id": 1}]}
    assert coauthor_names(meta) == ["a", "b"]
    assert coauthor_names({}) == []


def test_requested_creator_is_stored(catalogue):
    assert catalogue.add_asset(item()) is True
    row = rows(catalogue)[0]
    assert row["requested_creator"] == "requested_account"
    assert row["creator"] == "author_account"


def test_coauthors_never_become_the_creator(catalogue):
    meta = {"coauthors": [{"username": "someone_else"}]}
    catalogue.add_asset(item(metadata_json=json.dumps(meta)))
    row = rows(catalogue)[0]
    assert row["creator"] == "author_account"
    assert coauthor_names(json.loads(row["metadata_json"])) == ["someone_else"]


def test_two_url_routes_are_one_row(catalogue):
    assert catalogue.add_asset(item(source_url="https://www.instagram.com/p/XYZ/")) is True
    assert catalogue.add_asset(item(source_url="https://www.instagram.com/reel/XYZ/")) is False
    found = rows(catalogue)
    assert len(found) == 1
    assert found[0]["source_url"] == "https://www.instagram.com/p/XYZ/"
    assert catalogue.find_duplicate_shortcodes() == []


def test_dedupe_is_case_insensitive(catalogue):
    assert catalogue.add_asset(item(extractor_id="XYZ")) is True
    assert catalogue.add_asset(item(extractor_id="xyz", source_url="https://www.instagram.com/reel/xyz/")) is False
    assert len(rows(catalogue)) == 1


def test_unknown_shortcode_is_not_deduplicated(catalogue):
    assert catalogue.add_asset(item(extractor_id=None, source_url="https://www.instagram.com/reel/ONE/")) is True
    assert catalogue.add_asset(item(extractor_id=None, source_url="https://www.instagram.com/reel/TWO/")) is True
    assert len(rows(catalogue)) == 2


def test_duplicate_report_is_read_only(catalogue):
    # Simulate the one legacy pair that predates the dedupe.
    with catalogue.connect() as conn:
        for url in ("https://www.instagram.com/p/OLD/", "https://www.instagram.com/reel/OLD/"):
            conn.execute(
                "INSERT INTO assets (platform, creator, title, source_url, extractor_id) VALUES (?,?,?,?,?)",
                ("Instagram", "creator_a", "legacy", url, "OLD"),
            )
    before = len(rows(catalogue))
    report = catalogue.find_duplicate_shortcodes()
    assert len(report) == 1
    assert report[0]["shortcode"] == "old"
    assert report[0]["rows"] == 2
    assert len(rows(catalogue)) == before


def test_existing_row_is_not_rewritten_on_collision(catalogue):
    catalogue.add_asset(item(creator="author_account", requested_creator=None))
    with catalogue.connect() as conn:
        conn.execute("UPDATE assets SET status='Downloaded', file_path='C:/media/XYZ.mp4' WHERE extractor_id='XYZ'")
    assert catalogue.add_asset(item(creator="other_author", requested_creator="other_request")) is False
    row = rows(catalogue)[0]
    assert row["creator"] == "author_account"
    assert row["requested_creator"] is None
    assert row["status"] == "Downloaded"
    assert row["file_path"] == "C:/media/XYZ.mp4"


def test_migration_leaves_requested_creator_null(catalogue):
    # initialize() was already called by the fixture; a second call must not fill it in.
    catalogue.initialize()
    with sqlite3.connect(catalogue.DB_PATH) as conn:
        assert conn.execute("SELECT COUNT(*) FROM assets WHERE requested_creator IS NOT NULL").fetchone()[0] == 0

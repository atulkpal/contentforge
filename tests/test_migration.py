"""Task 9: the migration is additive, idempotent, and preserves every row.

The tests build a database with the pre-migration schema, migrate it, and
compare. They never open the live ``data/contentforge.db`` except through an
explicit read-only copy, which is skipped when the file is absent (as in CI).
"""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

import database

ROOT = Path(__file__).resolve().parents[1]
LIVE_DB = ROOT / "data" / "contentforge.db"

# Columns that existed before the migration. status/error/updated_at are
# excluded because initialize() legitimately recovers interrupted downloads.
STABLE = (
    "id", "platform", "creator", "title", "source_url", "extractor_id",
    "upload_date", "duration", "view_count", "description", "thumbnail",
    "file_path", "metadata_json", "created_at",
)

OLD_SCHEMA = """
CREATE TABLE assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL DEFAULT 'Unknown',
    creator TEXT,
    title TEXT,
    source_url TEXT NOT NULL UNIQUE,
    extractor_id TEXT,
    upload_date TEXT,
    duration INTEGER,
    view_count INTEGER,
    description TEXT,
    thumbnail TEXT,
    status TEXT NOT NULL DEFAULT 'Queued',
    file_path TEXT,
    metadata_json TEXT,
    error TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE integration_state (
    key TEXT PRIMARY KEY, value TEXT, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    entity_id TEXT,
    details TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

ROWS = [
    ("Instagram", "creator_a", "Instagram Reel AAA", "https://www.instagram.com/reel/AAA/", "AAA", "Downloaded", "C:/downloads/AAA.mp4"),
    ("Instagram", "creator_b", "Instagram Post BBB", "https://www.instagram.com/p/BBB/", "BBB", "Queued", None),
    ("YouTube", "channel_c", "A video", "https://www.youtube.com/watch?v=CCC", "CCC", "Downloaded", "C:/downloads/CCC.mp4"),
    ("Instagram", "creator_d", "Interrupted", "https://www.instagram.com/reel/DDD/", "DDD", "In Progress", "C:/downloads/DDD.mp4"),
]


def build_old_database(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SCHEMA)
    for platform, creator, title, url, extractor, status, file_path in ROWS:
        conn.execute(
            "INSERT INTO assets (platform, creator, title, source_url, extractor_id, status, file_path) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (platform, creator, title, url, extractor, status, file_path),
        )
    conn.commit()
    conn.close()


def digest(conn: sqlite3.Connection) -> str:
    h = hashlib.sha256()
    for row in conn.execute(f"SELECT {', '.join(STABLE)} FROM assets ORDER BY id"):
        h.update(repr(tuple(row)).encode("utf-8", "replace"))
    return h.hexdigest()


def table_names(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def index_names(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}


def copy_database(source: Path, target: Path) -> None:
    """Copy through SQLite so a live WAL file cannot be missed."""
    src = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
    dst = sqlite3.connect(target)
    try:
        with dst:
            src.backup(dst)
    finally:
        dst.close()
        src.close()


@pytest.fixture
def migrated(tmp_path, monkeypatch):
    path = tmp_path / "contentforge.db"
    build_old_database(path)
    monkeypatch.setattr(database, "DB_PATH", path)
    with sqlite3.connect(path) as conn:
        before_digest = digest(conn)
        before_statuses = [tuple(r) for r in conn.execute("SELECT id, status FROM assets ORDER BY id")]
    database.initialize()
    with sqlite3.connect(path) as conn:
        yield {
            "path": path,
            "conn": conn,
            "before_digest": before_digest,
            "before_statuses": before_statuses,
        }


def test_existing_rows_are_unchanged(migrated):
    conn = migrated["conn"]
    assert conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == len(ROWS)
    assert digest(conn) == migrated["before_digest"], "the migration must not rewrite existing columns"


def test_initialize_leaves_a_live_download_alone(migrated):
    """The UI runs initialize() on every rerun; it must not touch In Progress."""
    conn = migrated["conn"]
    assert conn.execute("SELECT status FROM assets WHERE id = 4").fetchone()[0] == "In Progress"


def test_interrupted_download_is_recovered_once_by_the_worker(migrated):
    conn = migrated["conn"]
    assert database.recover_interrupted_downloads() == 1
    assert database.recover_interrupted_downloads() == 0
    status, error = conn.execute("SELECT status, error FROM assets WHERE id = 4").fetchone()
    assert status == "Queued"
    assert error == "Recovered after interrupted session"
    # The other rows keep their status exactly.
    expected = [row for row in migrated["before_statuses"] if row[0] != 4]
    actual = [tuple(r) for r in conn.execute("SELECT id, status FROM assets WHERE id != 4 ORDER BY id")]
    assert actual == expected


def test_new_schema_exists(migrated):
    conn = migrated["conn"]
    assert {"inbox_tasks", "task_events"} <= table_names(conn)
    assert {"idx_inbox_tasks_status", "idx_task_events_task", "idx_assets_instagram_shortcode"} <= index_names(conn)


def test_requested_creator_is_null_on_every_existing_row(migrated):
    conn = migrated["conn"]
    assert "requested_creator" in {row[1] for row in conn.execute("PRAGMA table_info(assets)")}
    non_null = conn.execute("SELECT COUNT(*) FROM assets WHERE requested_creator IS NOT NULL").fetchone()[0]
    assert non_null == 0, "no existing row may be backfilled"


def test_wal_is_enabled(migrated):
    conn = migrated["conn"]
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"


def test_second_run_is_a_noop(migrated):
    conn = migrated["conn"]
    before = digest(conn)
    before_tables = table_names(conn)
    before_indexes = index_names(conn)
    database.initialize()
    conn2 = sqlite3.connect(migrated["path"])
    try:
        assert digest(conn2) == before
        assert table_names(conn2) == before_tables
        assert index_names(conn2) == before_indexes
        assert conn2.execute("SELECT COUNT(*) FROM inbox_tasks").fetchone()[0] == 0
    finally:
        conn2.close()


def test_task_tables_accept_a_row(migrated):
    conn = migrated["conn"]
    conn.execute(
        "INSERT INTO inbox_tasks (task_id, source_url, command) VALUES (?, ?, ?)",
        ("abc123", "https://example.com/x", "DISCOVER"),
    )
    conn.execute("INSERT INTO task_events (task_id, event) VALUES (?, ?)", ("abc123", "created"))
    row = conn.execute("SELECT status, attempt, content_ids, result FROM inbox_tasks WHERE task_id='abc123'").fetchone()
    assert tuple(row) == ("RECEIVED", 0, "", "")
    conn.rollback()


def test_empty_database_bootstraps(tmp_path, monkeypatch):
    path = tmp_path / "fresh.db"
    monkeypatch.setattr(database, "DB_PATH", path)
    database.initialize()
    with sqlite3.connect(path) as conn:
        assert {"assets", "inbox_tasks", "task_events"} <= table_names(conn)
        assert conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == 0
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"


@pytest.mark.skipif(not LIVE_DB.exists(), reason="live catalogue is not present in this checkout")
def test_live_database_copy_migrates_cleanly(tmp_path, monkeypatch):
    copy = tmp_path / "live-copy.db"
    copy_database(LIVE_DB, copy)
    monkeypatch.setattr(database, "DB_PATH", copy)
    with sqlite3.connect(copy) as conn:
        before_rows = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
        before_digest = digest(conn)
        in_progress = conn.execute("SELECT COUNT(*) FROM assets WHERE status='In Progress'").fetchone()[0]
        columns = {row[1] for row in conn.execute("PRAGMA table_info(assets)")}
        owned_before = (
            conn.execute("SELECT COUNT(*) FROM assets WHERE requested_creator IS NOT NULL").fetchone()[0]
            if "requested_creator" in columns else 0
        )
    database.initialize()
    with sqlite3.connect(copy) as conn:
        assert conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == before_rows
        assert digest(conn) == before_digest
        # Migration never backfills ownership; only real imports set it.
        assert conn.execute(
            "SELECT COUNT(*) FROM assets WHERE requested_creator IS NOT NULL"
        ).fetchone()[0] == owned_before
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    if in_progress == 0:
        with sqlite3.connect(copy) as conn:
            assert conn.execute("SELECT COUNT(*) FROM assets WHERE error='Recovered after interrupted session'").fetchone()[0] == 0

import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data" / "contentforge.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

def connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn

def initialize():
    with connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS assets (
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
            )
        """)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(assets)")}
        if "error" not in columns:
            conn.execute("ALTER TABLE assets ADD COLUMN error TEXT")
        if "file_path" not in columns:
            conn.execute("ALTER TABLE assets ADD COLUMN file_path TEXT")
        conn.execute("""CREATE TABLE IF NOT EXISTS integration_state (
            key TEXT PRIMARY KEY, value TEXT, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            entity_id TEXT,
            details TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        # Recover interrupted downloads after an application or PC restart.
        conn.execute("UPDATE assets SET status='Queued', error='Recovered after interrupted session', updated_at=CURRENT_TIMESTAMP WHERE status='In Progress'")

def add_asset(item):
    with connect() as conn:
        cur = conn.execute("""
            INSERT OR IGNORE INTO assets
            (platform, creator, title, source_url, extractor_id, upload_date,
             duration, view_count, description, thumbnail, metadata_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            item.get("platform") or "Unknown", item.get("creator"),
            item.get("title") or "Untitled", item["source_url"],
            item.get("extractor_id"), item.get("upload_date"),
            item.get("duration"), item.get("view_count"),
            item.get("description"), item.get("thumbnail"),
            item.get("metadata_json")
        ))
        return cur.rowcount == 1

def get_assets():
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM assets ORDER BY created_at DESC, id DESC"
        ).fetchall()]

def get_queued_assets():
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM assets WHERE status='Queued' ORDER BY id"
        ).fetchall()]

def get_failed_assets():
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM assets WHERE status='Failed' ORDER BY id"
        ).fetchall()]

def update_asset_status(asset_id, status, file_path=None, error=None):
    with connect() as conn:
        conn.execute("""
            UPDATE assets SET status=?, file_path=COALESCE(?, file_path),
            error=?, updated_at=CURRENT_TIMESTAMP WHERE id=?
        """, (status, file_path, error, asset_id))

def get_stats():
    with connect() as conn:
        row = conn.execute("""
            SELECT COUNT(*) AS total,
            SUM(CASE WHEN status='Queued' THEN 1 ELSE 0 END) AS queued,
            SUM(CASE WHEN status='Downloaded' THEN 1 ELSE 0 END) AS downloaded,
            SUM(CASE WHEN status='Failed' THEN 1 ELSE 0 END) AS failed
            FROM assets
        """).fetchone()
        return {k: (row[k] or 0) for k in row.keys()}


def delete_asset(asset_id):
    """Delete one library record. Files are handled by the UI's safe cleanup helper."""
    with connect() as conn:
        conn.execute("DELETE FROM assets WHERE id=?", (int(asset_id),))


def delete_creator_assets(platform, creator):
    """Delete all records for an exact platform/creator pair; returns deleted rows."""
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM assets WHERE platform=? AND creator=?",
            (platform, creator)
        ).fetchall()]
        conn.execute("DELETE FROM assets WHERE platform=? AND creator=?", (platform, creator))
        return rows


def update_asset_identity(asset_id, platform=None, creator=None):
    with connect() as conn:
        conn.execute("""
            UPDATE assets
            SET platform=COALESCE(?, platform),
                creator=COALESCE(?, creator),
                updated_at=CURRENT_TIMESTAMP
            WHERE id=?
        """, (platform, creator, int(asset_id)))


def delete_queued_assets(asset_ids):
    """Remove only queued records from the acquisition queue; never touches media files."""
    ids = sorted({int(value) for value in asset_ids})
    if not ids:
        return 0
    placeholders = ",".join("?" for _ in ids)
    with connect() as conn:
        cur = conn.execute(
            f"DELETE FROM assets WHERE status='Queued' AND id IN ({placeholders})",
            ids
        )
        return cur.rowcount


def record_audit_event(event_type, entity_id=None, details=None):
    import json
    with connect() as conn:
        conn.execute("INSERT INTO audit_events (event_type, entity_id, details) VALUES (?, ?, ?)",
                     (str(event_type), None if entity_id is None else str(entity_id),
                      json.dumps(details, ensure_ascii=False, default=str) if not isinstance(details, str) else details))



def update_asset_metadata(asset_id, metadata_json, file_path=None, creator=None):
    with connect() as conn:
        conn.execute("""UPDATE assets SET metadata_json=?, file_path=COALESCE(?,file_path),
            creator=COALESCE(?,creator), updated_at=CURRENT_TIMESTAMP WHERE id=?""",
            (metadata_json, file_path, creator, int(asset_id)))

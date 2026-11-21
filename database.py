import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data" / "contentforge.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

def connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    # Wait for a writer instead of failing immediately; the worker and the UI
    # are separate processes and both touch this file.
    conn.execute("PRAGMA busy_timeout=30000")
    return conn

def initialize():
    with connect() as conn:
        # WAL is persistent in the file, so setting it once is enough. It lets a
        # reader (UI) continue while the worker writes.
        conn.execute("PRAGMA journal_mode=WAL")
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
        # The creator the user asked for. NULL means "not recorded" and callers
        # fall back to creator. Never backfilled, so existing rows keep behaving
        # exactly as before.
        if "requested_creator" not in columns:
            conn.execute("ALTER TABLE assets ADD COLUMN requested_creator TEXT")
        # Set when Delete removed the media but kept the record (status
        # 'Media removed'); cleared by FORCE DOWNLOAD.
        if "media_removed_at" not in columns:
            conn.execute("ALTER TABLE assets ADD COLUMN media_removed_at TEXT")
        # Duplicate lookup by shortcode (contract §10.4). An expression index
        # avoids adding a column or rewriting any row.
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_assets_instagram_shortcode
            ON assets(lower(extractor_id)) WHERE platform = 'Instagram'
        """)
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
        # Remote inbox tasks (contract §2). The sheet is a projection of this table.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS inbox_tasks (
                task_id       TEXT PRIMARY KEY,
                sheet_row     INTEGER,
                source_url    TEXT NOT NULL,
                platform      TEXT,
                command       TEXT NOT NULL,
                status        TEXT NOT NULL DEFAULT 'RECEIVED',
                content_ids   TEXT NOT NULL DEFAULT '',
                result        TEXT NOT NULL DEFAULT '',
                error         TEXT,
                attempt       INTEGER NOT NULL DEFAULT 0,
                batch_size    INTEGER,
                lease_id      TEXT,
                lease_expires REAL,
                created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_inbox_tasks_status
            ON inbox_tasks (status, lease_expires)
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                event TEXT NOT NULL,
                detail TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_task_events_task
            ON task_events (task_id, id)
        """)


def recover_interrupted_downloads():
    """Put files a dead worker was downloading back in the queue.

    Only the worker calls this, once at startup while it holds the
    single-instance lock: then no download can be running. The UI calls
    ``initialize()`` on every rerun, so the reset must not live there or it
    would flip the file being downloaded right now back to Queued.
    """
    with connect() as conn:
        cur = conn.execute(
            "UPDATE assets SET status='Queued', error='Recovered after interrupted session', "
            "updated_at=CURRENT_TIMESTAMP WHERE status='In Progress'"
        )
        return cur.rowcount

def add_asset(item):
    platform = item.get("platform") or "Unknown"
    # Instagram serves one post under /p/X/ and /reel/X/. The shortcode is the
    # identity, so a second route must not create a second row (contract §10.4).
    if str(platform).lower() == "instagram" and item.get("extractor_id"):
        if find_asset_by_shortcode(platform, item["extractor_id"]):
            return False
    # The same holds for YouTube: /shorts/ID, watch?v=ID and youtu.be/ID are
    # one video. Its IDs are case-sensitive, so the match is exact.
    if str(platform).lower() == "youtube" and str(item.get("extractor_id") or "").strip():
        with connect() as conn:
            if conn.execute(
                "SELECT 1 FROM assets WHERE platform=? AND extractor_id=? LIMIT 1",
                (platform, str(item["extractor_id"]).strip()),
            ).fetchone():
                return False
    requested = str(item.get("requested_creator") or "").strip() or None
    with connect() as conn:
        cur = conn.execute("""
            INSERT OR IGNORE INTO assets
            (platform, creator, title, source_url, extractor_id, upload_date,
             duration, view_count, description, thumbnail, metadata_json,
             requested_creator)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            platform, item.get("creator"),
            item.get("title") or "Untitled", item["source_url"],
            item.get("extractor_id"), item.get("upload_date"),
            item.get("duration"), item.get("view_count"),
            item.get("description"), item.get("thumbnail"),
            item.get("metadata_json"), requested
        ))
        return cur.rowcount == 1


def find_asset_by_shortcode(platform, shortcode):
    """Return the row holding this platform-native ID, if any."""
    shortcode = str(shortcode or "").strip().lower()
    if not shortcode:
        return None
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM assets WHERE platform=? AND lower(extractor_id)=? ORDER BY id LIMIT 1",
            (platform, shortcode),
        ).fetchone()
        return dict(row) if row else None


def find_duplicate_shortcodes():
    """Read-only report of catalogue rows sharing one Instagram shortcode."""
    with connect() as conn:
        return [dict(r) for r in conn.execute("""
            SELECT platform, lower(extractor_id) AS shortcode, COUNT(*) AS rows,
                   GROUP_CONCAT(id) AS ids
              FROM assets
             WHERE platform='Instagram'
               AND extractor_id IS NOT NULL AND extractor_id <> ''
             GROUP BY platform, lower(extractor_id)
            HAVING COUNT(*) > 1
             ORDER BY shortcode
        """)]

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

def mark_media_removed(asset_id):
    """The post's media files are gone; its record stays (core/media.py)."""
    with connect() as conn:
        conn.execute("""
            UPDATE assets SET status='Media removed', media_removed_at=CURRENT_TIMESTAMP,
                   error=NULL, updated_at=CURRENT_TIMESTAMP
             WHERE id=?
        """, (int(asset_id),))


def requeue_assets(asset_ids):
    """FORCE DOWNLOAD / RETRY: media-removed or failed posts back to Queued."""
    ids = [int(value) for value in asset_ids]
    if not ids:
        return 0
    placeholders = ",".join("?" for _ in ids)
    with connect() as conn:
        cur = conn.execute(f"""
            UPDATE assets SET status='Queued', media_removed_at=NULL, error=NULL,
                   updated_at=CURRENT_TIMESTAMP
             WHERE id IN ({placeholders}) AND status IN ('Media removed', 'Failed')
        """, ids)
        return cur.rowcount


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
            SUM(CASE WHEN status='Failed' THEN 1 ELSE 0 END) AS failed,
            SUM(CASE WHEN status='Media removed' THEN 1 ELSE 0 END) AS media_removed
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


def update_asset_metadata(asset_id, metadata_json, file_path=None, creator=None):
    with connect() as conn:
        conn.execute("""UPDATE assets SET metadata_json=?, file_path=COALESCE(?,file_path),
            creator=COALESCE(?,creator), updated_at=CURRENT_TIMESTAMP WHERE id=?""",
            (metadata_json, file_path, creator, int(asset_id)))

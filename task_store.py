"""SQLite-backed task queue with lease-based claiming (contract §3–§7).

The spreadsheet is a projection of this table, never the queue itself. A task is
claimed with one atomic UPDATE, so two workers can never run the same row, and a
worker that lost its lease cannot write a result.

Statuses: RECEIVED → QUEUED → RUNNING → DONE / FAILED / CANCELLED / SUPERSEDED.
An expired RUNNING lease becomes STALLED and is requeued until ``max_attempts``.
"""
from __future__ import annotations

import time
import uuid
from contextlib import contextmanager

from database import connect

TERMINAL = frozenset({"DONE", "FAILED", "CANCELLED", "SUPERSEDED"})
QUEUEABLE = frozenset({"RECEIVED", "STALLED"})
DEFAULT_TTL = 120.0
MAX_ATTEMPTS = 3


@contextmanager
def _tx():
    conn = connect()
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def note(task_id, text) -> bool:
    """Record progress text on a task without changing its status.

    The UI shows this for tasks that have no Sheet row to write to.
    """
    with _tx() as conn:
        cur = conn.execute(
            "UPDATE inbox_tasks SET result=?, updated_at=CURRENT_TIMESTAMP WHERE task_id=?",
            (str(text or "")[:3000], task_id),
        )
        return cur.rowcount == 1


def new_task_id() -> str:
    """UUID4 hex, 32 characters, matching contract §1.1."""
    return uuid.uuid4().hex


def _event(conn, task_id, event, detail=None):
    conn.execute(
        "INSERT INTO task_events (task_id, event, detail) VALUES (?, ?, ?)",
        (task_id, event, detail),
    )


def _row(conn, task_id):
    row = conn.execute("SELECT * FROM inbox_tasks WHERE task_id=?", (task_id,)).fetchone()
    return dict(row) if row else None


def create_task(task_id, source_url, command, *, platform=None, batch_size=None,
                content_ids="", result="", sheet_row=None) -> bool:
    """Insert a task in RECEIVED. Idempotent: an existing task is left alone."""
    with _tx() as conn:
        cur = conn.execute("""
            INSERT OR IGNORE INTO inbox_tasks
                (task_id, sheet_row, source_url, platform, command, status,
                 content_ids, result, batch_size)
            VALUES (?, ?, ?, ?, ?, 'RECEIVED', ?, ?, ?)
        """, (task_id, sheet_row, source_url, platform, command,
              content_ids or "", result or "", batch_size))
        created = cur.rowcount == 1
        if created:
            _event(conn, task_id, "RECEIVED", command)
        return created


def enqueue(task_id) -> bool:
    """RECEIVED or STALLED → QUEUED."""
    with _tx() as conn:
        cur = conn.execute("""
            UPDATE inbox_tasks
               SET status='QUEUED', updated_at=CURRENT_TIMESTAMP
             WHERE task_id=? AND status IN ('RECEIVED', 'STALLED')
        """, (task_id,))
        if cur.rowcount:
            _event(conn, task_id, "QUEUED")
        return cur.rowcount == 1


def claim(worker_id, ttl=DEFAULT_TTL, exclude=None):
    """Atomically claim the oldest queued task. Returns the task dict or None.

    One statement, so a second worker sees either no row or a row that is
    already RUNNING. ``attempt`` increases with every claim. ``exclude`` lets a
    worker skip work it currently cannot run (for example a profile scan that is
    waiting for the browser) without touching its status.
    """
    now = time.time()
    expires = now + float(ttl)
    excluded = tuple(str(value) for value in (exclude or ()) if value)
    clause = ""
    if excluded:
        clause = f" AND task_id NOT IN ({', '.join('?' for _ in excluded)})"
    with _tx() as conn:
        row = conn.execute(f"""
            UPDATE inbox_tasks
               SET status='RUNNING', lease_id=?, lease_expires=?,
                   attempt=attempt+1, updated_at=CURRENT_TIMESTAMP
             WHERE task_id = (
                   SELECT task_id FROM inbox_tasks
                    WHERE status IN ('QUEUED', 'STALLED')
                      AND (lease_expires IS NULL OR lease_expires < ?){clause}
                    ORDER BY created_at, rowid
                    LIMIT 1
             )
            RETURNING *
        """, (worker_id, expires, now, *excluded)).fetchone()
        if row:
            _event(conn, row["task_id"], "RUNNING", f"lease={worker_id} attempt={row['attempt']}")
        return dict(row) if row else None


def release(task_id, lease_id, *, reason="released", event="PAUSED") -> bool:
    """Give a running task back to the queue without counting an attempt.

    Used for a cooperative PAUSE/STOP between files and for a finished batch
    that still has work left. The lease is cleared, so the worker cannot write
    a result after releasing, and the attempt counter is rolled back because
    nothing failed.
    """
    with _tx() as conn:
        cur = conn.execute("""
            UPDATE inbox_tasks
               SET status='QUEUED', lease_id=NULL, lease_expires=NULL,
                   attempt=CASE WHEN attempt > 0 THEN attempt - 1 ELSE 0 END,
                   updated_at=CURRENT_TIMESTAMP
             WHERE task_id=? AND lease_id=? AND status='RUNNING'
        """, (task_id, lease_id))
        if cur.rowcount:
            _event(conn, task_id, event, reason)
        return cur.rowcount == 1


def renew_lease(task_id, lease_id, ttl=DEFAULT_TTL) -> bool:
    """Extend a live lease. False means the task was cancelled, finished or lost."""
    expires = time.time() + float(ttl)
    with _tx() as conn:
        cur = conn.execute("""
            UPDATE inbox_tasks
               SET lease_expires=?, updated_at=CURRENT_TIMESTAMP
             WHERE task_id=? AND lease_id=? AND status='RUNNING'
        """, (expires, task_id, lease_id))
        return cur.rowcount == 1


def complete(task_id, lease_id, *, result="", content_ids=None) -> bool:
    """RUNNING → DONE. Only the lease holder may write."""
    with _tx() as conn:
        cur = conn.execute("""
            UPDATE inbox_tasks
               SET status='DONE', result=?, content_ids=COALESCE(?, content_ids),
                   error=NULL, lease_id=NULL, lease_expires=NULL,
                   updated_at=CURRENT_TIMESTAMP
             WHERE task_id=? AND lease_id=? AND status='RUNNING'
        """, (result or "", content_ids, task_id, lease_id))
        if cur.rowcount:
            _event(conn, task_id, "DONE", result or None)
        return cur.rowcount == 1


def fail(task_id, lease_id, error) -> bool:
    """RUNNING → FAILED with the error preserved."""
    message = str(error or "")[:3000]
    with _tx() as conn:
        cur = conn.execute("""
            UPDATE inbox_tasks
               SET status='FAILED', error=?, lease_id=NULL, lease_expires=NULL,
                   updated_at=CURRENT_TIMESTAMP
             WHERE task_id=? AND lease_id=? AND status='RUNNING'
        """, (message, task_id, lease_id))
        if cur.rowcount:
            _event(conn, task_id, "FAILED", message)
        return cur.rowcount == 1


def park(task_id, reason) -> bool:
    """FAILED without a lease: duplicate ID, ambiguous row, missing row."""
    message = str(reason or "")[:3000]
    with _tx() as conn:
        cur = conn.execute("""
            UPDATE inbox_tasks
               SET status='FAILED', result=?, error=?, lease_id=NULL,
                   lease_expires=NULL, updated_at=CURRENT_TIMESTAMP
             WHERE task_id=? AND status NOT IN ('DONE', 'FAILED', 'CANCELLED', 'SUPERSEDED')
        """, (message, message, task_id))
        if cur.rowcount:
            _event(conn, task_id, "FAILED", message)
        return cur.rowcount == 1


def cancel(task_id) -> bool:
    """Stop a task between files. Completed files are kept.

    A ``STALLED`` task (its worker died mid-run) is cancellable too, or a
    CANCEL typed while the queue is paused would be ignored and the task
    would run anyway on the next RUN.
    """
    with _tx() as conn:
        cur = conn.execute("""
            UPDATE inbox_tasks
               SET status='CANCELLED', lease_id=NULL, lease_expires=NULL,
                   updated_at=CURRENT_TIMESTAMP
             WHERE task_id=? AND status IN ('RECEIVED', 'QUEUED', 'RUNNING', 'STALLED')
        """, (task_id,))
        if cur.rowcount:
            _event(conn, task_id, "CANCELLED")
        return cur.rowcount == 1


def supersede(task_id, reason="source URL changed") -> bool:
    """Close a task whose row now points at a different URL. Nothing is deleted."""
    with _tx() as conn:
        cur = conn.execute("""
            UPDATE inbox_tasks
               SET status='SUPERSEDED', lease_id=NULL, lease_expires=NULL,
                   error=?, updated_at=CURRENT_TIMESTAMP
             WHERE task_id=? AND status NOT IN ('DONE', 'FAILED', 'CANCELLED', 'SUPERSEDED')
        """, (str(reason)[:3000], task_id))
        if cur.rowcount:
            _event(conn, task_id, "SUPERSEDED", reason)
        return cur.rowcount == 1


def reap_expired(now=None, max_attempts=MAX_ATTEMPTS) -> list[str]:
    """Mark tasks whose lease expired ``STALLED``; fail them after ``max_attempts``.

    ``STALLED`` is claimable like ``QUEUED`` but tells the user, on the row,
    that a worker stopped in the middle of this task and it will resume.
    Pass ``now=math.inf`` to reclaim every running lease, which is safe only
    when the single-instance lock proves no other worker is alive.
    """
    now = time.time() if now is None else float(now)
    reaped = []
    with _tx() as conn:
        rows = conn.execute("""
            SELECT * FROM inbox_tasks
             WHERE status='RUNNING' AND lease_expires IS NOT NULL AND lease_expires < ?
             ORDER BY created_at, rowid
        """, (now,)).fetchall()
        for row in rows:
            task_id = row["task_id"]
            _event(conn, task_id, "STALLED", f"lease expired after attempt {row['attempt']}")
            if int(row["attempt"] or 0) >= int(max_attempts):
                conn.execute("""
                    UPDATE inbox_tasks
                       SET status='FAILED', error='Lease expired after repeated attempts',
                           lease_id=NULL, lease_expires=NULL, updated_at=CURRENT_TIMESTAMP
                     WHERE task_id=? AND status='RUNNING'
                """, (task_id,))
                _event(conn, task_id, "FAILED", "lease expired after repeated attempts")
            else:
                conn.execute("""
                    UPDATE inbox_tasks
                       SET status='STALLED', lease_id=NULL, lease_expires=NULL,
                           updated_at=CURRENT_TIMESTAMP
                     WHERE task_id=? AND status='RUNNING'
                """, (task_id,))
            reaped.append(task_id)
    return reaped


def set_sheet_row(task_id, row) -> bool:
    """Refresh the row hint. Never used to locate a write (contract §1.2)."""
    with _tx() as conn:
        cur = conn.execute("""
            UPDATE inbox_tasks
               SET sheet_row=?, updated_at=CURRENT_TIMESTAMP
             WHERE task_id=? AND (sheet_row IS NULL OR sheet_row <> ?)
        """, (int(row), task_id, int(row)))
        return cur.rowcount == 1


def set_content_ids(task_id, lease_id, content_ids) -> bool:
    """The running task's Content IDs (FORCE DOWNLOAD fills them in itself)."""
    with _tx() as conn:
        cur = conn.execute("""
            UPDATE inbox_tasks SET content_ids=?, updated_at=CURRENT_TIMESTAMP
             WHERE task_id=? AND lease_id=? AND status='RUNNING'
        """, (str(content_ids or ""), task_id, lease_id))
        return cur.rowcount == 1


def set_command(task_id, command) -> bool:
    """Change the command of a task that has not started yet."""
    with _tx() as conn:
        cur = conn.execute("""
            UPDATE inbox_tasks
               SET command=?, updated_at=CURRENT_TIMESTAMP
             WHERE task_id=? AND status IN ('RECEIVED', 'QUEUED') AND command <> ?
        """, (str(command), task_id, str(command)))
        if cur.rowcount:
            _event(conn, task_id, "COMMAND_CHANGED", str(command))
        return cur.rowcount == 1


def reopen(task_id, command=None) -> bool:
    """Re-open a finished task because its row carries a new command.

    The Task ID belongs to the row for as long as its URL stays the same
    (contract §1.1), so a second DISCOVER or DOWNLOAD on that row is a new
    execution of the same task rather than a new identity. The lease is cleared
    so a worker holding an old lease cannot write into the reopened task.
    ``SUPERSEDED`` is not reopened: its row already has a fresh ID.
    """
    with _tx() as conn:
        row = _row(conn, task_id)
        if not row or row["status"] not in {"DONE", "FAILED", "CANCELLED"}:
            return False
        cur = conn.execute("""
            UPDATE inbox_tasks
               SET status='QUEUED', command=COALESCE(?, command), attempt=0,
                   lease_id=NULL, lease_expires=NULL, error=NULL,
                   updated_at=CURRENT_TIMESTAMP
             WHERE task_id=? AND status IN ('DONE', 'FAILED', 'CANCELLED')
        """, (command, task_id))
        if cur.rowcount:
            _event(conn, task_id, "REOPENED", str(command or row["command"]))
        return cur.rowcount == 1


def has_event(task_id, event) -> bool:
    with _tx() as conn:
        return conn.execute(
            "SELECT 1 FROM task_events WHERE task_id=? AND event=? LIMIT 1", (task_id, event)
        ).fetchone() is not None


def get_task(task_id):
    with _tx() as conn:
        return _row(conn, task_id)


def list_tasks(status=None, limit=200):
    with _tx() as conn:
        if status is None:
            rows = conn.execute(
                "SELECT * FROM inbox_tasks ORDER BY created_at, rowid LIMIT ?", (int(limit),)
            )
        elif isinstance(status, str):
            rows = conn.execute(
                "SELECT * FROM inbox_tasks WHERE status=? ORDER BY created_at, rowid LIMIT ?",
                (status, int(limit)),
            )
        else:
            placeholders = ",".join("?" for _ in status)
            rows = conn.execute(
                f"SELECT * FROM inbox_tasks WHERE status IN ({placeholders}) ORDER BY created_at, rowid LIMIT ?",
                (*status, int(limit)),
            )
        return [dict(r) for r in rows]


def events(task_id):
    with _tx() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM task_events WHERE task_id=? ORDER BY id", (task_id,)
        )]


def record_event(task_id, event, detail=None):
    """Append one event without changing status (ROW_LOST, ROW_AMBIGUOUS, ...)."""
    with _tx() as conn:
        _event(conn, task_id, event, detail)


def recent(limit=15):
    """Newest tasks first, for the UI's task list."""
    with _tx() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM inbox_tasks ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (int(limit),),
        )]

"""Reconcile the INBOX sheet with the local task queue (contract §1, §3, §7).

The sheet is the interface; ``inbox_tasks`` is the queue. Reconciliation reads
the sheet once, gives every command row a stable ``Task ID``, mirrors new rows
into SQLite, and notices rows that changed, moved or disappeared.

Every status write resolves the task's *current* row by scanning column I. A
row number read earlier is only ever a hint, never the target of a write.

``sheets_sync`` is imported as a module so tests can swap the Google calls for
the in-memory fake without touching this file.
"""
from __future__ import annotations

import sheets_sync
import task_store

DUPLICATE_MESSAGE = "Duplicate Task ID — clear column I to re-issue"
AMBIGUOUS_MESSAGE = "Task ID appears on more than one row"
SHEET_STATUS = {
    "DISCOVER": "IMPORTED",
    "DOWNLOAD": "DOWNLOADED",
    "CANCEL": "CANCELLED",
    "RETRY": "DOWNLOADED",
}


def read_inbox(ensure=True):
    """Every row of INBOX, A:I, with its stable Task ID."""
    return sheets_sync.get_inbox_rows(ensure=ensure)


def _task_id(row) -> str:
    return str(row.get("Task ID") or "").strip()


def _command(row) -> str:
    return str(row.get("Command") or "").strip().upper()


def _url(row) -> str:
    return str(row.get("Source URL") or "").strip()


def owner_rows(rows):
    """The lowest-numbered row for each Task ID (§1.3)."""
    owners = {}
    for row in rows:
        task_id = _task_id(row)
        if not task_id:
            continue
        current = owners.get(task_id)
        if current is None or int(row["row"]) < int(current["row"]):
            owners[task_id] = row
    return owners


def duplicate_rows(rows):
    """Every occurrence of a Task ID except the owning row, by ID."""
    groups = {}
    for row in rows:
        task_id = _task_id(row)
        if task_id:
            groups.setdefault(task_id, []).append(row)
    duplicates = {}
    for task_id, group in groups.items():
        if len(group) > 1:
            group = sorted(group, key=lambda item: int(item["row"]))
            duplicates[task_id] = group[1:]
    return duplicates


def assign_missing_ids(rows=None, write=True):
    """Give every row with a command and no ID a fresh Task ID (§1.1).

    Returns the IDs written. A second call on the same sheet writes nothing.
    With ``write=False`` the rows are labelled in memory only, so a dry run can
    report what it would do without touching the sheet.
    """
    if rows is None:
        rows = read_inbox(ensure=write)
    assigned = []
    for row in rows:
        if _command(row) and not _task_id(row):
            if write:
                task_id = task_store.new_task_id()
                sheets_sync.set_task_id(row["row"], task_id)
            else:
                task_id = f"dry-{int(row['row'])}"
            row["Task ID"] = task_id
            assigned.append(task_id)
    return assigned


def park_duplicates(rows=None, write=True):
    """Mark every copy of a duplicated ID as inert (§1.3).

    The lowest row owns the ID. The others get an explanation in ``Result`` and
    are never processed or written to again. Column I is deliberately left
    alone: the user clears it to issue a fresh ID.
    """
    rows = read_inbox() if rows is None else rows
    parked = []
    for group in duplicate_rows(rows).values():
        for row in group:
            if str(row.get("Result") or "") != DUPLICATE_MESSAGE:
                if write:
                    sheets_sync.set_inbox_result(row["row"], DUPLICATE_MESSAGE)
                row["Result"] = DUPLICATE_MESSAGE
            parked.append(int(row["row"]))
    return parked


def _new_task(row, task_id, command, url):
    return task_store.create_task(
        task_id,
        url,
        command,
        platform=str(row.get("Platform") or "").strip() or None,
        content_ids=str(row.get("Content IDs") or ""),
        result=str(row.get("Result") or ""),
        sheet_row=int(row["row"]),
    )


def _cancel_if_live(task_id):
    task = task_store.get_task(task_id)
    if task and task["status"] in {"RECEIVED", "QUEUED", "RUNNING"}:
        return task_store.cancel(task_id)
    return False


def sync_tasks(rows=None, dry_run=False):
    """Mirror the sheet's rows into ``inbox_tasks``.

    New rows become queued tasks. A changed URL supersedes the old task and
    issues a new ID. A new command on a finished row reopens that same task,
    because the ID lives as long as the row (§1.1). A ``CANCEL`` stops a task
    that has not finished. ``dry_run`` describes the same decisions without
    writing to the sheet or the queue.
    """
    rows = read_inbox() if rows is None else rows
    summary = {
        "created": [], "queued": [], "reopened": [],
        "cancelled": [], "superseded": [], "moved": [],
    }
    for task_id, row in owner_rows(rows).items():
        command = _command(row)
        url = _url(row)
        if not command:
            continue
        task = task_store.get_task(task_id)

        if task is None:
            summary["created"].append(task_id)
            if command == "CANCEL":
                if dry_run or _cancel_if_live(task_id):
                    summary["cancelled"].append(task_id)
            else:
                if dry_run:
                    summary["queued"].append(task_id)
                else:
                    _new_task(row, task_id, command, url)
                    if task_store.enqueue(task_id):
                        summary["queued"].append(task_id)
            continue

        # A different URL is a different request (contract §1.4). Nothing is
        # deleted: the old task stays in history and its assets stay.
        if url and url != str(task.get("source_url") or ""):
            summary["superseded"].append(task_id)
            if dry_run:
                summary["created"].append(task_id)
                continue
            task_store.supersede(task_id)
            replacement = task_store.new_task_id()
            sheets_sync.set_task_id(row["row"], replacement)
            row["Task ID"] = replacement
            _new_task(row, replacement, command, url)
            if task_store.enqueue(replacement):
                summary["queued"].append(replacement)
            continue

        if int(row["row"]) != int(task.get("sheet_row") or 0):
            if dry_run or task_store.set_sheet_row(task_id, row["row"]):
                summary["moved"].append(task_id)

        if command == "CANCEL":
            if dry_run or _cancel_if_live(task_id):
                summary["cancelled"].append(task_id)
            continue

        if command != str(task.get("command") or "").upper():
            status = str(task.get("status") or "").upper()
            if status in {"DONE", "FAILED", "CANCELLED"}:
                if dry_run or task_store.reopen(task_id, command):
                    summary["reopened"].append(task_id)
            elif status in {"RECEIVED", "QUEUED"}:
                if dry_run or task_store.set_command(task_id, command):
                    summary["reopened"].append(task_id)
    return summary


def record_missing_rows(rows=None, dry_run=False):
    """Record ``ROW_LOST`` once for a live task whose row was deleted (§1.5).

    The task keeps running locally and the catalogue is never rolled back; only
    the event log notes that there is nothing left to write to.
    """
    rows = read_inbox() if rows is None else rows
    present = {_task_id(row) for row in rows if _task_id(row)}
    lost = []
    for task in task_store.list_tasks(limit=100000):
        if task.get("sheet_row") is None:
            continue  # created by the UI, not by a sheet row
        if task["task_id"] in present:
            continue
        if str(task["status"]).upper() not in {"RECEIVED", "QUEUED", "RUNNING", "STALLED"}:
            continue
        if task_store.has_event(task["task_id"], "ROW_LOST"):
            continue
        if not dry_run:
            task_store.record_event(task["task_id"], "ROW_LOST", "INBOX row no longer present")
        lost.append(task["task_id"])
    return lost


def reconcile(dry_run=False):
    """One full pass: IDs, duplicates, tasks, missing rows."""
    rows = read_inbox(ensure=not dry_run)
    assigned = assign_missing_ids(rows, write=not dry_run)
    parked = park_duplicates(rows, write=not dry_run)
    summary = sync_tasks(rows, dry_run=dry_run)
    lost = record_missing_rows(rows, dry_run=dry_run)
    return {
        "rows": len(rows),
        "assigned": assigned,
        "parked": parked,
        "lost": lost,
        "dry_run": dry_run,
        **summary,
    }


def sheet_status(status, command=None) -> str:
    """Translate a local status into the vocabulary the user already knows."""
    status = str(status or "").upper()
    command = str(command or "").upper()
    if status in {"RECEIVED", "QUEUED"}:
        return "QUEUED"
    if status == "RUNNING":
        return "DISCOVERING" if command == "DISCOVER" else "DOWNLOADING"
    if status == "DONE":
        return SHEET_STATUS.get(command, "DOWNLOADED")
    if status == "STALLED":
        return "STALLED"
    if status == "SUPERSEDED":
        return "IMPORTED"
    if status in {"FAILED", "CANCELLED"}:
        return status
    return "QUEUED"


def write_status(task_id, status=None, result=None, content_ids=None, command=None):
    """Write a task's outcome to whichever row currently holds its ID (§7).

    Returns True when the row was found (even if the values were already
    correct), False when it was missing or ambiguous. A row number is never
    trusted; the whole ID column is scanned on every call.
    """
    rows = read_inbox()
    task_id = str(task_id or "").strip()
    matches = [row for row in rows if _task_id(row) == task_id]
    if not matches:
        task_store.record_event(task_id, "ROW_LOST", "INBOX row no longer present")
        return False

    matches.sort(key=lambda row: int(row["row"]))
    owner = matches[0]
    # A copy that reconciliation already marked is inert (§1.3). Anything else
    # sharing the ID is a genuine ambiguity and must not be guessed (§7).
    unmarked = [row for row in matches[1:] if str(row.get("Result") or "") != DUPLICATE_MESSAGE]
    if unmarked:
        task_store.record_event(
            task_id, "ROW_AMBIGUOUS", f"{len(matches)} rows carry this Task ID"
        )
        task_store.park(task_id, AMBIGUOUS_MESSAGE)
        return False

    new_status = owner.get("Status") or "" if status is None else str(status)
    new_result = owner.get("Result") or "" if result is None else str(result)
    new_ids = owner.get("Content IDs") or "" if content_ids is None else str(content_ids)
    new_command = None if command is None else str(command)

    unchanged = (
        new_status == str(owner.get("Status") or "")
        and new_result == str(owner.get("Result") or "")
        and new_ids == str(owner.get("Content IDs") or "")
        and (new_command is None or new_command == str(owner.get("Command") or ""))
    )
    if unchanged:
        return True

    sheets_sync.update_inbox_row(
        owner["row"], new_status, new_result, new_ids, command=new_command
    )
    return True

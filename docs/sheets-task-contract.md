# Google Sheets task contract

**Status:** proposed, implemented in Tasks 9–12 and 21–22.
**Companion:** `docs/sheets-audit.md` describes what is broken today. This document defines the replacement.

## Goal

A row in the INBOX is a task with a stable identity. Two rows can never influence each other, a row can move or be edited without losing its work, and the local database — not the spreadsheet — decides what is pending.

## Non-goals

- Changing the meaning of columns A–H.
- Adding commands or settings.
- Multi-user or concurrent editors. One person, one spreadsheet.
- Changing how media is named or where it is stored.

## 1. Identity

### 1.1 Task ID

`Task ID` is a UUID4 hex string (32 characters) stored in `INBOX!I`.

- Assigned by ContentForge the first time a row is seen with a non-empty `Command` and an empty `Task ID`.
- Written once. Never regenerated while the row keeps the same URL.
- All status writes locate the row by scanning column I for this value.
- `Submitted At` is **not** identity: rows are copied, sorted and edited.

### 1.2 Row numbers

A row number may be recorded as a hint (`inbox_tasks.sheet_row`) to make lookups cheaper. It is never trusted for a write. If the ID is not found at the recorded row, the whole column is searched.

### 1.3 Duplicate IDs

Copy-paste produces two rows with the same ID.

- The **lowest row number** owns the ID.
- Every other occurrence is not processed and receives `Result = "Duplicate Task ID — clear column I to re-issue"`.
- Column I on the duplicate is **not** cleared automatically: clearing it would silently create a second live task. The user clears it deliberately, and the next poll assigns a fresh ID.
- No status write ever targets a duplicate.

### 1.4 URL edited after assignment

If a row keeps its `Task ID` but its `Source URL` changes:

1. The existing task is marked `SUPERSEDED` and stopped if it is not running; if it is running, it finishes the current file first.
2. A new `Task ID` is written to the row.
3. The old task's catalogue entries are left intact. Nothing is deleted.

### 1.5 Row deleted while a task runs

The task completes locally. The status write detects a missing row and records `ROW_LOST` in `task_events`. The row is never recreated, and the catalogue is never rolled back.

## 2. Local schema (additive only)

```sql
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
);

CREATE INDEX IF NOT EXISTS idx_inbox_tasks_status
    ON inbox_tasks (status, lease_expires);

CREATE TABLE IF NOT EXISTS task_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    TEXT NOT NULL,
    event      TEXT NOT NULL,
    detail     TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_task_events_task
    ON task_events (task_id, id);
```

`assets` is unchanged. Ownership of an asset by a task is expressed through `task_events` plus the task's `content_ids`, not by a foreign key, so existing rows need no migration.

## 3. Status machine

### 3.1 Local statuses

| Status | Meaning | Terminal |
|---|---|---|
| `RECEIVED` | Row seen, ID assigned, not yet reconciled | No |
| `QUEUED` | Ready to be claimed | No |
| `RUNNING` | Claimed by a worker with a live lease | No |
| `DONE` | Finished successfully | Yes |
| `FAILED` | Finished with an error recorded | Yes |
| `CANCELLED` | Stopped by the user | Yes |
| `SUPERSEDED` | URL changed; replaced by a new task | Yes |
| `STALLED` | Lease expired without completion | No — requeued |

### 3.2 Sheet vocabulary (unchanged for the user)

| Local | Sheet `Status` |
|---|---|
| `RECEIVED`/`QUEUED` | `QUEUED` |
| `RUNNING` + DISCOVER | `DISCOVERING` |
| `RUNNING` + DOWNLOAD | `DOWNLOADING` |
| `DONE` + DISCOVER | `IMPORTED` |
| `DONE` + DOWNLOAD | `DOWNLOADED` |
| `DONE` + CANCEL | `CANCELLED` |
| `FAILED` | `FAILED` |
| `STALLED` | `STALLED` |
| `SUPERSEDED` | `IMPORTED` (previous result retained) |

### 3.3 Transitions

| From | Event | To |
|---|---|---|
| `RECEIVED` | Row validated | `QUEUED` |
| `QUEUED` | Claimed by worker | `RUNNING` |
| `RUNNING` | Work finished | `DONE` |
| `RUNNING` | Work raised | `FAILED` |
| `QUEUED`/`RUNNING` | `CANCEL` observed | `CANCELLED` (after current file) |
| `RUNNING` | Lease expired | `STALLED` → `QUEUED` (attempt + 1) |
| `QUEUED`/`RUNNING` | URL changed | `SUPERSEDED` |
| `STALLED` | attempt ≥ 3 | `FAILED` |

Only one transition is allowed per lease. A worker that lost its lease must not write a result.

### 3.4 A new command on the same row

The phone workflow uses one row for two phases: `DISCOVER` fills `Content IDs`, then the user selects `DOWNLOAD` on the same row. The Task ID belongs to the row for as long as its URL stays the same (§1.1), so this is a second execution of the same task, not a new identity.

| Situation | Result |
|---|---|
| Terminal (`DONE`/`FAILED`/`CANCELLED`) + any Command, including the one that just ran | Reopened: same ID, command replaced, `attempt` reset, lease cleared, `REOPENED` event, status `QUEUED`. `Content IDs` and the catalogue are kept. The worker clears the Command cell in its final write, so a command on a finished row is always a new request. |
| Terminal + the row still shows `QUEUED`/`DISCOVERING`/`DOWNLOADING`/`PAUSED`/`STOPPED`/`STALLED` | The final write was lost. Reconcile writes the outcome again (Status, Result, Content IDs; Command untouched) and acts on any command next pass. |
| `RECEIVED`/`QUEUED`/`RUNNING`/`STALLED` + `CANCEL` | `CANCELLED`; the row shows `CANCELLED` and the Command cell is cleared. A `CANCEL` on a finished row is just cleared. |
| A command typed while the task runs | Kept: the worker's own writes never overwrite a Command cell that differs from the command it is running. |
| `RECEIVED`/`QUEUED` + a different Command | Command replaced in place, `COMMAND_CHANGED` event. |
| `RUNNING` + a different Command | Ignored until the current work finishes; the next reconcile sees the new command on a terminal task. |
| `SUPERSEDED` + any Command | Ignored. The row already has a fresh ID from §1.4. |

A stale lease cannot write into a reopened task: `REOPENED` clears the lease, so the old worker's `complete`/`fail` returns false.


## 4. Lease

- Claim is a single atomic statement:

```sql
UPDATE inbox_tasks
   SET status='RUNNING', lease_id=?, lease_expires=?, attempt=attempt+1, updated_at=CURRENT_TIMESTAMP
 WHERE task_id=?
   AND status='QUEUED'
   AND (lease_expires IS NULL OR lease_expires < ?);
```

A zero row count means the task was already claimed — the worker moves on without retrying.

- Default TTL: 120 s.
- The worker renews the lease before each downloaded file and after each completed asset.
- On startup, `RUNNING` rows with an expired lease become `STALLED`, then `QUEUED`. `attempt >= 3` becomes `FAILED` with the last error preserved.
- `CANCEL` is cooperative: it is read between files, never mid-write.

## 5. Sheet layout

### 5.1 Before

```
A Source URL | B Platform | C Command | D Status | E Result | F Content IDs | G Submitted At | H Updated At |
I (empty)  | J:M panels | N help
```

### 5.2 After

```
A Source URL | B Platform | C Command | D Status | E Result | F Content IDs | G Submitted At | H Updated At |
I Task ID  | J spacer   | K:N panels | O help
```

- A–H headers, dropdowns and widths are untouched.
- Panels shift one column right: `J1:M8` → `K1:N8`, validation moves from `K`/`L` to `L`/`M`.
- Help moves from `N1` to `O1`.
- The `I` column is 34 characters wide, header `Task ID`, and is **not** protected: users need to clear it when recovering from a duplicate.

### 5.3 Migration

Runs once, from the app or worker, in this order:

1. Verify headers `A1:H1` match the expected eight names. Abort otherwise, writing nothing.
2. Delete legacy `CONTROL` and `SETTINGS` tabs only if they still exist **and** their values have already been mirrored into the panels.
3. Write `Task ID` to `I1`.
4. Assign IDs to every existing row with a non-empty `Command`.
5. Move the panel block `J1:M8` → `K1:N8` and the help block `N` → `O`.
6. Update data validation and column widths.
7. Record a marker in `task_events` so a re-run is a no-op.

Any failure aborts before step 3, leaving A–H intact and the sheet usable.

## 6. Scan protocol

Replaces the single control/result slot (finding F1).

```
data/scan_requests/<task_id>.json   {"task_id", "url", "limit", "requested_at"}
data/scan_results/<task_id>.json    {"task_id", "status", "items", "message", "completed_at"}
```

Rules:

1. The browser lists `scan_requests/`, sorts by `requested_at`, processes the oldest, then deletes the request file. Re-requesting a task keeps its original `requested_at`, so a resumed scan keeps its place in the queue.
2. It writes exactly one result file named after the task, atomically (temp file + `os.replace`).
3. The worker consumes a result only for the task it holds with that `task_id`, and only while that task has a scan in flight (a `SCAN_REQUESTED` event not followed by `REOPENED`, `CANCELLED` or `SUPERSEDED`). Otherwise the file is discarded and a fresh scan is requested. It deletes the result file after import.
4. A result older than 30 minutes is deleted unread and the task is failed with `scan result expired`.
   A `scanned` result with no new links completes the task (`IMPORTED`); only `error` results fail it. A browser `error` status fails the running task only when the browser process is gone, because a per-scan error already lives in that scan's own result file.
5. At most one scan runs at a time, because Chrome can only show one profile. Queueing is explicit, not implicit.
6. The legacy `instagram_browser_control.json` / `state.result` path is removed for scans. The state file still carries the human-readable status message.

## 7. Write rules

`write_status(task_id, ...)`:

1. Read `I:I` once per poll, build `{id: [rows]}`.
2. Look up the task.
3. Exactly one row → write its `C:H` (or `D:H` when the command is unchanged).
4. Zero rows → `task_events: ROW_LOST`, no write.
5. More than one row → `task_events: ROW_AMBIGUOUS`, no write, and the task is parked as `FAILED` with an explanatory result. Rows that reconciliation already marked as duplicates (§1.3) are inert: the lowest row is written and the marked copies are ignored.
6. Never write based on a remembered row number.

`Content IDs` is written only by the task that produced them, from `inbox_tasks.content_ids`.

## 8. Compatibility

- Existing sheets keep working: A–H are untouched and old rows receive IDs on first reconcile.
- The app must start with no Google configuration at all. Remote features disable themselves; local features are unaffected.
- If migration cannot run, the app logs it and continues in local-only mode. It must never block startup.
- Rollback is "ignore column I and move the panels back", documented in `docs/operations.md`.

## 9. Invariants the tests must hold

| # | Invariant | Test |
|---|---|---|
| I1 | Reconciling an unchanged sheet performs zero writes | `test_reconcile.py::test_second_pass_is_a_noop` |
| I2 | A row inserted above a running task does not change which task is updated | `test_isolation.py::test_status_write_follows_the_task_when_rows_shift` |
| I3 | A duplicate `Task ID` receives no writes | `test_reconcile.py::test_duplicate_id_is_parked` |
| I4 | Two profile scans produce two independent results | `test_scan_routing.py::test_results_are_routed_by_task_id` (Task 15) |
| I5 | A `DOWNLOAD` task with empty Content IDs never re-discovers | `test_reconcile.py::test_download_does_not_rediscover` |
| I6 | A task cannot be claimed twice | `test_task_store.py::test_concurrent_claims_never_share_a_task` |
| I7 | Restart resumes without duplicating completed assets | `test_worker_resume.py::test_resume_skips_downloaded` (Task 16) |
| I8 | Every row exposes a stable `Task ID` after reconcile | `test_isolation.py::test_inbox_row_exposes_stable_task_id` |
| I9 | A collab post found on a requested profile stays owned by that profile and creates no second creator tab | `test_creator_ownership.py::test_repair_only_runs_without_a_requested_creator` |
| I10 | The same shortcode arriving as `/p/X/` and `/reel/X/` yields one catalogue row | `test_creator_ownership.py::test_two_url_routes_are_one_row` |
| I11 | Coauthor names are recorded in metadata, never in `creator` | `test_creator_ownership.py::test_coauthors_never_become_the_creator` |

## 10. Creator ownership

Added after the user reported that a collab Reel appears under two creators and produces an extra tab in the spreadsheet.

### 10.1 What is happening, measured

The live catalogue holds 743 assets across 18 creator names. Six of those names own exactly one asset. 620 of the 3,343 gallery-dl sidecars on disk carry a `coauthors` list; 53 rows already have one in `metadata_json`.

Two independent mechanisms create a second creator for one piece of media:

1. **Sidecar re-ownership.** A profile scan records `creator` as the scanned handle (`instagram_worker.py:202`). When the media is later downloaded, `repair_instagram_creator` (`app.py:102-132`) trusts the sidecar's `username` — the post's *primary author* — and rewrites `creator`, moves the file into that author's folder, and therefore creates a new creator tab. Any collab on the requested grid is silently handed to the other account.
2. **Two URL routes, one shortcode.** `assets.source_url` is `UNIQUE`, but `https://www.instagram.com/p/X/` and `https://www.instagram.com/reel/X/` are different strings. The catalogue already contains one such pair (`ExamplePost6`).

Both are data-shape bugs, not sheet bugs, so they are fixed in the catalogue rather than patched in the projection.

### 10.2 Rule

**An asset belongs to the creator the user asked for.**

| Origin | Owner |
|---|---|
| Profile scan | The scanned handle. |
| Individual URL | The author resolved from the page or sidecar. |

- Coauthors are metadata, never owners. They live in `metadata_json.coauthors`, appear in a read-only `Collaborators` column on `ALL CONTENT` and the creator tabs, and are searchable. They never get a tab, a folder, or an inbox row.
- The UI creator filter also matches coauthor names, so a collab is visible under both accounts there. That is a display-only join; the asset still has one owner and one row.
- `repair_instagram_creator` may still correct `creator` and file placement for URL-originated assets. For scan-originated assets it must not change the owner and must not move media.
- Creator tabs group by `COALESCE(requested_creator, creator)`. The UI groups by the same value and additionally lists coauthors as secondary matches.

### 10.3 Schema (still additive, no row rewrite)

```sql
ALTER TABLE assets ADD COLUMN requested_creator TEXT;  -- NULL on every existing row
CREATE INDEX IF NOT EXISTS idx_assets_instagram_shortcode
    ON assets(lower(extractor_id)) WHERE platform = 'Instagram';
```

- `requested_creator` is `NULL` for all 743 existing rows, so `COALESCE` reproduces today's grouping exactly. No backfill, no update.
- The shortcode index is an expression index; it makes duplicate lookups cheap without adding a column or writing to any row.

### 10.4 Deduplication

`database.add_asset` resolves an Instagram shortcode before inserting:

1. Look up `lower(extractor_id)` for the same platform.
2. If a row exists, do not insert a second one. Attach the newly seen URL and any coauthors to the existing row's `metadata_json`.
3. If no row exists, insert normally.

This collapses `/p/X/` and `/reel/X/`, trailing slashes, `reels` vs `reel`, and mobile/host variants into one row. The single pair already in the database is left untouched and reported by `find_duplicate_shortcodes()`, which the UI may surface. Deleting or merging it requires an explicit user action.

### 10.5 Collab found on two requested profiles

First scan wins. One row, one owner, no duplicate, deterministic because reconciliation processes tasks FIFO. The second profile's scan still counts the link as seen for that profile's progress file, so it is not re-emitted forever.

### 10.6 What this deliberately does not change

- Existing creators, folders and tabs are not renamed or removed. The six single-asset names stay; some are genuine single-URL submissions and the tool cannot prove otherwise.
- No sidecar is deleted, and no media file is moved as part of the migration.
- No merge tool is built. A one-time "move these into their owner" action was considered and rejected: it would rewrite `creator`, move media, delete a tab and lose history, and it cannot be reversed if the guess is wrong.
- The five known collab leftovers stay as they are. They are evidence of the old behaviour, not work in progress:

| Creator now | Shortcode | Coauthor |
|---|---|---|
| `creator_b` | `ExamplePost5` | `creator_f` |
| `creator_h` | `ExamplePost4` | `creator_f` |
| `creator_a` | `ExamplePost3` | `creator_e` |
| `creator_i` | `ExamplePost2` | `creator_e` |
| `creator_j` | `ExamplePost1` | `creator_e` |

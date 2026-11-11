# Task 23 — three-row interference test, live (2026-11-12)

Three rows added together to the live INBOX and run by the detached worker
(logon Scheduled Task, Task 22 code). While a task was running, one of the
three rows was **moved** (`moveDimension`) so every later status write had to
find its row again. Only the test's own rows were written or moved.

Raw before/after rows: `data/task23-round1.json`, `data/task23-round2.json`
(local, not committed).

## Round 1 — profile DISCOVER, single DOWNLOAD, bad-URL DISCOVER

Row 26 (bad URL) was moved to row 24 while row 24's profile scan ran, so the
profile row finished on row 25 and the DOWNLOAD row ran on row 26.

| Row | Kind | Status | Result | Content IDs | Events |
|---|---|---|---|---|---|
| 24 | bad-URL DISCOVER | `IMPORTED` | Discovered 0 · 0 new · 0 already catalogued | 0 | RECEIVED → QUEUED → RUNNING → DONE |
| 25 | profile DISCOVER | `IMPORTED` | Profile scan: 50 links · 50 new · 0 already catalogued | 50 | RECEIVED → QUEUED → RUNNING → SCAN_REQUESTED → DONE |
| 26 | single DOWNLOAD | `DOWNLOADED` | Downloaded 1/1 successfully | 1 | RECEIVED → QUEUED → RUNNING → DONE |

- No row's Content IDs contain another row's IDs.
- The profile's 50 links are all owned by `creator_c`.
- **Defect found:** the bad URL reported `IMPORTED · Discovered 0`.
  yt-dlp's `ignoreerrors` turned an unreadable URL into an empty result.
  Fixed in `fix: fail a DISCOVER whose URL cannot be read at all`, then
  re-tested in round 2.

## Round 2 — reordered: bad-URL DISCOVER, single DOWNLOAD, profile DISCOVER

Row 29 (profile) was moved to row 27 while a task ran.

| Row | Kind | Status | Result | Content IDs | Events |
|---|---|---|---|---|---|
| 27 | profile DISCOVER | `IMPORTED` | Profile scan: 50 links · 50 new · 0 already catalogued | 50 | RECEIVED → QUEUED → RUNNING → SCAN_REQUESTED → DONE |
| 28 | bad-URL DISCOVER | `FAILED` | Could not access this source. It may be private, removed or mistyped. Details: [youtube] c | 0 | RECEIVED → QUEUED → RUNNING → FAILED |
| 29 | single DOWNLOAD | `DOWNLOADED` | Downloaded 1/1 successfully | 1 | RECEIVED → QUEUED → RUNNING → DONE |

- No overlap between rows; the failure text appears on the bad-URL row only.
- The profile's 50 links are all `creator_c` and share **none** with
  round 1's 50 (the next batch, as designed).
- Each task has its own independent event trace in `task_events`.

## Audit findings

| Finding | Status | Evidence |
|---|---|---|
| **F1** One global scan slot, last request wins | Resolved | Per-task request/result files (Task 15); two profiles queued together completed in order with their own links (live, 2026-11-12); `tests/test_scan_routing.py`, `tests/test_isolation.py` |
| **F2** Row number used as identity | Resolved | `update_inbox_row` deleted; every write is located by Task ID on a fresh read and confirmed (Task 22); rows moved mid-run here still received their own status; `tests/test_guarded_writes.py` sorts the sheet mid-write |
| **F3** Asset selection crosses rows | Resolved | DOWNLOAD never re-discovers (contract §9 I5); each DOWNLOAD here touched exactly its 1 Content ID; errors land on the failing task's row (Task 16) |
| **F4** 90-second acknowledgement window | Resolved | Results are files named by task and kept until consumed (30-minute expiry); the browser no longer waits for the UI |
| F5 Multiple pollers | Resolved | The UI poller is removed (Task 19); one worker by lock |
| F6 Full rewrite on every mutation | Resolved | Partial, changed-rows-only sync once per drained queue (2 min → 12 s) |

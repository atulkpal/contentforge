# Google Sheets remote workflow — audit

**Date:** 2026-11-11
**Scope:** the remote-control path only: INBOX commands, profile scans, download batches, status writes, catalogue mirroring, and the loopback bridge.
**Method:** static trace of `app.py`, `sheets_sync.py`, `instagram.py`, `instagram_worker.py`, `instagram_bridge.py` against the observed state files and the user's reported symptoms. No live Google calls were made and no sheet was modified.

## Why this document exists

The user reported two symptoms:

1. With several rows set to `DISCOVER` or `DOWNLOAD`, only the last one is acted on; the ones in between are skipped.
2. A `DOWNLOAD` on one row picks up data that belongs to a different row, especially when another row's `DISCOVER` failed.

Both are reproduced below as code paths, not guesses. The fix is defined in `docs/sheets-task-contract.md`.

## How the workflow works today

| Stage | Code | Behaviour |
|---|---|---|
| Poll | `app.py:354` `@st.fragment(run_every="30s")` | One poll per open Streamlit session. |
| Read | `sheets_sync.py:399` `get_inbox_rows()` | Reads `INBOX!A:H`, 5-second process cache. |
| Scan request | `app.py:408` → `instagram.py:151` | Writes one global control file with `action=scan_profile, url`. |
| Scan execution | `instagram_worker.py:106` | Worker reads that file once per 0.5 s loop, navigates, scrolls up to 160 rounds. |
| Scan result | `instagram_worker.py:204` | Publishes one `result` list into the global state file. |
| Scan pickup | `app.py:375` | Any row in `DISCOVERING` accepts any `scanned` result. |
| Download | `app.py:440-453` | Matches assets by `extractor_id` / `source_url` / `content_id` against the row's `Content IDs` cell. |
| Status write | `sheets_sync.py:405` `update_inbox_row(row_number, ...)` | Writes `C{row}:H{row}`. |
| Mirror | `sheets_sync.py:252` `_sync_tab` | Full read + rewrite of every tab after each mutation. |

## Findings

### F1 — One global scan slot, no request identity (high)

**Symptom.** Two or more profile rows set to `DISCOVER`; the last request wins, middle rows are lost, and links land on the wrong row.

**Mechanism.** There is exactly one control file and one result field:

- `instagram.py:148` writes `instagram_browser_control.json` with `{action, url, requested_at}`. A second request overwrites the first.
- `instagram_worker.py:106` compares `requested_at` to the last handled value, so a new request interrupts the queue rather than joining it.
- `instagram_worker.py:204` stores the result in a single `result` key.
- `app.py:375` assigns that result to the **first** row whose status is `DISCOVERING`, regardless of which URL was scanned.

**Failure sequence.**

1. Row 2 `DISCOVER profile A` → control file points at A.
2. Row 3 `DISCOVER profile B` arrives in the same poll → control file is overwritten with B.
3. Worker scans B and publishes `result` = B's links.
4. The next poll finds row 2 first, marks it `IMPORTED`, and writes **B's** Content IDs to **row 2**.

The result is that profiles are silently swapped and one row is skipped entirely. This is exactly the reported "last one is picked up".

**Aggravating factor.** `instagram_worker.py:213` waits only 90 seconds for the app to acknowledge a result before discarding it (`result=[]` at `:223`). A 30-second poll plus any active download batch exceeds that, so results can vanish even when the routing is correct.

### F2 — Row number is used as identity (high)

**Symptom.** Status and IDs appear on the wrong row; editing the sheet while a batch runs makes it worse.

**Mechanism.** `sheets_sync.py:399` enumerates rows from a cached read; `sheets_sync.py:405` writes back to `C{row}:H{row}`. The cache (`sheets_sync.py:54`) has a 5-second TTL and is process-global. Any insert, delete, sort or filter between the read and the write moves the target.

**Failure sequence.** A task starts on row 7. While its download runs, the user deletes a finished row above it. The next status write goes to row 7, which is now a different task.

### F3 — Asset selection is global and can cross rows (high)

**Symptom.** Downloading one row pulls items that belong to another row, particularly when the other row's discovery failed.

**Mechanism.** `app.py:440-453`:

1. Split the row's `Content IDs` cell on commas.
2. Include every asset whose `extractor_id`, `source_url` or computed content ID is in that set.
3. If nothing matched, **re-discover the row's URL and import whatever it returns**.
4. `add_asset` is globally unique on `source_url` (`database.py:54`), so assets are shared, never owned by a row.

A row whose discovery failed has an empty `Content IDs` cell. Step 3 then imports assets for that URL, and because the catalogue is global, subsequent selection can include assets that another row also references. There is no record of which task produced which asset.

Additionally, when a profile scan fails, `app.py:391` writes the error to the first `DISCOVERING` row in sheet order, not to the row whose scan failed.

### F4 — The acknowledgement window is unrealistic (medium)

`instagram_worker.py:213-226` waits up to 90 s for `status != scanned`, then clears the result. Poll cadence is 30 s and downloads run in the same fragment, so a busy session loses scan output. There is no retry and no error surfaced to the user.

### F5 — Multiple pollers, no lock (high)

`app.py:354` decorates a function that runs once per Streamlit session. Two browser tabs produce two independent pollers with no coordination. Both can claim the same INBOX row and run the same batch. SQLite is in rollback-journal mode (`database.py:8`), so concurrent writers can also raise "database is locked".

### F6 — Full catalogue rewrite on every mutation (medium)

`sheets_sync.py:252` reads and rewrites `ALL CONTENT` plus one tab per creator. With 18 creators that is roughly 60–100 API calls per sync, and `sync_sheets_if_connected()` runs after every local change and every batch. The documented per-user write limit is 60 requests per minute; the backoff at `sheets_sync.py:42` hides the problem rather than preventing it.

### F7 — Remote panels are overwritten on startup (medium)

`sheets_sync.py:328` rewrites `INBOX!J1:M8` every time the schema is ensured, and `sheets_sync.py:394` deletes the legacy `CONTROL` and `SETTINGS` tabs. A global command typed into the panel does not survive a restart, which makes `PAUSE` unreliable exactly when it matters.

### F8 — The UI is the scheduler (high, by design)

`README_CONTENTFORGE_2_0.txt` (now archived) states it plainly: closing the browser session stops polling. The remote path therefore only works while the app is open, which contradicts the intended "control it while travelling" use case.

### F9 — No liveness signal (medium)

Nothing writes a heartbeat to the sheet. A crashed worker leaves rows on `DISCOVERING` indefinitely, indistinguishable from a slow scan. The user cannot tell "still working" from "dead" from their phone.

### F10 — The bridge trusts any extension (low on one PC, high for a public release)

`instagram_bridge.py:37-43` accepts any `Origin` beginning with `chrome-extension://` and has no shared secret. Any installed extension could read pending scan commands or inject catalogue rows and cookies. Acceptable for a single trusted machine; not acceptable as a published default.

## What already works and should be preserved

- `INSERT OR IGNORE` on `source_url` makes repeated discovery idempotent (`database.py:54`).
- JSON state writes are atomic: temp file plus `os.replace` (`instagram.py:58-63`, `instagram_worker.py:18-19`).
- Interrupted downloads recover to `Queued` on startup (`database.py:52`).
- Worker reuse is guarded by a PID liveness probe (`instagram.py:66-79`), so stale state files do not block new scans.
- Cancel and pause are checked between files, never mid-write (`app.py:481-490`), so files are not corrupted.
- The manual extension path is fully independent of the remote path and was not implicated in any finding.
- Download logging records the exact command and the tail of both streams, which is why this audit could be written from evidence rather than guesses.

## Target state (summary)

1. Every row gets a stable `Task ID`; all reads and writes address that ID, never a row number.
2. The task queue lives in SQLite; the sheet is a projection of it.
3. Profile scans use one request file and one result file per task ID, processed FIFO.
4. A detached single-instance worker owns polling and acquisition, with a heartbeat surfaced in the sheet.
5. Catalogue mirroring becomes incremental instead of a full rewrite.
6. The bridge gains a shared token before the project is published.

Detailed schema, state machine and file protocol: [`docs/sheets-task-contract.md`](sheets-task-contract.md).

## Reproduction matrix (to run at Task 23)

| # | Scenario | Expected after fix |
|---|---|---|
| 1 | Rows 2 and 3 both `DISCOVER` separate profiles | Each row receives its own links; both complete |
| 2 | Row 2 `DISCOVER` fails, row 3 `DOWNLOAD` runs | Error stays on row 2; row 3 downloads only its own assets |
| 3 | Start a batch, then insert a row above it | Status still lands on the correct task |
| 4 | Same URL submitted in two rows | Each task tracked separately; no shared ownership ambiguity |
| 5 | Kill the worker mid-batch, restart | Task resumes, no duplicate downloads |
| 6 | Two browser tabs open | Only one poller acts |
| 7 | Row duplicated (same `Task ID`) | Later duplicate is parked, nothing is written |

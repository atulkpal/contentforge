# Implementation Plan: ContentForge — Git, detached worker, per-row task isolation, public release

## Overview

ContentForge currently works: 743 catalogue rows, 572 downloaded, 171 queued, 0 failed, 544 successful gallery-dl runs. But the thing that runs unattended is a Streamlit session, the Google Sheet addresses work by row number instead of identity, and there is no version control. This plan takes the working tool and turns it into a maintainable, publishable project without changing the data it already holds.

The work is ordered so that every phase leaves a working system:

1. **Safety net** — verify a backup, put the source under Git, delete the abandoned theme variants, add licence/docs/CI.
2. **Audit and contract** — write down exactly how the remote Sheet workflow fails today, then define the task identity contract that fixes it.
3. **Task engine** — additive SQLite tables + lease-based task store + extracted acquisition core, all covered by tests that run without Google or Instagram.
4. **Detached worker** — move discovery/download/Sheets polling out of Streamlit into a single-instance worker process with a heartbeat.
5. **UI** — the app becomes an enqueue-and-observe surface; it never downloads inline again.
6. **Row isolation, live** — the `Task ID` column, ID-matched status writes, and a three-row interference test against the real sheet.
7. **Public release** — externalised config, onboarding docs, secret scan, GitHub repo.

## Constraints (agreed with the user)

- **No data deletion.** `downloads/` is never modified by this work. Existing rows in `assets`, `audit_events`, `integration_state` are never deleted or rewritten by tooling.
- **Additive schema only.** `CREATE TABLE IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`, `ALTER TABLE ... ADD COLUMN`. No `DROP`, no destructive `UPDATE` of existing columns beyond the status fields the app already owns.
- **Verified backup first.** A copy of `data/contentforge.db` is taken and integrity-checked before any migration touches the live file.
- **The phone workflow must keep working.** Columns A–H of `INBOX` keep their current meaning. New columns are added to the right of H, and the J:M panels shift right rather than changing shape.
- **Single look.** `app.py`'s dark UI survives; `app_dark.py`, `app_butalism.py`, `app_Stich_interface.py` and their READMEs are deleted (Git history keeps them).
- **Nothing secret is committed.** No DB, media, cookies, OAuth client/token, Chrome profile, or `*.zip`.

## Architecture Decisions

### D1. SQLite is the queue; the Sheet is the interface

Today the Sheet is both the interface and the queue, which is why row position matters. After this change:

```
Google Sheet INBOX  ──read──▶  task reconciliation  ──▶  inbox_tasks (SQLite)
       ▲                                                      │
       └───────── status writes by Task ID ◀── worker claims ──┘
                                                              │
                                                     discovery / download
```

`inbox_tasks` becomes the authority on what is pending, what is running, and what failed. The Sheet cell is a projection of that row. This is what makes a stable ID possible and makes a worker restart safe.

### D2. `Task ID` is a column, not a convention

A `Task ID` (UUID4 hex) is written to `INBOX!I` when the app first sees a row with a command. Every subsequent read/write is matched by that ID, never by `row_number`. If the ID appears zero times or more than once, the task is parked as `ROW_MISMATCH` and no write happens — refusing to guess is the correct behaviour for a shared workbook.

`Submitted At` is not reused as identity: users edit and copy rows, and timestamps collide.

### D3. One request file per scan, not one global slot

The current single `instagram_browser_control.json` + single `result` field cannot represent two pending scans. Replace with:

- `data/scan_requests/<task_id>.json` — written by the app, claimed by the worker
- `data/scan_results/<task_id>.json` — written by the worker, consumed by the app

The worker takes the oldest request, one at a time. A result is only accepted for the task whose ID matches. Two DISCOVER rows produce two request files and two results; the middle row can no longer be skipped.

### D4. Detached worker, single instance, heartbeat

`worker.py` owns polling and acquisition. It takes an exclusive lock (`data/worker.lock`, PID + start time, checked for liveness) so a second launch exits cleanly. It writes `data/worker_heartbeat.json` every 10 s. Streamlit reads SQLite and the heartbeat; it no longer polls Google.

### D5. The task store is the only path to a download

Both the Sheet and the local UI create tasks. There is no second code path that downloads directly from the UI. This removes the duplicate-download race and means "works while travelling" and "works from the desktop" are the same mechanism.

### D6. Config is per-user, never hardcoded

`SPREADSHEET_ID` moves out of `sheets_sync.py` into `data/config.json` (Git-ignored) with a Settings field and a first-run check. A stranger cloning the repo creates their own Google Cloud project; the README documents that.

### D7. Sheet status vocabulary stays

`DISCOVERING / IMPORTED / DOWNLOADING / DOWNLOADED / FAILED / PAUSED / CANCELLED` remain, plus `STALLED` for a task whose worker heartbeat is old. Changing words the user recognises from a phone is not part of this work.

## Confirmed defects (from the audit, before any change)

These are the user-reported issues, traced to code.

**F1 — Last request wins; middle rows are lost.**
`app.py:372-395` accepts any `scanned` result for any `DISCOVERING` row. `instagram.py:144-148` writes one global control file; `instagram_worker.py:106-112` reads it; `instagram_worker.py:204` publishes one `result`. A second DISCOVER overwrites the first request, and the result is attributed to the first `DISCOVERING` row in sheet order. This is exactly "the last one is picked up, not anything in between".

**F2 — Row number is identity.**
`sheets_sync.py:400-418` enumerates rows and `update_inbox_row` writes `C{row}:H{row}`. Insert, delete, sort, or filter between read and write moves the target. `_READ_CACHE` (`sheets_sync.py:27,55-66`) is a 5-second process-global cache, so a batch that takes minutes writes against a stale snapshot.

**F3 — Failed discovery bleeds into a DOWNLOAD row.**
`app.py:441-463` matches assets by intersecting `extractor_id` / `source_url` / `content_id` with a comma-joined `Content IDs` cell. When that cell is empty the code re-discovers the URL and imports whatever it finds. `add_asset` is global and unique on `source_url`, so any row can adopt an asset another row discovered. A failing DISCOVER writes its error to the first `DISCOVERING` row it finds (`app.py:391-395`), not to the row that failed.

**F4 — The acknowledgement window is shorter than real work.**
`instagram_worker.py:213-226` waits up to 90 s for Streamlit to clear `scanned` before discarding the result (`result=[]`). One 30 s poll plus a download batch exceeds that, so scan output is silently dropped.

**F5 — Two pollers, no lock.**
`app.py:353` runs the fragment once per Streamlit session; `app.py:493` downloads in-process. Two browser tabs process the same row twice, and concurrent writers hit SQLite without WAL.

**F6 — Full rewrite per mutation.**
`sheets_sync.py:253-286` reads and rewrites `ALL CONTENT` plus every creator tab on each local mutation. At 19 tabs that is roughly 100 API calls per sync against a 60-writes/minute user quota. The backoff at `:42-52` masks it.

**F7 — Remote panels are clobbered.**
`sheets_sync.py:329-360` rewrites `INBOX!J1:M8` on every process start, and `:394-397` deletes `CONTROL` and `SETTINGS` tabs. A user-entered global command does not survive a restart.

**F8 — The UI is the scheduler.**
`README_CONTENTFORGE_2_0.txt:43` states it: closing the browser stops remote work. This is the blocker for the travel use case.

**F9 — No liveness signal.**
A crashed worker leaves rows on `DISCOVERING` forever, indistinguishable from a slow scan.

**F10 — Bridge trusts any extension.**
`instagram_bridge.py:37-43` accepts any origin beginning `chrome-extension://`; no shared secret. Fine for one PC, not for a public release.

Also worth keeping: `INSERT OR IGNORE` on `source_url` is already idempotent, JSON state writes are atomic (`instagram.py:58-63`), and interrupted downloads recover on startup (`database.py:52`). The audit is not all bad news.

## Task List

### Phase 0 — Safety net and repository

#### Task 1: Verified backup and baseline snapshot
**Description:** Copy `data/contentforge.db` to `backups/contentforge-pre-refactor-<date>.db`, run `PRAGMA integrity_check`, record row counts and file counts in `docs/baseline.md`. No application change.
**Acceptance criteria:**
- [ ] Backup copy exists, opens read-only, `integrity_check` returns `ok`
- [ ] Row counts recorded: assets 743 / downloaded 572 / queued 171 / failed 0
- [ ] `downloads/` file count and total size recorded, before and after, unchanged
**Verification:** Manual: open the backup copy read-only, compare counts with `docs/baseline.md`.
**Dependencies:** None
**Files likely touched:** `backups/` (new, Git-ignored), `docs/baseline.md`
**Estimated scope:** XS

#### Task 2: Initialise Git with a source-only first commit
**Description:** `git init -b main`, add `.gitignore` (DB, media, cookies, OAuth, Chrome profile, `.venv`, `logs/`, `__pycache__`, `*.zip`, `backups/`), `.gitattributes` (LF normalisation, binary media), `.editorconfig`. Commit the current source as the baseline so every later change is a reviewable diff.
**Acceptance criteria:**
- [ ] `git status` clean after commit
- [ ] `git ls-files` contains no `.db`, `.zip`, cookie, token, or file under `downloads/`/`logs/`/`data/instagram_browser_profile`
- [ ] Repo size under ~5 MB
**Verification:** `git ls-files | Select-String -Pattern "\.db$|\.zip$|token|cookies|browser_profile"` returns nothing.
**Dependencies:** Task 1
**Files likely touched:** `.gitignore`, `.gitattributes`, `.editorconfig`
**Estimated scope:** S

#### Task 3: Remove abandoned variants and contradictory docs
**Description:** Delete `app_dark.py`, `app_butalism.py`, `app_Stich_interface.py` and the 12 superseded `README_*.txt` / `FINAL_RELEASE_NOTES.txt` files in one commit, with the message recording that Git history retains them. Move the two durable facts from those files (the task contract and the security rules) into `docs/` first.
**Acceptance criteria:**
- [ ] One app entrypoint remains (`app.py`) and `run_contentforge.bat` still starts it
- [ ] No README claims a version the code does not implement
- [ ] Every deleted file is recoverable via `git show HEAD~1:<path>`
**Verification:** `python -m py_compile app.py`; `git log --diff-filter=D --summary` lists exactly the intended files.
**Dependencies:** Task 2
**Files likely touched:** deletions only, `docs/`
**Estimated scope:** S

#### Task 4: Public-repo scaffolding
**Description:** Rewrite `README.md` as the single source of truth (what it does, what it does not do, install, first-run, screenshots placeholder, rights disclaimer), add `LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`, `docs/architecture.md`.
**Acceptance criteria:**
- [ ] A stranger can follow the README from clone to first successful DISCOVER
- [ ] Licence file present and referenced from README
- [ ] Security policy states that cookies, tokens and the DB are local-only and how to report a leak
**Verification:** Manual read-through by the user; link check with `npx markdown-link-check` or equivalent.
**Dependencies:** Task 3
**Files likely touched:** `README.md`, `LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`, `docs/architecture.md`
**Estimated scope:** M

#### Task 5: Pin dependencies, add lint config and CI
**Description:** Pin the exact versions currently installed (streamlit 1.66.1, pandas 3.1.0, yt-dlp 2026.10.26, gallery-dl 1.32.19, google-api-python-client 2.201.0, google-auth 2.62.1, google-auth-oauthlib 1.5.0, google-auth-httplib2 0.4.4, playwright 1.65.0) in `requirements.txt`, add `requirements-dev.txt` (pytest, ruff), `pyproject.toml`, and a GitHub Actions workflow running compile + ruff + pytest on Windows/Python 3.14. Pinning gallery-dl matters because upstream breakage is this project's known failure mode.
**Acceptance criteria:**
- [ ] Fresh venv install from `requirements.txt` reproduces the running versions
- [ ] CI passes on the baseline commit
- [ ] `requirements-dev.txt` separate so end users do not install test tooling
**Verification:** Create a throwaway venv in `%TEMP%`, install, `pip check`; push branch and watch CI.
**Dependencies:** Task 2
**Files likely touched:** `requirements.txt`, `requirements-dev.txt`, `pyproject.toml`, `.github/workflows/ci.yml`
**Estimated scope:** S

#### Checkpoint A — after Tasks 1–5
- [ ] `git status` clean, no secrets tracked, repo under 5 MB
- [ ] Fresh clone + install + `streamlit run app.py` works
- [ ] CI green
- [ ] User reviews the baseline commit and approves the deletion commit before Phase 1

### Phase 1 — Audit and task contract

#### Task 6: Write the remote-workflow audit
**Description:** Produce `docs/sheets-audit.md` with F1–F10 above, each with the code reference, the user-visible symptom, and the failure sequence. Add a table of the current INBOX lifecycle and a section on what already works.
**Acceptance criteria:**
- [ ] Every finding has a file:line reference
- [ ] Each of the user's two reported symptoms maps to at least one finding
- [ ] Document states what is intentionally unchanged
**Verification:** User reads it and confirms the described symptoms match what they experienced.
**Dependencies:** Task 3
**Files likely touched:** `docs/sheets-audit.md`
**Estimated scope:** S

#### Task 7: Define the task contract
**Description:** Specify `inbox_tasks` and `task_events` schemas, the status machine (`RECEIVED → QUEUED → RUNNING → DONE|FAILED|CANCELLED|STALLED`), lease semantics, ID assignment, duplicate-ID handling, row-mismatch handling, and the Sheet column layout including where the J:M panels move.
**Acceptance criteria:**
- [ ] Status transitions are enumerated with the event that triggers each
- [ ] Failure paths (row moved, row deleted, duplicate ID, worker crash mid-task) each have a defined outcome
- [ ] Column layout diagram shows A–I data, J spacer, K–N panels, O help
**Verification:** Review with the user; no code yet.
**Dependencies:** Task 6
**Files likely touched:** `docs/sheets-task-contract.md`
**Estimated scope:** S

#### Task 8: Build a fake Sheets service and failing isolation tests
**Description:** `tests/fake_sheets.py` emulating the subset of the Google Sheets API used (values.get/update/append/batchUpdate, sheet map). Then write tests that reproduce F1 and F3: three rows (two DISCOVER, one DOWNLOAD), injected row insert, empty `Content IDs`. They must fail against current code.
**Acceptance criteria:**
- [ ] Fake service supports the exact calls used and records them for assertions
- [ ] At least three failing tests, one per defect
- [ ] No network, no real spreadsheet, runs in seconds
**Verification:** `pytest tests/test_isolation.py -q` → expected failures, each naming a finding.
**Dependencies:** Task 7
**Files likely touched:** `tests/fake_sheets.py`, `tests/test_isolation.py`, `pytest.ini`
**Estimated scope:** M

#### Checkpoint B — after Tasks 6–8
- [x] Audit reviewed and accepted
- [ ] Contract approved by the user
- [x] Failing tests demonstrate F1 and F3 on demand
- [ ] User confirms the `Task ID` column placement before any live sheet change
- [x] User confirms contract §10: requested creator owns the asset, coauthors stay metadata
- [x] Decisions recorded 2026-11-11: first scan wins · UI shows coauthors as secondary matches · six single-asset creators left untouched, no merge tool

### Phase 2 — Task engine

#### Task 9: Additive database migration
**Description:** Extend `database.initialize()` with `inbox_tasks`, `task_events`, `assets.requested_creator` (nullable, no backfill) and the indexes, including the partial shortcode expression index from contract §10.3. Idempotent, additive only. Enable `PRAGMA journal_mode=WAL` and `busy_timeout` in `connect()` (pending user approval — see Open Questions).
**Acceptance criteria:**
- [ ] Running `initialize()` twice is a no-op the second time
- [ ] Existing `assets` rows unchanged (count and checksum of `assert` columns compared before/after)
- [ ] `requested_creator` is NULL on every pre-existing row
- [ ] Tested against a copy, then against the live DB with the Task 1 backup in place
**Verification:** `pytest tests/test_migration.py -q`; before/after row count and `sha256` of `select * from assets order by id`.
**Dependencies:** Task 1
**Files likely touched:** `database.py`, `tests/test_migration.py`
**Estimated scope:** S

#### Task 9b: Creator ownership and shortcode dedupe
**Description:** Implement contract §10: stamp `requested_creator` on scan-discovered assets, make `repair_instagram_creator` leave scan-owned assets and their media alone, record coauthors in `metadata_json`, resolve an Instagram shortcode in `add_asset` before inserting, and add `find_duplicate_shortcodes()`.
**Acceptance criteria:**
- [ ] A collab post found on a requested profile is owned by that profile
- [ ] `/p/X/` and `/reel/X/` collapse to one row
- [ ] Coauthors never appear in `creator`
- [ ] Creator tabs group by owner only; the UI filter also matches coauthors as a display-only join
- [ ] No existing row, folder or tab is renamed, moved or deleted
- [ ] No merge tool is built
**Verification:** `pytest tests/test_creator_ownership.py -q`; before/after `assets` count and creators list.
**Dependencies:** Task 9
**Files likely touched:** `database.py`, `app.py`, `sheets_sync.py`, `tests/test_creator_ownership.py`
**Estimated scope:** M

#### Task 10: Task store with lease-based claiming
**Description:** `task_store.py`: create from sheet row, claim with lease token and expiry, complete, fail with error, cancel, park as `ROW_MISMATCH`, append `task_events`. Atomic claim via a single `UPDATE ... WHERE status='QUEUED' AND (lease_expires IS NULL OR lease_expires < ?)`.
**Acceptance criteria:**
- [ ] Two concurrent claimers never both get the same task
- [ ] An expired lease is reclaimable; a live lease is not
- [ ] Every transition writes one `task_events` row
**Verification:** `pytest tests/test_task_store.py -q`, including a threaded double-claim test.
**Dependencies:** Task 9
**Files likely touched:** `task_store.py`, `tests/test_task_store.py`
**Estimated scope:** M

#### Task 11: Extract the acquisition core out of the UI
**Description:** Move discovery/download orchestration from `app.py` into `core/acquisition.py` (and keep `downloader.py` / `discovery.py` as the leaf implementations). Pure move, no behaviour change: `app.py` calls the same functions through the core module.
**Acceptance criteria:**
- [ ] No Streamlit import anywhere under `core/`
- [ ] `app.py` shrinks by the extracted logic and still passes compile
- [ ] Existing manual flows (Add content, Downloads) behave identically
**Verification:** `python -m py_compile`; manual smoke of both pages before and after.
**Dependencies:** Task 2
**Files likely touched:** `core/acquisition.py` (new), `app.py`, `downloader.py`, `discovery.py`
**Estimated scope:** M

#### Task 12: Sheet ↔ task reconciliation adapter
**Description:** `sheet_tasks.py`: read A:I, assign `Task ID` to rows with a command and no ID, create/update local tasks, detect deleted/moved rows, and write status back by locating the ID — never by remembered row number.
**Acceptance criteria:**
- [ ] Re-running reconciliation on an unchanged sheet produces zero writes
- [ ] A row inserted above a running task does not change which task is updated
- [ ] A duplicated `Task ID` parks the later row as `ROW_MISMATCH` and writes nothing
- [ ] The Task 8 isolation tests now pass
**Verification:** `pytest tests/test_isolation.py tests/test_reconcile.py -q`
**Dependencies:** Tasks 8, 10
**Files likely touched:** `sheet_tasks.py`, `tests/test_reconcile.py`
**Estimated scope:** M

#### Checkpoint C — after Tasks 9–12
- [ ] All unit tests green, including the three originally failing isolation tests
- [ ] Live DB migrated once, with the backup verified and `assets` unchanged
- [ ] No UI behaviour change yet — the app still runs exactly as before

### Phase 3 — Detached worker

#### Task 13: Worker process with lock and heartbeat
**Description:** `worker.py`: exclusive lock with liveness check, heartbeat file every 10 s, poll loop, `--dry-run` that reconciles but executes nothing, structured logging to `logs/worker.log` with rotation.
**Acceptance criteria:**
- [ ] Second instance exits with a clear message and does not touch the queue
- [ ] Stale lock from a killed process is detected by PID liveness and reclaimed
- [ ] `--dry-run` performs zero downloads and zero writes to the Sheet
**Verification:** Launch twice; kill the first with `Stop-Process`; restart; confirm reclamation.
**Dependencies:** Task 12
**Files likely touched:** `worker.py`, `logs/` handling, `docs/operations.md`
**Estimated scope:** M

#### Task 14: Run individual-URL DISCOVER and DOWNLOAD through the worker
**Description:** Wire one task end-to-end: Sheet row → discover → assets → download → status by ID. Keep batch size and global RUN/PAUSE/STOP semantics.
**Acceptance criteria:**
- [ ] With the UI closed, a DISCOVER row completes and shows `IMPORTED`
- [ ] A DOWNLOAD row downloads exactly its batch and shows `DOWNLOADED`
- [ ] PAUSE between files leaves remaining assets queued and the row `PAUSED`
- [ ] Retry requeues only failed assets belonging to that task
**Verification:** Live test on a disposable row and a short public YouTube URL.
**Dependencies:** Task 13
**Files likely touched:** `worker.py`, `core/acquisition.py`, `sheet_tasks.py`
**Estimated scope:** M

#### Task 15: Per-request scan files and profile DISCOVER
**Description:** Replace the single control/state slot with `data/scan_requests/<task_id>.json` and `data/scan_results/<task_id>.json`. Worker processes oldest-first, one at a time; result carries the task ID; app accepts only a matching ID.
**Acceptance criteria:**
- [ ] Two profile DISCOVER rows queued together both complete, in order, with their own links
- [ ] Killing the worker mid-scan leaves the request reclaimable, not lost
- [ ] A stale result from a previous run is never applied to a new task
**Verification:** `pytest tests/test_scan_routing.py -q` plus a two-row live test.
**Dependencies:** Task 14
**Files likely touched:** `instagram_worker.py`, `instagram.py`, `worker.py`, `tests/test_scan_routing.py`
**Estimated scope:** M

#### Task 16: Heartbeat-driven status and error attribution
**Description:** Surface worker liveness as `STALLED` on rows whose lease expired, and make every failure write to the task that owns it. Update the `Worker Status` and `Last Message` cells from the heartbeat.
**Acceptance criteria:**
- [ ] Killing the worker turns its running row `STALLED` within two poll intervals
- [ ] Restart resumes that task without duplicating completed assets
- [ ] Error text always lands on the failing row
**Verification:** Kill/restart test with a deliberately failing URL in row 3 while rows 1–2 run.
**Dependencies:** Task 15
**Files likely touched:** `worker.py`, `sheet_tasks.py`
**Estimated scope:** S

#### Task 17: Launchers and scheduled start
**Description:** `run_contentforge.bat` starts worker then UI; `install_scheduled_task.ps1` registers a logon task so remote commands work without the UI open. Document both in `docs/operations.md`.
**Acceptance criteria:**
- [ ] Logon start works after reboot with no console interaction
- [ ] Only one worker runs even if the batch file is double-clicked
- [ ] Uninstall instructions exist
**Verification:** Reboot test; double-click test; `Get-ScheduledTask` shows the entry.
**Dependencies:** Task 16
**Files likely touched:** `run_contentforge.bat`, `install_scheduled_task.ps1`, `docs/operations.md`
**Estimated scope:** S

#### Checkpoint D — after Tasks 13–17
- [ ] UI closed, Sheet DISCOVER + DOWNLOAD completes end-to-end
- [ ] Worker restart resumes without duplicate downloads
- [ ] Only one worker instance possible
- [ ] User runs one real task from their phone before proceeding

### Phase 4 — Front end

#### Task 18: UI enqueues tasks instead of doing work
**Description:** Add content and Downloads pages write tasks and observe them. No `download_asset` call remains in `app.py`. Manual extension import keeps its current direct-to-catalogue path.
**Acceptance criteria:**
- [ ] Every download initiated from the UI appears as a task with an ID
- [ ] Closing the browser mid-batch does not interrupt the download
- [ ] Queue/failed views read from SQLite, not from a re-sync
**Verification:** Start a batch, close the tab, reopen, confirm completion and correct statuses.
**Dependencies:** Task 17
**Files likely touched:** `app.py`, `core/acquisition.py`
**Estimated scope:** M

#### Task 19: Operations panel and UI fixes
**Description:** Add a System section: worker online/offline, heartbeat age, current task, queue depth, last error, restart-worker button. Remove `poll_google_inbox` from `app.py`. Fix the batch-size metric that renders before its widget (`app.py:923` vs `:925`).
**Acceptance criteria:**
- [ ] UI never shows "online" when the heartbeat is stale
- [ ] No Google API call originates from a Streamlit session
- [ ] Batch size card matches the selector on first render
**Verification:** Stop the worker and confirm the panel flips within 20 s; inspect logs for zero Sheets calls from the UI.
**Dependencies:** Task 18
**Files likely touched:** `app.py`
**Estimated scope:** M

#### Task 20: Library read-path cleanup
**Description:** Replace repeated `get_assets()` + per-asset sidecar scans with one query and the existing caches; keep pagination at 40. Measure before/after on the real 743-row library.
**Acceptance criteria:**
- [ ] Library page render time improves measurably
- [ ] No change in which assets match a search or filter
**Verification:** Time the page with 743 rows before and after; compare filtered counts for three queries.
**Dependencies:** Task 18
**Files likely touched:** `app.py`
**Estimated scope:** S

#### Checkpoint E — after Tasks 18–20
- [ ] All five pages work with the worker running and with it stopped
- [ ] No inline downloads remain in the UI
- [ ] Side-by-side timing recorded

### Phase 5 — Row isolation, live

#### Task 21: Add the `Task ID` column and shift the panels
**Description:** One migration call: write `Task ID` header to `I1`, assign IDs to existing command rows, move panels from J:M to K:N and help from N to O, and extend the validation ranges. Idempotent; refuses to run if the expected layout is not found.
**Acceptance criteria:**
- [ ] A–H unchanged, including header text and dropdowns
- [ ] Re-running the migration writes nothing
- [ ] Aborting on unexpected layout leaves the sheet untouched
**Verification:** Run against a copy of the sheet first, then live with the user watching.
**Dependencies:** Task 12, Checkpoint D
**Files likely touched:** `sheet_tasks.py`, `sheets_sync.py`
**Estimated scope:** M

#### Task 22: Replace row-number writes with ID-matched writes
**Description:** Delete the `update_inbox_row(row_number, ...)` path; all writes go through `write_status_by_task_id`. Keep `Submitted At` preservation.
**Acceptance criteria:**
- [ ] No code path writes a status to a row number
- [ ] A row sorted or moved between polls is still updated correctly
- [ ] Duplicate IDs never receive a write
**Verification:** Live test: start a task, sort the sheet, confirm the correct row updates.
**Dependencies:** Task 21
**Files likely touched:** `sheet_tasks.py`, `sheets_sync.py`, `worker.py`, `tests/test_reconcile.py`
**Estimated scope:** M

#### Task 23: Three-row interference test, live
**Description:** Rows: (1) profile DISCOVER, (2) individual DOWNLOAD, (3) DISCOVER of a deliberately bad URL. Run them together. Verify row 1 gets row 1's links, row 2 downloads only its own asset, row 3 fails alone.
**Acceptance criteria:**
- [ ] No row's `Content IDs` contains another row's IDs
- [ ] The failure message appears only on row 3
- [ ] Repeating the test with rows reordered gives the same result
**Verification:** Screenshot of the sheet before/after; `task_events` shows three independent traces.
**Dependencies:** Task 22
**Files likely touched:** none (test artefact in `docs/`)
**Estimated scope:** S

#### Checkpoint F — after Tasks 21–23
- [ ] User reproduces the scenario from their phone
- [ ] Audit findings F1–F4 marked resolved with evidence
- [ ] No data lost, no catalogue rows deleted

### Phase 6 — Public release

#### Task 24: First-run configuration
**Description:** `data/config.json` (Git-ignored) holding spreadsheet ID, batch size, poll interval, worker paths, bridge token. Settings UI field, validation, and a friendly first-run state when unconfigured. Remove the hardcoded `SPREADSHEET_ID` from `sheets_sync.py:15`.
**Acceptance criteria:**
- [ ] A fresh clone with no config starts, explains what is missing, and does not crash
- [ ] Changing the spreadsheet ID in Settings takes effect without editing code
- [ ] No personal ID remains in tracked files
**Verification:** `git grep` for the current ID returns nothing; run with config deleted.
**Dependencies:** Task 19
**Files likely touched:** `sheets_sync.py`, `app.py`, `config.py`, `data/config.example.json`
**Estimated scope:** M

#### Task 25: Onboarding documentation
**Description:** Step-by-step: Google Cloud project, OAuth desktop client, sheet creation and sharing, extension load, dedicated Chrome profile, scheduled worker, troubleshooting. Include screenshots.
**Acceptance criteria:**
- [ ] A non-technical reader can reach a first successful DISCOVER
- [ ] Every failure message in the app maps to a troubleshooting entry
- [ ] Rights/legal section is explicit about not bypassing access controls
**Verification:** Dry run by someone who has not built it, or a written walkthrough the user follows on a second PC.
**Dependencies:** Task 24
**Files likely touched:** `README.md`, `docs/setup.md`, `docs/troubleshooting.md`
**Estimated scope:** M

#### Task 26: Security and secret pass
**Description:** Token-gate the loopback bridge, verify cookie file permissions, redact cookies and tokens from logs, scan full Git history for secrets, confirm `.gitignore` coverage, and document the trust model.
**Acceptance criteria:**
- [ ] Bridge rejects requests without the configured token
- [ ] `git log -p` contains no credential material
- [ ] Logs contain no cookie values or authorization headers
**Verification:** `gitleaks` or `trufflehog` over full history; manual request without token returns 403.
**Dependencies:** Task 24
**Files likely touched:** `instagram_bridge.py`, `chrome_extension/*`, `docs/security.md`
**Estimated scope:** M

#### Task 27: Publish
**Description:** Create the GitHub repository, push `main`, tag `v2.1.0`, write release notes describing the task-identity change and the migration, and enable issues.
**Acceptance criteria:**
- [ ] Public repo contains only source, docs, and config example
- [ ] Release notes tell existing users to back up before upgrading
- [ ] CI green on `main`
**Verification:** Clone into a clean directory, follow the README, confirm success.
**Dependencies:** Tasks 5, 25, 26
**Files likely touched:** none
**Estimated scope:** S

#### Checkpoint G — release gate
- [ ] Fresh clone installs and runs per README
- [ ] No secrets in history
- [ ] Licence and security policy present
- [ ] User approves before the repo is made public

## Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Live DB migration corrupts the catalogue | High | Verified backup, additive-only DDL, before/after checksum of `assets`, migration tested on a copy first |
| Sheet migration writes to the wrong rows | High | Refuses to run on unexpected layout, dry-run against a copy, user present for the live run, IDs written before any status change |
| Instagram breaks during the refactor | Medium | Acquisition code is only moved, not rewritten, in Phase 2; pin gallery-dl; keep the manual extension path intact throughout |
| Detached worker becomes unobservable | Medium | Heartbeat, `STALLED` status, structured log, UI panel, and a restart control |
| Refactor stalls with two half-migrated paths | Medium | Feature flag `worker.enabled`; the UI path stays functional until Phase 4 is signed off |
| WAL mode surprises on a shared folder | Low | WAL is local-only; documented, reversible with `PRAGMA journal_mode=DELETE` |
| Public repo exposes personal data | High | Secret scan over full history, config externalised, `.gitignore` reviewed before the first commit |
| Scope creep into their other known issues | Medium | Those are captured in Open Questions and scheduled after Checkpoint F |

## Decisions (locked 2026-11-11)

| # | Decision |
|---|---|
| 1 | **Licence:** MIT |
| 2 | **Repository:** public, `contentforge`, `main`, under the user's GitHub account (`gh` 2.94.0 available); local `git init` first, push at Phase 6 |
| 3 | **Variants:** delete `app_dark.py`, `app_butalism.py`, `app_Stich_interface.py` and the 12 superseded READMEs; Git history is the archive |
| 4 | **`data.zip` and `working_05_112026_1-58-am.zip`:** move to a `backups/` folder outside the repo and keep them; never on GitHub |
| 5 | **WAL mode:** approved |
| 6 | **`Task ID`:** column I; panels J:M → K:N; help N → O; A–H unchanged for the phone workflow |
| 7 | **Spreadsheet ID:** move out of `sheets_sync.py` into Git-ignored config |
| 8 | **Worker start:** logon Scheduled Task plus a console launcher for debugging |
| 9 | **Chrome:** keep the existing visible dedicated Chrome window exactly as it works today — do not convert to headless |
| 10 | **Test surfaces:** approved (`INBOX_TEST` tab or a sheet copy, one safe public profile, one short YouTube URL) |
| 11 | **Commit style:** small conventional commits, one branch + PR per phase |

### Standing rule from this conversation

> Anything that already works is not touched unless the task explicitly requires it. The visible Chrome lifecycle in particular is left alone.

## Still open (non-blocking unless noted)

1. **Outstanding issue list** — the user's remaining known bugs, to be scheduled after Checkpoint F. *Ask before Phase 5 so the task schema does not need a second migration.*
2. **README identity** — attribution name/handle and tagline. Git identity is `Atul Pal <87218397+atulkpal@users.noreply.github.com>`; confirm the public handle before Task 4.
3. **`INBOX_TEST` tab vs. a full sheet copy** — decide at Task 21 when the migration is rehearsed.
4. **Chrome extension in the public release** — keep as documented manual fallback (current plan); confirm at Task 25 if onboarding friction becomes a concern.

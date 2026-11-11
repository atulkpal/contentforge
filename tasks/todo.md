# ContentForge — working task list

Plan: `tasks/plan.md` · Created from the 2026-11-11 planning session · Task 1 complete

Decisions locked: MIT licence · public repo `contentforge` · delete theme variants · zips moved outside the repo · WAL approved · `Task ID` in column I · spreadsheet ID externalised · worker via logon task + console · visible Chrome unchanged · test surfaces approved · conventional commits with a PR per phase · requested creator owns an asset, coauthors are display-only · first scan wins · existing single-asset creators untouched.

Status key: `[ ]` todo · `[~]` in progress · `[x]` done · `[!]` blocked

## Ground rules for every task

- [ ] No deletions from `downloads/`; existing `assets` rows are never removed or rewritten by tooling
- [ ] Schema changes are additive only (`CREATE ... IF NOT EXISTS`, `ALTER TABLE ADD COLUMN`)
- [ ] Verified DB backup exists before any live migration
- [ ] One app entrypoint (`app.py`), one look, one README
- [ ] Nothing secret, no media, no DB, no zips in Git
- [ ] Tests pass, compile passes, human approves before the next phase

## Phase 0 — Safety net and repository

- [x] **1. Verified backup and baseline** — DB copy + `integrity_check`, record 743/572/171/0 and `downloads/` size · XS — done 2026-11-11, see `docs/baseline.md`
- [x] **2. Git init** — `.gitignore`, `.gitattributes`, `.editorconfig`, source-only baseline commit, repo < 5 MB · S — 32 files tracked, `.git` 0.2 MB
- [x] **3. Delete variants** — `app_dark.py`, `app_butalism.py`, `app_Stich_interface.py`, 12 superseded READMEs (history keeps them) · S — 2,735 lines removed, all recoverable
- [x] **4. Repo scaffolding** — new `README.md`, `LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`, `docs/architecture.md`, `docs/setup.md` · M
- [x] **5. Pin deps + CI** — exact versions, `requirements-dev.txt`, `pyproject.toml`, Windows/Py3.14 Actions workflow, smoke tests · S — ruff clean, 10 tests pass

**Checkpoint A** — clean clone compiles, lints and tests green · no secrets tracked · DB digest and `downloads/` unchanged · **awaiting user approval** (full dependency install from scratch not yet run)

## Phase 1 — Audit and contract

- [x] **6. Remote-workflow audit** — `docs/sheets-audit.md`, findings F1–F10 with file:line evidence · S
- [x] **7. Task contract** — `docs/sheets-task-contract.md`, schema, status machine, leases, column layout · S
- [x] **8. Fake Sheets + failing isolation tests** — reproduce F1, F2 and the scan-slot loss without network · M — 3 red tests, `--runxfail` proves them

**Checkpoint B** — audit and contract written · red tests demonstrate the defects on demand · `Task ID` placement approved · §10 creator rule decided 2026-11-11 · **implementation can start on the user's go**

## Phase 2 — Task engine

- [x] **9. Additive migration** — `inbox_tasks`, `task_events`, `requested_creator`, shortcode index, WAL · S — live DB migrated 2026-11-11, digest and statuses unchanged, backup `contentforge-pre-phase2-20261111-143359.db`
- [x] **9b. Creator ownership + dedupe** — requested creator owns the asset, coauthors stay metadata, `/p/X/` and `/reel/X/` collapse · M — `creator_identity.py`, 11 tests, sheet gains a `Collaborators` column
- [x] **10. Task store** — lease claim, complete, fail, park, event log · M — `task_store.py`, 15 tests including a threaded double-claim
- [x] **11. Extract acquisition core** — `core/acquisition.py`, no behaviour change · M — discovery, import, selection, download and creator repair moved out of `app.py`
- [x] **12. Sheet ⇄ task reconciliation** — assign IDs, match by ID, detect moved/duplicate rows · M — `sheet_tasks.py`, 16 reconcile tests; the two isolation tests now pass without `xfail`

**Checkpoint C** — all unit tests green · live DB migrated once with backup · UI unchanged

## Phase 3 — Detached worker

- [x] **13. Worker process** — single-instance lock, heartbeat, `--dry-run`, rotating log · M — `worker.py`, 13 tests including stale-lock reclaim and a write-free dry run
- [x] **14. Individual-URL DISCOVER + DOWNLOAD through worker** — works with UI closed · M — `worker.py` execution + 10 tests: batch boundary, PAUSE/CANCEL between files, RETRY scope, empty Content IDs, deferred profile scans, Sheet-write failure
- [x] **15. Per-request scan files** — `scan_requests/<task_id>`, `scan_results/<task_id>` · M — code + `tests/test_scan_routing.py` (14 tests) green, F1 isolation test passes without `xfail`, `tests/conftest.py` blocks any test from launching the real browser; live two-profile run 2026-11-12 passed in order with real Chrome (DB copy; it caught Chrome quitting after closing its last tab, now fixed + regression test); first live worker run 2026-11-12: phone-issued DISCOVER on row 21 (`creator_d`) → IMPORTED, 33 links owned by the requested creator, settings panel untouched; backup `contentforge-pre-live-worker-20261112-014159.db`. Revoked Google token now falls back to sign-in. Follow-ups same night: dedicated Chrome closes itself 60 s after its last successful scan (live: closed after 62 s); catalogue mirror runs once per drained queue, only for changed creators, skips unchanged rows, and indexes sidecars per folder (live sync 2 min → 12 s). Remaining: two rows queued together from the phone
- [x] **16. Heartbeat status + error attribution** — `STALLED`, resume, correct row gets the error · S — reaped tasks become `STALLED` on their own row; orphaned leases reclaimed on the first pass (lock proves no other worker); `Worker Status`/`Last Message` written only on change; 6 tests + live `taskkill /F` test (STALLED → IMPORTED, one asset)
- [~] **17. Launchers** — worker + UI batch file, logon Scheduled Task, uninstall notes · S — `run_contentforge.bat` starts worker then UI; `install_scheduled_task.ps1` (+ `-Uninstall`) written and parse-checked; double-launch refused live; UI legacy poller idles while a worker is alive. **User to run the installer and do the reboot test** (registering was blocked for the agent as a persistence change)

**Checkpoint D** — phone-issued DISCOVER + DOWNLOAD completes with UI closed · restart resumes · one instance only · 2026-11-12: phone DISCOVER→DOWNLOAD for `creator_k` (2/2) and `creator_g` (12/12) via the worker; kill/restart and double-launch verified; **logon task install + reboot test still with the user**

## Phase 4 — Front end

- [x] **18. UI enqueues tasks** — no `download_asset` left in `app.py` · M — Downloads/Retry/Discover queue tasks (`core/ui_tasks.py`); live task table from SQLite; legacy INBOX poller deleted (159 lines)
- [x] **19. Operations panel** — worker state, queue, current task, last error, restart; remove polling fragment; fix batch-size card · M — System panel on Overview with Start/Stop/Restart (tested live); zero Google calls from all five pages (trapped); batch size comes from the worker heartbeat
- [x] **20. Library read path** — one query, existing caches, timed on 743 rows · S — one cached metadata build keyed by a library signature: warm render 0.67 s → 0.19 s on 779 rows, identical results for three filter combinations

**Checkpoint E** — five pages work with worker up and down · zero Sheets calls from the UI · 2026-11-12: all five pages render with the worker online and offline, 0 Google calls trapped; Library timing recorded

## Phase 5 — Row isolation, live

- [x] **21. `Task ID` column + panel shift** — `I` data, `J` spacer, `K:N` panels, `O` help, idempotent migration · M — one insert-before-J request; rehearsed on a copy tab, then live 2026-11-12: A:H and Task IDs unchanged, dropdowns moved K→L, re-run writes nothing; INBOX values backed up to `data/inbox-before-layout-migration-20261112-030552.json`
- [x] **22. ID-matched writes** — remove every row-number status write · M — `update_inbox_row` deleted; status, Task ID and duplicate writes go through `guarded_inbox_write` (fresh read → locate by ID/URL → write → read back → undo + retry if a sort moved the row). Row developer metadata was tested and rejected: it does not follow a sort
- [x] **23. Three-row interference test** — DISCOVER / DOWNLOAD / bad DISCOVER, then reordered · S — live, two rounds with a row moved mid-run; no cross-row IDs; found and fixed a bad URL reporting `IMPORTED 0`; evidence in `docs/task23-interference.md`

**Checkpoint F** — user reproduces from phone · F1–F4 resolved with evidence · no data lost · 2026-11-12: F1–F4 (and F5, F6) marked resolved with evidence; no catalogue rows deleted; **phone reproduction is with the user**

## Phase 6 — Public release

- [x] **24. First-run config** — `data/config.json`, Settings field, no hardcoded spreadsheet ID · M — `config.py` (re-read on change, no restart); Settings link/ID field with validation and a 3-step checklist; worker follows the config each pass; fresh-clone test: all five pages render, worker runs with Sheets off
- [x] **25. Onboarding docs** — Google Cloud, OAuth, sheet setup, extension, Chrome profile, troubleshooting · M — `docs/setup.md` walkthrough with a check per step; `docs/troubleshooting.md` covers every user-facing message (enforced by `tests/test_docs_messages.py`); screenshots not included; second-PC walkthrough still to do
- [x] **26. Security pass** — bridge token, cookie permissions, log redaction, full-history secret scan · M — bridge token-gated (live: 403, nothing written); dead scan endpoints and extension polling removed; UI bound to localhost, Streamlit telemetry off; `redact.py` on both logs; credential file names ignored anywhere; history: no real credential in 37 commits (gitleaks blocked for the agent; command in SECURITY.md); ACL finding: `CodexSandboxUsers` can read `data/` via the parent `projects` folder
- [~] **27. Publish** — GitHub repo, `v2.1.0` tag, release notes with backup warning · S — 2026-11-12: history scrubbed (spreadsheet ID, Gmail author, creator handles, post IDs; backup bundle + mapping in `backups/`), pushed to **private** `atulkpal/contentforge`, CI green; going public, tag and notes still to do

**Checkpoint G** — fresh clone works per README · no secrets in history · user approves going public

## User-reported issues

| # | Report | Where it is handled |
|---|---|---|
| U1 | Only the last `DISCOVER` is acted on; rows in between are skipped | F1 · Tasks 12, 15 |
| U2 | A collab Reel is shown under two creators, and the second one gets its own spreadsheet tab | §10 · Task 9b |
| U3 | "Only the creator I requested should be catalogued; other users found there should not be added" | §10.2 · Task 9b |

Decided 2026-11-12: name **ContentForge**, tagline "Collect boldly. Organise beautifully.", subtitle "A local-first archive for Instagram and YouTube, run from a Google Sheet on your phone.", credit "Built by Ashwath AI · created by Atul Pal (@atulkpal)"; LICENSE copyright: Ashwath AI (registered business); pyproject author Atul Pal, maintainer Ashwath AI. Still open: the user's known-issues list before going public.

# Baseline snapshot — pre-refactor

Taken 2026-11-11 19:44 local, before any source, schema, or repository change.

## Database

| Item | Value |
|---|---|
| Live file | `data/contentforge.db` (24.42 MB) |
| Backup | `backups/contentforge-pre-refactor-20261111-1944.db` |
| Backup SHA-256 | `35AC7E962586DA2CD909244141AC5079DF3812F57395FA70656B687B4DDED930` |
| `PRAGMA integrity_check` | `ok` (live and backup) |
| Rows in `assets` | 743 |
| Statuses | Downloaded 572 · Queued 171 · Failed 0 |
| Platforms | Instagram 682 · YouTube 61 |
| Distinct creators | 18 |
| Rows with `file_path` | 572 |
| `audit_events` rows | 0 |
| `integration_state` rows | 0 |
| Oldest / newest `created_at` | 2026-11-03 15:01:55 / 2026-11-10 13:50:07 |
| `assets` table digest (sha256 over `select * order by id`) | `ad7d9c3ee7b486493c6816b08c858dbe16963942135d3ac2ba7b8c0f3e71c583` |

The live and backup digests are identical, so the backup is a faithful copy.

## Media

| Item | Value |
|---|---|
| Files under `downloads/` | 6,725 |
| Total size | 6,196.3 MB |
| Media files | 3,381 |
| JSON sidecars | 3,343 |
| Creator folders on disk | 23 (includes `Unknown Creator` and `YouTube/*`) |
| Dedicated Chrome profile | 753.8 MB (`data/instagram_browser_profile`) |

`downloads/` is treated as read-only for this work.

## Environment at baseline

| Item | Value |
|---|---|
| Python (venv) | 3.14.7 |
| streamlit | 1.66.1 |
| pandas | 3.1.0 |
| yt-dlp | 2026.10.26 |
| yt-dlp-ejs | 0.8.0 |
| gallery-dl | 1.32.19 (installed in venv; a second copy sits in the global Python 3.14 Scripts directory) |
| playwright | 1.65.0 |
| google-api-python-client | 2.201.0 |
| google-auth / oauthlib / httplib2 | 2.62.1 / 1.5.0 / 0.4.4 |
| Git | repository not initialised |
| GitHub CLI | 2.94.0, authenticated identity available |

## Rollback

If any later step needs to be undone:

1. Stop ContentForge (`run_contentforge.bat` console) and the Instagram worker.
2. Close the dedicated ContentForge Chrome window.
3. Copy `backups/contentforge-pre-refactor-20261111-1944.db` over `data/contentforge.db` (full rollback to before the refactor), or `backups/contentforge-pre-phase2-20261111-143359.db` to undo only the Task 9 migration. Both hold identical catalogue data; the Phase 2 copy predates the new tables and the `requested_creator` column.
4. Delete `data/contentforge.db-wal` and `data/contentforge.db-shm` if present, and stop every process using the file first.
5. Restart.

`downloads/` is not involved in rollback and must not be modified.

## Verification performed

- [x] Backup exists and is byte-identical in digest to the live DB
- [x] `integrity_check` returns `ok` on both copies
- [x] Row counts and statuses recorded
- [x] `downloads/` file count, size, media count and sidecar count recorded

## Checkpoint A comparison (2026-11-11, after Tasks 2–5)

| Check | Baseline | After | Result |
|---|---|---|---|
| `assets` rows | 743 | 743 | unchanged |
| `assets` digest | `ad7d9c3e…3e71c583` | `ad7d9c3e…3e71c583` | unchanged |
| `integrity_check` | `ok` | `ok` | unchanged |
| `downloads/` files | 6,725 | 6,725 | unchanged |
| `downloads/` size | 6,196.3 MB | 6,196.3 MB | unchanged |
| Media / sidecars | 3,381 / 3,343 | 3,381 / 3,343 | unchanged |

Nothing under `data/` or `downloads/` was written during Phase 0. The Streamlit app was deliberately not launched, because startup reconciliation can move media files into corrected creator folders.

## Phase 2 migration record (2026-11-11, Task 9)

Before the live database was touched, a second copy was taken through SQLite's backup API:

| Item | Value |
|---|---|
| File | `backups/contentforge-pre-phase2-20261111-143359.db` |
| Size | 24.42 MB |
| SHA-256 | `628EB82F06F2B8EA6F35346A78F72EB7A7AF7B2DB2C672CC8D1CDFCD020F338A` |
| `integrity_check` | `ok` |

Migration result:

| Check | Before | After |
|---|---|---|
| `assets` rows | 743 | 743 |
| Status counts | 572 Downloaded / 171 Queued | identical |
| Stable digest | `51c06fbf…` | `51c06fbf…` |
| `requested_creator` non-null | — | 0 (no backfill) |
| New tables | — | `inbox_tasks`, `task_events` |
| New indexes | — | `idx_inbox_tasks_status`, `idx_task_events_task`, `idx_assets_instagram_shortcode` |
| `journal_mode` | `delete` | `wal` |
| `integrity_check` | `ok` | `ok` |
| `downloads/` | 6,725 files / 6,196.3 MB | unchanged |

The stable digest hashes every pre-migration column except `status`, `error` and `updated_at`, which `initialize()` is allowed to touch when recovering an interrupted download. There were zero `In Progress` rows, so nothing was recovered or rewritten.

`SELECT *` digests recorded earlier (`ad7d9c3e…`) are no longer directly comparable, because the row shape now includes `requested_creator`. Use the stable digest (`sha256` over `id, platform, creator, title, source_url, extractor_id, upload_date, duration, view_count, description, thumbnail, file_path, metadata_json, created_at`) from here on.

### Migration additions

- `assets.requested_creator TEXT` — nullable, all existing rows `NULL`.
- `inbox_tasks`, `task_events` and their indexes — per `docs/sheets-task-contract.md` §2.
- `idx_assets_instagram_shortcode` — partial expression index for duplicate lookup, no column and no row rewrite.
- `PRAGMA journal_mode=WAL` set once in `initialize()`; `PRAGMA busy_timeout=30000` on every connection.


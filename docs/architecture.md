# Architecture

## Purpose

ContentForge is a single-user, local-first acquisition and catalogue tool. It favours reliability on one machine over horizontal scale, and it treats the local SQLite database as the only source of truth.

## Modules

| Module | Responsibility |
|---|---|
| `worker.py` | The detached worker: single-instance lock, heartbeat, reconciles the INBOX, claims one task at a time and runs it. Owns every Google Sheets call. |
| `task_store.py` | `inbox_tasks` and `task_events`: lease-based claim, complete, fail, release, stall reaping. |
| `sheet_tasks.py` | INBOX ⇄ task reconciliation by Task ID: assign IDs, detect moved, duplicate and lost rows, write statuses. |
| `sheets_sync.py` | Google Sheets access: guarded INBOX writes (locate by ID, write, read back, undo if moved), panels, and the catalogue mirror (ALL CONTENT + per-creator tabs). |
| `inbox_layout.py` | Detects the INBOX layout and builds the one-request Task ID migration. |
| `core/acquisition.py` | Discovery, import, selection and download of assets, shared by the worker. |
| `core/ui_tasks.py` | What the UI may do with work: queue a task and read the queue. |
| `core/worker_requests.py` | Local hand-off files for the Sheet work the UI asks for (full sync, deletion requests). |
| `core/library.py` | Library display rules shared by the cards and the filters. |
| `app.py` | Streamlit UI: Overview (with the worker's System panel), Library, Downloads, Add content, Settings. Never downloads and never calls Google. |
| `database.py` | SQLite schema, additive migrations, asset CRUD, startup recovery of interrupted rows. |
| `creator_identity.py` | Who owns an asset (the requested creator) and shortcode dedupe. |
| `discovery.py` | URL validation and catalogue discovery for YouTube (via `yt-dlp`) and Instagram (delegated). |
| `downloader.py` | Filename/folder safety and dispatch to the Instagram or `yt-dlp` downloader. |
| `instagram.py` | Instagram URL parsing, the per-task scan queue, browser-session lifecycle, `gallery-dl` invocation. |
| `instagram_worker.py` | Owns the dedicated Chrome over CDP, serves scan requests oldest first, closes Chrome after 60 s idle. |
| `instagram_bridge.py` | Loopback HTTP bridge on `127.0.0.1:8765` for the Chrome extension's manual collection. |

## Data flow

```
 Google Sheet INBOX ──reconcile (by Task ID)──▶ worker.py ──claim──▶ task_store (SQLite)
        ▲                                          │
        │ guarded status writes                    ├── DISCOVER (URL) ──▶ discovery ──▶ catalogue
        └──────────────────────────────────────────┤
                                                   ├── DISCOVER (profile) ──▶ data/scan_requests/<task_id>.json
                                                   │        instagram_worker (Chrome) ──▶ data/scan_results/<task_id>.json
                                                   └── DOWNLOAD / RETRY ──▶ downloader ──▶ downloads/<Platform>/<Creator>/

 Streamlit UI ──queue tasks──▶ task_store          UI ──hand-off files──▶ worker ──▶ Google
             ◀──read──────── SQLite, heartbeat
```

## Process model

| Process | Lifetime | Notes |
|---|---|---|
| Worker (`worker.py`) | From logon (Scheduled Task) or `run_contentforge.bat` | One instance by lock. Polls every 15 s. A killed worker's task is marked `STALLED` and resumed by the next one. |
| Streamlit (`app.py`) | While you use it | Queues work and shows it. Closing it never interrupts a download. |
| Instagram browser worker (`instagram_worker.py`) | Started by the worker for a profile scan | One scan at a time; closes Chrome 60 s after its last successful scan. |
| Chrome (dedicated profile) | While scans are queued | Separate from the daily profile. Holds the Instagram session. |
| Chrome extension | Browser lifetime | Manual link collection into the bridge. |

## Storage

```
data/contentforge.db                   assets, inbox_tasks, task_events (WAL)
data/worker.lock, worker_heartbeat.json  single instance and liveness
data/scan_requests/, scan_results/      one file per profile scan, named by task
data/catalogue_sync_request.json, sheet_delete_*.json   UI → worker hand-off
data/instagram_browser_profile/         dedicated Chrome profile
data/instagram_session_cookies.txt      Netscape cookie file
data/instagram_profile_progress.json    per-profile emitted links
downloads/<Platform>/<Creator>/         media + gallery-dl sidecars
logs/worker.log                         rotating worker log
```

## Resolved structural constraints

The audit in `docs/sheets-audit.md` lists them; evidence is in `docs/task23-interference.md`.

1. Remote control no longer depends on an open browser tab: the worker owns the INBOX, and only one can run.
2. INBOX rows are addressed by a stable Task ID in column I. Every write is confirmed on the row that owns it.
3. Each profile scan has its own request and result file, so concurrent DISCOVERs cannot swap results.
4. The catalogue mirror sends only changed rows of changed creators, once per drained queue.

## Design principles

- Local first: no hosted component, no account, no telemetry.
- One source of truth: SQLite. The spreadsheet is a projection and a command channel.
- Cooperative cancellation: never kill a downloader mid-file; check between files.
- Additive migrations: the catalogue must survive every upgrade.
- No access-control bypass: only content the signed-in user can already reach.

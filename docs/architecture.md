# Architecture

## Purpose

ContentForge is a single-user, local-first acquisition and catalogue tool. It favours reliability on one machine over horizontal scale, and it treats the local SQLite database as the only source of truth.

## Modules

| Module | Responsibility |
|---|---|
| `app.py` | Streamlit UI: Overview, Library, Downloads, Add content, Settings. Also currently hosts the Google Sheets poll fragment. |
| `database.py` | SQLite schema, additive migrations, asset CRUD, startup recovery of interrupted rows. |
| `discovery.py` | URL validation and catalogue discovery for YouTube (via `yt-dlp`) and Instagram (delegated). |
| `downloader.py` | Filename/folder safety and dispatch to the Instagram or `yt-dlp` downloader. |
| `instagram.py` | Instagram URL parsing, browser-session lifecycle, `gallery-dl` invocation, cookie-file handling. |
| `instagram_worker.py` | Long-lived worker that owns the dedicated Chrome instance over CDP, scans profile grids, writes results and progress. |
| `instagram_bridge.py` | Loopback HTTP bridge on `127.0.0.1:8765` for the Chrome extension's manual collection. |
| `sheets_sync.py` | Google Sheets mirror (ALL CONTENT plus per-creator tabs) and the remote INBOX command reader. |

## Data flow

```
                    ┌──────────────────────────────┐
   Chrome extension │  manual: collect links       │
                    └──────────────┬───────────────┘
                                   │ POST /catalogue
                                   ▼
                    ┌──────────────────────────────┐
                    │  instagram_bridge (127.0.0.1)│
                    └──────────────┬───────────────┘
                                   │ read_inbox
                                   ▼
   Google Sheet ──poll──▶ app.py poll fragment ──▶ discovery / downloader
        ▲                        │                        │
        │                        ▼                        ▼
        └──── status writes ── SQLite catalogue ◀── downloads/<Platform>/<Creator>/
                                 │
                                 ▼
                        Streamlit UI (read/write)
```

## Process model (current)

| Process | Lifetime | Notes |
|---|---|---|
| Streamlit (`app.py`) | User session | Runs the UI **and** the 30-second Sheets poll. Closing the tab stops remote commands. |
| Instagram worker (`instagram_worker.py`) | Spawned on demand | Owns Chrome over CDP on port 9222. One scan at a time. Exits when the browser closes. |
| Chrome (dedicated profile) | Until closed | Separate from the daily profile. Holds the Instagram session. |
| Chrome extension | Browser lifetime | Manual collection plus a legacy background poller. |

## Storage

```
data/contentforge.db        assets, audit_events, integration_state
data/instagram_browser_profile/  dedicated Chrome profile
data/instagram_session_cookies.txt  Netscape cookie file
data/instagram_profile_progress.json  per-profile emitted links
data/instagram_browser_state.json / control.json  worker IPC
downloads/<Platform>/<Creator>/  media + gallery-dl sidecars
logs/                       acquisition and worker logs
```

## Known structural constraints

These are documented so they are not mistaken for accidents. The audit in `docs/sheets-audit.md` tracks their resolution.

1. The Sheets poll lives inside the UI session, so remote control requires an open browser tab, and two open tabs poll concurrently.
2. The remote inbox is addressed by spreadsheet row number, not by a stable identity.
3. The browser worker exposes one global scan result, not one per request.
4. Catalogue mirroring rewrites every tab on each mutation, which does not scale past a few thousand rows.

## Design principles

- Local first: no hosted component, no account, no telemetry.
- One source of truth: SQLite. The spreadsheet is a projection and a command channel.
- Cooperative cancellation: never kill a downloader mid-file; check between files.
- Additive migrations: the catalogue must survive every upgrade.
- No access-control bypass: only content the signed-in user can already reach.

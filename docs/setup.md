# Setup

This covers the optional integrations. The base app runs without any of it.

## 1. Python environment

```bat
py -3 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

`setup_windows.bat` does this for you. `run_contentforge.bat` starts the app inside the virtual environment.

## 2. Chrome extension (manual Instagram collection)

1. Open `chrome://extensions`.
2. Enable **Developer mode**.
3. Choose **Load unpacked** and select the `chrome_extension` folder in this project.
4. Pin **ContentForge Instagram Collector** to the toolbar.
5. Open an Instagram profile in the same Chrome window, scroll until the grid loads, then click the extension and press **Collect visible Instagram links**.
6. In ContentForge, open **Add content** and press **Import Chrome links**.

The extension posts to `http://127.0.0.1:8765`, which only listens while ContentForge is running. It also copies your Instagram session cookies into `data/instagram_session_cookies.txt` so the downloader can authenticate. That file is a credential.

## 3. Dedicated Chrome profile (automatic profile discovery)

Automatic discovery uses its own Chrome profile at `data/instagram_browser_profile`, on debugging port 9222. It is deliberately separate from your daily profile.

- First use opens a Chrome window and asks you to sign in to Instagram once.
- Say signed in, later scans reuse the session.
- Close that window when you are finished; it is reopened on demand.
- `gallery-dl` and the worker both prefer the locally stored cookie file over reading your main browser.

If the worker cannot start, check `data/instagram_browser_worker.log` and confirm no other process is using port 9222.

## 4. Google Sheets remote control

### Create the credentials

1. Open the [Google Cloud console](https://console.cloud.google.com/).
2. Create a project, then enable the **Google Sheets API**.
3. Configure the OAuth consent screen (External is fine; add yourself as a test user).
4. Create credentials → OAuth client ID → **Desktop app**.
5. Download the JSON and save it as `data/google_oauth_client.json`.

### Create the spreadsheet

1. Create a spreadsheet and note its ID from the URL:
   `https://docs.google.com/spreadsheets/d/<SPREADSHEET_ID>/edit`
2. Make sure the Google account you will authorize has edit access.

### Point ContentForge at it

Tell ContentForge which spreadsheet to use. Copy the ID from your sheet's URL (`https://docs.google.com/spreadsheets/d/<ID>/edit`) into `data/config.json`:

```json
{"spreadsheet_id": "<ID>"}
```

or set the environment variable `CONTENTFORGE_SPREADSHEET_ID`. `data/` is Git-ignored, so your ID never ends up in the repository.

### Authorize

Start the app, open **Settings**, and press **Connect Google account**. A browser window opens for the local OAuth flow. The token is written to `data/google_token.json` and refreshed automatically; if it is ever revoked, ContentForge asks you to sign in again.

The sync creates:

- `ALL CONTENT` — the full catalogue, 21 columns
- one tab per creator
- `INBOX` — A:H for commands, I for the Task ID (filled in by ContentForge), K:N for settings and control, O for help

### Use the inbox

1. Paste a URL into column A.
2. Set column C to `DISCOVER`.
3. Wait for `Status` to become `IMPORTED`.
4. Set column C to `DOWNLOAD`.
5. The row moves to `DOWNLOADING`, then `DOWNLOADED` or `FAILED`.

`CANCEL` stops that row between files. `RETRY` requeues only its failed items. The global `RUN` / `PAUSE` / `STOP` cell and the batch size live in the panels to the right.

The background worker reads the inbox every 15 seconds, so the UI does not need to be open. Install it to start at logon with `install_scheduled_task.ps1` (see `docs/operations.md`). Several rows can run at once; each gets only its own result, even if you sort the sheet meanwhile.

## 5. Troubleshooting

| Symptom | Check |
|---|---|
| `Chrome bridge unavailable` | Another process is using port 8765, or the app is not running. |
| Extension collects nothing | Scroll the profile until thumbnails are visible; Instagram lazy-loads the grid. |
| Profile scan never finishes | Sign in to Instagram in the dedicated Chrome window; check `data/instagram_browser_state.json`. |
| `gallery-dl` errors | `gallery-dl --version` must be 1.32.19 or newer; Instagram changes break extractors regularly. |
| Sheets sync fails with quota errors | Too many writes in a minute. Wait, then sync again. The catalogue mirror rewrites every tab. |
| Downloads land under `Unknown Creator` | The sidecar JSON was missing. Re-download the item so metadata is written. |

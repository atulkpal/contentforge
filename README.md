# ContentForge

**Collect boldly. Organise beautifully.**

A local-first archive for Instagram and YouTube, run from a Google Sheet on your phone.

ContentForge discovers, downloads and catalogues the Instagram and YouTube media you are allowed to keep. A background worker on your PC does the work; a Google Sheet INBOX lets you queue it from your phone.

Everything runs on your own machine. The catalogue lives in SQLite, the media lives in a folder you own, and nothing is uploaded anywhere except the spreadsheet rows you explicitly ask for.

**Open source · MIT licence.** Free to use, change and share. [Download the latest release](https://github.com/atulkpal/contentforge/releases/latest), then follow the [setup guide](docs/setup.md). The guide covers the Google Sheet and the Chrome extension. If you'd rather not set it up yourself, Ashwath AI can do it for you (setup service: see the [ContentForge page](https://ashwathai.online/products/contentforge/)).

## What it does

- **Catalogue** — one SQLite library for every asset: platform, creator, caption, status, local file path, carousel composition.
- **Instagram** — collects post/Reel permalinks from a profile you have open in Chrome (via a local extension), then downloads each item with `gallery-dl`. A dedicated Chrome profile can also be driven automatically for profile discovery.
- **YouTube** — discovers channels, playlists and individual videos through `yt-dlp` and queues them.
- **Downloads** — sequential batches, resumable, with per-file retry and error capture.
- **Google Sheets (optional)** — a remote inbox. Paste a URL from your phone, choose `DISCOVER` or `DOWNLOAD`, and the PC picks it up. The sheet also mirrors the whole catalogue.
- **Updates** — the worker looks for new versions of its downloaders once a day and installs them when you say yes.
- **Local UI** — a Streamlit workspace for browsing, searching, inspecting and deleting what you collected.

## What it deliberately does not do

- It does not bypass private accounts, login walls, rate limits or any other access control.
- It does not publish, repost or schedule content.
- It does not upload your media, cookies or database anywhere.
- It does not promise that a public post is licensed for reuse. See [Rights and legal](#rights-and-legal).

## Requirements

- Windows 10 or 11 (the launchers and the Chrome automation are Windows-specific; the Python modules themselves are portable)
- Python 3.11 or newer (developed on 3.14)
- Google Chrome, signed in to Instagram in a normal profile
- Optional: a Google account if you want the Sheets integration

## Install

```bat
git clone <your-fork-url> ContentForge
cd ContentForge
setup_windows.bat
```

`setup_windows.bat` creates `.venv`, installs the pinned requirements, and creates `data/`, `downloads/` and `logs/`.

To install manually:

```bat
py -3 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

## Run

```bat
run_contentforge.bat
```

The app opens at `http://localhost:8501` (this PC only), and a minimised worker window starts alongside it. The worker does all discovery and downloading, so closing the browser tab never interrupts a download. To start the worker at every sign-in instead, run `install_scheduled_task.ps1` once.

First run creates `data/contentforge.db`. Nothing else is required to browse and download YouTube content.

**New here?** Follow [`docs/setup.md`](docs/setup.md) step by step; every error message is explained in [`docs/troubleshooting.md`](docs/troubleshooting.md).

## Instagram setup

Two independent paths exist, and they are intentionally separate:

1. **Manual collection (default).** Open Instagram in your normal Chrome profile, load a creator's grid, click the ContentForge extension, and press **Collect visible Instagram links**. The links arrive in the local bridge; import them from **Add content**.
2. **Automatic profile discovery (optional).** ContentForge opens a dedicated Chrome profile stored in `data/instagram_browser_profile` and scans the profile you submit. Sign in there once. This profile is separate from your daily Chrome profile.

Install the extension from `chrome_extension/` via `chrome://extensions` → Developer mode → **Load unpacked**, then paste the bridge token from **Add content → Bridge token for the extension** into its popup once. The bridge refuses requests without it.

The extension can read your Instagram session cookies so the downloader can authenticate. They are written to `data/instagram_session_cookies.txt` and never leave the machine. Treat that file like a password.

## Google Sheets (optional)

SQLite stays the source of truth. The spreadsheet is a mirror plus a command inbox.

1. Create a Google Cloud project and an OAuth **Desktop** client.
2. Save the client JSON as `data/google_oauth_client.json`.
3. Create a spreadsheet and paste its link into **Settings → Spreadsheet link or ID** (saved in `data/config.json`, never in the code).
4. In **Settings**, press **Connect Google account**. The worker builds the INBOX and the catalogue tabs.

Every INBOX row gets a stable Task ID in column I, so several rows can run at once without interfering, even if you sort the sheet.

Inbox commands:

| Command | Effect |
|---|---|
| `DISCOVER` | Catalogue the URL's accessible items. Profile URLs are scanned in the dedicated browser. |
| `DOWNLOAD` | Download queued items for that row, up to the batch size. |
| `CANCEL` | Stop that row between files. Completed files are kept. |
| `RETRY` | Requeue only the failed items for that row. (`DOWNLOAD` does the same once nothing else is left.) |
| `DELETE` | Remove the media of everything from that row; the records stay, so it is never downloaded again. |
| `FORCE DOWNLOAD` | Download that row's removed media again. |

Global `RUN` / `PAUSE` / `STOP` and the batch size live in the panels to the right of the inbox.

**Delete keeps the record.** Deleting removes a post's media (videos, images,
every carousel slide) but keeps its catalogue row, its `.json` sidecars and a
small thumbnail, and its status becomes `Media removed`. The post is then
never downloaded again: DISCOVER counts it as already catalogued and DOWNLOAD
skips it. `FORCE DOWNLOAD` brings it back. The same rule applies everywhere:

| Where | Delete | Get it back |
|---|---|---|
| INBOX Command | `DELETE`: everything from that row (a profile or channel row means all of that creator's posts; a single-post link means that post) | `FORCE DOWNLOAD` |
| Sheet Action (column S) in ALL CONTENT or a creator tab | `DELETE` for that post | `FORCE DOWNLOAD` |
| Library card / Creator management | **Delete media** | **Force download** |

Sheet deletes happen straight away (the worker reads column S about every
30 seconds and clears the cell once done). Posts that were never downloaded
are left as they were.

## Storage

```
data/contentforge.db            catalogue (SQLite)
data/instagram_browser_profile/ dedicated Chrome profile
data/instagram_session_cookies.txt
downloads/<Platform>/<Creator>/ media and gallery-dl sidecars
logs/                            acquisition and worker logs
```

`data/`, `downloads/`, `logs/` and every credential file are Git-ignored.

## Architecture

See [`docs/architecture.md`](docs/architecture.md) for the module map, the data flow, and the current process model.

## Project status

The application works and is in daily use. Remote control runs in a detached background worker that starts at logon, so the UI can stay closed. Every INBOX row has a stable Task ID, and concurrent commands cannot interfere with each other (see `docs/task23-interference.md`). It is being prepared for a public release.

## Rights and legal

Only download and reuse content you are authorised to use. A public post is not a licence. Instagram's terms restrict automated access; you are responsible for complying with them and with local copyright law. This project is a personal archiving tool, not a scraper-as-a-service, and it will not be extended to defeat access controls.

## Security

Secrets stay local. Read [`SECURITY.md`](SECURITY.md) before using the Sheets integration on a shared machine.

## Privacy

ContentForge sends nothing to us: no account, no server, no analytics. If you connect Google Sheets, the sign-in stays on your PC and is used only for the spreadsheet you choose. Read the [privacy policy](PRIVACY.md) (published at [ashwathai.online/products/contentforge/privacy](https://ashwathai.online/products/contentforge/privacy/)).

## Licence

[MIT](LICENSE)

---

Built by **[Ashwath AI](https://ashwathai.online/)** · created by **Atul Pal** ([@atulkpal](https://github.com/atulkpal)) · [ContentForge home page](https://ashwathai.online/products/contentforge/) · [Terms](https://ashwathai.online/terms/)

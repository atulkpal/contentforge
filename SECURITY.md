# Security policy

## Reporting a vulnerability

Open a private security advisory on GitHub, or email the maintainer. Please do not file a public issue for anything involving credentials, local file access or the loopback bridge.

## What this project stores locally

| File | Contents | Sensitivity |
|---|---|---|
| `data/contentforge.db` | Catalogue, captions, file paths, task history | Personal |
| `data/instagram_session_cookies.txt` | Live Instagram session cookies | **Credential** |
| `data/instagram_browser_profile/` | A full Chrome profile, including cookies and history | **Credential** |
| `data/google_oauth_client.json` | OAuth client ID and secret | **Credential** |
| `data/google_token.json` | Refresh and access tokens for your spreadsheet | **Credential** |
| `data/config.json` | Spreadsheet ID and local settings | Personal |
| `downloads/` | Media and metadata you acquired | Personal |

None of these are committed to Git. `.gitignore` excludes `data/`, `downloads/`, `logs/`, `backups/`, archives and `.env` files.

## Trust model

ContentForge trusts **your Windows account on this PC** and nothing else.
Everything it stores lives under the project folder, and every listener is
bound to `127.0.0.1`.

| Boundary | Control | What it stops | What it does not stop |
|---|---|---|---|
| Streamlit UI (`localhost:8501`) | `.streamlit/config.toml` binds to `localhost` | Other devices on your network opening the UI (it has no login and can delete the library) | Programs already running as you on this PC |
| Extension bridge (`127.0.0.1:8765`) | Every request must carry the bridge token (`X-ContentForge-Token`, constant-time compare); one endpoint, `POST /catalogue` | Other extensions in the same Chrome, web pages, and local programs that do not have the token, writing links or planting Instagram cookies | A program that can read `data/config.json` |
| Instagram cookies from the extension | Only `instagram.com` cookies are written to `data/instagram_session_cookies.txt` | Foreign cookies smuggled in with a request | — |
| Google Sheets | Only the worker calls Google; the UI's one call is the first sign-in you start | A browser tab or a second UI session acting on the INBOX | Anyone you share the spreadsheet with: treat INBOX edit access as permission to queue downloads on this PC |
| Logs | `redact.py` masks cookie values, OAuth tokens, client secrets, bearer and bridge headers before anything is written | Credentials echoed in a downloader's error text | — |
| Git | `data/`, `downloads/`, `backups/`, `logs/` and credential file names (`client_secret*.json`, `*cookies*.txt`, `token.json`, …) are ignored anywhere in the tree | Committing a credential by saving it in the wrong folder | — |

The **bridge token** is generated on first start and shown in ContentForge →
Add content → *Bridge token for the extension*. Paste it into the extension's
popup once. **Generate a new token** there retires the old one immediately.

## Network exposure

- The UI listens on `localhost:8501` only. Streamlit usage statistics are turned off.
- The Chrome extension talks to the loopback bridge on `127.0.0.1:8765` with the bridge token. Neither is reachable from other machines.
- Nothing is sent to a third party except Google Sheets API calls you authorize, and the requests `yt-dlp` / `gallery-dl` make to the platforms you ask them to fetch.
- Cookies are never sent to Google Sheets.

## Hardening recommendations

- Use a dedicated Google account or a dedicated spreadsheet for this tool.
- Keep `data/` on an encrypted volume if the machine is shared.
- Revoke access at `https://myaccount.google.com/permissions` if a token may have leaked, then delete `data/google_token.json` and re-authorize.
- Sign out of Instagram in the dedicated Chrome profile when you stop using automatic discovery, then delete the profile folder.
- Rotate your Instagram password if `instagram_session_cookies.txt` or the browser profile is exposed.

## Known limitations

- File permissions are Windows defaults: you, SYSTEM and Administrators can read `data/`. Any other local account or group that has read access to a parent folder inherits read access to your credentials. Check with `Get-Acl data | Format-List`, and remove such entries from `data/` (for example `icacls data /remove:g "<GROUP>" /t`, after disabling inheritance with `icacls data /inheritance:d`).
- Anyone who can edit the INBOX sheet can queue discoveries and downloads on this PC.
- Acquisition depends on third-party tools (`yt-dlp`, `gallery-dl`) and on platforms that change frequently. Keep them updated, and treat failures as expected rather than exceptional.

## Verifying

- Full Git history scanned on 2026-11-12: none of the real credential values on the maintainer's PC (Instagram cookies, Google tokens, OAuth client, spreadsheet ID, bridge token) and no common key format appear in any commit. To re-check with gitleaks: `gitleaks git . --redact`.
- `tests/test_bridge_security.py` proves the bridge refuses requests without the token and writes nothing; `tests/test_redaction.py` proves the log filter.

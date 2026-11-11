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

## Network exposure

- The Chrome extension talks to a loopback-only bridge on `127.0.0.1:8765`. It is not reachable from other machines.
- Nothing is sent to a third party except Google Sheets API calls you authorize, and the requests `yt-dlp` / `gallery-dl` make to the platforms you ask them to fetch.
- Cookies are never sent to Google Sheets.

## Hardening recommendations

- Use a dedicated Google account or a dedicated spreadsheet for this tool.
- Keep `data/` on an encrypted volume if the machine is shared.
- Revoke access at `https://myaccount.google.com/permissions` if a token may have leaked, then delete `data/google_token.json` and re-authorize.
- Sign out of Instagram in the dedicated Chrome profile when you stop using automatic discovery, then delete the profile folder.
- Rotate your Instagram password if `instagram_session_cookies.txt` or the browser profile is exposed.

## Known limitations

- The loopback bridge authenticates the caller by `Origin` header only. Any extension installed in the same browser could POST to it. Do not install untrusted extensions alongside this tool.
- Logs intentionally include download commands and error output; they do not include cookie values.
- Acquisition depends on third-party tools (`yt-dlp`, `gallery-dl`) and on platforms that change frequently. Keep them updated, and treat failures as expected rather than exceptional.

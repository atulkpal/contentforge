# Troubleshooting

Find the message you see, then follow the fix. Messages are grouped by where
they appear. `logs\worker.log` has the detail behind every sheet status.

## Overview, Downloads, Add content

| Message | Cause | Fix |
|---|---|---|
| **WORKER: OFFLINE** / "The background worker is not running. Queued work waits until it starts." | The worker process is not running | Press **Start worker**, or run `run_contentforge.bat`. Install the logon task so it starts by itself ([setup §3](setup.md#3-start-the-worker-automatically-recommended)) |
| "Google is disconnected (the sign-in expired or was removed), so the phone INBOX is off." | A spreadsheet is chosen but Google refused the saved sign-in (most often: the OAuth app is still in **Testing**, where a sign-in lasts 7 days) | Settings → **Connect Google account**. To stop it happening every week, publish the OAuth app ([setup §4.1](setup.md#41-create-a-google-cloud-oauth-client-once)) |
| "Google Sheets is not set up, so the phone INBOX is off." | No spreadsheet, OAuth client or sign-in yet | Optional. Follow [setup §4](setup.md#4-google-sheets-control-from-your-phone-optional) when you want it |
| Batch size card shows "—" | The worker has not reported a batch size yet (just started, or Sheets not set up) | Wait a minute; without Sheets the worker uses 10 |
| "Chrome bridge unavailable. Restart ContentForge and check port 8765." | Another program uses port 8765, or a second ContentForge UI is open | Close other ContentForge windows; restart the UI. `netstat -ano | findstr 8765` shows who holds the port |
| "No assets match these filters." | Filters exclude everything | Set the filters back to **All** |
| A task shows **Resuming** | The worker stopped (crash, restart, reboot) in the middle of it | Nothing: the next worker pass resumes it. Files already downloaded are not downloaded again |

## Settings

| Message | Cause | Fix |
|---|---|---|
| "That is not a Google Sheets link or ID." | The pasted text is not a sheet address | Copy the address bar of your sheet: `https://docs.google.com/spreadsheets/d/<ID>/edit` |
| "Google sign-in failed: …" | The sign-in window was closed, or the OAuth client is wrong | Check `data\google_oauth_client.json` is a **Desktop app** client and your address is a **test user** on the consent screen; press **Connect Google account** again |
| "OAuth client JSON not found. Place the downloaded file at: …" | The client file is missing or misnamed | Save the JSON from Google Cloud as `data\google_oauth_client.json` ([setup §4.1](setup.md#41-create-a-google-cloud-oauth-client-once)) |
| "Google Sheets packages are missing." | Requirements not installed in `.venv` | Run `setup_windows.bat` again |
| "No Google spreadsheet is configured." | No spreadsheet saved | Settings → **SPREADSHEET LINK OR ID** → **Save spreadsheet** |
| "{ID} is not present in the local catalogue." (deletion requests) | The sheet asks to delete something this PC does not have | Press **Clear stale request** |
| Google shows "access blocked" or "app not verified" | The OAuth app is in testing and your address is not a test user | Add yourself under **OAuth consent screen → Test users** |
| Google asks you to sign in again although you did before | The Google token expired or was revoked | Sign in again; the old token is set aside automatically. Every 7 days? Publish the OAuth app ([setup §4.1](setup.md#41-create-a-google-cloud-oauth-client-once)) |
| "Google did not return a sign-in. Please try Connect Google account again." | The browser sign-in finished without giving ContentForge a token | Press **Connect Google account** again and finish every step in the browser |

## Google Sheet INBOX (Status / Result)

| Status / Result | Cause | Fix |
|---|---|---|
| Row stays empty, no Task ID | The worker is not running, or Sheets is not connected | Check Overview: **WORKER: ONLINE** and the Settings checklist |
| `QUEUED` for a long time | Global Command is `PAUSE`/`STOP`, or another task is running | Set **Global Command** to `RUN`; tasks run one at a time |
| `STALLED` · "The worker stopped during this task; it resumes on the next pass." | The worker was stopped mid-task | Nothing: it resumes when the worker runs |
| `FAILED` · "Could not access this source. It may be private, removed or mistyped. Details: …" | The link does not work for your account | Open it in a browser; fix the link or remove the row |
| `FAILED` · "Please enter a complete http:// or https:// URL." | Column A is not a full link | Paste the whole address including `https://` |
| `FAILED` · "Source URL is empty" | Column A is blank | Paste a link |
| `FAILED` · "No Content IDs on this row. Run DISCOVER first." | `DOWNLOAD` on a row that was never discovered | Set the row to `DISCOVER`, wait for `IMPORTED`, then `DOWNLOAD` |
| `FAILED` · "No catalogue row matches this task's Content IDs." | The items were deleted from the library | `DISCOVER` the row again |
| `FAILED` · "Downloaded X/Y · Z failed" | Some files failed; the rest are kept | Set the row to `RETRY`; it requeues only the failed items |
| `FAILED` · "scan result expired" | A profile scan finished more than 30 minutes before the worker collected it | `DISCOVER` again |
| `FAILED` · "Lease expired after repeated attempts" | The same task stalled three times | Check `logs\worker.log` for the error; usually the PC slept or a download hung |
| `FAILED` · "Unknown command: …" | Column C holds something else | Use the dropdown: `DISCOVER`, `DOWNLOAD`, `CANCEL`, `RETRY`, `DELETE`, `FORCE DOWNLOAD` |
| `MEDIA REMOVED` · "Media removed for N post(s) · … freed · records kept" | `DELETE` worked: the files are gone, the records stay, and those posts are never downloaded again | Nothing; `FORCE DOWNLOAD` on the row gets them back |
| `FAILED` · "Nothing from this row is in the library yet. Run DISCOVER first." | `DELETE` or `FORCE DOWNLOAD` on a row whose posts were never catalogued | `DISCOVER` the row first |
| `DOWNLOADED` · "All N item(s) already downloaded (M with media removed; choose FORCE DOWNLOAD to get them again)" | `DOWNLOAD` skips posts whose media you deleted | Choose `FORCE DOWNLOAD` if you want them back |
| Sheet Action stays `DELETE` / `FORCE DOWNLOAD` in ALL CONTENT or a creator tab | The worker is not running, or it could not read the Sheet | Check **WORKER: ONLINE**; it acts within about 30 seconds and then clears the cell |
| `Result`: "Duplicate Task ID — clear column I to re-issue" | You copied a row including its Task ID | Clear column I on the copy; it gets its own ID |
| `Result`: "Task ID appears on more than one row" | The same Task ID is on two live rows | Clear column I on the row you added last |
| Worker Status cell does not update; `worker.log` says "The INBOX layout is not recognised, so ContentForge will not write to its panels." | The INBOX columns were rearranged by hand | Run `python inbox_layout_migrate.py --check`; restore the layout described in [setup §4.4](setup.md#44-the-inbox) |

## Instagram profile DISCOVER (dedicated Chrome)

| Message | Cause | Fix |
|---|---|---|
| "Google Chrome was not found." | Chrome is not installed in the usual place | Install Google Chrome, or add `chrome.exe` to `PATH` |
| "Chrome started but its local debugging endpoint did not become ready." | Port 9222 is busy, or Chrome was blocked | Close Chrome windows started with debugging; retry |
| "No Instagram tab found. Open Instagram in this Chrome window, sign in…" / "The current tab is not an Instagram profile." | The dedicated window is not signed in, or Instagram showed a login or challenge page | Sign in to Instagram in the dedicated window, then `DISCOVER` again |
| "You are on an individual media page." | The link is a post, not a profile | Use the profile link `https://www.instagram.com/<name>/`, or `DISCOVER` the post link (single item) |
| "The submitted URL is not an Instagram profile URL." / "The submitted Instagram URL is not a profile URL." / "Invalid Instagram profile URL submitted through Sheets." | The link is not `instagram.com/<name>/` | Fix the link in column A |
| "Chrome debugging connection closed." / "The Instagram browser stopped." | The dedicated window was closed during a scan | `DISCOVER` again; a closed window is reopened automatically once |
| `QUEUED` · "Waiting for the dedicated Instagram browser to finish this scan." then `FAILED` · "The Instagram browser did not finish this scan after 3 waits…" | The dedicated window is closed, signed out or stuck on a challenge. Other rows keep running meanwhile | Open the window and sign in to Instagram, then `DISCOVER` again |
| `IMPORTED` with "no new links" / "No unseen links in the currently accessible portion…" | Everything visible was already collected, or Instagram stopped loading more | Nothing to do, or try again later |
| `IMPORTED` with "Found only … of the … posts this profile shows…" | Instagram stopped loading the grid, even after two automatic reloads; some posts may also be hidden from the grid | `DISCOVER` again later; already collected posts are kept |
| "Instagram Chrome worker failed: …" | Unexpected browser error | See `data\instagram_browser_worker.log`; `DISCOVER` again |

## Downloads

| Message | Cause | Fix |
|---|---|---|
| "gallery-dl is not installed." | Requirements missing | Run `setup_windows.bat` again |
| "gallery-dl did not produce a media file for … (exit code …). Details: …" | Instagram refused (signed out, rate limited, private, removed) | Sign in through the extension or the dedicated window; wait if rate limited; `RETRY` later |
| "Instagram download timed out for …" | Slow network or a stuck download | `RETRY` |
| "Cannot determine Instagram shortcode; refusing to use a shared filename." / "Not a supported Instagram media URL: …" | The link is not a post or Reel link | Use a `/p/…`, `/reel/…` or `/tv/…` link |
| "This video is not available" on every video of a channel that plays fine in the browser | YouTube changed and `yt-dlp` is too old | Install the update the worker offers (Global Command `UPDATE`, or **Install update** in the app), then `RETRY` |
| "Update failed, still on the old version: …" (System panel) | No internet, a full disk, or a broken release | The old version was put back; try `UPDATE` again later |
| "yt-dlp did not return download information." / "yt-dlp completed but the final media file could not be located." / "Downloader returned without a verifiable media file." | The platform changed or blocked the download | Update the tools: `.venv\Scripts\pip install -U yt-dlp gallery-dl`, then `RETRY` |
| Many Instagram downloads fail at once after working before | Instagram changed and broke the downloader | `gallery-dl --version` must be at least the version in `requirements.txt`; update it as above |
| Files land under `downloads\Instagram\Unknown Creator` | The post's metadata sidecar was missing | Delete that item in the Library and download it again; the creator is repaired from the new metadata |

## Chrome extension popup

| Message | Cause | Fix |
|---|---|---|
| "First time: paste the bridge token below." / "Paste the bridge token from ContentForge first (Bridge token, below)." | No token saved in the extension | Copy it from ContentForge → Add content → **Bridge token for the extension**, paste, **Save token** |
| "ContentForge rejected this request: the bridge token is missing or wrong." | The token changed (for example **Generate a new token**) | Paste the current token again |
| "That does not look like a ContentForge bridge token." | Pasted something else | Copy the whole token |
| "Open an Instagram profile in the active Chrome tab first." | The active tab is not Instagram | Switch to the Instagram tab, then click the extension |
| "No media links detected. … Scroll the profile grid until thumbnails are visible" | Instagram had not loaded the grid | Scroll down the profile, then collect again |
| "Chrome could not read the Instagram page." | The page was still loading | Reload the profile and retry |
| "Local ContentForge bridge rejected the links." / network error | ContentForge is not running, or the bridge is unavailable | Start ContentForge; see "Chrome bridge unavailable" above |

## Worker console and log

| Message | Cause | Fix |
|---|---|---|
| "Another ContentForge worker is already running (pid N). Exiting." | A worker is already running (often the logon task) | Nothing: only one may run. This is expected when the launcher starts after the logon task |
| The same "already running (pid N)" line repeats and the UI still shows the worker offline | Older versions only: the worker crashed and Windows gave its PID to another program | Update ContentForge; the worker now ignores a reused PID. On an older copy, delete `data/worker.lock` once and start the worker |
| "reconcile failed: … invalid_grant: Token has been expired or revoked" | Older versions only: the Google token was revoked | Update ContentForge, then Settings → **Connect Google account** |
| "Google is disconnected …" (a WARNING, once) | Google refused the sign-in; the worker set it aside and carries on with local work | Settings → **Connect Google account**; the worker picks the new sign-in up within 15 seconds, no restart needed |
| "catalogue sync failed; it will be retried" | A temporary Sheets or network error | Nothing; it retries on the next idle pass |

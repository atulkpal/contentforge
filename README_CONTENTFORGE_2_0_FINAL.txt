CONTENTFORGE 2.0 — ACQUISITION ENGINE
====================================

This is a consolidated update based on the latest uploaded ContentForge Google Sheets V2 source and the subsequent Sheet DOWNLOAD command patch.

WHAT'S INCLUDED
- Existing dark ContentForge interface and acquisition modules retained.
- Google Sheets INBOX schema with separate Command and Status columns.
- Automatic migration of the previous six-column INBOX layout, preserving submitted URLs, statuses, results and Content IDs.
- CONTROL tab: Global Command (RUN / PAUSE / STOP), worker status and last message.
- SETTINGS tab: Batch Size (default 10; validated range 1–50).
- INBOX commands: DISCOVER, DOWNLOAD, CANCEL, RETRY.
- Sheet-driven downloads through the existing local downloader, one file at a time.
- Global PAUSE/STOP and per-source CANCEL checked between files. An active downloader call is allowed to finish safely; completed files are retained and unfinished assets remain queued.
- Failed items are not silently retried. Use RETRY explicitly.
- Local SQLite recovery: assets left In Progress at startup are returned to Queued.
- Existing ALL CONTENT and creator tabs remain the catalogue mirror; Sheet Action deletion requests still require local confirmation.
- SQLite audit_events table is created for future event logging.

INSTALL
1. Stop ContentForge (Ctrl+C in its PowerShell window).
2. Back up your complete existing project folder.
3. Extract this ZIP into the existing ContentForge project root and replace files when prompted.
4. Do NOT replace/delete your data, downloads, logs, chrome_extension, or Instagram browser/session folders.
5. Keep data/google_oauth_client.json and data/google_token.json in place. They are not included in this ZIP.
6. From the project root run:
      pip install -r requirements.txt
      streamlit run app.py
7. Open Settings and click Connect Google / Sync full catalogue once. This creates CONTROL and SETTINGS and migrates the old INBOX header layout.

SHEET WORKFLOW
INBOX columns:
Source URL | Platform | Command | Status | Result | Content IDs | Submitted At | Updated At

- Add a source URL, set Command=DISCOVER.
- After Status becomes IMPORTED, set Command=DOWNLOAD.
- Set Command=CANCEL to stop that source between files.
- Set Command=RETRY to requeue failed items for that source.
- CONTROL: set Global Command to PAUSE or STOP to prevent new files starting; set RUN to resume.
- SETTINGS: change Batch Size (1–50). The next poll applies the validated value.

IMPORTANT OPERATIONAL LIMITATIONS
- The current polling loop is a Streamlit fragment running every 30 seconds while the ContentForge browser session is connected to the app. It is independent of which app page is selected, but it is NOT a detached Windows service: closing the browser session or stopping Streamlit stops polling.
- PAUSE / STOP / CANCEL are cooperative. They are checked between files, not inside an active yt-dlp/gallery-dl download. The active file is allowed to finish to avoid corrupting output.
- Batch size controls how many items are processed per poll. Processing remains single-threaded.
- The configured batch size is implemented. Other advanced tuning (quality profiles, concurrency, retry policy) is deliberately not exposed as settings until individually implemented and tested.
- This build does not implement automatic publishing or post-publication media deletion. That is deferred until the publishing pipeline provides an explicit completion signal.

VALIDATION
- Python syntax compilation and static integration checks were run during packaging.
- Live Google Sheets API, OAuth, YouTube download, Instagram download, cancellation and deletion end-to-end tests must be performed on the target PC.


CONTENTFORGE 2.0 CONSOLIDATED ACQUISITION BUILD
================================================
Google Sheet layout:
- A:H: INBOX (Source URL, Platform, Command, Status, Result, Content IDs, Submitted At, Updated At)
- I: visual spacer
- J:M: Settings and Control panels on the INBOX sheet
- N onward: quick-start help
- ALL CONTENT and per-creator tabs remain.

Commands:
- DISCOVER: individual media URL discovery, or automatic profile collection for an Instagram profile URL.
- DOWNLOAD: download queued content locally.
- CANCEL: cancel remaining items for that source.
- RETRY: requeue failed items.
Global control dropdown: RUN / PAUSE / STOP.
Batch size dropdown: 5 / 10 / 15 / 20 / 25 / 50.

Instagram profile automation:
- On first use, ContentForge launches a dedicated local Chrome profile in data/instagram_browser_profile.
- Sign in to Instagram in that Chrome window once if prompted.
- The worker imports locally captured extension cookies from data/instagram_session_cookies.txt when available; otherwise sign in once in the dedicated Chrome window. Thereafter a profile URL submitted with DISCOVER is opened and scanned automatically by the local worker.
- This automation uses the local browser session and does not transfer credentials to Google Sheets.
- Instagram may limit visible content or browsing speed; only accessible content is collected.
- The existing Chrome extension and loopback bridge are intentionally retained. Do not delete the user's chrome_extension folder; it is not overwritten by this source package.

Creator attribution:
- After Instagram download, creator username/full name is read from gallery-dl JSON sidecar metadata.
- SQLite creator identity is repaired and media/sidecar are moved into downloads/Instagram/<username>/.
- Existing downloaded Instagram files with Unknown Creator are checked at app startup and repaired when their sidecar exists.

Install/update:
1. Stop ContentForge and back up the project folder.
2. Extract this ZIP over the project root.
3. Preserve data/, downloads/, logs/, chrome_extension/ and all local OAuth/cookie files.
4. Run: pip install -r requirements.txt
5. Run: streamlit run app.py
6. Connect Google once. The INBOX tab is migrated/updated to the fixed layout.
7. Sign in once in the dedicated ContentForge Chrome window when automatic profile discovery is first used.

Security:
Never upload google_oauth_client.json, google_token.json or Instagram cookie/session files.

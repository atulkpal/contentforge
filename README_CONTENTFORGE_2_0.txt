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

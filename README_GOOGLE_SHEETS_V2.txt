CONTENTFORGE — GOOGLE SHEETS TWO-WAY / INBOX UPDATE

This update builds on the supplied working Google Sheets integration.

WHAT'S NEW
- Local catalogue additions and download batch status changes trigger a best-effort Sheets sync.
- Local library deletions and creator/queue removals trigger a Sheets sync.
- ALL CONTENT has a Sheet Action column.
- To request a deletion from Sheets, set Sheet Action to DELETE REQUESTED.
- ContentForge checks these requests in Settings and requires explicit confirmation before deleting the local catalogue row and media.
- A new INBOX tab is created with Source URL, Platform, Status, Result, Content IDs, Submitted At.
- Add a URL to INBOX and set Status to READY. While ContentForge is running and Google is authorized, it polls every 30 seconds, discovers accessible items, imports them into SQLite and updates the row to IMPORTED or FAILED.

IMPORTANT OPERATING RULES
- SQLite remains the local operational source of truth.
- Do not physically delete rows from ALL CONTENT to request deletion. Use Sheet Action = DELETE REQUESTED. A physically removed row cannot reliably be distinguished from an accidental edit; it will be restored by the next catalogue sync.
- Sheet-originated deletion requires confirmation in ContentForge Settings.
- A READY inbox entry discovers/catalogues content and adds it to the local queue; it does not automatically start downloading. Download batches remain user-controlled as in the existing app.
- Creator tabs and ALL CONTENT are generated catalogue views. Do not manually edit their catalogue columns. Use INBOX for new URLs and Sheet Action for deletion requests.
- OAuth client JSON and token remain local under data/ and are excluded from Git.

INSTALL
1. Stop ContentForge.
2. Back up the existing project folder.
3. Extract this ZIP into the project root, replacing the included files.
4. Preserve data/, downloads/, logs/, chrome_extension/, and all local cookies/tokens.
5. Run: pip install -r requirements.txt
6. Start: streamlit run app.py
7. In Settings, click Connect Google / Sync full catalogue once to create/upgrade the INBOX and Sheet Action columns.

VALIDATION
- Python syntax compilation passed for the included Python modules.
- This environment cannot authorize against your private Google account or exercise the local downloader/browser. Verify the OAuth token remains present and test with one disposable INBOX URL and one deletion request first.

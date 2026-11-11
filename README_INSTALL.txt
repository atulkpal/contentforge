CONTENTFORGE — BOLD PAPER UI REDESIGN
Palette: Paper / Cobalt / Acid Lime
Design: Experimental / Bold

WHAT'S INCLUDED
- app.py: redesigned Streamlit frontend
- Existing backend modules and data are intentionally not included or changed.

INSTALL
1. Stop ContentForge in the PowerShell window (Ctrl+C).
2. Open your project folder:
   C:\Users\Atul\projects\ContentForge
3. Make a backup of your current app.py (for example, app_before_paper_ui.py).
4. Extract this ZIP and copy the included app.py into the project folder, replacing the old app.py.
5. Do not replace or delete database.py, discovery.py, downloader.py, instagram.py,
   instagram_bridge.py, chrome_extension, data, downloads, or logs.
6. Start the app:
   streamlit run app.py
7. Open http://localhost:8502

WHAT CHANGED
- New editorial Paper / Cobalt / Acid Lime visual system.
- Bold typography, asymmetric colour panels, chunky borders and offset shadows.
- Redesigned Overview, Library, Downloads, Add content and Settings screens.
- Sidebar navigation and quick actions now consistently route to the selected page.
- More compact creator/library cards while retaining search and filters.

FUNCTIONALITY RETAINED
- Instagram Chrome extension bridge and link import.
- YouTube URL discovery and catalogue insertion.
- SQLite-backed library and creator management.
- Individual video deletion and creator-wide deletion.
- Queue selection, select-all, batch-size limit and remove-selected.
- Sequential batch downloads, status updates and retry of failed downloads.
- Local thumbnails, sidecar metadata, source links and media previews.
- Existing local storage paths and backend modules.

VALIDATION
- Python syntax compilation passed.
- Static checks confirmed all 14 required backend workflow symbols remain referenced.
- This environment does not have the project's Streamlit runtime or local database,
  so a live browser/end-to-end test has not been performed. Please launch locally and
  report any layout or interaction issues for the next iteration.


GOOGLE SHEETS CATALOGUE SYNC
1. Install updated dependencies: pip install -r requirements.txt
2. Create the folder data if it does not exist.
3. Copy your downloaded Google OAuth Desktop client JSON to data/google_oauth_client.json.
4. Start ContentForge and open Settings.
5. Click Connect Google / Sync full catalogue. A Google authorization page opens in your browser.
6. Sign in with the Google account added as an OAuth test user and approve access.
7. ContentForge mirrors every SQLite catalogue record to ALL CONTENT and one tab per creator. Re-sync updates rows by Content ID instead of duplicating them.

The OAuth client JSON and token are local secrets. Never commit them to GitHub or share them. This initial sync does not delete, move, or modify any local media. SQLite remains the local source of truth.

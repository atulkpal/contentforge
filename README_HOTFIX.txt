ContentForge sequential Instagram browser lifecycle fix

Install:
1. Stop Streamlit and any ContentForge Instagram worker.
2. Back up app.py, instagram_worker.py, and sheets_sync.py.
3. Extract the three Python files into the ContentForge project root, overwriting matching files.
4. Restart ContentForge.

Behaviour:
- Sheet profile scans are processed one command at a time.
- After a scan, the worker publishes the result and waits for Streamlit to import it.
- Streamlit acknowledges the result after updating the INBOX row and syncing the catalogue.
- The worker then closes the scanned profile tab/window.
- If Chrome exits after the last tab closes, the worker exits cleanly; the next profile command starts a fresh dedicated Chrome session.
- If Chrome remains alive in the background, the worker waits for the next command and opens a fresh profile tab.
- The normal Chrome profile and manual extension workflow are not touched.
- Carries forward the previously tested remote-download progress and Google Sheets transient SSL retry changes.

Validation: Python compilation passed. Live Windows Chrome lifecycle, Instagram login and Google Sheets polling must be tested on the user's PC.

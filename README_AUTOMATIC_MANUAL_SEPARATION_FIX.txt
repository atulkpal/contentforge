ContentForge 2.0 — Separate Instagram workflows + creator Sheet repair

WHAT CHANGED
1. MANUAL workflow remains the normal Chrome + ContentForge extension + Import Chrome links.
   - The extension's manual collection path is unchanged.
   - Manual links still enter the local extension inbox and are imported by the button.
2. AUTOMATIC Google Sheets profile discovery now uses a separate dedicated Chrome profile.
   - A DISCOVER command for an Instagram profile starts/reuses the dedicated ContentForge browser.
   - ContentForge sends scan_profile directly to the Playwright worker.
   - The worker navigates to the exact submitted profile URL and scans the visible accessible grid.
   - It no longer queues an extension command or depends on the extension's background poller.
   - The dedicated browser does not load the manual collector extension.
   - First use may require signing in to Instagram once in the dedicated browser. Its profile is stored locally under data/instagram_browser_profile.
3. Creator repair:
   - Existing downloaded Instagram assets marked Unknown Creator are checked against their sidecar JSON.
   - Media and sidecar are moved into downloads/Instagram/<username>/.
   - SQLite creator and file_path are updated.
   - If Google Sheets OAuth is configured, repaired identities are synced to ALL CONTENT and creator tabs.

INSTALL
1. Stop Streamlit / close ContentForge.
2. Back up your current project folder.
3. Extract this ZIP into the project root, overwriting matching source files.
   The ZIP intentionally excludes data/, downloads/, OAuth tokens, and cookies.
4. Start ContentForge again.
5. For automatic discovery, issue DISCOVER for an Instagram profile in INBOX.
   The dedicated ContentForge Chrome window should open/navigate to that exact profile.
   Sign in there if Instagram requests it. Then wait for the scan to finish.
6. Manual workflow remains separate: use your usual Chrome profile, the extension, and Import Chrome links.

VALIDATION
- Python syntax compilation passed for app.py, instagram.py, instagram_worker.py, instagram_bridge.py, and sheets_sync.py.
- This is not an end-to-end test against the user's Instagram account or Google Sheet.
- Instagram may restrict or fail to expose profile media; only accessible visible links are collected.

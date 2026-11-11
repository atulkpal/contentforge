ContentForge 2.0 — Automatic Instagram Profile Collector integration

What changed
- Kept the existing popup workflow: "Collect visible Instagram links".
- Added an MV3 background service worker that polls the local loopback bridge for remote profile-scan commands.
- Added a content script that progressively scrolls an Instagram profile and collects post/Reel/video permalinks.
- The dedicated ContentForge Chrome worker now launches Chrome with the unpacked extension loaded.
- Profile scan results flow back through the existing local bridge and into the existing ContentForge profile-scan result channel.
- Locally available Instagram cookies are transferred to the existing local cookie file by the extension background worker.

Install
1. Stop Streamlit.
2. Close the dedicated ContentForge Chromium/Chrome window completely.
3. Extract this ZIP over the ContentForge project root, preserving data/, downloads/, logs/ and other user data.
4. Start Streamlit again.
5. When the dedicated ContentForge Chrome window opens, check chrome://extensions and confirm "ContentForge Instagram Collector" is enabled. The worker loads it from the project's chrome_extension folder.
6. Sign in to Instagram in that dedicated Chrome profile if prompted.
7. Submit an Instagram profile URL in INBOX and set Command=DISCOVER.

Manual fallback
- The extension popup button remains available and continues to POST collected links to the local bridge.
- This change does not remove the extension's manual workflow.

Operational notes
- Chrome must remain open and the ContentForge Streamlit session must be active for remote profile discovery.
- The extension polls the loopback-only bridge for commands. No phone-side installation is required.
- Instagram may throttle or limit profile loading. The collector stops after repeated no-growth scroll rounds and reports the actual number collected.
- Do not upload data/google_oauth_client.json, data/google_token.json, or Instagram cookie/session files.

Validation performed here
- Python syntax compilation passed for app.py, instagram.py, instagram_bridge.py, instagram_worker.py and sheets_sync.py.
- Node syntax checks passed for background.js, content.js and popup.js.
- Live Instagram browsing and Google Sheets end-to-end behaviour still require validation on the user's PC.

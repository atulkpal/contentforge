ContentForge 2.0 — Reel / Google Sheets classification hotfix

What this fixes
- Google Sheets previously classified an Instagram Reel as Carousel when its
  gallery-dl sidecar reported count/media_count > 1.
- The Library already prioritizes the canonical /reel/ URL. This hotfix applies
  the same rule to the Google Sheets catalogue writer.
- A /reel/ URL is now always written as Reel with Media Count = 1.
- Genuine /p/ multi-asset posts continue to be classified as Carousel or
  Mixed Carousel.
- Existing row upserts update columns A:U, so running Sync Catalogue after
  applying this patch corrects existing rows in ALL CONTENT and creator tabs.

Install
1. Stop ContentForge.
2. Back up your current project folder (especially data/contentforge.db,
   downloads/, OAuth client_secret.json and token.json).
3. Extract this ZIP into the project folder and overwrite sheets_sync.py.
4. Restart ContentForge and run Sync Catalogue.
5. Check the affected post in ALL CONTENT and its creator tab.

No database migration or media redownload is required.

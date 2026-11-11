CONTENTFORGE 2.0 — REEL CLASSIFICATION HOTFIX

Fix:
- Instagram Reel URLs (/reel/<shortcode>/) are always classified as Reel.
- Reel metadata `count` is ignored for carousel classification and the displayed expected media count is 1.
- Genuine /p/<shortcode>/ posts still use gallery-dl `count` to identify carousels.
- If the source URL is unavailable, multiple locally downloaded media files remain sufficient evidence of a carousel.

This is a focused correction to the consolidated carousel release. No database migration or schema change is required.

Install:
1. Stop ContentForge.
2. Back up the current project folder.
3. Extract this ZIP over a COPY of the consolidated release/project folder.
4. Keep the existing data/, downloads/, OAuth files and token files.
5. Restart and refresh the Library.

Validation: Python syntax compilation and synthetic Reel-vs-carousel classification tests. Live Instagram metadata has not been tested here.

CONTENTFORGE 2.0 — CONSOLIDATED CAROUSEL + SEQUENTIAL WORKER RELEASE

WHAT CHANGED
- Library continues to use one SQLite record per original Instagram post.
- Instagram posts are classified as Reel, Video, Image, Carousel or Mixed Carousel.
- Carousel cards show downloaded slide count versus the total count found in gallery-dl sidecar metadata.
- Opening DETAILS + SOURCE displays the downloaded carousel images/videos.
- Deleting a post removes all matching shortcode-prefixed media files and gallery-dl JSON sidecars from that creator folder, then removes the single parent catalogue record.
- Deletion is constrained to the local downloads directory. Other posts in the folder are not touched.
- Google Sheets content rows retain the 21-column A:U layout for both append and update operations.
- Includes the sequential dedicated Instagram browser acknowledgement/close workflow, visible remote batch progress, and transient Sheets transport retry/backoff.
- Manual Chrome extension collection remains separate and unchanged.

INSTALL
1. Close ContentForge/Streamlit.
2. Make a backup copy of your entire existing ContentForge folder, especially data/contentforge.db, downloads/, data/ and OAuth files.
3. Extract this ZIP over a copy of the project folder (do not overwrite your only working copy).
4. Keep your existing data/, downloads/, Google OAuth client file and token file. They are not included in this source package.
5. Start ContentForge using run_contentforge.bat.

NOTES
- Existing database schema is unchanged; no migration is required.
- Carousel grouping relies on gallery-dl's parent shortcode, slide-number filenames and JSON sidecars.
- The displayed downloaded count may be lower than the total carousel count if some slides were not downloaded.
- Do not delete a creator folder manually while ContentForge is running.
- Instagram collection still requires an authorised Instagram session and access to the content.

VALIDATION PERFORMED
- Python syntax compilation for all project Python modules.
- Sidecar-based classification tests: image carousel and mixed image/video carousel.
- Grouped media discovery and scoped parent-post deletion test; unrelated files were preserved.
- No live Instagram, Google Sheets OAuth, or real browser session test was performed in this environment. Test those workflows on the backed-up local copy before replacing your working installation.

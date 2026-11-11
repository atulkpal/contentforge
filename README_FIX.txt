CONTENTFORGE 2.0 – INSTAGRAM DISCOVERY + CREATOR/SHEETS RECONCILIATION FIX

Install: stop Streamlit, back up the project, extract this ZIP over the project root, then restart with run_contentforge.bat. Keep data/google_oauth_client.json, data/google_token.json, Instagram cookies, data/contentforge.db and downloads/ intact.

Changes:
1) Profile discovery now parses Instagram media permalinks in both /reel/CODE/ and /username/reel/CODE/ forms and inspects all anchor hrefs during progressive scrolling.
2) Downloaded Instagram assets are reconciled against their adjacent gallery-dl JSON sidecars at app startup, including records whose database creator is already correct but whose file path/metadata still says Unknown Creator. Files are moved into downloads/Instagram/<username>/ and SQLite paths/metadata are updated.
3) Sheets sync rebuilds ALL CONTENT and active creator tabs from SQLite; the empty Unknown Creator tab is deleted only after it is emptied and only if it is exactly named Unknown Creator.

Validation performed: Python compilation and synthetic permalink parser tests. Live Instagram/Google Sheets E2E cannot be run from this environment; verify with one profile URL and one manual link before batch use.

ContentForge 2.0 — Stitch UI Integration (Dark Studio)

This patch applies the dark, media-first visual direction from the supplied Google Stitch export to the existing Streamlit application.

Included:
- app.py: based on the installed Library Performance Fix version.
- Dark charcoal / blue / lime design system.
- Refined sidebar branding and navigation.
- Updated typography, cards, buttons, inputs, tabs, tables, expanders and progress bars.
- Library summary metrics and more defined media-card surfaces.
- Preserves the existing data, download, queue, carousel, deletion, Chrome and Google Sheets logic.
- Preserves the existing Library performance improvements: one-time Instagram creator reconciliation, cached sidecar lookups, pagination and on-demand carousel detail loading.

Installation:
1. Stop ContentForge / Streamlit.
2. Back up your current app.py (for example, app_before_stitch_ui.py).
3. Extract this ZIP into the ContentForge project root, replacing app.py.
4. Restart ContentForge using your normal launch method.

Do NOT replace or delete:
- data/ or contentforge.db
- downloads/
- chrome_extension/
- OAuth client files or token files
- instagram worker/control/state files
- any other project modules

This is a visual-layer update. No database migration is included.

Validation:
- Python syntax compilation passed.
- This environment cannot run against your Windows machine, your installed Streamlit version, local media library or connected Google Sheets. Please check all five pages after installation.

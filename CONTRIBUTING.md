# Contributing

## Scope

ContentForge is a personal archiving tool. Changes that help it work reliably on one machine are welcome. Changes that turn it into a hosted scraping service, bypass access controls, or add publishing automation are out of scope.

## Development setup

```bat
py -3 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt -r requirements-dev.txt
```

Run the app with `run_contentforge.bat`. Run checks with:

```bat
python -m py_compile app.py database.py discovery.py downloader.py instagram.py instagram_bridge.py instagram_worker.py sheets_sync.py
python -m ruff check .
python -m pytest -q
```

## Ground rules

- **Never commit data.** `data/`, `downloads/`, `logs/`, backups, cookies, OAuth files and archives are ignored. If you find one tracked, treat it as a bug.
- **Catalogue data is sacred.** Code must not delete catalogue rows or media as a side effect. Destructive operations require an explicit user action.
- **Schema changes are additive.** Use `CREATE TABLE IF NOT EXISTS` and `ALTER TABLE ... ADD COLUMN`. Test migrations against a copy of a real database before touching a live one.
- **Anything that already works is not refactored for taste.** Keep acquisition behaviour stable; it depends on platforms that change under us.

## Commit style

Conventional commits, small and atomic:

```
feat: add per-row task identity
fix: route scan results by task id
docs: document the sheet contract
chore: pin dependency versions
```

One branch and one pull request per phase of work, even when working solo, so each change has a review gate.

## Pull requests

1. Describe the user-visible change and how you verified it.
2. Include the commands you ran and their output.
3. Note anything you could not verify (live Instagram sessions, a real spreadsheet, a Windows-only path).
4. Do not include screenshots of your own catalogue, cookies or spreadsheet IDs.

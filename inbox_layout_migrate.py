"""Check or apply the INBOX Task ID layout (plan Task 21).

    python inbox_layout_migrate.py --check     # report only, writes nothing
    python inbox_layout_migrate.py --apply     # migrate (stop the worker first)

Safe to repeat: an already migrated sheet is left alone, and an unexpected
layout is refused without writing anything.
"""
import argparse
import json

import sheets_sync

parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
group = parser.add_mutually_exclusive_group(required=True)
group.add_argument("--check", action="store_true")
group.add_argument("--apply", action="store_true")
args = parser.parse_args()
print(json.dumps(sheets_sync.migrate_inbox_layout(dry_run=args.check), indent=1))

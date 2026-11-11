"""Creator ownership rules (docs/sheets-task-contract.md §10).

An asset belongs to the creator the user asked for. Coauthors are metadata:
they are displayed, but they never own a row, a folder or a spreadsheet tab.

Kept free of Streamlit and Google so the repair path, the sheet projection and
the UI all answer the same question the same way.
"""
from __future__ import annotations

UNKNOWN = "Unknown Creator"


def owner_of(asset) -> str:
    """The creator an asset is grouped under."""
    asset = asset or {}
    requested = str(asset.get("requested_creator") or "").strip()
    if requested:
        return requested
    creator = str(asset.get("creator") or "").strip()
    return creator or UNKNOWN


def should_reown(asset) -> bool:
    """True only when no requested creator was recorded.

    Legacy rows and individual Instagram URLs may still be repaired from the
    gallery-dl sidecar. A profile scan already knows who the user asked for, so
    its owner must not be rewritten.
    """
    return not str((asset or {}).get("requested_creator") or "").strip()


def coauthor_names(meta) -> list[str]:
    """Coauthor usernames from gallery-dl metadata, de-duplicated, order kept."""
    names: list[str] = []
    for entry in (meta or {}).get("coauthors") or []:
        if isinstance(entry, dict):
            name = str(entry.get("username") or "").strip()
        elif isinstance(entry, str):
            name = entry.strip()
        else:
            name = ""
        if name:
            names.append(name)
    seen: set[str] = set()
    unique: list[str] = []
    for name in names:
        key = name.casefold()
        if key not in seen:
            seen.add(key)
            unique.append(name)
    return unique

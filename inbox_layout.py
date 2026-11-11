"""INBOX tab layout: detect it, and move it to the Task ID layout (plan Task 21).

Old layout (until Phase 5)            New layout
  A:H  inbox                            A:H  inbox (unchanged)
  I    blank gutter (Task IDs, no head) I    Task ID (header "Task ID")
  J:M  settings + control panels        J    blank gutter
  N    help                             K:N  settings + control panels
                                        O    help

The move is one structural request: a blank column is inserted before J, so
Google carries the panels, their dropdowns, formatting and current values to
K:O. Columns A:H are never written. Detection is a pure function so it can be
tested without Google.
"""
from __future__ import annotations

import re

INBOX_HEADERS = ["Source URL", "Platform", "Command", "Status", "Result", "Content IDs", "Submitted At", "Updated At"]
TASK_ID_HEADER = "Task ID"
SETTINGS_TITLE = "CONTENTFORGE SETTINGS"
CONTROL_TITLE = "CONTENTFORGE CONTROL"
HELP_TITLE = "CONTENTFORGE HELP"
TASK_ID_RE = re.compile(r"[0-9a-f]{32}")

OLD, NEW, BLANK, UNKNOWN = "old", "new", "blank", "unknown"
PANEL_BASE = {OLD: 9, NEW: 10, BLANK: 10}  # 0-based column of the panel labels
WIDTH = 15  # A..O


def col(index: int) -> str:
    """0-based column index → letters (0 → A, 10 → K)."""
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _pad(grid, rows=None):
    rows = max(len(grid), rows or 0)
    out = [list(r) + [""] * (WIDTH - len(r)) for r in grid[:rows]]
    out += [[""] * WIDTH for _ in range(rows - len(out))]
    return [[str(c or "").strip() for c in r[:WIDTH]] for r in out]


def classify(grid) -> tuple[str, str]:
    """``(layout, reason)`` for an INBOX grid read from A1:O<n>."""
    g = _pad(grid, 9)
    head = g[0]
    if head[:8] != INBOX_HEADERS:
        return UNKNOWN, f"A1:H1 is not the INBOX header: {head[:8]}"
    if head[8] == TASK_ID_HEADER and head[10] == SETTINGS_TITLE and g[3][10] == CONTROL_TITLE and head[14] == HELP_TITLE:
        return NEW, "Task ID in I, panels in K:N, help in O"
    if head[8] == TASK_ID_HEADER:
        return UNKNOWN, "I1 says Task ID but the panels are not in K:N with help in O"
    if not any(head[9:]) and not any(r[9] or r[13] for r in g[1:9]):
        return BLANK, "no panels yet"
    if head[8] != "":
        return UNKNOWN, f"I1 is not blank: {head[8]!r}"
    if head[9] != SETTINGS_TITLE or g[3][9] != CONTROL_TITLE or head[13] != HELP_TITLE:
        return UNKNOWN, "panels are not where the old layout keeps them (J1, J4, N1)"
    for number, row in enumerate(g[1:], start=2):
        if row[8] and not TASK_ID_RE.fullmatch(row[8]):
            return UNKNOWN, f"I{number} holds something that is not a Task ID: {row[8][:40]!r}"
        if row[14]:
            return UNKNOWN, f"O{number} is not empty; inserting a column would move it"
        if number > 9 and any(row[9:14]):
            return UNKNOWN, f"J{number}:N{number} has data outside the panels"
    if g[0][14]:
        return UNKNOWN, "O1 is not empty"
    return OLD, "blank I1, panels in J:M, help in N"


def migration_requests(sheet_id: int) -> list[dict]:
    """The single batchUpdate that turns the old layout into the new one."""
    return [
        # A blank column before J: J:N move to K:O with values, dropdowns and
        # formatting. Inherit from I (the plain 28 px gutter), not the panels.
        {"insertDimension": {
            "range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 9, "endIndex": 10},
            "inheritFromBefore": True,
        }},
        {"updateCells": {
            "range": {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 8, "endColumnIndex": 9},
            "rows": [{"values": [{"userEnteredValue": {"stringValue": TASK_ID_HEADER}}]}],
            "fields": "userEnteredValue",
        }},
        # I1 looks like the other headers.
        {"copyPaste": {
            "source": {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 7, "endColumnIndex": 8},
            "destination": {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 8, "endColumnIndex": 9},
            "pasteType": "PASTE_FORMAT",
        }},
        # I now shows IDs; J is the new gutter.
        {"updateDimensionProperties": {
            "range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 8, "endIndex": 9},
            "properties": {"pixelSize": 120}, "fields": "pixelSize",
        }},
        {"updateDimensionProperties": {
            "range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 9, "endIndex": 10},
            "properties": {"pixelSize": 28}, "fields": "pixelSize",
        }},
    ]

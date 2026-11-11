"""Task 21: the INBOX layout is recognised exactly, or left alone."""
from __future__ import annotations

import inbox_layout as L

HEAD = L.INBOX_HEADERS
TID = "0336e4113ea643de9f161786d64d1e21"


def old_grid():
    rows = [HEAD + ["", L.SETTINGS_TITLE, "", "", "", L.HELP_TITLE]]
    panel = [["Batch Size", "50"], [], [L.CONTROL_TITLE], ["Global Command", "RUN"],
             ["Worker Status", "IDLE"], ["Last Message", "x"], ["Last Poll", ""]]
    for n in range(1, 9):
        label = panel[n - 1] if n - 1 < len(panel) else []
        rows.append([f"https://example.com/{n}", "", "", "", "", "", "", "", TID if n == 3 else ""]
                    + (label + [""] * 4)[:4] + ["help line"])
    rows.append(["https://example.com/9"] + [""] * 7 + [""])
    return rows


def new_grid():
    rows = []
    for r in old_grid():
        r = r + [""] * (14 - len(r))
        rows.append(r[:9] + [""] + r[9:14])
    rows[0][8] = L.TASK_ID_HEADER
    return rows


def test_col_letters():
    assert [L.col(i) for i in (0, 8, 9, 10, 14, 25, 26)] == ["A", "I", "J", "K", "O", "Z", "AA"]


def test_the_live_shape_is_recognised_as_old():
    assert L.classify(old_grid())[0] == L.OLD


def test_the_migrated_shape_is_recognised_as_new():
    assert L.classify(new_grid())[0] == L.NEW
    assert L.PANEL_BASE[L.NEW] == L.PANEL_BASE[L.OLD] + 1


def test_a_brand_new_sheet_is_blank():
    assert L.classify([HEAD])[0] == L.BLANK


def test_unexpected_layouts_are_refused():
    grid = old_grid()
    grid[4][8] = "my notes"
    layout, reason = L.classify(grid)
    assert layout == L.UNKNOWN and "I5" in reason

    grid = old_grid()
    grid[2] = grid[2] + [""] * (15 - len(grid[2]))
    grid[2][14] = "something in O"
    assert L.classify(grid)[0] == L.UNKNOWN, "an insert would move a user's column"

    grid = old_grid()
    grid.append(["x"] + [""] * 9 + ["stray value in K"])
    assert L.classify(grid)[0] == L.UNKNOWN

    grid = old_grid()
    grid[0][0] = "URL"
    assert L.classify(grid)[0] == L.UNKNOWN

    grid = new_grid()
    grid[0][14] = ""
    assert L.classify(grid)[0] == L.UNKNOWN, "half-migrated is not new"


def test_the_migration_is_one_insert_before_j_plus_the_header():
    requests = L.migration_requests(42)
    insert = requests[0]["insertDimension"]
    assert insert["range"] == {"sheetId": 42, "dimension": "COLUMNS", "startIndex": 9, "endIndex": 10}
    assert insert["inheritFromBefore"] is True
    header = requests[1]["updateCells"]
    assert header["range"]["startColumnIndex"] == 8
    assert header["rows"][0]["values"][0]["userEnteredValue"]["stringValue"] == "Task ID"
    touched = [r for r in requests if "updateCells" in r or "copyPaste" in r]
    for r in touched:
        rng = r.get("updateCells", {}).get("range") or r["copyPaste"]["destination"]
        assert rng["startColumnIndex"] >= 8, "columns A:H are never written"

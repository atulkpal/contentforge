"""In-memory stand-in for the subset of the Google Sheets API ContentForge uses.

Only what the tests need is implemented: A1 ranges over a single tab per call,
values get/update/append/clear, and a recorded call log. No network, no auth.

Deliberately strict: an unparseable range raises instead of silently doing
nothing, so a test cannot pass because the fake skipped the work.
"""
from __future__ import annotations

import re

_RANGE = re.compile(r"^(?:'([^']+)'|([^!]+))!(\$?[A-Za-z]+\$?\d*)(?::(\$?[A-Za-z]+\$?\d*))?$")
_CELL = re.compile(r"^\$?([A-Za-z]+)\$?(\d+)?$")


def column_index(letters: str) -> int:
    index = 0
    for char in letters.upper():
        index = index * 26 + (ord(char) - 64)
    return index - 1


class _Request:
    def __init__(self, payload):
        self._payload = payload

    def execute(self):
        return self._payload


class FakeSheets:
    """Minimal fake that behaves like ``service.spreadsheets()``."""

    def __init__(self):
        self._tabs: dict[str, list[list[str]]] = {}
        self.calls: list[tuple[str, str | None, dict | None]] = []

    # -- test setup helpers -------------------------------------------------

    def add_tab(self, title: str, rows=None):
        self._tabs[title] = [list(row) for row in (rows or [])]
        return self

    def insert_row(self, title: str, index: int, values):
        self._tabs[title].insert(index, list(values))

    def delete_row(self, title: str, index: int):
        del self._tabs[title][index]

    def find_row(self, title: str, column: int, value: str) -> int:
        for index, row in enumerate(self._tabs[title]):
            if column < len(row) and row[column] == value:
                return index
        raise AssertionError(f"{value!r} not found in {title!r} column {column}")

    def cell(self, title: str, row: int, column: int) -> str:
        rows = self._tabs.get(title, [])
        if row >= len(rows):
            return ""
        data = rows[row]
        return data[column] if column < len(data) else ""

    def read_range(self, range_name: str) -> list[list[str]]:
        title, r1, c1, r2, c2 = self._parse(range_name)
        return [[self.cell(title, row, col) for col in range(c1, c2 + 1)] for row in range(r1, r2 + 1)]

    # -- API surface --------------------------------------------------------

    def spreadsheets(self):
        return self

    def values(self):
        return self

    def get(self, spreadsheetId=None, range=None):  # noqa: A002 - API signature
        self.calls.append(("get", range, None))
        if range is None:
            return _Request({"sheets": [{"properties": {"title": t, "sheetId": i}} for i, t in enumerate(self._tabs)]})
        return _Request({"values": self.read_range(range)})

    def update(self, spreadsheetId=None, range=None, valueInputOption=None, body=None):  # noqa: A002
        self.calls.append(("update", range, body))
        values = (body or {}).get("values") or []
        title, r1, c1, _, _ = self._parse(range)
        rows = self._tabs.setdefault(title, [])
        while len(rows) < r1 + len(values):
            rows.append([])
        for offset, row in enumerate(values):
            target = rows[r1 + offset]
            while len(target) < c1 + len(row):
                target.append("")
            for col, value in enumerate(row):
                target[c1 + col] = value
        return _Request({"updatedRows": len(values)})

    def append(self, spreadsheetId=None, range=None, valueInputOption=None, insertDataOption=None, body=None):  # noqa: A002
        self.calls.append(("append", range, body))
        values = (body or {}).get("values") or []
        title, _, c1, _, _ = self._parse(range)
        rows = self._tabs.setdefault(title, [])
        for row in values:
            target = [""] * c1
            target.extend(row)
            rows.append(target)
        return _Request({"updates": {"updatedRows": len(values)}})

    def clear(self, spreadsheetId=None, range=None, body=None):  # noqa: A002
        self.calls.append(("clear", range, body))
        title, r1, c1, r2, c2 = self._parse(range)
        for row in range(r1, min(r2, len(self._tabs.get(title, [])) - 1) + 1):
            data = self._tabs[title][row]
            for col in range(c1, min(c2, len(data) - 1) + 1):
                data[col] = ""
        return _Request({})

    def batchGet(self, spreadsheetId=None, ranges=None):  # noqa: A002
        self.calls.append(("batchGet", tuple(ranges or ()), None))
        return _Request({"valueRanges": [
            {"range": r, "values": self.read_range(r)} for r in (ranges or [])
        ]})

    def batchUpdate(self, spreadsheetId=None, body=None):  # noqa: A002
        self.calls.append(("batchUpdate", None, body))
        # values().batchUpdate carries "data"; spreadsheets().batchUpdate
        # (formatting, validation, tabs) carries "requests" and is recorded only.
        for item in (body or {}).get("data") or []:
            self.update(range=item["range"], body={"values": item["values"]})
            self.calls.pop()
        replies = []
        titles = list(self._tabs)
        for request in (body or {}).get("requests") or []:
            if "addSheet" in request:
                title = request["addSheet"]["properties"]["title"]
                self._tabs.setdefault(title, [])
                replies.append({"addSheet": {"properties": {"title": title, "sheetId": list(self._tabs).index(title)}}})
                continue
            cells = request.get("updateCells")
            if cells:  # a typed value written into one tab by sheetId
                grid = cells["range"]
                title = titles[grid["sheetId"]] if grid["sheetId"] < len(titles) else None
                for r, row in enumerate(cells.get("rows") or []):
                    for c, value in enumerate(row.get("values") or []):
                        text = (value.get("userEnteredValue") or {}).get("stringValue")
                        if title is not None and text is not None:
                            rows = self._tabs[title]
                            while len(rows) <= grid["startRowIndex"] + r:
                                rows.append([])
                            target = rows[grid["startRowIndex"] + r]
                            col = grid["startColumnIndex"] + c
                            target.extend([""] * (col + 1 - len(target)))
                            target[col] = text
            replies.append({})
        return _Request({"replies": replies})

    # -- parsing ------------------------------------------------------------

    def _parse(self, range_name: str):
        match = _RANGE.match(str(range_name).strip())
        if not match:
            raise ValueError(f"Unsupported range: {range_name!r}")
        title = match.group(1) or match.group(2)
        start, end = match.group(3), match.group(4) or match.group(3)
        c1, r1 = _split_cell(start)
        c2, r2 = _split_cell(end)
        last_row = max(len(self._tabs.get(title, [])) - 1, 0)
        if r1 is None:
            r1 = 0
        if r2 is None:
            r2 = last_row
        if c2 is None:
            c2 = c1
        return title, r1, c1, max(r2, r1), c2


def _split_cell(cell: str):
    match = _CELL.match(cell)
    if not match:
        raise ValueError(f"Unsupported cell: {cell!r}")
    column = column_index(match.group(1))
    row = int(match.group(2)) - 1 if match.group(2) else None
    return column, row

"""Task 25: every failure message a user can see has a troubleshooting entry.

Messages are pulled from the code, so a new error without documentation
fails this test instead of surprising a user.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = (ROOT / "docs" / "troubleshooting.md").read_text(encoding="utf-8")
SOURCES = [*ROOT.glob("*.py"), *(ROOT / "core").glob("*.py")]
RAISERS = {"InstagramError", "DiscoveryError", "RuntimeError", "_fail_task", "error", "warning"}

# Programming errors or progress notes, never shown as a failure to a user.
NOT_USER_FACING = {
    "A browser scan needs a task id",
    "Unsupported browser action",
    "Use the persistent ContentForge Chrome browser",
    "No assets match these filters",  # documented, but phrased as a hint
    "Payload size invalid",
    "Invalid item list",
    "Unknown endpoint",
    "Instagram session cookies are transferred",
    "could not",
    "task ",
    "browser down during",
    "catalogue sync failed",
    "full catalogue sync requested",
    "global control is",
    "signal ",
}


def _literal_prefix(node) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        out = []
        for part in node.values:
            if isinstance(part, ast.Constant):
                out.append(part.value)
            else:
                break
        return "".join(out)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _literal_prefix(node.left)
    return ""


def user_messages():
    found = {}
    for path in SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if name not in RAISERS:
                continue
            # logger.error/warning go to the log; only the worker's lock message is user-facing
            owner = getattr(getattr(node.func, "value", None), "attr", "") or getattr(getattr(node.func, "value", None), "id", "")
            args = node.args[1:2] if name == "_fail_task" else node.args[:1]
            for arg in args:
                text = _literal_prefix(arg).strip()
                if len(text) < 12 or "%s" in text and owner == "log" and "Another ContentForge worker" not in text:
                    continue
                if name in {"error", "warning"} and owner not in {"st", "left"} and "Another ContentForge worker" not in text:
                    continue
                found.setdefault(text, f"{path.name}:{node.lineno}")
    return found


def _key(text):
    """The message's first sentence, before any {placeholder}; what the doc quotes."""
    head = re.split(r"\{|%s|: $", text)[0]
    head = re.split(r"(?<=[A-Za-z0-9)])\. ", head)[0]
    return head.strip().rstrip(".:").strip()[:60]


def test_every_user_facing_failure_is_documented():
    missing = []
    for text, where in user_messages().items():
        key = _key(text)
        if not key or any(key.startswith(skip) for skip in NOT_USER_FACING):
            continue
        if key not in DOC:
            missing.append(f"{where}: {key!r}")
    assert not missing, "add these to docs/troubleshooting.md:\n" + "\n".join(missing)


def test_sheet_messages_are_documented():
    import sheet_tasks

    for text in (sheet_tasks.DUPLICATE_MESSAGE, sheet_tasks.AMBIGUOUS_MESSAGE, "scan result expired",
                 "Lease expired after repeated attempts", "resumes on the next pass"):
        assert text in DOC, text


def test_extension_messages_are_documented():
    popup = (ROOT / "chrome_extension" / "popup.js").read_text(encoding="utf-8")
    for message in re.findall(r"(?:new Error\(|textContent = )['`]([^'`$]{12,})", popup):
        key = _key(message.split("${")[0])
        if key.startswith(("Scanning", "Token saved", "Collected")):
            continue
        assert key in DOC, key

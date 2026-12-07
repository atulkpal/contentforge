"""The Streamlit settings that keep the app private and readable."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8"))


def test_the_ui_listens_on_this_pc_only_and_sends_no_statistics():
    assert CONFIG["server"]["address"] == "localhost"
    assert CONFIG["browser"]["gatherUsageStats"] is False


def test_streamlit_widgets_are_dark_like_the_app():
    """7 Dec 2026: without this, Streamlit drew the Library's search, filter and
    page boxes light grey under the app's light text, so the chosen filter
    ("ashwathai") and the page number could not be seen."""
    theme = CONFIG["theme"]
    assert theme["base"] == "dark"
    app = (ROOT / "app.py").read_text(encoding="utf-8")
    ink = re.search(r"--ink:(#[0-9A-Fa-f]{6})", app.split("DARK PAPER", 1)[1]).group(1)
    assert theme["textColor"].upper() == ink.upper(), "Streamlit's text colour must match the app's ink"

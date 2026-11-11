"""Library display rules shared by the cards and the filters.

Kept out of ``app.py`` so the Library's format label can be tested without
starting Streamlit, and so a card and the FORMAT filter can never disagree.
"""
from __future__ import annotations

import re
from pathlib import Path

VIDEO_SUFFIXES = {".mp4", ".mov", ".webm", ".m4v"}


def instagram_card_summary(asset, meta):
    """Cheap card label; detailed child-media inspection is deferred until opened."""
    source = str(asset.get("source_url") or meta.get("post_url") or "").lower()
    path = Path(asset.get("file_path") or "")
    is_reel = bool(re.search(r"/reel/[^/?#]+", source))
    try:
        expected = max(1, int(meta.get("count") or 1))
    except (TypeError, ValueError):
        expected = 1
    if is_reel:
        return "Reel", 1
    if expected > 1:
        return "Carousel", expected
    if path.suffix.lower() in VIDEO_SUFFIXES or meta.get("video_url"):
        return "Video", 1
    return "Image", 1


def media_format(asset, meta) -> str:
    """The format pill shown on a Library card: Reel, Carousel, Short, Video…"""
    platform = str(asset.get("platform") or "").lower()
    if platform == "instagram":
        return instagram_card_summary(asset, meta)[0]
    source = str(asset.get("source_url") or "").lower()
    if platform == "youtube":
        # Queued items have no file yet; the URL already says what they are.
        if "/shorts/" in source or meta.get("is_short"):
            return "Short"
        return "Video"
    if Path(asset.get("file_path") or "").suffix.lower() in VIDEO_SUFFIXES:
        return "Video"
    return "Media"


def format_options(assets, metas) -> list[str]:
    """Formats present in this library, for the FORMAT filter, plus "All"."""
    return ["All"] + sorted({media_format(a, metas[a["id"]]) for a in assets})

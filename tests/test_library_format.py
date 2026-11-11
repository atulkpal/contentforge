"""The Library FORMAT filter uses the same label as each card."""
from __future__ import annotations

from core.library import format_options, media_format


def ig(url, file_path="", **meta):
    return {"id": url, "platform": "Instagram", "source_url": url, "file_path": file_path}, meta


def test_instagram_formats():
    assert media_format(*ig("https://www.instagram.com/reel/AAA/")) == "Reel"
    # A Reel stays a Reel even when gallery-dl reports count > 1.
    assert media_format(*ig("https://www.instagram.com/reel/AAA/", count=3)) == "Reel"
    assert media_format(*ig("https://www.instagram.com/p/BBB/", count=4)) == "Carousel"
    assert media_format(*ig("https://www.instagram.com/p/CCC/", "x/CCC_1.mp4")) == "Video"
    assert media_format(*ig("https://www.instagram.com/p/DDD/", "x/DDD_1.jpg")) == "Image"


def test_youtube_formats_do_not_depend_on_a_downloaded_file():
    short = {"platform": "YouTube", "source_url": "https://www.youtube.com/shorts/xyz", "file_path": ""}
    video = {"platform": "YouTube", "source_url": "https://www.youtube.com/watch?v=xyz", "file_path": ""}
    assert media_format(short, {}) == "Short"
    assert media_format(video, {}) == "Video"


def test_options_list_only_formats_in_the_library():
    assets = [
        {"id": 1, "platform": "Instagram", "source_url": "https://www.instagram.com/reel/A/"},
        {"id": 2, "platform": "Instagram", "source_url": "https://www.instagram.com/p/B/"},
        {"id": 3, "platform": "YouTube", "source_url": "https://youtube.com/shorts/C"},
    ]
    metas = {1: {}, 2: {"count": 5}, 3: {}}
    assert format_options(assets, metas) == ["All", "Carousel", "Reel", "Short"]

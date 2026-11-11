"""A URL that yields nothing is a failure, not "0 found" (live Task 23 finding)."""
from __future__ import annotations

import pytest

import discovery


class FakeYDL:
    def __init__(self, options, result):
        self.options, self.result = options, result

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        if self.result is None:
            self.options["logger"].error("ERROR: [youtube] abc: This video is unavailable")
        return self.result


def use(monkeypatch, result):
    monkeypatch.setattr(discovery.yt_dlp, "YoutubeDL", lambda options: FakeYDL(options, result))


def test_an_unreadable_url_raises_with_the_reason(monkeypatch):
    use(monkeypatch, None)
    with pytest.raises(discovery.DiscoveryError, match="This video is unavailable"):
        discovery.discover_url("https://www.youtube.com/watch?v=abc", 5, False, None)


def test_a_playlist_with_one_broken_entry_still_returns_the_rest(monkeypatch):
    use(monkeypatch, {"title": "list", "entries": [None, {"id": "ok1", "url": "https://www.youtube.com/watch?v=ok1",
                                                          "title": "One", "channel": "Chan"}]})
    items = discovery.discover_url("https://www.youtube.com/playlist?list=x", 5, False, None)
    assert len(items) == 1

"""The browser scan must not report a stalled profile grid as complete."""
import pytest

import instagram
import instagram_worker as bw
import task_store
from test_scan_routing import ALICE, FakeBrowser, catalogued, env, media, scan_worker  # noqa: F401


class FakePage:
    """A profile grid; each load stops at its own number of posts."""

    def __init__(self, stops, header="28 posts"):
        self.stops, self.header = list(stops), header
        self.loads, self.shown, self.waited = 1, min(12, stops[0]), 0

    def is_closed(self):
        return False

    def reload(self, **_):
        self.loads += 1
        self.shown = min(12, self._stop())

    def _stop(self):
        return self.stops[min(self.loads, len(self.stops)) - 1]

    def evaluate(self, script):
        if "header" in script:
            return self.header
        self.shown = min(self._stop(), self.shown + 12)

    def wait_for_timeout(self, ms):
        self.waited += ms

    def locator(self, _):
        return self

    def evaluate_all(self, _):
        return [f"https://www.instagram.com/alice/reel/P{n}/" for n in range(self.shown)]


def test_a_grid_stalled_at_twelve_is_reloaded_until_every_post_is_found():
    page = FakePage([12, 28])
    links, expected = bw.collect_profile_links(page)
    assert (len(links), expected, page.loads) == (28, 28, 2)
    assert links[0] == "https://www.instagram.com/reel/P0/"


def test_a_complete_grid_is_read_once_and_finishes_quickly():
    page = FakePage([28])
    links, _ = bw.collect_profile_links(page)
    assert (len(links), page.loads) == (28, 1)
    assert page.waited < 9 * 1200


def test_a_grid_that_never_loads_stops_after_three_passes_and_says_so():
    page = FakePage([12])
    links, expected = bw.collect_profile_links(page)
    assert (len(links), page.loads) == (12, bw.SCAN_PASSES)
    assert "only 12 of the 28 posts" in bw.shortfall_note(len(links), expected)


def test_without_a_stated_count_the_scan_does_not_reload():
    page = FakePage([12], header="")
    assert bw.collect_profile_links(page)[1] is None
    assert page.loads == 1
    assert bw.shortfall_note(12, None) == ""


@pytest.mark.parametrize("text, count", [
    ("alice\n28 posts\n8,849 followers", 28), ("1 post", 1), ("1,234 posts", 1234),
    ("12.3K posts", 12300), ("0 posts", 0), ("8,849 followers", None), ("", None),
])
def test_the_post_count_is_read_from_the_header(text, count):
    assert bw.parse_post_count(text) == count


def test_the_sheet_row_shows_that_posts_are_missing(env, monkeypatch):  # noqa: F811
    FakeBrowser(monkeypatch, {"alice": media("alice", "A1")})
    real = instagram.write_scan_result
    monkeypatch.setattr(instagram, "write_scan_result",
                        lambda *a, **k: real(*a, **{**k, "note": bw.shortfall_note(1, 28)}))
    env.task("alice-task", ALICE, "DISCOVER")
    scan_worker(env).tick()
    assert catalogued("alice") == ["A1"]
    assert "only 1 of the 28 posts" in task_store.get_task("alice-task")["result"]

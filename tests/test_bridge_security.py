"""Task 26: the extension bridge accepts nothing without the bridge token."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

import config
import instagram_bridge as bridge

EXT = "chrome-extension://abcdefghijklmnop"


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(bridge, "DATA", tmp_path)
    monkeypatch.setattr(bridge, "INBOX", tmp_path / "inbox.json")
    monkeypatch.setattr(bridge, "COOKIE_FILE", tmp_path / "cookies.txt")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", tmp_path
    httpd.shutdown()


def call(base, path="/catalogue", body=None, token=None, origin=EXT, method="POST"):
    headers = {"Content-Type": "application/json"}
    if origin:
        headers["Origin"] = origin
    if token is not None:
        headers[bridge.TOKEN_HEADER] = token
    data = json.dumps(body if body is not None else {"items": []}).encode() if method == "POST" else None
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {}


ITEM = {"platform": "Instagram", "creator": "someone", "source_url": "https://www.instagram.com/reel/AAA111/", "extractor_id": "AAA111"}
COOKIES = [
    {"domain": ".instagram.com", "name": "sessionid", "value": "ig-session", "path": "/", "secure": True},
    {"domain": ".evil.example", "name": "track", "value": "x"},
]


def test_no_token_is_refused_and_writes_nothing(server):
    base, tmp = server
    status, body = call(base, body={"items": [ITEM], "cookies": COOKIES})
    assert status == 403 and "token" in body["error"]
    assert not (tmp / "inbox.json").exists()
    assert not (tmp / "cookies.txt").exists(), "no one can plant cookies without the token"


def test_a_wrong_token_is_refused(server):
    base, tmp = server
    config.bridge_token()
    assert call(base, body={"items": [ITEM]}, token="not-the-token")[0] == 403
    assert not (tmp / "inbox.json").exists()


def test_the_right_token_is_accepted_and_only_instagram_cookies_are_kept(server):
    base, tmp = server
    status, body = call(base, body={"items": [ITEM], "cookies": COOKIES}, token=config.bridge_token())
    assert status == 200 and body["accepted"] == 1 and body["cookies_saved"] == 1
    saved = (tmp / "cookies.txt").read_text(encoding="utf-8")
    assert "sessionid" in saved and "evil" not in saved


def test_a_non_extension_origin_is_refused_even_with_the_token(server):
    base, _ = server
    assert call(base, token=config.bridge_token(), origin="https://www.instagram.com")[0] == 403
    assert call(base, token=config.bridge_token(), origin=None)[0] == 403


def test_the_old_scan_endpoints_are_gone(server):
    base, _ = server
    assert call(base, "/next-profile-scan", method="GET")[0] == 404
    assert call(base, "/profile-result", token=config.bridge_token())[0] == 404


def test_a_regenerated_token_retires_the_old_one(server):
    base, _ = server
    old = config.bridge_token()
    config.regenerate_bridge_token()
    assert call(base, body={"items": [ITEM]}, token=old)[0] == 403

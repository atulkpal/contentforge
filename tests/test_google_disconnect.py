"""A dead Google sign-in turns the Sheet off loudly; it never hangs the worker.

On 4 Dec 2026 the refresh token expired, the windowless worker opened a
browser sign-in nobody saw and waited ~18 hours, and the next worker ran
with the Sheet silently off for days. The Settings button, meanwhile,
answered from a remembered connection and only flashed.
"""
from __future__ import annotations

import logging
import sys
import types

import pytest

import config
import database
import sheet_tasks
import sheets_sync
import worker

SHEET = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abc"


class RefreshError(Exception):
    """Same name as google.auth.exceptions.RefreshError: Google said no."""


class TransportError(Exception):
    """Same name as google.auth.exceptions.TransportError: only the network."""


class FakeCreds:
    def __init__(self, refresh_error=None):
        self.expired = True
        self.refresh_token = "r"
        self.valid = False
        self._refresh_error = refresh_error

    def refresh(self, _request):
        if self._refresh_error:
            raise self._refresh_error
        self.valid = True
        self.expired = False

    def to_json(self):
        return "{}"


@pytest.fixture
def google(tmp_path, monkeypatch):
    """Fake Google libraries; the browser sign-in is recorded, never opened."""
    token = tmp_path / "google_token.json"
    client = tmp_path / "google_oauth_client.json"
    client.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(sheets_sync, "TOKEN_FILE", token)
    monkeypatch.setattr(sheets_sync, "CLIENT_FILE", client)
    monkeypatch.setattr(sheets_sync, "_SERVICE", None)
    config.save(spreadsheet_id=SHEET)

    calls = {"browser": 0, "creds": None}

    class Flow:
        @staticmethod
        def from_client_secrets_file(*_args, **_kwargs):
            return Flow()

        def run_local_server(self, **_kwargs):
            calls["browser"] += 1
            creds = FakeCreds()
            creds.valid = True
            return creds

    class Credentials:
        @staticmethod
        def from_authorized_user_file(*_args, **_kwargs):
            return calls["creds"]

    def module(name, **attrs):
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, mod)

    module("google_auth_oauthlib.flow", InstalledAppFlow=Flow)
    module("google.oauth2.credentials", Credentials=Credentials)
    module("google.auth.transport.requests", Request=lambda: None)
    module("googleapiclient.discovery", build=lambda *a, **k: object())
    return token, calls


def test_the_worker_never_opens_a_browser_sign_in(google):
    token, calls = google
    with pytest.raises(sheets_sync.GoogleDisconnected):
        sheets_sync._service()
    assert calls["browser"] == 0
    assert sheets_sync.needs_reconnect() is True


def test_a_refused_sign_in_is_set_aside_and_reported(google):
    token, calls = google
    token.write_text("{}", encoding="utf-8")
    calls["creds"] = FakeCreds(RefreshError("invalid_grant"))
    with pytest.raises(sheets_sync.GoogleDisconnected):
        sheets_sync._service()
    assert not token.exists()
    assert token.with_name("google_token.revoked.json").exists()
    assert calls["browser"] == 0


def test_a_network_blip_keeps_a_good_sign_in(google):
    token, calls = google
    token.write_text("{}", encoding="utf-8")
    calls["creds"] = FakeCreds(TransportError("connection reset"))
    with pytest.raises(TransportError):
        sheets_sync._service()
    assert token.exists(), "a dropped connection is not a dead sign-in"


def test_a_remembered_connection_is_dropped_once_the_token_is_gone(google, monkeypatch):
    token, calls = google
    monkeypatch.setattr(sheets_sync, "_SERVICE", "remembered")
    with pytest.raises(sheets_sync.GoogleDisconnected):
        sheets_sync._service()


def test_a_new_sign_in_replaces_the_remembered_client(google):
    token, calls = google
    token.write_text("{}", encoding="utf-8")
    good = FakeCreds()
    calls["creds"] = good
    first = sheets_sync._service()
    assert sheets_sync._service() is first, "the client is reused while the sign-in is unchanged"
    token.write_text('{"new": "sign-in"}', encoding="utf-8")  # Settings saved a fresh one
    assert sheets_sync._SERVICE_STAMP != sheets_sync._token_stamp()
    sheets_sync._service()
    assert sheets_sync._SERVICE_STAMP == sheets_sync._token_stamp()


def test_connect_always_signs_in_fresh(google, monkeypatch):
    token, calls = google
    monkeypatch.setattr(sheets_sync, "_SERVICE", "remembered")
    sheets_sync.connect()
    assert calls["browser"] == 1
    assert token.exists()


def test_a_token_dying_mid_run_turns_the_sheet_off(google):
    token, _calls = google
    token.write_text("{}", encoding="utf-8")

    class Request:
        def execute(self):
            raise RefreshError("invalid_grant")

    with pytest.raises(sheets_sync.GoogleDisconnected):
        sheets_sync._execute_with_backoff(Request())
    assert not token.exists()


# -- the worker says so, once, and keeps working ------------------------------


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.warnings = []

    def emit(self, record):
        if record.levelno == logging.WARNING:
            self.warnings.append(record.getMessage())


@pytest.fixture
def make_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "contentforge.db")
    database.initialize()
    capture = Capture()
    logger = logging.getLogger("contentforge.worker.disconnect-test")
    logger.handlers[:] = [capture]
    logger.propagate = False

    def build():
        w = worker.Worker(lock_path=tmp_path / "w.lock", heartbeat_path=tmp_path / "hb.json",
                          logger=logger)
        return w, capture

    return build


def test_a_signed_out_worker_warns_once_and_shows_it(google, make_worker):
    w, capture = make_worker()
    w.tick()
    w.tick()
    assert capture.warnings == [sheets_sync.DISCONNECTED_MESSAGE]
    assert w.last_error == sheets_sync.DISCONNECTED_MESSAGE


def test_a_refused_token_during_reconcile_turns_the_sheet_off(google, make_worker, monkeypatch):
    token, _calls = google
    token.write_text("{}", encoding="utf-8")

    def refuse(**_kwargs):
        raise RefreshError("invalid_grant")

    monkeypatch.setattr(sheet_tasks, "reconcile", refuse)
    w, capture = make_worker()
    w.tick()
    assert not token.exists(), "set aside so Settings shows Connect Google account"
    assert w.remote_enabled is False
    assert capture.warnings == [sheets_sync.DISCONNECTED_MESSAGE]

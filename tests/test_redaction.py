"""Task 26: credentials are masked before anything is logged."""
from __future__ import annotations

import logging

from redact import MASK, RedactingFilter, redact


def test_cookies_tokens_and_headers_are_masked():
    text = "\n".join([
        "Cookie: sessionid=4512%3AabcDEF123; csrftoken=zzTop999; other=keep",
        ".instagram.com\tTRUE\t/\tTRUE\t1799999999\tsessionid\tSECRETVALUE123",
        "Authorization: Bearer ya29.a0AfH6SMBlongaccesstokenvalue000",
        '{"refresh_token": "1//0gLongRefreshTokenValue000000", "client_secret": "GOCSPX-abcdefghijk"}',
        "X-ContentForge-Token: Wq3-longbridgetokenvalue_123",
    ])
    out = redact(text)
    for secret in ("4512%3AabcDEF123", "zzTop999", "SECRETVALUE123", "ya29.a0", "1//0gLong", "GOCSPX-abc", "longbridgetoken"):
        assert secret not in out, secret
    assert "other=keep" in out
    assert out.count(MASK) >= 7


def test_ordinary_log_lines_are_untouched():
    line = r"[2026-11-12] shortcode=AAA111 URL: https://www.instagram.com/reel/AAA111/ Exit code: 0 C:\path\file.mp4"
    assert redact(line) == line


def test_the_logging_filter_redacts_the_final_message():
    record = logging.LogRecord("t", logging.ERROR, __file__, 1, "download failed: %s", ("sessionid=abc123secret",), None)
    RedactingFilter().filter(record)
    assert "abc123secret" not in record.getMessage()
    assert "download failed" in record.getMessage()


def test_the_worker_logger_carries_the_filter(tmp_path):
    import worker

    logger = worker.configure_logging(log_path=tmp_path / "w.log", console=False)
    logger.error("token leaked? %s", "ya29.a0AfH6SMBlongaccesstokenvalue000")
    for h in logger.handlers:
        h.flush()
    assert "ya29.a0" not in (tmp_path / "w.log").read_text(encoding="utf-8")

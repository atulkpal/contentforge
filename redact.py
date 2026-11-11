"""Mask credentials in text before it is written to a log (Task 26).

Nothing ContentForge logs today contains a secret (checked against the real
values on 2026-11-12), but logs keep the raw output of yt-dlp and gallery-dl,
and a future error message could echo a cookie or a token. Paths, URLs and
error text stay readable; only the secret part is replaced.
"""
from __future__ import annotations

import logging
import re

MASK = "<redacted>"
_COOKIE_NAMES = r"sessionid|csrftoken|ds_user_id|ds_user|rur|mid|ig_did|ig_nrcb|shbid|shbts|datr|fbsr_\w+|c_user|xs"

_RULES = [
    # name=value pairs in a Cookie header or a URL
    (re.compile(rf"\b({_COOKIE_NAMES})=([^;\s&\"']+)", re.I), rf"\1={MASK}"),
    # a Netscape cookie-file line: the 7th tab-separated field is the value
    (re.compile(r"^((?:[^\t\n]*\t){6})[^\t\n]+$", re.M), rf"\1{MASK}"),
    # Authorization / bridge headers
    (re.compile(r"(Authorization:\s*(?:Bearer|Basic)\s+)\S+", re.I), rf"\1{MASK}"),
    (re.compile(r"(X-ContentForge-Token[\"']?\s*[:=]\s*[\"']?)[\w-]+", re.I), rf"\1{MASK}"),
    # Google OAuth material
    (re.compile(r"ya29\.[\w-]{20,}"), MASK),
    (re.compile(r"1//0[\w-]{20,}"), MASK),
    (re.compile(r"GOCSPX-[\w-]{10,}"), MASK),
    (re.compile(r"(\"(?:access_token|refresh_token|client_secret|token)\"\s*:\s*\")[^\"]+"), rf"\1{MASK}"),
]


def redact(text) -> str:
    text = "" if text is None else str(text)
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text


class RedactingFilter(logging.Filter):
    """Logging filter: the final message is redacted before any handler sees it."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad format string must still log
            message = str(record.msg)
        cleaned = redact(message)
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        record.msg, record.args = cleaned, ()
        return True

"""Google Sheets catalogue sync for ContentForge.
SQLite remains the local source of truth. This module only mirrors catalogue data.
"""
from __future__ import annotations
import json, re, time
from datetime import datetime, timezone
from pathlib import Path
from collections import defaultdict

from creator_identity import owner_of, coauthor_names
import config
import inbox_layout

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
CLIENT_FILE = DATA / "google_oauth_client.json"
TOKEN_FILE = DATA / "google_token.json"
_ACTIVE_SPREADSHEET = None


def spreadsheet_id() -> str:
    """The configured spreadsheet (``config.py``), read on every call.

    Switching to another spreadsheet in Settings drops the read cache and
    the INBOX schema check, so nothing from the previous sheet is reused.
    """
    global _ACTIVE_SPREADSHEET, _SCHEMA_READY
    current = config.spreadsheet_id()
    if current != _ACTIVE_SPREADSHEET:
        _ACTIVE_SPREADSHEET = current
        _SCHEMA_READY = False
        _READ_CACHE.clear()
    return current
MASTER_TAB = "ALL CONTENT"
INBOX_TAB = "INBOX"
CONTROL_TAB = "CONTROL"
SETTINGS_TAB = "SETTINGS"
HELP_COL = "N"
INBOX_COMMANDS = ["DISCOVER", "DOWNLOAD", "CANCEL", "RETRY", "DELETE", "FORCE DOWNLOAD"]
INBOX_HEADERS = ["Source URL", "Platform", "Command", "Status", "Result", "Content IDs", "Submitted At", "Updated At"]
CONTROL_HEADERS = ["Setting", "Value", "Updated At"]
SETTINGS_DEFAULTS = {"Batch Size": "10"}
# Reuse the OAuth service and avoid repeated spreadsheet schema discovery.
_SERVICE = None
_SERVICE_STAMP = None
_SCHEMA_READY = False
_READ_CACHE = {}


def _is_quota_error(exc):
    return "429" in str(exc) or "RATE_LIMIT_EXCEEDED" in str(exc) or "Quota exceeded" in str(exc)


def _is_transient_transport_error(exc):
    message = str(exc).lower()
    names = ("ssl", "record_layer_failure", "connection reset", "connection aborted",
             "remote end closed", "timed out", "timeout", "incomplete read",
             "temporarily unavailable", "service unavailable", "502", "503", "504")
    return any(token in message for token in names)


def _execute_with_backoff(request, attempts=5):
    for attempt in range(attempts):
        try:
            return request.execute()
        except Exception as exc:
            if _is_refused_sign_in(exc):
                # The token died while the client was cached (worker running
                # for days): set it aside so the UI asks for a new sign-in.
                _set_aside_token()
                raise GoogleDisconnected(DISCONNECTED_MESSAGE) from exc
            retryable = _is_quota_error(exc) or _is_transient_transport_error(exc)
            if not retryable or attempt == attempts - 1:
                raise
            # Exponential backoff with a small cap; retries only transient
            # transport/quota failures, not validation or permission errors.
            time.sleep(min(2 ** attempt, 12))


def _cached_values(range_name, ttl=5):
    now = time.monotonic()
    cached = _READ_CACHE.get(range_name)
    if cached and now - cached[0] < ttl:
        return cached[1]
    service = _service()
    result = _execute_with_backoff(service.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id(), range=range_name
    ))
    values = result.get("values", [])
    _READ_CACHE[range_name] = (now, values)
    return values


def _invalidate_reads(*ranges):
    if not ranges:
        _READ_CACHE.clear()
    else:
        for key in ranges:
            _READ_CACHE.pop(key, None)


HEADERS = [
    "Content ID", "Platform", "Creator", "Content Type", "Original URL",
    "Title", "Description / Caption", "Published Date", "Duration (seconds)",
    "Views", "Likes", "Dislikes", "Comments", "Hashtags", "Thumbnail URL",
    "Download Status", "Local File Path", "Last Synced", "Sheet Action",
    "Media Count", "Downloaded Assets", "Collaborators"
]


def _json(value):
    try: return json.loads(value) if value else {}
    except Exception: return {}


def _metadata(asset):
    meta = _json(asset.get("metadata_json"))
    path = Path(asset.get("file_path") or "")
    candidates = []
    if path.is_file():
        candidates += [path.with_suffix(path.suffix + ".json"), path.with_suffix(".json")]
    root = ROOT / "downloads" / (asset.get("platform") or "Unknown") / (asset.get("creator") or "Unknown Creator")
    shortcode = str(meta.get("shortcode") or meta.get("post_shortcode") or asset.get("extractor_id") or "")
    if root.exists() and shortcode:
        candidates += list(root.glob(f"{shortcode}*.json"))
        candidates += list(root.glob(f"*{shortcode}*.json"))
    for p in candidates:
        try:
            side = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(side, dict): meta.update({k:v for k,v in side.items() if v not in (None, "", [], {})})
            break
        except Exception: pass
    return meta


def _content_id(asset, meta):
    platform = str(asset.get("platform") or "").lower()
    if "instagram" in platform:
        value = meta.get("post_shortcode") or meta.get("sidecar_shortcode") or meta.get("shortcode") or asset.get("extractor_id")
        if not value:
            m = re.search(r"instagram\.com/(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)", str(asset.get("source_url") or ""))
            value = m.group(1) if m else None
        if value: return str(value)
    value = asset.get("extractor_id") or meta.get("id") or meta.get("display_id")
    if value: return str(value)
    # Stable fallback for records without a platform-native ID.
    import hashlib
    return "cf_" + hashlib.sha256(str(asset.get("source_url") or asset.get("id")).encode()).hexdigest()[:20]


def _text(value):
    if value is None: return ""
    if isinstance(value, (dict, list, tuple)): return json.dumps(value, ensure_ascii=False)
    return str(value)


_SIDECAR_INDEX = {}


def _sidecar_index(folder):
    """``{post shortcode: [(sidecar path, is_video), ...]}`` for one folder.

    Built once per folder and reused until the folder changes. Parsing every
    sidecar for every asset was quadratic: ~50,000 reads and 97 s for the
    222-item creator_e folder on 2026-11-12.
    """
    try:
        stamp = folder.stat().st_mtime_ns
    except OSError:
        return {}
    key = str(folder).casefold()
    cached = _SIDECAR_INDEX.get(key)
    if cached and cached[0] == stamp:
        return cached[1]
    index = {}
    for side_path in folder.glob("*.json"):
        try:
            side = json.loads(side_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(side, dict):
            continue
        side_post = str(side.get("post_shortcode") or side.get("sidecar_shortcode") or side.get("shortcode") or "")
        if not side_post:
            continue
        ext = str(side.get("extension") or side_path.name.rsplit(".", 2)[-2].split(".")[-1]).lower()
        is_video = bool(side.get("video_url")) or ext in {"mp4", "mov", "webm", "m4v"}
        index.setdefault(side_post, []).append((side_path, is_video))
    _SIDECAR_INDEX[key] = (stamp, index)
    return index


def _carousel_details(asset, meta):
    """Return post-level media type/count and number of locally downloaded children."""
    platform = str(asset.get("platform") or "").lower()
    if "instagram" not in platform:
        return ("Short" if meta.get("is_short") else "Video", 1, 1 if asset.get("file_path") else 0)
    subcategory = str(meta.get("subcategory") or "").lower()
    media_count = 1
    try: media_count = max(1, int(meta.get("count") or meta.get("media_count") or 1))
    except (TypeError, ValueError): pass
    shortcode = str(meta.get("post_shortcode") or meta.get("sidecar_shortcode") or meta.get("shortcode") or asset.get("extractor_id") or "")
    media_files = []
    mixed = False
    folder = Path(asset.get("file_path") or "").parent
    if folder.is_dir() and shortcode:
        media_files = list(_sidecar_index(folder).get(shortcode, []))
        if media_files:
            mixed = any(v for _, v in media_files) and any(not v for _, v in media_files)
    downloaded = 0
    for side_path, _ in media_files:
        media_path = Path(str(side_path)[:-5]) if str(side_path).lower().endswith(".json") else side_path
        if media_path.is_file(): downloaded += 1
    source_url = str(asset.get("source_url") or "").lower()
    # The canonical Instagram URL wins over gallery-dl's `count`: Reel sidecars
    # can expose count/media_count values greater than one even though the post
    # is a single video. Keep Sheets consistent with the Library classifier.
    is_reel_url = bool(re.search(r"/reel/[^/?#]+", source_url))
    if is_reel_url or subcategory in {"reel", "reels"}:
        downloaded_reel = downloaded if media_files else (1 if asset.get("file_path") and Path(asset.get("file_path")).is_file() else 0)
        return ("Reel", 1, downloaded_reel)
    if media_count > 1:
        return ("Mixed Carousel" if mixed else "Carousel", media_count, downloaded)
    is_video = bool(meta.get("video_url")) or str(meta.get("extension") or "").lower() in {"mp4", "mov", "webm", "m4v"}
    return ("Video" if is_video else "Image", 1, 1 if asset.get("file_path") else 0)


def _row(asset):
    meta = _metadata(asset)
    tags = meta.get("tags") or meta.get("hashtags") or []
    if isinstance(tags, str): tags = [tags]
    content_type, media_count, downloaded_assets = _carousel_details(asset, meta)
    published = meta.get("post_date") or meta.get("upload_date") or asset.get("upload_date")
    if published and re.fullmatch(r"\d{8}", str(published)):
        published = f"{str(published)[:4]}-{str(published)[4:6]}-{str(published)[6:8]}"
    return [
        _content_id(asset, meta), asset.get("platform") or "Unknown", owner_of(asset),
        content_type, asset.get("source_url") or "", asset.get("title") or "Untitled",
        meta.get("description") or asset.get("description") or "", published or "",
        asset.get("duration") or meta.get("duration") or meta.get("audio_duration") or "",
        asset.get("view_count") or meta.get("view_count") or "", meta.get("likes") or meta.get("like_count") or "",
        meta.get("dislikes") or "", meta.get("comment_count") or meta.get("comments") or "",
        ", ".join(str(x).lstrip("#") for x in tags) if isinstance(tags, (list, tuple)) else _text(tags),
        asset.get("thumbnail") or meta.get("display_url") or meta.get("thumbnail") or "", asset.get("status") or "Queued",
        asset.get("file_path") or "", datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"), "",
        media_count, downloaded_assets, ", ".join(coauthor_names(meta))
    ]


class GoogleDisconnected(RuntimeError):
    """Google refused the saved sign-in, or there is none: a person must reconnect."""


DISCONNECTED_MESSAGE = (
    "Google is disconnected (the sign-in expired or was removed), so the phone INBOX is off. "
    "Press Connect Google account in Settings to turn it back on."
)


def _token_stamp():
    """Identifies the saved sign-in, so a new one replaces a remembered client."""
    try:
        stat = TOKEN_FILE.stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def needs_reconnect() -> bool:
    """A spreadsheet is chosen but there is no sign-in to reach it with."""
    return bool(spreadsheet_id()) and not TOKEN_FILE.exists()


def _set_aside_token() -> None:
    """Keep a refused sign-in for reference; its absence is what asks for a new one."""
    global _SERVICE
    _SERVICE = None
    try:
        TOKEN_FILE.replace(TOKEN_FILE.with_name(TOKEN_FILE.stem + ".revoked.json"))
    except OSError:
        pass


def _is_refused_sign_in(exc) -> bool:
    # google.auth.exceptions.RefreshError: Google said no (expired or revoked
    # refresh token). A TransportError is only the network and keeps the token.
    return type(exc).__name__ == "RefreshError"


def connect():
    """The sign-in a person starts from Settings: always a fresh one.

    A connection remembered from before would otherwise answer at once
    without signing in, and the button would only flash.
    """
    global _SERVICE
    _SERVICE = None
    service = _service(interactive=True)
    if not TOKEN_FILE.exists():
        raise RuntimeError("Google did not return a sign-in. Please try Connect Google account again.")
    return service


def _service(interactive=False):
    """The Sheets client, signed in with the saved token.

    Only ``connect`` may open a browser sign-in. Everywhere else (the
    background worker above all) a missing or refused sign-in raises
    ``GoogleDisconnected``: a sign-in opened from a windowless process waits
    for someone who never sees it, and the worker hung that way for hours.
    """
    global _SERVICE, _SERVICE_STAMP
    stamp = _token_stamp()
    if _SERVICE is not None and stamp is not None and stamp == _SERVICE_STAMP:
        return _SERVICE
    # No token, or a new sign-in saved by Settings: never keep using the old
    # one, or its refusal would later set the new, good token aside.
    _SERVICE = None
    try:
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise RuntimeError("Google Sheets packages are missing. Run: pip install -r requirements.txt") from exc
    DATA.mkdir(parents=True, exist_ok=True)
    if not spreadsheet_id():
        raise RuntimeError(
            "No Google spreadsheet is configured. Paste your sheet's link into "
            "Settings → Google Sheets, or set CONTENTFORGE_SPREADSHEET_ID."
        )
    if not CLIENT_FILE.exists():
        raise RuntimeError(f"OAuth client JSON not found. Place the downloaded file at: {CLIENT_FILE}")
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = None
    if TOKEN_FILE.exists():
        try: creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), scopes)
        except Exception: creds = None
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception as exc:
            if not _is_refused_sign_in(exc):
                raise  # the network, not the sign-in: try again next pass
            _set_aside_token()
            creds = None
    if not creds or not creds.valid:
        if not interactive:
            raise GoogleDisconnected(DISCONNECTED_MESSAGE)
        flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_FILE), scopes)
        creds = flow.run_local_server(host="localhost", port=0, open_browser=True, prompt="consent")
        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
        try: TOKEN_FILE.chmod(0o600)
        except OSError: pass
    _SERVICE = build("sheets", "v4", credentials=creds, cache_discovery=False)
    _SERVICE_STAMP = _token_stamp()
    return _SERVICE


def _sheet_map(service):
    result = service.spreadsheets().get(spreadsheetId=spreadsheet_id()).execute()
    return {s["properties"]["title"]: s["properties"]["sheetId"] for s in result.get("sheets", [])}


def _safe_title(value):
    value = re.sub(r"[\[\]:*?/\\]", "-", str(value or "Unknown Creator")).strip(" '")
    return (value or "Unknown Creator")[:90]


def _ensure_tab(service, tabs, title, headers=None):
    """Create ``title`` if missing, with ``headers`` (the catalogue's by default).

    The INBOX passes its own: it used to get the catalogue's 22 headings, so on
    a brand-new spreadsheet I1:O1 held "Duration (seconds)…", the INBOX layout
    was "unknown" and the worker could never write its status panels.
    """
    headers = HEADERS if headers is None else headers
    if title in tabs: return tabs[title]
    body = {"requests": [{"addSheet": {"properties": {"title": title}}}]}
    response = service.spreadsheets().batchUpdate(spreadsheetId=spreadsheet_id(), body=body).execute()
    sid = response["replies"][0]["addSheet"]["properties"]["sheetId"]
    tabs[title] = sid
    service.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id(), range=f"'{title}'!A1",
        valueInputOption="RAW", body={"values": [headers]}
    ).execute()
    return sid


LAST_SYNCED_COL = HEADERS.index("Last Synced")


def _row_changed(old_row, new_row) -> bool:
    """Compare as the Sheet shows it, ignoring the Last Synced stamp.

    The API trims trailing empty cells and returns text, so both sides are
    padded and stringified. Rewriting unchanged rows sent the whole library on
    every sync (100 s for 776 rows on 2026-11-12).
    """
    width = max(len(old_row), len(new_row))
    for col in range(width):
        if col == LAST_SYNCED_COL:
            continue
        old = old_row[col] if col < len(old_row) else ""
        new = new_row[col] if col < len(new_row) else ""
        old_text = str("" if old is None else old)
        new_text = str("" if new is None else new)
        if old_text == new_text:
            continue
        # The Sheet shows 82.0 as "82": equal numbers are not a change.
        try:
            if float(old_text.replace(",", "")) == float(new_text):
                continue
        except ValueError:
            pass
        return True
    return False


def _sync_tab(service, title, rows):
    # ContentForge-owned rows are upserted by Content ID; stale IDs are removed after local deletion.
    got = service.spreadsheets().values().get(spreadsheetId=spreadsheet_id(), range=f"'{title}'!A:V").execute()
    existing = got.get("values", [])
    if not existing:
        service.spreadsheets().values().update(spreadsheetId=spreadsheet_id(), range=f"'{title}'!A1:V1", valueInputOption="RAW", body={"values": [HEADERS]}).execute()
        existing = [HEADERS]
    elif existing[0][:len(HEADERS)] != HEADERS:
        service.spreadsheets().values().update(spreadsheetId=spreadsheet_id(), range=f"'{title}'!A1:V1", valueInputOption="RAW", body={"values": [HEADERS]}).execute()
    id_to_row = {}
    for idx, row in enumerate(existing[1:], start=2):
        if row and row[0]: id_to_row[str(row[0])] = idx
    updates, appends = [], []
    for row in rows:
        row_id = str(row[0])
        if row_id in id_to_row:
            old_row = existing[id_to_row[row_id]-1]
            if len(old_row) > 18 and not row[18]:
                row[18] = old_row[18]
            if not _row_changed(old_row, row):
                continue
            updates.append({"range": f"'{title}'!A{id_to_row[row_id]}:V{id_to_row[row_id]}", "values": [row]})
        else:
            appends.append(row)
    if updates:
        service.spreadsheets().values().batchUpdate(spreadsheetId=spreadsheet_id(), body={"valueInputOption": "RAW", "data": updates}).execute()
    if appends:
        service.spreadsheets().values().append(spreadsheetId=spreadsheet_id(), range=f"'{title}'!A:V", valueInputOption="RAW", insertDataOption="INSERT_ROWS", body={"values": appends}).execute()
    # Remove rows whose Content IDs no longer exist locally. Delete bottom-up to preserve row indexes.
    local_ids = {str(row[0]) for row in rows}
    stale_rows = [idx for cid, idx in id_to_row.items() if cid not in local_ids]
    if stale_rows:
        sid = _sheet_map(service).get(title)
        requests = [{"deleteDimension": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": idx-1, "endIndex": idx}}} for idx in sorted(stale_rows, reverse=True)]
        service.spreadsheets().batchUpdate(spreadsheetId=spreadsheet_id(), body={"requests": requests}).execute()
    return len(updates), len(appends)


def _ensure_values_tab(service, title, headers, defaults=None):
    tabs = _sheet_map(service)
    _ensure_tab(service, tabs, title, headers)
    got = service.spreadsheets().values().get(spreadsheetId=spreadsheet_id(), range=f"'{title}'!A1:Z200").execute().get("values", [])
    if title == INBOX_TAB:
        # Migrate the original six-column layout without losing submitted URLs or IDs.
        if got and got[0][:6] == ["Source URL", "Platform", "Status", "Result", "Content IDs", "Submitted At"]:
            migrated = [INBOX_HEADERS]
            for old in got[1:]:
                old = old + [""] * (6-len(old))
                old_status = str(old[2]).strip().upper()
                command = "DISCOVER" if old_status in {"READY", "DISCOVER"} else (old_status if old_status in {"DOWNLOAD", "CANCEL", "RETRY"} else "")
                status = "NEW" if command == "DISCOVER" else ("IMPORTED" if old_status == "IMPORTED" else old_status)
                migrated.append([old[0], old[1], command, status, old[3], old[4], old[5], ""])
            service.spreadsheets().values().clear(spreadsheetId=spreadsheet_id(), range=f"'{title}'!A:Z", body={}).execute()
            service.spreadsheets().values().update(spreadsheetId=spreadsheet_id(), range=f"'{title}'!A1", valueInputOption="RAW", body={"values": migrated}).execute()
            got = migrated
        elif not got or got[0][:len(headers)] != headers:
            service.spreadsheets().values().update(spreadsheetId=spreadsheet_id(), range=f"'{title}'!A1", valueInputOption="RAW", body={"values": [headers]}).execute()
    elif not got or got[0][:len(headers)] != headers:
        service.spreadsheets().values().update(spreadsheetId=spreadsheet_id(), range=f"'{title}'!A1", valueInputOption="RAW", body={"values": [headers]}).execute()
        got = [headers]
    if defaults and len(got) <= 1:
        rows = [[k, v, ""] for k, v in defaults.items()]
        service.spreadsheets().values().update(spreadsheetId=spreadsheet_id(), range=f"'{title}'!A2", valueInputOption="RAW", body={"values": rows}).execute()
    return service


def ensure_inbox(service=None):
    """Keep acquisition inbox in A:H and compact remote controls on the same sheet."""
    global _SCHEMA_READY
    service = service or _service()
    if not _SCHEMA_READY:
        _ensure_values_tab(service, INBOX_TAB, INBOX_HEADERS)
        _ensure_remote_panels(service)
        _SCHEMA_READY = True
        _invalidate_reads()
    return service


def _inbox_layout(tab=None, ttl=5):
    """``(layout, panel base column)`` for INBOX, from one cached read of A1:O9."""
    tab = tab or INBOX_TAB
    grid = _cached_values(f"'{tab}'!A1:O9", ttl=ttl)
    layout, _reason = inbox_layout.classify(grid)
    return layout, inbox_layout.PANEL_BASE.get(layout)


def _panel_range(rows, first, last=None, tab=None):
    """A1 range for panel columns ``first..last`` (0 = label column) on ``rows``."""
    layout, base = _inbox_layout(tab)
    if base is None:
        raise RuntimeError(
            "The INBOX layout is not recognised, so ContentForge will not write to its panels. "
            "Run: python inbox_layout_migrate.py --check"
        )
    a, b = rows
    left = inbox_layout.col(base + first)
    right = inbox_layout.col(base + (first if last is None else last))
    return f"'{tab or INBOX_TAB}'!{left}{a}:{right}{b}"


def _ensure_remote_panels(service):
    """Write the settings/control panels and help where the layout keeps them.

    Old sheets keep J:M + N until ``migrate_inbox_layout`` moves them; new and
    empty sheets get K:N + O. An unrecognised layout is left alone.
    """
    layout, base = _inbox_layout(ttl=0)
    if base is None:
        print("ContentForge: INBOX layout not recognised; panels left untouched.")
        return
    defaults = [
        ["CONTENTFORGE SETTINGS", "", "", ""],
        ["Batch Size", "10", "", ""],
        ["", "", "", ""],
        ["CONTENTFORGE CONTROL", "", "", ""],
        ["Global Command", "RUN", "", ""],
        ["Worker Status", "IDLE", "", ""],
        ["Last Message", "", "", ""],
        ["Last Poll", "", "", ""],
    ]
    panel = f"'{INBOX_TAB}'!{inbox_layout.col(base)}1:{inbox_layout.col(base + 3)}8"
    existing = _cached_values(panel, ttl=0)
    # Preserve user selections and values when the panel already exists.
    if existing and any(any(c for c in row) for row in existing):
        values = [row + [""] * (4 - len(row)) for row in existing]
        values += [[""] * 4 for _ in range(8 - len(values))]
        for r, row in enumerate(defaults):
            for c in (0, 1):
                if row[c] and not values[r][c]:
                    values[r][c] = row[c]
    else:
        values = defaults
    service.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id(), range=panel,
        valueInputOption="USER_ENTERED", body={"values": values}
    ).execute()
    help_rows = [
        ["CONTENTFORGE HELP"],
        ["1. Paste a YouTube URL, Instagram Reel URL or Instagram profile URL in column A."],
        ["2. Choose DISCOVER in column C. Profile URLs are collected by the local Chrome worker."],
        ["3. When discovery finishes, choose DOWNLOAD in column C to download on this PC."],
        ["4. CANCEL stops pending items for that source; RETRY requeues failed items."],
        ["5. DELETE removes the media of everything from that row but keeps the records, so it is never downloaded again; FORCE DOWNLOAD gets it back. Per post: Sheet Action in ALL CONTENT or a creator tab."],
        ["Global Command: RUN permits work; PAUSE waits safely; STOP halts between files. UPDATE installs a downloader update when Last Message offers one."],
        ["Batch Size controls the maximum number downloaded per pass (1–50)."],
        ["The PC and ContentForge must remain running. Instagram access must remain authorised."],
        ["Column I (Task ID) is filled in by ContentForge. Do not edit it; clear it to re-issue a row."],
    ]
    service.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id(), range=f"'{INBOX_TAB}'!{inbox_layout.col(base + 4)}1",
        valueInputOption="RAW", body={"values": help_rows}
    ).execute()
    sid = _sheet_map(service).get(INBOX_TAB)
    if sid is not None:
        value_col = base + 1
        header_fmt = {"userEnteredFormat": {"backgroundColor": {"red": 0.12, "green": 0.1, "blue": 0.1}, "textFormat": {"foregroundColor": {"red": 1, "green": 1, "blue": 1}, "bold": True}}}
        requests = [
            {"setDataValidation": {"range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": 1000, "startColumnIndex": 2, "endColumnIndex": 3},
             "rule": {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": v} for v in INBOX_COMMANDS]}, "strict": True, "showCustomUi": True}}},
            {"setDataValidation": {"range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": 2, "startColumnIndex": value_col, "endColumnIndex": value_col + 1},
             "rule": {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": str(v)} for v in [5, 10, 15, 20, 25, 50]]}, "strict": True, "showCustomUi": True}}},
            {"setDataValidation": {"range": {"sheetId": sid, "startRowIndex": 4, "endRowIndex": 5, "startColumnIndex": value_col, "endColumnIndex": value_col + 1},
             "rule": {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": v} for v in ["RUN", "PAUSE", "STOP", "UPDATE"]]}, "strict": True, "showCustomUi": True}}},
            {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": base, "endColumnIndex": base + 4}, "cell": header_fmt, "fields": "userEnteredFormat(backgroundColor,textFormat)"}},
            {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 3, "endRowIndex": 4, "startColumnIndex": base, "endColumnIndex": base + 4}, "cell": header_fmt, "fields": "userEnteredFormat(backgroundColor,textFormat)"}},
            {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": base - 1, "endIndex": base}, "properties": {"pixelSize": 28}, "fields": "pixelSize"}},
            {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": base + 4, "endIndex": base + 5}, "properties": {"pixelSize": 440}, "fields": "pixelSize"}},
        ]
        if layout != inbox_layout.OLD:
            requests.append({"updateCells": {
                "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 8, "endColumnIndex": 9},
                "rows": [{"values": [{"userEnteredValue": {"stringValue": inbox_layout.TASK_ID_HEADER}}]}],
                "fields": "userEnteredValue"}})
        service.spreadsheets().batchUpdate(spreadsheetId=spreadsheet_id(), body={"requests": requests}).execute()


def migrate_inbox_layout(tab=None, dry_run=False, service=None):
    """Move INBOX to the Task ID layout (plan Task 21). Safe to run repeatedly.

    Returns a report. Writes nothing if the sheet is already migrated, if the
    layout is not exactly the one expected, or with ``dry_run``.
    """
    tab = tab or INBOX_TAB
    service = service or _service()
    def read():
        return service.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id(), range=f"'{tab}'!A:O").execute().get("values", [])
    before = read()
    layout, reason = inbox_layout.classify(before)
    report = {"tab": tab, "layout": layout, "reason": reason, "rows": max(0, len(before) - 1), "written": False}
    if layout == inbox_layout.NEW:
        report["status"] = "already migrated; nothing written"
        return report
    if layout != inbox_layout.OLD:
        report["status"] = "aborted: unexpected layout; nothing written"
        return report
    if dry_run:
        report["status"] = "would insert a column before J and add the Task ID header"
        return report
    sid = _sheet_map(service).get(tab)
    if sid is None:
        report["status"] = f"aborted: tab {tab!r} not found"
        return report
    service.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id(), body={"requests": inbox_layout.migration_requests(sid)}
    ).execute()
    report["written"] = True
    _invalidate_reads()
    after = read()
    report["layout_after"], _ = inbox_layout.classify(after)
    pad = lambda grid: [list(r[:8]) + [""] * (8 - len(r[:8])) for r in grid]  # noqa: E731
    report["a_to_h_unchanged"] = pad(before) == pad(after)
    report["task_ids_unchanged"] = [r[8] if len(r) > 8 else "" for r in before[1:]] == [r[8] if len(r) > 8 else "" for r in after[1:]]
    report["status"] = "migrated" if report["layout_after"] == inbox_layout.NEW else "migrated, but the result was not recognised"
    return report


def get_inbox_rows(ensure=True):
    """Rows of INBOX including the stable Task ID in column I (contract §1).

    ``ensure=False`` reads without creating or repairing the tab, which is what
    ``worker.py --dry-run`` uses so a rehearsal writes nothing to the sheet.
    """
    if ensure:
        ensure_inbox()
    values = _cached_values(f"'{INBOX_TAB}'!A:I")
    rows = []
    for i, r in enumerate(values[1:], start=2):
        entry = {"row": i}
        for j, header in enumerate(INBOX_HEADERS):
            entry[header] = r[j] if j < len(r) else ""
        entry["Task ID"] = r[8] if len(r) > 8 else ""
        rows.append(entry)
    return rows


WRITTEN, UNCHANGED, MISSING, CONFLICT = "written", "unchanged", "missing", "conflict"


def _now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _inbox_grid(service):
    """A fresh read of INBOX A:I, every row padded to nine cells."""
    got = service.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id(), range=f"'{INBOX_TAB}'!A:I").execute().get("values", [])
    return [[str(c) for c in r] + [""] * (9 - len(r)) for r in got]


def _inbox_row(service, row_number):
    got = service.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id(), range=f"'{INBOX_TAB}'!A{row_number}:I{row_number}").execute().get("values", [])
    cells = [str(c) for c in got[0]] if got else []
    return cells + [""] * (9 - len(cells))


def _put_back(service, row_number, first, width, before, occupant) -> bool:
    """Undo a write that landed on a row which moved in during the write.

    The row now at ``row_number`` is matched to its pre-write self by every
    column the write did not touch; its old values are written back.
    """
    touched = set(range(first, first + width))
    key = lambda cells: [c for i, c in enumerate(cells[:9]) if i not in touched]  # noqa: E731
    matches = [r for r in before[1:] if key(r) == key(occupant)]
    if len(matches) != 1:
        print(f"ContentForge: could not restore INBOX row {row_number} after a sort ({len(matches)} candidates).")
        return False
    if occupant[first:first + width] == matches[0][first:first + width]:
        return True  # the write did not land on this row; nothing to undo
    _execute_with_backoff(service.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id(),
        range=f"'{INBOX_TAB}'!{inbox_layout.col(first)}{row_number}:{inbox_layout.col(first + width - 1)}{row_number}",
        valueInputOption="RAW", body={"values": [matches[0][first:first + width]]}))
    return True


def guarded_inbox_write(locate, build, first_col, belongs, attempts=3):
    """Write one INBOX row chosen by content, never by a remembered row number.

    ``locate(grid)``  → 1-based row number on a fresh read, or ``None``
    ``build(cells)``  → values to write from column ``first_col`` (0-based), or ``None`` if nothing changes
    ``belongs(cells)`` → True when, after the write, that row is still the intended one

    The Sheets API cannot write "where column I equals X", and row tags do not
    follow a sort (tested 2026-11-12). So each write is confirmed by reading
    the row back; if a sort moved another row into place, its values are put
    back and the write is retried at the row's new position.
    Returns ``written``, ``unchanged``, ``missing`` or ``conflict``.
    """
    service = ensure_inbox()
    for _ in range(attempts):
        before = _inbox_grid(service)
        row_number = locate(before)
        if row_number is None:
            return MISSING
        values = build(before[row_number - 1])
        if values is None:
            return UNCHANGED
        last = first_col + len(values) - 1
        _execute_with_backoff(service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id(),
            range=f"'{INBOX_TAB}'!{inbox_layout.col(first_col)}{row_number}:{inbox_layout.col(last)}{row_number}",
            valueInputOption="RAW", body={"values": [values]}))
        _invalidate_reads()
        after = _inbox_row(service, row_number)
        if belongs(after):
            return WRITTEN
        # The sheet was re-ordered during the write. Undo anything that landed
        # on the row that moved in, and check whether the intended row (now
        # elsewhere) already carries the write before trying again.
        _put_back(service, row_number, first_col, len(values), before, after)
        _invalidate_reads()
        now = _inbox_grid(service)
        if any(belongs(cells) and cells[first_col:last + 1] == values for cells in now[1:]):
            return WRITTEN
    return CONFLICT


def set_task_id(row_number, task_id, expected_url, replacing=""):
    """Put a Task ID on the row for ``expected_url`` whose ID cell is ``replacing``.

    The row number is only a hint: if the sheet was re-ordered, the row is
    found again by URL. Returns True once the ID is confirmed on that row.
    """
    url = str(expected_url or "").strip()
    old = str(replacing or "").strip()

    def fits(cells):
        return cells[0].strip() == url and cells[8].strip() == old

    def locate(grid):
        if 1 < row_number <= len(grid) and fits(grid[row_number - 1]):
            return row_number
        candidates = [i for i, cells in enumerate(grid[1:], start=2) if fits(cells) and cells[2].strip()]
        return candidates[0] if len(candidates) == 1 else None

    result = guarded_inbox_write(
        locate, lambda cells: [str(task_id)], 8,
        lambda cells: cells[0].strip() == url and cells[8].strip() == str(task_id))
    return result == WRITTEN


def set_inbox_result(row_number, result, task_id):
    """Mark a duplicate copy of ``task_id`` (column E only). The lowest row is left alone."""
    task_id = str(task_id)

    def locate(grid):
        rows = [i for i, cells in enumerate(grid[1:], start=2) if cells[8].strip() == task_id]
        copies = rows[1:]
        if row_number in copies:
            return row_number
        unmarked = [i for i in copies if grid[i - 1][4] != str(result)]
        return unmarked[0] if unmarked else None

    return guarded_inbox_write(
        locate, lambda cells: None if cells[4] == str(result) else [str(result)], 4,
        lambda cells: cells[8].strip() == task_id) in {WRITTEN, UNCHANGED}


def write_task_row(task_id, status, result, content_ids, command=None, expect_command=None):
    """Status write for the row that owns ``task_id`` (the lowest row carrying it).

    Writes C:H (with a command) or D:H. ``Submitted At`` is preserved; a row
    that already shows these values is not rewritten.

    With ``expect_command`` (the command the running task was started with),
    a Command cell that now holds something else was typed by the user during
    the run, so it is kept rather than overwritten (review #5).
    """
    task_id = str(task_id)

    def locate(grid):
        rows = [i for i, cells in enumerate(grid[1:], start=2) if cells[8].strip() == task_id]
        return rows[0] if rows else None

    def build(cells):
        # ``None`` keeps what the row shows now, on this fresh read.
        new = [cells[3] if status is None else str(status),
               cells[4] if result is None else str(result),
               cells[5] if content_ids is None else str(content_ids)]
        wanted = command
        if command is not None and expect_command is not None:
            typed = str(cells[2] or "").strip().upper()
            if typed and typed not in {str(expect_command).strip().upper(), str(command).strip().upper()}:
                wanted = cells[2]
        if new == cells[3:6] and (wanted is None or cells[2] == str(wanted)):
            return None
        tail = new + [cells[6] or _now_iso(), _now_iso()]
        return ([str(wanted)] + tail) if wanted is not None else tail

    return guarded_inbox_write(locate, build, 2 if command is not None else 3,
                               lambda cells: cells[8].strip() == task_id)


def get_control():
    ensure_inbox()
    values = _cached_values(_panel_range((5, 8), 0, 1))
    result = {}
    for row in values:
        if len(row) > 1 and row[0]: result[str(row[0])] = row[1]
    return result


def set_global_command(value):
    """Put the Global Command back after an UPDATE was taken."""
    service = ensure_inbox()
    _execute_with_backoff(service.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id(), range=_panel_range((5, 5), 1),
        valueInputOption="RAW", body={"values": [[str(value)]]}))
    _invalidate_reads(_panel_range((5, 8), 0, 1))


def set_control_status(status, message=""):
    service = ensure_inbox()
    stamp = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    # One write for the three contiguous cells instead of three round trips.
    _execute_with_backoff(service.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id(), range=_panel_range((6, 8), 1),
        valueInputOption="RAW",
        body={"values": [[str(status)], [str(message)[:500]], [stamp]]}))
    _invalidate_reads(_panel_range((5, 8), 0, 1))


def get_settings():
    ensure_inbox()
    values = _cached_values(_panel_range((1, 2), 0, 1))
    batch = 10
    if len(values)>1 and len(values[1])>1:
        try: batch = int(values[1][1])
        except (TypeError,ValueError): batch = 10
    if batch not in {5,10,15,20,25,50}: batch=10
    return {"batch_size":batch,"poll_interval":30,"max_concurrent":1}


# Per-post commands in the Sheet Action column (S) of ALL CONTENT and every
# creator tab. The worker acts on them straight away and clears the cell.
SHEET_ACTIONS = ("DELETE", "FORCE DOWNLOAD")
SHEET_ACTION_ALIASES = {"DELETE REQUESTED": "DELETE"}  # the old two-step value
ACTION_COL = HEADERS.index("Sheet Action")
_ACTION_DROPDOWNS = set()


def _catalogue_titles(tabs):
    return [t for t in tabs if t not in {INBOX_TAB, CONTROL_TAB, SETTINGS_TAB}]


def _ensure_action_dropdowns(service, tabs, titles):
    """A DELETE / FORCE DOWNLOAD dropdown on column S, once per tab per run."""
    requests = []
    for title in titles:
        if title in _ACTION_DROPDOWNS or title not in tabs:
            continue
        requests.append({"setDataValidation": {
            "range": {"sheetId": tabs[title], "startRowIndex": 1,
                      "startColumnIndex": ACTION_COL, "endColumnIndex": ACTION_COL + 1},
            "rule": {"condition": {"type": "ONE_OF_LIST",
                                   "values": [{"userEnteredValue": v} for v in SHEET_ACTIONS]},
                     "strict": True, "showCustomUi": True}}})
    if requests:
        _execute_with_backoff(service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id(), body={"requests": requests}))
    _ACTION_DROPDOWNS.update(titles)


def get_sheet_actions():
    """Every post whose Sheet Action says DELETE or FORCE DOWNLOAD.

    One read of column S across ALL CONTENT and the creator tabs (only tabs
    whose S1 is the catalogue header), then column A of the tabs that have
    something to do. Returns ``[{"tab", "row", "content_id", "action"}]``.
    """
    service = _service()
    tabs = _sheet_map(service)
    titles = _catalogue_titles(tabs)
    if not titles:
        return []
    got = _execute_with_backoff(service.spreadsheets().values().batchGet(
        spreadsheetId=spreadsheet_id(), ranges=[f"'{t}'!S1:S" for t in titles]))
    ours, pending = [], {}
    for title, value_range in zip(titles, got.get("valueRanges", []), strict=False):
        values = value_range.get("values") or []
        if not values or not values[0] or values[0][0] != "Sheet Action":
            continue
        ours.append(title)
        for row_number, cells in enumerate(values[1:], start=2):
            raw = str(cells[0] if cells else "").strip().upper()
            action = SHEET_ACTION_ALIASES.get(raw, raw)
            if action in SHEET_ACTIONS:
                pending.setdefault(title, []).append((row_number, action))
    _ensure_action_dropdowns(service, tabs, ours)
    if not pending:
        return []
    with_ids = list(pending)
    ids = _execute_with_backoff(service.spreadsheets().values().batchGet(
        spreadsheetId=spreadsheet_id(), ranges=[f"'{t}'!A1:A" for t in with_ids]))
    found = []
    for title, value_range in zip(with_ids, ids.get("valueRanges", []), strict=False):
        column = value_range.get("values") or []
        for row_number, action in pending[title]:
            cells = column[row_number - 1] if row_number - 1 < len(column) else []
            content_id = str(cells[0] if cells else "").strip()
            if content_id:
                found.append({"tab": title, "row": row_number,
                              "content_id": content_id, "action": action})
    return found


def clear_sheet_actions(entries):
    """Blank the Sheet Action cells the worker has acted on.

    Each cell is cleared only if its row still holds the same Content ID on a
    fresh read, so a sort in between never clears another post's command.
    """
    entries = list(entries or [])
    if not entries:
        return 0
    service = _service()
    titles = sorted({e["tab"] for e in entries})
    got = _execute_with_backoff(service.spreadsheets().values().batchGet(
        spreadsheetId=spreadsheet_id(), ranges=[f"'{t}'!A1:A" for t in titles]))
    columns = {t: (vr.get("values") or []) for t, vr in zip(titles, got.get("valueRanges", []), strict=False)}
    data = []
    for entry in entries:
        column = columns.get(entry["tab"], [])
        index = int(entry["row"]) - 1
        cells = column[index] if index < len(column) else []
        if str(cells[0] if cells else "").strip() == str(entry["content_id"]):
            data.append({"range": f"'{entry['tab']}'!S{int(entry['row'])}", "values": [[""]]})
    if data:
        _execute_with_backoff(service.spreadsheets().values().batchUpdate(
            spreadsheetId=spreadsheet_id(), body={"valueInputOption": "RAW", "data": data}))
    return len(data)


def _contentforge_tabs(service, titles):
    """The tabs among ``titles`` that ContentForge made: row 1 is the catalogue header.

    A creator tab with no assets left is removed; a tab the user added for
    their own notes never is, whatever it is called.
    """
    if not titles:
        return []
    got = service.spreadsheets().values().batchGet(
        spreadsheetId=spreadsheet_id(), ranges=[f"'{t}'!A1:V1" for t in titles]).execute()
    ours = []
    for title, value_range in zip(titles, got.get("valueRanges", []), strict=False):
        header = (value_range.get("values") or [[]])[0]
        if header[:len(HEADERS)] == HEADERS:
            ours.append(title)
    return ours


def sync_catalogue(assets, only_content_ids=None):
    """Sync local catalogue records to ALL CONTENT and the creator tabs.

    With ``only_content_ids`` the master tab is still upserted in full (one
    read, changed rows only), but only the creator tabs that hold one of those
    Content IDs are rewritten and no tab is deleted. A full sync rewrites every
    creator tab, which takes minutes on a large library.
    """
    partial = only_content_ids is not None
    wanted_ids = {str(value).strip() for value in (only_content_ids or []) if str(value).strip()}
    service = _service()
    tabs = _sheet_map(service)
    if MASTER_TAB not in tabs and "Sheet1" in tabs:
        first_values = service.spreadsheets().values().get(spreadsheetId=spreadsheet_id(), range="'Sheet1'!A:Z").execute().get("values", [])
        if not first_values:
            sid = tabs.pop("Sheet1")
            service.spreadsheets().batchUpdate(spreadsheetId=spreadsheet_id(), body={"requests": [{"updateSheetProperties": {"properties": {"sheetId": sid, "title": MASTER_TAB}, "fields": "title"}}]}).execute()
            tabs[MASTER_TAB] = sid
    _ensure_tab(service, tabs, MASTER_TAB)
    ensure_inbox(service)
    rows_by_creator = defaultdict(list); all_rows = []
    for asset in assets:
        row = _row(asset); all_rows.append(row)
        rows_by_creator[(_safe_title(row[2]), row[1])].append(row)
    master_result = _sync_tab(service, MASTER_TAB, all_rows)
    creator_result = {"updated": 0, "added": 0, "tabs": 0}
    title_counts = defaultdict(int)
    for creator, _platform in rows_by_creator: title_counts[creator.casefold()] += 1
    active_creator_tabs = set()
    for (creator, platform), rows in rows_by_creator.items():
        title = creator if title_counts[creator.casefold()] == 1 else _safe_title(f"{creator} ({platform})")
        active_creator_tabs.add(title)
        if partial and not any(str(row[0]) in wanted_ids for row in rows):
            continue
        _ensure_tab(service, tabs, title)
        updated, added = _sync_tab(service, title, rows)
        creator_result["updated"] += updated; creator_result["added"] += added; creator_result["tabs"] += 1
    # Remove obsolete creator tabs while protecting all system tabs.
    protected = {MASTER_TAB, INBOX_TAB, CONTROL_TAB, SETTINGS_TAB, "Sheet1"}
    candidates = [] if partial else [
        title for title in list(tabs)
        if title not in protected and title not in active_creator_tabs]
    stale_creator_tabs = _contentforge_tabs(service, candidates)
    if stale_creator_tabs:
        requests = [{"deleteSheet": {"sheetId": tabs[title]}} for title in stale_creator_tabs]
        service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id(), body={"requests": requests}
        ).execute()
    return {"master_updated": master_result[0], "master_added": master_result[1], **{f"creator_{k}":v for k,v in creator_result.items()}, "total": len(all_rows)}

import json
import re
import yt_dlp
from urllib.parse import urlparse
from instagram import is_instagram_url, discover_instagram, InstagramError


class DiscoveryError(Exception):
    pass


def _safe_int(value):
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _channel_name(info, parent, original_url):
    # Prefer actual channel/uploader fields; flat playlist entries often omit them.
    for source in (info, parent):
        for key in ("channel", "uploader", "creator"):
            value = source.get(key)
            if value and str(value).strip():
                return str(value).strip()
    for source in (info, parent):
        for key in ("channel_url", "uploader_url", "webpage_url"):
            value = source.get(key) or ""
            match = re.search(r"/@([^/?#]+)", str(value))
            if match:
                return match.group(1)
    match = re.search(r"/@([^/?#]+)", original_url)
    if match:
        return match.group(1)
    title = parent.get("title") or ""
    title = re.sub(r"\s*[-|]\s*(shorts|videos|live|streams)\s*$", "", str(title), flags=re.I)
    return title.strip() or "Unknown Creator"


def _normalise(info, fallback_url=None, parent=None):
    parent = parent or {}
    extractor = str(info.get("extractor_key") or info.get("extractor") or
                     parent.get("extractor_key") or parent.get("extractor") or "")
    is_youtube = ("youtube" in extractor.lower() or
                  "youtube.com" in str(fallback_url or "") or
                  "youtu.be" in str(fallback_url or ""))
    platform = "Instagram" if "instagram" in extractor.lower() else ("YouTube" if is_youtube else (extractor or "Unknown"))

    # Flat playlist entries commonly have only an ID and no webpage_url.
    entry_id = info.get("id")
    webpage_url = info.get("webpage_url") or info.get("original_url") or info.get("url")
    if is_youtube and entry_id:
        if not webpage_url or str(webpage_url) == str(entry_id):
            webpage_url = f"https://www.youtube.com/watch?v={entry_id}"
        elif not str(webpage_url).startswith(("http://", "https://")):
            webpage_url = f"https://www.youtube.com/watch?v={entry_id}"
    if not webpage_url:
        webpage_url = fallback_url
    if not webpage_url:
        return None

    creator = _channel_name(info, parent, fallback_url or "")
    if platform == "Instagram":
        creator = info.get("uploader") or info.get("owner_username") or creator

    return {
        "platform": platform,
        "creator": creator,
        "title": info.get("title") or entry_id or "Untitled",
        "source_url": webpage_url,
        "extractor_id": entry_id,
        "upload_date": info.get("upload_date"),
        "duration": _safe_int(info.get("duration")),
        "view_count": _safe_int(info.get("view_count")),
        "description": info.get("description"),
        "thumbnail": info.get("thumbnail"),
        "metadata_json": json.dumps(info, ensure_ascii=False, default=str),
    }


class _ErrorLog:
    """yt-dlp logger that keeps the last error message and drops the rest."""

    def __init__(self):
        self.last = ""

    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        text = str(msg or "").replace("ERROR: ", "", 1).strip()
        if text:
            self.last = text[:500]


def discover_url(url, max_items=50, instagram_browser_cookies=True, instagram_cookies_file=None):
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise DiscoveryError("Please enter a complete http:// or https:// URL.")
    if is_instagram_url(url):
        try:
            return discover_instagram(url, int(max_items), instagram_browser_cookies, instagram_cookies_file)
        except InstagramError as exc:
            raise DiscoveryError(str(exc)) from exc

    errors = _ErrorLog()
    options = {
        "quiet": True, "no_warnings": True, "skip_download": True,
        "extract_flat": "in_playlist", "playlistend": int(max_items),
        # Skip broken entries inside a playlist, but see the guard below for
        # a URL that cannot be read at all.
        "ignoreerrors": True, "noplaylist": False, "socket_timeout": 30,
        "logger": errors,
    }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        message = str(exc).strip() or exc.__class__.__name__
        raise DiscoveryError("Could not access this source. Details: " + message) from exc

    if not info:
        # ``ignoreerrors`` turns "this URL does not exist" into an empty
        # result; a source that yields nothing at all is a failure.
        detail = errors.last or "nothing could be read from this URL"
        raise DiscoveryError(
            "Could not access this source. It may be private, removed or mistyped. Details: " + detail
        )
    entries = info.get("entries")
    if entries is None:
        entries = [info]

    results, seen = [], set()
    for entry in entries:
        if not entry:
            continue
        item = _normalise(entry, fallback_url=url, parent=info)
        if not item:
            continue
        # Avoid accidentally cataloguing a channel/playlist URL repeatedly.
        key = item["source_url"].split("&list=")[0]
        if key in seen:
            continue
        seen.add(key)
        results.append(item)
        if len(results) >= int(max_items):
            break
    return results

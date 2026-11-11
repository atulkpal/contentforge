import re
import json
from pathlib import Path
import yt_dlp
from instagram import download_instagram

ROOT = Path(__file__).resolve().parent
DOWNLOAD_ROOT = ROOT / "downloads"

def safe_folder(value, fallback):
    value = (value or fallback).strip()
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value)
    return value.strip(" .")[:80] or fallback

def download_asset(asset, instagram_browser_cookies=True, instagram_cookies_file=None):
    platform_value = (asset.get("platform") or "").strip()
    source_url = str(asset.get("source_url") or "")
    # Repair legacy YouTube records whose flat extractor metadata was incomplete.
    if platform_value.lower() in ("", "unknown") and ("youtube.com" in source_url or "youtu.be" in source_url):
        platform_value = "YouTube"
    platform = safe_folder(platform_value, "Unknown")
    creator_value = (asset.get("creator") or "").strip()
    if not creator_value or creator_value.lower() in ("unknown", "unknown creator"):
        try:
            meta = json.loads(asset.get("metadata_json") or "{}")
        except Exception:
            meta = {}
        creator_value = meta.get("channel") or meta.get("uploader") or meta.get("creator") or "Unknown Creator"
    creator = safe_folder(creator_value, "Unknown Creator")
    if platform.lower() == "instagram":
        return download_instagram(asset, instagram_browser_cookies, instagram_cookies_file)
    target = DOWNLOAD_ROOT / platform / creator
    target.mkdir(parents=True, exist_ok=True)
    output_template = str(target / "%(title).150B [%(id)s].%(ext)s")
    options = {"quiet": False, "no_warnings": False, "noplaylist": True, "outtmpl": output_template,
        "format": "bv*+ba/b", "writethumbnail": True, "writeinfojson": True, "ignoreerrors": False,
        "retries": 3, "fragment_retries": 3, "socket_timeout": 30, "js_runtimes": {"node": {}}}
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(asset["source_url"], download=True)
        if not info:
            raise RuntimeError("yt-dlp did not return download information.")
        candidates = []
        for key in ("filepath", "_filename"):
            if info.get(key): candidates.append(Path(info[key]))
        for item in info.get("requested_downloads") or []:
            for key in ("filepath", "filename"):
                if item.get(key): candidates.append(Path(item[key]))
        try: candidates.append(Path(ydl.prepare_filename(info)))
        except Exception: pass
        for candidate in candidates:
            if not candidate.is_absolute(): candidate = ROOT / candidate
            if candidate.is_file(): return str(candidate.resolve())
        media_exts = {".mp4", ".mkv", ".webm", ".mov", ".m4v"}
        media = [p for p in target.glob("*") if p.is_file() and p.suffix.lower() in media_exts and (str(info.get("id", "")) in p.name)]
        if media: return str(max(media, key=lambda p: p.stat().st_mtime).resolve())
        raise RuntimeError("yt-dlp completed but the final media file could not be located.")

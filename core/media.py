"""Delete a post's media but keep its record (docs/idea-remove-media-keep-record.md).

Deleting frees the disk and nothing else: the catalogue row, the ``.json`` /
``.info.json`` sidecars and a small thumbnail stay, and the row's status
becomes ``Media removed``. The row still exists, so a later DISCOVER counts
the post as already catalogued and DOWNLOAD never picks it up (it only takes
``Queued``). FORCE DOWNLOAD puts it back in the queue.

Used by the app's Delete buttons and by the worker for the Sheet's DELETE
commands, so both behave the same.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import database
from downloader import DOWNLOAD_ROOT

MEDIA_REMOVED = "Media removed"
THUMB_DIR_NAME = ".thumbs"
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".webm", ".m4v", ".mkv", ".m4a", ".mp3", ".opus"}
# Files that hold a download's record rather than its media.
SIDECAR_SUFFIXES = (".json",)


# -- which files are media ---------------------------------------------------


def _inside_downloads(path: Path) -> bool:
    try:
        return DOWNLOAD_ROOT.resolve() in path.resolve().parents
    except (OSError, ValueError):
        return False


def _shortcode(asset) -> str:
    try:
        import json
        meta = json.loads(asset.get("metadata_json") or "{}")
    except (TypeError, ValueError):
        meta = {}
    return str(meta.get("post_shortcode") or meta.get("shortcode") or asset.get("extractor_id") or "").strip()


def media_files(asset) -> list[Path]:
    """The files that hold this post's media (never its sidecars).

    Instagram: every ``<shortcode>_*`` file next to the download (carousel
    slides included), minus ``.json`` sidecars. Other platforms: the
    downloaded file and same-name video/audio parts; the ``.webp`` / ``.jpg``
    thumbnail yt-dlp saves beside it is kept, like the sidecar.
    """
    raw = asset.get("file_path")
    if not raw:
        return []
    media = Path(raw)
    if not _inside_downloads(media):
        return []
    candidates = {media}
    instagram = str(asset.get("platform") or "").lower() == "instagram"
    shortcode = _shortcode(asset) if instagram else ""
    if media.parent.is_dir():
        if shortcode:
            candidates.update(media.parent.glob(f"{glob_escape(shortcode)}_*"))
        else:
            candidates.update(
                p for p in media.parent.glob(f"{glob_escape(media.stem)}.*")
                if p.suffix.lower() in VIDEO_SUFFIXES
            )
    found = []
    for path in candidates:
        name = path.name.lower()
        if name.endswith(SIDECAR_SUFFIXES):
            continue
        if not instagram and path != media and path.suffix.lower() in IMAGE_SUFFIXES:
            continue
        try:
            if path.is_file() and _inside_downloads(path):
                found.append(path)
        except OSError:
            continue
    return sorted(found)


def glob_escape(text: str) -> str:
    return re.sub(r"([\[\]*?])", r"[\1]", str(text))


def thumbnail_path(asset) -> Path:
    """Where the kept thumbnail of a media-removed post lives."""
    return DOWNLOAD_ROOT / THUMB_DIR_NAME / f"{int(asset['id'])}.jpg"


def find_ffmpeg():
    return shutil.which("ffmpeg")


def _keep_thumbnail(asset, files) -> None:
    """Save a small JPEG of the first image or video frame, if ffmpeg is installed.

    Optional: without ffmpeg the Library falls back to the post's online
    thumbnail. Never raises; a missing thumbnail must not stop a delete.
    """
    target = thumbnail_path(asset)
    if target.exists():
        return
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return
    images = [p for p in files if p.suffix.lower() in IMAGE_SUFFIXES]
    videos = [p for p in files if p.suffix.lower() in VIDEO_SUFFIXES - {".m4a", ".mp3", ".opus"}]
    source = (images or videos or [None])[0]
    if source is None:
        return
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-i", str(source), "-frames:v", "1",
             "-vf", "scale=320:-2", "-q:v", "5", str(target)],
            check=False, timeout=60,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        pass


# -- removing and restoring --------------------------------------------------


def can_remove(asset) -> bool:
    """Downloaded posts, and failed ones with some files on disk."""
    status = str(asset.get("status") or "")
    if status == "Downloaded":
        return True
    return status == "Failed" and bool(media_files(asset))


def remove_media(asset) -> dict:
    """Delete one post's media, keep its record. Returns files and bytes freed."""
    if not can_remove(asset):
        return {"removed": False, "files": 0, "bytes": 0}
    files = media_files(asset)
    _keep_thumbnail(asset, files)
    freed = count = 0
    for path in files:
        try:
            size = path.stat().st_size
            path.unlink()
        except OSError:
            continue
        freed += size
        count += 1
    database.mark_media_removed(asset["id"])
    return {"removed": True, "files": count, "bytes": freed}


def remove_media_for(assets) -> dict:
    """Remove media for many posts. Counts what was done and what was left."""
    summary = {"removed": 0, "bytes": 0, "already": 0, "not_downloaded": 0, "ids": []}
    for asset in assets:
        status = str(asset.get("status") or "")
        if status == MEDIA_REMOVED:
            summary["already"] += 1
            continue
        outcome = remove_media(asset)
        if outcome["removed"]:
            summary["removed"] += 1
            summary["bytes"] += outcome["bytes"]
            summary["ids"].append(asset["id"])
        else:
            summary["not_downloaded"] += 1
    return summary


def requeue(assets) -> list:
    """FORCE DOWNLOAD: media-removed and failed posts go back to Queued.

    Returns every post that is now waiting to download, including ones that
    were already queued.
    """
    ids = [a["id"] for a in assets if str(a.get("status") or "") in {MEDIA_REMOVED, "Failed"}]
    database.requeue_assets(ids)
    wanted = {int(a["id"]) for a in assets}
    return [
        a for a in database.get_assets()
        if int(a["id"]) in wanted and str(a.get("status") or "") == "Queued"
    ]


def human_size(size) -> str:
    size = float(size or 0)
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "bytes" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def describe_removal(summary) -> str:
    parts = [f"Media removed for {summary['removed']} post(s)",
             f"{human_size(summary['bytes'])} freed", "records kept"]
    if summary.get("already"):
        parts.append(f"{summary['already']} already removed")
    if summary.get("not_downloaded"):
        parts.append(f"{summary['not_downloaded']} not downloaded yet, left as they were")
    return " · ".join(parts)


# -- what an INBOX row covers ------------------------------------------------


_INSTAGRAM_POST = re.compile(r"instagram\.com/(?:[^/]+/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)", re.I)
_YOUTUBE_SHORT = re.compile(r"(?:youtube\.com/shorts/|youtu\.be/)([A-Za-z0-9_-]{6,})", re.I)


def single_item_id(url) -> str:
    """The post or video ID when ``url`` names one item, else ``""``."""
    url = str(url or "").strip()
    match = _INSTAGRAM_POST.search(url) or _YOUTUBE_SHORT.search(url)
    if match:
        return match.group(1)
    parsed = urlparse(url)
    if "youtube.com" in parsed.netloc.lower() and parsed.path.rstrip("/") == "/watch":
        return (parse_qs(parsed.query).get("v") or [""])[0]
    return ""


def assets_for_row(assets, url, content_ids):
    """Every catalogued post an INBOX row stands for.

    A link to one post or video is that item. A profile or channel is every
    post of that creator, not only the latest batch in the row's Content IDs,
    so DELETE on a creator's row clears all of them at once.
    """
    import instagram
    from core.acquisition import select_assets, split_content_ids
    from creator_identity import owner_of

    url = str(url or "").strip()
    item = single_item_id(url)
    if item:
        instagram_link = "instagram.com" in url.lower()
        return [
            a for a in assets
            if str(a.get("source_url") or "").strip() == url
            or (str(a.get("extractor_id") or "").lower() == item.lower() if instagram_link
                else str(a.get("extractor_id") or "") == item)
        ]
    on_instagram = "instagram.com" in url.lower()
    username = instagram.profile_username(url) if on_instagram and instagram.is_profile_url(url) else ""
    if username:
        return [
            a for a in assets
            if str(a.get("platform") or "").lower() == "instagram"
            and str(owner_of(a) or "").casefold() == username.casefold()
        ]
    listed = select_assets(assets, split_content_ids(content_ids))
    creators = {(a.get("platform"), owner_of(a)) for a in listed}
    return [a for a in assets if (a.get("platform"), owner_of(a)) in creators]

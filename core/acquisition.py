"""Discovery, import and download orchestration (contract §6–§7).

Moved out of ``app.py`` unchanged so the worker can run it with the UI closed.
The UI keeps its progress rendering and simply calls these functions.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path

from creator_identity import coauthor_names, should_reown
from database import (
    add_asset,
    get_assets,
    update_asset_identity,
    update_asset_metadata,
    update_asset_status,
)
from discovery import discover_url
from downloader import DOWNLOAD_ROOT, download_asset
# The sheet's Content ID is the identity the inbox writes into `Content IDs`.
# Importing it keeps selection in the worker identical to selection in the UI.
from sheets_sync import _content_id, _metadata

REEL_URL = re.compile(r"/reel/[^/?#]+")


def discover_source(url, limit=500):
    """Discover one URL without browser cookies, exactly as the inbox does."""
    return discover_url(url, limit, False, None)


def import_items(items):
    """Insert discovered items. Returns counts and the ids they expose."""
    added = skipped = 0
    ids = []
    for entry in items:
        if add_asset(entry):
            added += 1
        else:
            skipped += 1
        value = str(entry.get("extractor_id") or entry.get("source_url") or "").strip()
        if value:
            ids.append(value)
    return {"added": added, "skipped": skipped, "ids": ids}


def select_assets(assets, content_ids):
    """Select the catalogue rows named by a row's ``Content IDs`` cell.

    Matches on extractor id, source URL or computed Content ID, which is exactly
    the rule the inbox used before it moved here.
    """
    wanted = {str(value).strip() for value in content_ids if str(value).strip()}
    if not wanted:
        return []
    selected = []
    for asset in assets:
        meta = _metadata(asset)
        candidates = {
            str(asset.get("extractor_id") or ""),
            str(asset.get("source_url") or ""),
            str(_content_id(asset, meta)),
        }
        if candidates & wanted:
            selected.append(asset)
    return selected


def split_content_ids(value):
    return [part.strip() for part in str(value or "").split(",") if part.strip()]


def merge_row_content_ids(assets, previous, found, limit=45000):
    """The Content IDs a row should carry after another DISCOVER (review #8).

    IDs from earlier discovers that are still waiting (Queued or Failed) are
    kept in front of the new ones, so discovering twice before downloading
    loses nothing. Finished ones are dropped so the cell does not grow
    forever. When nothing is waiting and nothing new was found, the previous
    value is kept, so DOWNLOAD reports "already downloaded" rather than
    "Run DISCOVER first".
    """
    previous_ids = split_content_ids(previous)
    waiting = set()
    for asset in select_assets(assets, previous_ids):
        if str(asset.get("status") or "").lower() in {"queued", "failed"}:
            waiting |= {
                str(asset.get("extractor_id") or ""),
                str(asset.get("source_url") or ""),
                str(_content_id(asset, _metadata(asset))),
            }
    merged = [value for value in previous_ids if value in waiting]
    new_ids = split_content_ids(found if isinstance(found, str) else ", ".join(found))
    for value in new_ids:
        if value not in merged:
            merged.append(value)
    if not merged:
        return ", ".join(previous_ids)[:limit]
    return ", ".join(merged)[:limit]


def repair_instagram_creator(asset, downloaded_path):
    """Use the gallery-dl sidecar to correct creator metadata and folder placement.

    A profile scan already knows who the user asked for (contract §10), so its
    owner and media are left alone; only coauthors are recorded. Legacy rows and
    single-URL grabs may still be repaired from the sidecar.
    """
    if str(asset.get("platform") or "").lower() != "instagram":
        return downloaded_path, None
    media = Path(downloaded_path)
    side_candidates = [media.with_suffix(media.suffix + ".json"), media.with_suffix(".json")]
    sidecar = next((x for x in side_candidates if x.is_file()), None)
    if not sidecar:
        return downloaded_path, None
    try:
        meta = json.loads(sidecar.read_text(encoding="utf-8"))
    except Exception:
        return downloaded_path, None
    if not should_reown(asset):
        meta.update({"username": str(asset.get("creator") or ""), "fullname": meta.get("fullname") or ""})
        update_asset_metadata(asset["id"], json.dumps(meta, ensure_ascii=False, default=str))
        return downloaded_path, None
    owner = meta.get("owner") if isinstance(meta.get("owner"), dict) else {}
    creator = str(meta.get("username") or owner.get("username") or "").strip()
    fullname = str(meta.get("fullname") or owner.get("full_name") or "").strip()
    if not creator:
        return downloaded_path, None
    safe = re.sub(r"[^A-Za-z0-9 ._'-]", "_", creator).strip(" .")[:80] or creator
    target_dir = DOWNLOAD_ROOT / "Instagram" / safe
    target_dir.mkdir(parents=True, exist_ok=True)
    target_media = target_dir / media.name
    target_side = target_dir / sidecar.name
    if media.resolve() != target_media.resolve():
        if target_media.exists():
            target_media = target_dir / f"{media.stem}_{int(datetime.now().timestamp())}{media.suffix}"
        media.replace(target_media)
    if sidecar.exists() and sidecar.resolve() != target_side.resolve():
        sidecar.replace(target_dir / (target_media.name + ".json"))
    update_asset_identity(asset["id"], platform="Instagram", creator=creator)
    return str(target_media), {"username": creator, "fullname": fullname, **meta}


def _repair_youtube_identity(asset) -> None:
    """A YouTube link stored as platform "Unknown" is corrected before download.

    Moved from the UI's old inline download loop so the worker keeps it.
    """
    source = str(asset.get("source_url") or "")
    if str(asset.get("platform") or "").lower() != "unknown":
        return
    if "youtube.com" not in source and "youtu.be" not in source:
        return
    asset["platform"] = "YouTube"
    if not asset.get("creator") or asset.get("creator") == "Unknown Creator":
        meta = _metadata(asset)
        asset["creator"] = meta.get("channel") or meta.get("uploader") or "Unknown Creator"
    update_asset_identity(asset["id"], platform="YouTube", creator=asset.get("creator"))


def download_one(asset):
    """Download one asset and record the outcome. Returns ``(path, error)``.

    The error is returned rather than raised so a batch can continue exactly as
    the UI did before. Nothing is cancelled mid-file.
    """
    _repair_youtube_identity(asset)
    update_asset_status(asset["id"], "In Progress", error=None)
    try:
        path = download_asset(asset, instagram_browser_cookies=False, instagram_cookies_file=None)
        if not path or not Path(path).is_file():
            raise RuntimeError("Downloader returned without a verifiable media file.")
        path, repaired_meta = repair_instagram_creator(asset, path)
        if repaired_meta:
            update_asset_identity(asset["id"], platform="Instagram", creator=repaired_meta["username"])
        update_asset_status(asset["id"], "Downloaded", file_path=path, error=None)
        return path, None
    except Exception as exc:
        update_asset_status(asset["id"], "Failed", error=str(exc)[:3000])
        return None, exc


def run_batch(assets, should_stop=None, on_file=None, pause=2.0):
    """Sequentially download a batch, checking ``should_stop`` between files."""
    results = []
    for index, asset in enumerate(assets, 1):
        if should_stop is not None and should_stop():
            break
        path, error = download_one(asset)
        results.append((asset, path, error))
        if on_file is not None:
            on_file(index, len(assets), asset, path, error)
        if pause and index < len(assets):
            time.sleep(pause)
    return results


def reconcile_downloaded_creators():
    """Repair legacy downloaded Instagram identities once per process.

    Returns True when a row or file moved, so the caller can mirror the change.
    Scan-owned rows are never moved; only coauthors are recorded.
    """
    repair_pending = False
    for asset in get_assets():
        if str(asset.get("platform") or "").lower() != "instagram" or str(asset.get("status") or "").lower() != "downloaded":
            continue
        raw_path = asset.get("file_path")
        if not raw_path:
            continue
        media = Path(raw_path)
        if not media.is_file():
            continue
        side_candidates = [media.with_suffix(media.suffix + ".json"), media.with_suffix(".json")]
        sidecar = next((item for item in side_candidates if item.is_file()), None)
        if not sidecar:
            continue
        try:
            meta = json.loads(sidecar.read_text(encoding="utf-8"))
            if not should_reown(asset):
                if coauthor_names(meta):
                    meta.update({"username": str(asset.get("creator") or ""), "fullname": meta.get("fullname") or ""})
                    update_asset_metadata(asset["id"], json.dumps(meta, ensure_ascii=False, default=str))
                continue
            owner = meta.get("owner") if isinstance(meta.get("owner"), dict) else {}
            username = str(meta.get("username") or owner.get("username") or "").strip()
            if not username:
                continue
            fullname = str(meta.get("fullname") or owner.get("full_name") or "").strip()
            safe = re.sub(r"[^A-Za-z0-9 ._'-]", "_", username).strip(" .")[:80] or username
            target_dir = DOWNLOAD_ROOT / "Instagram" / safe
            target_dir.mkdir(parents=True, exist_ok=True)
            target_media = target_dir / media.name
            if media.resolve() != target_media.resolve():
                if target_media.exists() and target_media.stat().st_size != media.stat().st_size:
                    target_media = target_dir / f"{media.stem}_{asset['id']}{media.suffix}"
                if not target_media.exists():
                    media.replace(target_media)
                else:
                    media = target_media
            target_side = target_media.with_suffix(target_media.suffix + ".json")
            if sidecar.resolve() != target_side.resolve() and not target_side.exists():
                sidecar.replace(target_side)
            meta.update({"username": username, "fullname": fullname or meta.get("fullname", "")})
            update_asset_metadata(asset["id"], json.dumps(meta, ensure_ascii=False), str(target_media), username)
            if asset.get("creator") != username or str(asset.get("file_path")) != str(target_media) or "Unknown Creator" in str(asset.get("file_path")):
                repair_pending = True
        except Exception as repair_error:
            print(f"ContentForge sidecar reconciliation skipped for asset {asset.get('id')}: {repair_error}")
    return repair_pending

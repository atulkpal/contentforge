import html
import json
import re
from pathlib import Path
from datetime import datetime

import pandas as pd
import streamlit as st
import time

# Streamlit page configuration must be the first Streamlit command.
st.set_page_config(
    page_title="ContentForge",
    page_icon="◈",
    layout="wide",
    initial_sidebar_state="expanded",
)

from database import (
    initialize, add_asset, get_assets, get_stats,
    get_queued_assets, get_failed_assets, update_asset_status,
    delete_asset, delete_creator_assets, delete_queued_assets, update_asset_identity, update_asset_metadata
)
from discovery import discover_url, DiscoveryError
from downloader import download_asset
from creator_identity import owner_of, should_reown, coauthor_names
from instagram_bridge import start_bridge, read_inbox, clear_inbox
from instagram import is_profile_url, request_automatic_profile_scan, get_browser_state, clear_browser_results
from sheets_sync import (sync_catalogue, CLIENT_FILE, TOKEN_FILE, SPREADSHEET_ID, get_inbox_rows, update_inbox_row, get_delete_requests, mark_delete_request, get_control, set_control_status, get_settings, _content_id, _metadata)

ROOT = Path(__file__).resolve().parent
DOWNLOAD_ROOT = ROOT / "downloads"
initialize()
bridge_ok = start_bridge()
delete_notice = st.session_state.pop("contentforge_delete_notice", None)

# ---------- Data helpers ----------
def parse_json(value):
    try:
        return json.loads(value) if value else {}
    except Exception:
        return {}


def shortcode_from_asset(asset):
    meta = parse_json(asset.get("metadata_json"))
    return str(meta.get("shortcode") or meta.get("post_shortcode") or asset.get("extractor_id") or "")


@st.cache_data(show_spinner=False, max_entries=12000)
def _cached_json_file(path_string, modified_ns, file_size):
    try:
        return json.loads(Path(path_string).read_text(encoding="utf-8"))
    except Exception:
        return {}


@st.cache_data(show_spinner=False, max_entries=5000)
def _cached_sidecar_candidates(media_path_string, creator_dir_string, shortcode, media_exists, directory_mtime_ns):
    media_path = Path(media_path_string)
    creator_dir = Path(creator_dir_string)
    candidates = []
    if media_exists:
        candidates.extend([media_path.with_suffix(media_path.suffix + ".json"), media_path.with_suffix(".json")])
    if directory_mtime_ns and shortcode and creator_dir.exists():
        candidates.extend(creator_dir.glob(f"{shortcode}*.json"))
        candidates.extend(creator_dir.glob(f"*{shortcode}*.json"))
    # Keep order while removing duplicate paths.
    return list(dict.fromkeys(str(item) for item in candidates))


def sidecar_for(asset):
    path = Path(asset.get("file_path") or "")
    shortcode = shortcode_from_asset(asset)
    creator_dir = DOWNLOAD_ROOT / (asset.get("platform") or "Unknown") / (asset.get("creator") or "Unknown Creator")
    media_exists = path.is_file()
    try:
        directory_mtime_ns = creator_dir.stat().st_mtime_ns if creator_dir.is_dir() else 0
    except OSError:
        directory_mtime_ns = 0
    candidates = _cached_sidecar_candidates(str(path), str(creator_dir), shortcode, media_exists, directory_mtime_ns)
    for candidate_string in candidates:
        candidate = Path(candidate_string)
        try:
            stat = candidate.stat()
            if candidate.is_file():
                result = _cached_json_file(str(candidate), stat.st_mtime_ns, stat.st_size)
                if result:
                    return result
        except OSError:
            continue
    return {}


def metadata_for(asset):
    meta = parse_json(asset.get("metadata_json"))
    sidecar = sidecar_for(asset)
    merged = dict(meta)
    merged.update({k: v for k, v in sidecar.items() if v not in (None, "", [], {})})
    return merged


def repair_instagram_creator(asset, downloaded_path):
    """Use gallery-dl sidecar identity to repair creator metadata and folder placement."""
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
        # The user asked for this profile. Keep the owner and the file where the
        # downloader put them; only record the coauthors the sidecar exposes.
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


# Reconcile downloaded Instagram identities once per Streamlit server process.
# Previously this filesystem walk ran on every widget interaction / rerun.
@st.cache_resource(show_spinner=False)
def reconcile_instagram_creators_once():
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
                # Scan-originated: requested creator owns the row and the folder.
                # Record coauthors, but never move the media or rewrite the owner.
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

    # Sync the repair once, not on every Streamlit rerun.
    if repair_pending and TOKEN_FILE.exists():
        try:
            sync_catalogue(get_assets())
        except Exception as sync_error:
            print(f"ContentForge creator repair Sheets sync pending: {sync_error}")
    return repair_pending

_creator_repair_pending = reconcile_instagram_creators_once()


def fmt_duration(value):
    try:
        seconds = int(float(value))
        return f"{seconds // 60}:{seconds % 60:02d}" if seconds >= 60 else f"0:{seconds:02d}"
    except Exception:
        return "—"


def fmt_date(value):
    if not value:
        return "Date unavailable"
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value).strftime("%d %b %Y")
        raw = str(value).replace("-", "")
        if len(raw) >= 8 and raw[:8].isdigit():
            return datetime.strptime(raw[:8], "%Y%m%d").strftime("%d %b %Y")
        return str(value)[:16]
    except Exception:
        return str(value)[:16]


@st.cache_data(show_spinner=False, max_entries=5000)
def _cached_thumbnail_candidates(media_path_string, creator_dir_string, shortcode, media_exists, directory_mtime_ns):
    path = Path(media_path_string)
    creator_dir = Path(creator_dir_string)
    candidates = []
    if media_exists:
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            candidates.extend([path.with_suffix(ext), path.parent / f"{path.stem}{ext}"])
    if directory_mtime_ns and shortcode and creator_dir.exists():
        for ext in ("jpg", "jpeg", "png", "webp"):
            candidates.extend(creator_dir.glob(f"{shortcode}*.{ext}"))
    return list(dict.fromkeys(str(item) for item in candidates))


def local_thumbnail(asset, meta):
    path = Path(asset.get("file_path") or "")
    shortcode = shortcode_from_asset(asset)
    creator_dir = DOWNLOAD_ROOT / (asset.get("platform") or "Unknown") / (asset.get("creator") or "Unknown Creator")
    try:
        directory_mtime_ns = creator_dir.stat().st_mtime_ns if creator_dir.is_dir() else 0
    except OSError:
        directory_mtime_ns = 0
    candidates = _cached_thumbnail_candidates(str(path), str(creator_dir), shortcode, path.is_file(), directory_mtime_ns)
    for item_string in candidates:
        if Path(item_string).is_file():
            return item_string
    return meta.get("display_url") or asset.get("thumbnail")


def instagram_card_summary(asset, meta):
    """Cheap card label; detailed child-media inspection is deferred until opened."""
    source = str(asset.get("source_url") or meta.get("post_url") or "").lower()
    path = Path(asset.get("file_path") or "")
    is_reel = bool(re.search(r"/reel/[^/?#]+", source))
    try:
        expected = max(1, int(meta.get("count") or 1))
    except (TypeError, ValueError):
        expected = 1
    if is_reel:
        return "Reel", 1
    if expected > 1 or bool(re.search(r"/p/[^/?#]+", source)) and expected > 1:
        return "Carousel", expected
    if path.suffix.lower() in {".mp4", ".mov", ".webm", ".m4v"} or meta.get("video_url"):
        return "Video", 1
    return "Image", 1


def instagram_media_bundle(asset):
    """Find downloaded files and sidecars belonging to one Instagram post."""
    path = Path(asset.get("file_path") or "")
    if str(asset.get("platform") or "").lower() != "instagram":
        media = [path] if path.is_file() else []
        video = path.suffix.lower() in {".mp4", ".mov", ".webm", ".m4v"}
        return {"kind": "Video" if video else "Image", "media": media, "expected": len(media)}
    meta = metadata_for(asset)
    shortcode = str(meta.get("post_shortcode") or shortcode_from_asset(asset) or "").strip()
    media, sidecars, child_meta = [], [], []
    if path.parent.exists() and shortcode:
        for candidate in path.parent.glob(f"{shortcode}_*"):
            if not candidate.is_file():
                continue
            if candidate.name.lower().endswith(".json"):
                sidecars.append(candidate)
                try:
                    child_meta.append(json.loads(candidate.read_text(encoding="utf-8")))
                except Exception:
                    pass
            elif candidate.suffix.lower() in {".mp4", ".mov", ".webm", ".m4v", ".jpg", ".jpeg", ".png", ".webp"}:
                media.append(candidate)
    if path.is_file() and path not in media:
        media.append(path)
    combined = [meta] + child_meta
    counts = []
    for item in combined:
        try: counts.append(int(item.get("count") or 0))
        except (TypeError, ValueError): pass
    extensions = {p.suffix.lower() for p in media}
    has_video = bool(extensions & {".mp4", ".mov", ".webm", ".m4v"}) or any(x.get("video_url") for x in combined)
    has_image = bool(extensions & {".jpg", ".jpeg", ".png", ".webp"}) or any(x.get("extension") in {"jpg", "jpeg", "png", "webp"} for x in combined)
    source = str(asset.get("source_url") or meta.get("post_url") or "").lower()

    # gallery-dl's metadata `count` is not a reliable carousel discriminator:
    # some Reel sidecars can expose a count > 1. The source URL is authoritative.
    is_reel_url = bool(re.search(r"/reel/[^/?#]+", source))
    is_post_url = bool(re.search(r"/p/[^/?#]+", source))
    metadata_count = max(counts + [1])
    if is_reel_url:
        expected = 1
        kind = "Reel"
    else:
        # A /p/ post with count > 1 is a carousel. Multiple downloaded files
        # are also sufficient evidence when the original URL is unavailable.
        is_carousel = (is_post_url and metadata_count > 1) or len(media) > 1
        expected = max(metadata_count if is_carousel else 1, len(media), 1)
        if is_carousel:
            kind = "Mixed Carousel" if has_video and has_image else "Carousel"
        elif has_video:
            kind = "Video"
        else:
            kind = "Image"
    media.sort(key=lambda p: p.name.lower())
    return {"kind": kind, "media": media, "expected": expected, "sidecars": sidecars}


def remove_local_asset_files(asset):
    """Delete all downloaded files for a post, safely constrained to downloads/."""
    raw = asset.get("file_path")
    if not raw: return
    try:
        media = Path(raw).resolve()
        base = DOWNLOAD_ROOT.resolve()
        if base not in media.parents: return
        candidates = {media, media.with_suffix(media.suffix + ".json"), media.with_suffix(".info.json")}
        if str(asset.get("platform") or "").lower() == "instagram":
            meta = metadata_for(asset)
            shortcode = str(meta.get("post_shortcode") or shortcode_from_asset(asset) or "").strip()
            if shortcode:
                candidates.update(p for p in media.parent.glob(f"{shortcode}_*") if p.is_file())
        for candidate in candidates:
            try:
                resolved = candidate.resolve()
                if base in resolved.parents and resolved.is_file(): resolved.unlink()
            except (OSError, ValueError): pass
    except (OSError, ValueError): pass


def clean_text(value, limit=100):
    return html.escape(re.sub(r"\s+", " ", str(value or "")).strip()[:limit])

def sync_sheets_if_connected():
    """Best-effort outbound sync after local catalogue mutations."""
    if not TOKEN_FILE.exists():
        return
    try:
        sync_catalogue(get_assets())
    except Exception as exc:
        st.warning(f"Local change saved, but Google Sheets sync is pending: {exc}")


@st.fragment(run_every="30s")
def poll_google_inbox():
    """Poll Sheets commands while the ContentForge Streamlit session is open.

    Downloads are cooperative: PAUSE/STOP/CANCEL are checked between files.
    An active yt-dlp/gallery-dl call is allowed to finish safely.
    """
    if not TOKEN_FILE.exists():
        return
    try:
        settings = get_settings()
        control = get_control()
        global_command = str(control.get("Global Command", "RUN")).strip().upper() or "RUN"
        if global_command not in {"RUN", "PAUSE", "STOP"}:
            global_command = "RUN"
        if global_command in {"PAUSE", "STOP"}:
            set_control_status("PAUSED" if global_command == "PAUSE" else "STOPPED", "No new downloads will start; active file is allowed to finish.")
        inbox = get_inbox_rows()
        # Complete asynchronous profile scans requested from the remote Sheet.
        browser_state = get_browser_state()
        for pending in inbox:
            if str(pending.get("Status", "")).upper() == "DISCOVERING" and is_profile_url(str(pending.get("Source URL", ""))):
                if browser_state.get("status") == "scanned":
                    found = browser_state.get("result") or []
                    added = skipped = 0
                    ids = []
                    for entry in found:
                        if add_asset(entry): added += 1
                        else: skipped += 1
                        ids.append(str(entry.get("extractor_id") or entry.get("source_url") or ""))
                    update_inbox_row(pending["row"], "IMPORTED" if found else "FAILED",
                                     f"Profile scan complete: {len(found)} links · {added} new · {skipped} duplicates" if found else browser_state.get("message", "No accessible media links found."),
                                     ", ".join(ids)[:45000], command="")
                    sync_sheets_if_connected()
                    # Acknowledge the result so the dedicated worker can close
                    # this profile tab/window without losing the scan payload.
                    clear_browser_results()
                    browser_state = {"status":"ready"}
                elif browser_state.get("status") in {"error", "login_required"} or (
                    browser_state.get("status") == "ready" and str(browser_state.get("message","")).startswith("No media links found")
                ):
                    update_inbox_row(pending["row"], "FAILED", browser_state.get("message","Instagram browser scan failed.")[:500], pending.get("Content IDs",""), command="")
                    browser_state = {"status":"ready"}
        for item in inbox:
            command = str(item.get("Command", "")).strip().upper()
            url = str(item.get("Source URL", "")).strip()
            content_ids_text = str(item.get("Content IDs", ""))

            if command == "DISCOVER":
                if not url:
                    update_inbox_row(item["row"], "FAILED", "Source URL is empty", content_ids_text, command="")
                    continue
                update_inbox_row(item["row"], "DISCOVERING", "Discovering source…", content_ids_text, command="")
                try:
                    if is_profile_url(url) and "instagram.com" in url.lower():
                        browser_state = request_automatic_profile_scan(url, limit=50)
                        update_inbox_row(item["row"], "DISCOVERING",
                                         browser_state.get("message", "Automatic Instagram profile collection started on this PC."),
                                         content_ids_text, command="")
                        continue
                    found = discover_url(url, 500, False, None)
                    content_ids = [str(e.get("extractor_id") or e.get("source_url") or "") for e in found]
                    added = skipped = 0
                    for entry in found:
                        if add_asset(entry): added += 1
                        else: skipped += 1
                    update_inbox_row(item["row"], "IMPORTED", f"Discovered {len(found)} · {added} new · {skipped} already catalogued", ", ".join(x for x in content_ids if x)[:45000], command="")
                    sync_sheets_if_connected()
                except Exception as exc:
                    update_inbox_row(item["row"], "FAILED", str(exc)[:500], content_ids_text, command="")
                continue

            if command == "CANCEL":
                update_inbox_row(item["row"], "CANCELLED", "Source cancelled. Completed files are retained; unfinished items remain queued.", content_ids_text, command="")
                continue
            if command == "RETRY":
                command = "DOWNLOAD"
                content_ids_text = content_ids_text
            if command != "DOWNLOAD":
                continue
            if global_command != "RUN":
                update_inbox_row(item["row"], "PAUSED" if global_command == "PAUSE" else "STOPPED", "Global control is " + global_command + ". Set CONTROL to RUN to continue.", content_ids_text, command="DOWNLOAD")
                continue
            if not url:
                update_inbox_row(item["row"], "FAILED", "Source URL is empty", content_ids_text, command="")
                continue
            try:
                raw_ids = [x.strip() for x in content_ids_text.split(",") if x.strip()]
                assets = get_assets()
                selected = []
                for asset in assets:
                    meta = _metadata(asset)
                    candidates = {str(asset.get("extractor_id") or ""), str(asset.get("source_url") or ""), str(_content_id(asset, meta))}
                    if candidates.intersection(raw_ids): selected.append(asset)
                if not selected:
                    found = discover_url(url, 500, False, None)
                    for entry in found: add_asset(entry)
                    assets = get_assets()
                    wanted = {str(e.get("extractor_id") or e.get("source_url") or "") for e in found}
                    selected = [a for a in assets if str(a.get("extractor_id") or a.get("source_url") or "") in wanted]
                    raw_ids = [str(e.get("extractor_id") or e.get("source_url") or "") for e in found]
                    content_ids_text = ", ".join(raw_ids)[:45000]
                # RETRY requeues failed items; normal DOWNLOAD preserves completed items.
                if str(item.get("Command", "")).strip().upper() == "RETRY":
                    for asset in selected:
                        if str(asset.get("status", "")).lower() == "failed":
                            update_asset_status(asset["id"], "Queued", error=None)
                    selected = get_assets()
                    selected_ids = {a["id"] for a in selected if str(a.get("extractor_id") or a.get("source_url") or "") in set(raw_ids)}
                    selected = [a for a in selected if a["id"] in selected_ids]
                remaining = [a for a in selected if str(a.get("status") or "").lower() == "queued"]
                if not remaining:
                    update_inbox_row(item["row"], "DOWNLOADED", f"All {len(selected)} item(s) already downloaded", content_ids_text, command="")
                    continue
                batch = remaining[:settings["batch_size"]]
                update_inbox_row(item["row"], "DOWNLOADING", f"Processing batch of {len(batch)} · configured batch size {settings['batch_size']}", content_ids_text, command="DOWNLOAD")
                # Visible progress is rendered inside this Streamlit fragment, so
                # remote Sheet-triggered downloads are visible in the same app UI.
                download_progress = st.progress(0, text=f"Preparing remote batch · 0/{len(batch)}")
                download_status = st.empty()
                completed_in_batch = 0
                for asset_index, asset in enumerate(batch, 1):
                    display_name = str(asset.get("title") or asset.get("extractor_id") or f"Asset {asset.get('id')}")
                    download_status.info(f"Remote download {asset_index}/{len(batch)} · {display_name} · preparing")
                    download_progress.progress((asset_index - 1) / len(batch),
                                               text=f"Starting {asset_index}/{len(batch)}")
                    # Re-read row and global control before each file. Never kill a downloader mid-write.
                    live_row = next((r for r in get_inbox_rows() if r["row"] == item["row"]), None)
                    if live_row and str(live_row.get("Command", "")).strip().upper() == "CANCEL":
                        update_inbox_row(item["row"], "CANCELLED", "Cancelled between files; completed downloads are retained and remaining items stay queued.", content_ids_text, command="")
                        break
                    live_control = str(get_control().get("Global Command", "RUN")).strip().upper()
                    if live_control != "RUN":
                        set_control_status("PAUSED" if live_control == "PAUSE" else "STOPPED", "Stopped between files; remaining work is preserved.")
                        update_inbox_row(item["row"], "PAUSED" if live_control == "PAUSE" else "STOPPED", "Stopped between files; remaining items remain queued.", content_ids_text, command="DOWNLOAD")
                        break
                    update_asset_status(asset["id"], "In Progress", error=None)
                    download_status.info(f"Remote download {asset_index}/{len(batch)} · {display_name} · downloading")
                    try:
                        path = download_asset(asset, instagram_browser_cookies=False, instagram_cookies_file=None)
                        if not path or not Path(path).is_file():
                            raise RuntimeError("Downloader returned without a verifiable media file.")
                        path, repaired_meta = repair_instagram_creator(asset, path)
                        if repaired_meta:
                            # Preserve enriched sidecar metadata in SQLite for future syncs.
                            update_asset_identity(asset["id"], platform="Instagram", creator=repaired_meta["username"])
                        update_asset_status(asset["id"], "Downloaded", file_path=path, error=None)
                    except Exception as exc:
                        update_asset_status(asset["id"], "Failed", error=str(exc)[:3000])
                        download_status.warning(f"Remote download {asset_index}/{len(batch)} · {display_name} · failed: {str(exc)[:220]}")
                    completed_in_batch += 1
                    download_progress.progress(completed_in_batch / len(batch),
                                               text=f"Processed {completed_in_batch}/{len(batch)} remote downloads")
                    # Polite pacing: avoid hammering Instagram/YouTube and reduce
                    # transient TLS resets during subsequent Sheet synchronization.
                    if completed_in_batch < len(batch):
                        time.sleep(2.0)
                download_status.success(f"Remote batch finished · {completed_in_batch}/{len(batch)} files processed")
                refreshed = get_assets(); selected_ids = {a["id"] for a in selected}
                refreshed_selected = [a for a in refreshed if a["id"] in selected_ids]
                downloaded = sum(1 for a in refreshed_selected if str(a.get("status", "")).lower() == "downloaded")
                failed = sum(1 for a in refreshed_selected if str(a.get("status", "")).lower() == "failed")
                pending = sum(1 for a in refreshed_selected if str(a.get("status", "")).lower() == "queued")
                if pending:
                    new_status = "DOWNLOADING" if global_command == "RUN" else "PAUSED"
                    result = f"Downloaded {downloaded}/{len(selected)} · {pending} remaining · {failed} failed"
                    next_command = "DOWNLOAD"
                elif failed:
                    new_status, result, next_command = "FAILED", f"Downloaded {downloaded}/{len(selected)} · {failed} failed", ""
                else:
                    new_status, result, next_command = "DOWNLOADED", f"Downloaded {downloaded}/{len(selected)} successfully", ""
                update_inbox_row(item["row"], new_status, result, content_ids_text, command=next_command)
                sync_sheets_if_connected()
            except Exception as exc:
                update_inbox_row(item["row"], "FAILED", str(exc)[:500], content_ids_text, command="")
    except Exception as exc:
        st.caption(f"Google Sheets command poll: {exc}")

poll_google_inbox()


# ---------- Visual system ----------
def inject_css():
    st.markdown(r"""
    <style>
    :root {
      --paper:#F4F0E6; --paper2:#FFFCF4; --ink:#191919; --muted:#6D6A62;
      --blue:#3155D9; --blue-dark:#203CA8; --lime:#D9F34A; --coral:#EF684B;
      --line:#252525; --soft-line:#D8D1C2; --white:#FFFDF7;
    }
    html, body, [class*="css"] { font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
    .stApp { background:var(--paper); color:var(--ink); }
    [data-testid="stHeader"] { background:rgba(244,240,230,.94); }
    [data-testid="stSidebar"] { background:var(--blue); border-right:3px solid var(--ink); }
    [data-testid="stSidebar"] * { color:#fffdf7; }
    [data-testid="stSidebar"] [data-testid="stRadio"] label { padding:9px 12px; border:1px solid rgba(255,255,255,.22); border-radius:9px; margin:3px 0; font-weight:700; }
    [data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked) { background:var(--lime); color:var(--ink)!important; border:2px solid var(--ink); box-shadow:3px 3px 0 var(--ink); }
    [data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked) * { color:var(--ink)!important; }
    [data-testid="stSidebar"] hr { border-color:rgba(255,255,255,.3); }
    .block-container { max-width:1540px; padding-top:1.6rem; padding-bottom:3.5rem; }
    h1,h2,h3 { color:var(--ink)!important; letter-spacing:-.055em!important; font-weight:850!important; }
    h1 { font-size:clamp(2.4rem,4vw,4.2rem)!important; line-height:.98!important; }
    h2 { font-size:1.8rem!important; }
    h3 { font-size:1.25rem!important; }
    p, label, .stMarkdown, [data-testid="stCaptionContainer"] { color:var(--ink); }
    .brand-lockup { font-size:1.45rem; font-weight:950; letter-spacing:-.07em; line-height:1; }
    .brand-mark { display:inline-grid; place-items:center; width:31px; height:31px; background:var(--lime); color:var(--ink); border:2px solid var(--ink); border-radius:8px; margin-right:7px; font-size:1.1rem; }
    .side-kicker { color:#DCE4FF; font-size:.65rem; font-weight:800; letter-spacing:.18em; text-transform:uppercase; margin:12px 0 8px; }
    .eyebrow { display:inline-block; font-size:.68rem; font-weight:900; letter-spacing:.17em; text-transform:uppercase; color:var(--blue); margin-bottom:9px; }
    .hero { position:relative; overflow:hidden; background:var(--blue); color:white; border:3px solid var(--ink); border-radius:4px; padding:30px 32px; box-shadow:8px 8px 0 var(--ink); margin:3px 8px 28px 0; }
    .hero:after { content:"◈"; position:absolute; right:24px; top:-43px; color:var(--lime); font-size:12rem; line-height:1; transform:rotate(12deg); opacity:.95; }
    .hero .eyebrow { color:var(--lime); }
    .hero-title { position:relative; z-index:1; font-size:clamp(2.1rem,4vw,3.7rem); line-height:.98; letter-spacing:-.07em; font-weight:950; max-width:760px; color:white; }
    .hero-sub { position:relative; z-index:1; margin-top:13px; color:#E5E9FF; max-width:650px; font-size:.98rem; }
    .section-kicker { font-size:.68rem; letter-spacing:.15em; text-transform:uppercase; font-weight:900; color:var(--muted); }
    .metric-card { background:var(--paper2); border:2px solid var(--ink); padding:16px 17px; min-height:116px; box-shadow:4px 4px 0 var(--ink); }
    .metric-label { font-size:.68rem; letter-spacing:.12em; text-transform:uppercase; font-weight:900; color:var(--muted); }
    .metric-value { font-size:2.35rem; font-weight:950; letter-spacing:-.07em; line-height:1.1; margin-top:8px; }
    .metric-card.lime { background:var(--lime); }
    .metric-card.blue { background:#DCE4FF; }
    .metric-card.coral { background:#FFE0D7; }
    .metric-card.ink { background:#242424; color:white; }
    .metric-card.ink .metric-label,.metric-card.ink .metric-value { color:white; }
    .panel { background:var(--paper2); border:2px solid var(--ink); padding:18px; box-shadow:4px 4px 0 var(--ink); }
    .panel-blue { background:#DCE4FF; }
    .panel-lime { background:var(--lime); }
    .asset-card { background:var(--paper2); border:2px solid var(--ink); padding:10px; height:100%; box-shadow:3px 3px 0 var(--ink); }
    .asset-title { font-size:.91rem; font-weight:850; line-height:1.25; margin:.55rem 0 .25rem; color:var(--ink); overflow-wrap:anywhere; }
    .asset-meta { font-size:.73rem; line-height:1.45; color:var(--muted); }
    .pill { display:inline-block; padding:3px 8px; border:1.5px solid var(--ink); border-radius:3px; font-size:.64rem; font-weight:900; text-transform:uppercase; margin:5px 4px 0 0; background:#E9E5DA; color:var(--ink); }
    .pill-ok { background:var(--lime); }
    .pill-warn { background:#FFE4A8; }
    .pill-bad { background:#FFD0C5; }
    .stButton>button, .stDownloadButton>button { border:2px solid var(--ink)!important; border-radius:4px!important; font-weight:850!important; box-shadow:3px 3px 0 var(--ink); transition:transform .12s ease,box-shadow .12s ease; min-height:2.65rem; }
    .stButton>button:hover, .stDownloadButton>button:hover { transform:translate(2px,2px); box-shadow:1px 1px 0 var(--ink); border-color:var(--ink)!important; }
    .stButton>button[kind="primary"] { background:var(--lime)!important; color:var(--ink)!important; }
    .stButton>button[kind="secondary"] { background:var(--paper2)!important; color:var(--ink)!important; }
    div[data-baseweb="input"]>div, div[data-baseweb="select"]>div, .stTextArea textarea { background:var(--paper2)!important; border:1.5px solid var(--ink)!important; border-radius:3px!important; color:var(--ink)!important; }
    [data-testid="stDataEditor"] { border:2px solid var(--ink); }
    [data-testid="stTabs"] button { font-weight:850!important; color:var(--ink)!important; }
    [data-testid="stTabs"] button[aria-selected="true"] { border-bottom:4px solid var(--blue)!important; }
    [data-testid="stExpander"] { border:1.5px solid var(--ink)!important; border-radius:3px!important; background:var(--paper2)!important; }
    [data-testid="stAlert"] { border:1.5px solid var(--ink); border-radius:3px; }
    [data-testid="stProgressBar"] > div > div { background:var(--blue)!important; }
    [data-testid="stMetric"] { background:var(--paper2); border:2px solid var(--ink); padding:12px; box-shadow:3px 3px 0 var(--ink); }
    [data-testid="stMetricValue"] { font-weight:950; letter-spacing:-.06em; }
    .tiny-note { color:var(--muted); font-size:.75rem; }
    .stCheckbox label { font-weight:650; }
    /* DARK PAPER: charcoal stock, cobalt ink, acid-lime signal */
    :root {
      --paper:#11141B; --paper2:#1C212B; --ink:#F3F0E8; --muted:#A7A9B2;
      --blue:#3155D9; --blue-dark:#203CA8; --lime:#D9F34A; --coral:#FF8066;
      --line:#080A0F; --soft-line:#343B49; --white:#F3F0E8;
    }
    .stApp { background:var(--paper)!important; color:var(--ink)!important; }
    [data-testid="stHeader"] { background:rgba(17,20,27,.96)!important; }
    [data-testid="stSidebar"] { background:#202B55!important; border-right:3px solid #080A0F!important; }
    h1,h2,h3,p,label,.stMarkdown,[data-testid="stCaptionContainer"],.stText,
    [data-testid="stMarkdownContainer"] { color:var(--ink); }
    .brand-mark { border-color:#080A0F; }
    .hero { border-color:#080A0F; box-shadow:8px 8px 0 #080A0F; }
    .metric-card,.panel,.asset-card,[data-testid="stMetric"] { background:var(--paper2)!important; color:var(--ink)!important; border-color:#080A0F!important; box-shadow:4px 4px 0 #080A0F!important; }
    .metric-card.lime,.panel-lime { background:#D9F34A!important; color:#171A20!important; }
    .metric-card.lime *, .panel-lime * { color:#171A20!important; }
    .metric-card.blue,.panel-blue { background:#26345F!important; color:#F3F0E8!important; }
    .metric-card.coral { background:#482B2A!important; color:#FFF0E9!important; }
    .metric-card.ink { background:#090B10!important; }
    .asset-title { color:#F3F0E8!important; }
    .asset-meta,.metric-label,.section-kicker,.tiny-note { color:#A7A9B2!important; }
    .pill { border-color:#586071; background:#303746; color:#F3F0E8; }
    .pill-ok { background:#D9F34A; color:#171A20; border-color:#171A20; }
    .pill-warn { background:#604A24; color:#FFE4A8; }
    .pill-bad { background:#5B302D; color:#FFD0C5; }
    .stButton>button[kind="secondary"],.stDownloadButton>button { background:#252B37!important; color:#F3F0E8!important; }
    div[data-baseweb="input"]>div, div[data-baseweb="select"]>div, .stTextArea textarea,
    [data-baseweb="popover"], [data-baseweb="menu"] { background:#202632!important; border-color:#586071!important; color:#F3F0E8!important; }
    input,textarea,[data-baseweb="select"] * { color:#F3F0E8!important; }
    [data-testid="stDataEditor"], [data-testid="stExpander"] { background:#1C212B!important; border-color:#586071!important; color:#F3F0E8!important; }
    [data-testid="stTabs"] button { color:#D6D8DF!important; }
    [data-testid="stTabs"] button[aria-selected="true"] { border-bottom-color:var(--lime)!important; color:var(--lime)!important; }
    [data-testid="stAlert"] { background:#202632!important; border-color:#586071!important; color:#F3F0E8!important; }
    [data-testid="stMetricLabel"],[data-testid="stMetricValue"] { color:#F3F0E8!important; }
    [data-testid="stProgressBar"] > div { background:#343B49!important; }
    [data-testid="stCheckbox"] label, [data-testid="stRadio"] label { color:#F3F0E8!important; }
    [data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked) { color:#171A20!important; }
    a { color:#AFC0FF!important; }
    @media (max-width: 800px) { .hero { padding:22px; } .hero:after { right:-12px; opacity:.35; } .block-container { padding-left:1rem; padding-right:1rem; } }

    /* CONTRAST HOTFIX: dark ink on every acid-lime surface */
    .panel-lime, .panel-lime *,
    .metric-card.lime, .metric-card.lime * {
        color:#171A20 !important;
    }
    .panel-lime .section-kicker, .panel-lime h1, .panel-lime h2,
    .panel-lime h3, .panel-lime p, .panel-lime strong,
    .metric-card.lime .metric-label, .metric-card.lime .metric-value {
        color:#171A20 !important;
    }
    .stButton > button[kind="primary"],
    .stButton > button[kind="primary"] *,
    .stDownloadButton > button[kind="primary"],
    .stDownloadButton > button[kind="primary"] * {
        color:#171A20 !important;
    }
    [data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked),
    [data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked) * {
        color:#171A20 !important;
    }
    .pill-ok, .pill-ok * { color:#171A20 !important; }
    </style>
    """, unsafe_allow_html=True)


inject_css()
if delete_notice:
    st.success(delete_notice)

# ---------- Sidebar navigation ----------
nav_items = ["Overview", "Library", "Downloads", "Add content", "Settings"]
if "nav_target" in st.session_state:
    st.session_state["active_page"] = st.session_state.pop("nav_target")
if st.session_state.get("active_page") not in nav_items:
    st.session_state["active_page"] = "Overview"

with st.sidebar:
    st.markdown('<div class="brand-lockup"><span class="brand-mark">◈</span>CONTENT<br>FORGE</div>', unsafe_allow_html=True)
    st.markdown('<div class="side-kicker">THE CREATIVE CONTROL ROOM</div>', unsafe_allow_html=True)
    page = st.radio("Workspace", nav_items, key="active_page", label_visibility="collapsed")
    st.divider()
    stats = get_stats()
    st.markdown(f"**{stats['total']}** assets collected")
    st.caption("LOCAL-FIRST WORKSPACE")
    st.caption("● Windows · SQLite · Private")


def page_header(kicker, title, subtitle=None):
    st.markdown(f'<div class="eyebrow">{kicker}</div>', unsafe_allow_html=True)
    st.title(title)
    if subtitle:
        st.caption(subtitle)


def metric_card(label, value, style=""):
    st.markdown(
        f'<div class="metric-card {style}"><div class="metric-label">{label}</div><div class="metric-value">{value}</div></div>',
        unsafe_allow_html=True,
    )


# ---------- Overview ----------
if page == "Overview":
    st.markdown("""
    <div class="hero">
      <div class="eyebrow">YOUR CONTENT. YOUR RULES.</div>
      <div class="hero-title">Collect boldly.<br>Organise beautifully.</div>
      <div class="hero-sub">A local-first command centre for discovering, acquiring and organising video content from Instagram and YouTube.</div>
    </div>
    """, unsafe_allow_html=True)
    stats = get_stats()
    cols = st.columns(4)
    metrics = [
        ("LIBRARY ASSETS", stats["total"], ""),
        ("DOWNLOADED", stats["downloaded"], "lime"),
        ("IN THE QUEUE", stats["queued"], "blue"),
        ("NEEDS ATTENTION", stats["failed"], "coral"),
    ]
    for col, (label, value, style) in zip(cols, metrics, strict=True):
        with col:
            metric_card(label, value, style)
    st.write("")
    left, right = st.columns([1.35, .85], gap="large")
    with left:
        page_header("FRESH OFF THE PRESS", "Recently collected")
        recent = get_assets()[:7]
        if not recent:
            st.markdown('<div class="panel">Your library is a blank canvas. Add your first Instagram or YouTube source to get started.</div>', unsafe_allow_html=True)
        else:
            for asset in recent[:6]:
                meta = metadata_for(asset)
                title = clean_text(meta.get("description") or asset.get("title") or "Untitled", 145)
                status = asset.get("status") or "Queued"
                st.markdown(
                    f'<div class="panel" style="padding:12px 15px;margin-bottom:10px;box-shadow:2px 2px 0 #191919;">'
                    f'<div class="section-kicker">{clean_text(asset.get("platform") or "Unknown",24)} · {clean_text(asset.get("creator") or "Unknown creator",60)}</div>'
                    f'<div style="font-weight:850;margin:5px 0;">{title}</div>'
                    f'<div class="tiny-note">{status} · {fmt_date(meta.get("post_date") or asset.get("upload_date"))}</div></div>',
                    unsafe_allow_html=True,
                )
    with right:
        st.markdown('<div class="panel panel-lime"><div class="section-kicker">MAKE SOMETHING HAPPEN</div><h3>What are we collecting today?</h3><p>Jump straight into your workflow.</p></div>', unsafe_allow_html=True)
        if st.button("＋  Collect new content", type="primary", use_container_width=True):
            st.session_state["nav_target"] = "Add content"
            st.rerun()
        if st.button("▦  Explore the library", use_container_width=True):
            st.session_state["nav_target"] = "Library"
            st.rerun()
        if st.button("↓  Process download queue", use_container_width=True):
            st.session_state["nav_target"] = "Downloads"
            st.rerun()
        st.write("")
        st.markdown('<div class="panel panel-blue"><div class="section-kicker">LIBRARY PROGRESS</div><h3>' + str(stats["downloaded"]) + ' / ' + str(stats["total"]) + ' ready</h3></div>', unsafe_allow_html=True)
        st.progress(min(1.0, stats["downloaded"] / max(1, stats["total"])))
        st.caption("Downloaded assets compared with everything catalogued.")

# ---------- Library ----------
elif page == "Library":
    page_header("THE COLLECTION", "A library with a point of view.", "Search, inspect, organise and remove the content you've collected.")
    assets = get_assets()
    if assets:
        creator_pairs = sorted({((a.get("platform") or "Unknown"), (a.get("creator") or "Unknown Creator")) for a in assets})
        with st.expander(f"CREATOR MANAGEMENT  ·  {len(creator_pairs)} creators", expanded=False):
            st.caption("Remove a creator and all of their catalogue entries and local media files.")
            for creator_platform, creator_name in creator_pairs:
                creator_rows = [a for a in assets if (a.get("platform") or "Unknown") == creator_platform and (a.get("creator") or "Unknown Creator") == creator_name]
                with st.container(border=True):
                    c1, c2, c3 = st.columns([2, 1, 1])
                    c1.markdown(f"**{creator_name}**  \\n<small>{creator_platform} · {len(creator_rows)} assets</small>", unsafe_allow_html=True)
                    confirm_key = f"confirm_delete_creator_{creator_platform}_{creator_name}"
                    confirm = c2.checkbox("Confirm", key=confirm_key)
                    if c3.button("Delete creator", key=f"delete_creator_{creator_platform}_{creator_name}", disabled=not confirm, use_container_width=True):
                        for row in creator_rows:
                            remove_local_asset_files(row)
                        deleted_rows = delete_creator_assets(creator_platform, creator_name)
                        for deleted_item in deleted_rows:
                            remove_local_asset_files(deleted_item)
                        sync_sheets_if_connected()
                        st.session_state["contentforge_delete_notice"] = f"Deleted {len(deleted_rows)} item(s) for {creator_name}."
                        st.rerun()

    if not assets:
        st.markdown('<div class="panel panel-lime"><h3>Nothing here. Yet.</h3><p>Your next favourite creator is one URL away.</p></div>', unsafe_allow_html=True)
        if st.button("＋ Add content", type="primary"):
            st.session_state["nav_target"] = "Add content"
            st.rerun()
    else:
        df = pd.DataFrame(assets)
        metas = {asset["id"]: metadata_for(asset) for asset in assets}
        owner_names = {owner_of(asset) for asset in assets}
        collaborator_names = {name for meta in metas.values() for name in coauthor_names(meta)}
        f1, f2, f3, f4 = st.columns([2, 1, 1, 1])
        with f1:
            query = st.text_input("SEARCH THE ARCHIVE", placeholder="Creator, caption, hashtag, shortcode…")
        with f2:
            platform = st.selectbox("PLATFORM", ["All"] + sorted(df["platform"].fillna("Unknown").unique().tolist()))
        with f3:
            status = st.selectbox("STATUS", ["All"] + sorted(df["status"].fillna("Unknown").unique().tolist()))
        with f4:
            creator_options = ["All"] + sorted(owner_names | collaborator_names)
            creator = st.selectbox("CREATOR", creator_options)

        filtered = []
        q = query.casefold().strip()
        for asset in assets:
            meta = metas[asset["id"]]
            coauthors = coauthor_names(meta)
            tags_value = meta.get("tags") or []
            if not isinstance(tags_value, (list, tuple)):
                tags_value = [str(tags_value)]
            haystack = " ".join(str(x or "") for x in [
                asset.get("title"), asset.get("creator"), asset.get("requested_creator"), asset.get("source_url"),
                meta.get("description"), " ".join(map(str, tags_value)), " ".join(coauthors),
                meta.get("shortcode"), meta.get("post_shortcode")
            ]).casefold()
            if q and q not in haystack:
                continue
            if platform != "All" and asset.get("platform") != platform:
                continue
            if status != "All" and asset.get("status") != status:
                continue
            if creator != "All" and creator != owner_of(asset) and creator not in coauthors:
                continue
            filtered.append((asset, meta))

        page_size = 40
        total_pages = max(1, (len(filtered) + page_size - 1) // page_size)
        if st.session_state.get("library_page", 1) > total_pages:
            st.session_state["library_page"] = 1
        st.markdown(f'<div class="section-kicker">SHOWING {len(filtered)} OF {len(assets)} ASSETS</div>', unsafe_allow_html=True)
        if filtered:
            nav_col, info_col = st.columns([1, 3])
            with nav_col:
                current_page = st.number_input("LIBRARY PAGE", min_value=1, max_value=total_pages, step=1, key="library_page")
            with info_col:
                first_item = (int(current_page) - 1) * page_size + 1
                last_item = min(int(current_page) * page_size, len(filtered))
                st.caption(f"Showing {first_item}–{last_item} of {len(filtered)} · {total_pages} page(s) · 40 posts per page")
            page_items = filtered[(int(current_page) - 1) * page_size:int(current_page) * page_size]
            cols = st.columns(4, gap="medium")
            for index, (asset, meta) in enumerate(page_items):
                with cols[index % 4]:
                    with st.container():
                        thumb = local_thumbnail(asset, meta)
                        if thumb:
                            try:
                                st.image(thumb, use_container_width=True)
                            except Exception:
                                st.markdown('<div class="asset-card" style="height:150px;display:grid;place-items:center;">PREVIEW UNAVAILABLE</div>', unsafe_allow_html=True)
                        else:
                            st.markdown('<div class="asset-card" style="height:150px;display:grid;place-items:center;background:#DCE4FF;">NO PREVIEW</div>', unsafe_allow_html=True)
                        title = clean_text(meta.get("description") or asset.get("title") or "Untitled", 95)
                        status_value = asset.get("status") or "Queued"
                        status_class = "pill-ok" if status_value == "Downloaded" else ("pill-bad" if status_value == "Failed" else "pill-warn")
                        if str(asset.get("platform") or "").lower() == "instagram":
                            media_kind, expected_count = instagram_card_summary(asset, meta)
                            count_label = f"{expected_count} expected item(s)" if expected_count > 1 else "1 media item"
                        else:
                            media_kind = "Video" if Path(asset.get("file_path") or "").suffix.lower() in {".mp4", ".mov", ".webm", ".m4v"} else "Media"
                            count_label = "Open details for local file"
                        st.markdown(
                            f'<div class="asset-title">{title}</div>'
                            f'<div class="asset-meta">{clean_text(asset.get("creator") or "Unknown creator",48)} · {fmt_date(meta.get("post_date") or asset.get("upload_date"))}</div>'
                            f'<div><span class="pill">{clean_text(asset.get("platform") or "Unknown",20)}</span><span class="pill">{clean_text(media_kind,24)}</span><span class="pill {status_class}">{status_value}</span></div>'
                            f'<div class="asset-meta">{count_label}</div>',
                            unsafe_allow_html=True,
                        )
                        tags = meta.get("tags") or []
                        if not isinstance(tags, (list, tuple)):
                            tags = [str(tags)]
                        if tags:
                            st.caption(" · ".join(str(t) for t in tags[:3]))
                        delete_confirm_key = f"card_delete_confirm_{asset['id']}"
                        card_delete_confirm = st.checkbox("Confirm delete", key=delete_confirm_key, help="Deletes this original post and all associated downloaded carousel slides and sidecars.")
                        if st.button("Delete post + all media", key=f"card_delete_button_{asset['id']}", disabled=not card_delete_confirm, use_container_width=True):
                            remove_local_asset_files(asset)
                            delete_asset(asset["id"])
                            sync_sheets_if_connected()
                            st.session_state["contentforge_delete_notice"] = f"Deleted '{asset.get('title') or 'post'}' and its associated media from the library."
                            st.rerun()

                        detail_key = f"library_details_open_{asset['id']}"
                        if st.button("HIDE DETAILS" if st.session_state.get(detail_key) else "DETAILS + SOURCE", key=f"library_details_toggle_{asset['id']}", use_container_width=True):
                            st.session_state[detail_key] = not st.session_state.get(detail_key, False)
                        if st.session_state.get(detail_key):
                            st.write(str(meta.get("description") or asset.get("title") or "No caption")[:1500])
                            st.caption(f"Shortcode: {shortcode_from_asset(asset) or '—'}")
                            st.caption(f"Duration: {fmt_duration(meta.get('audio_duration') or asset.get('duration'))} · Likes: {meta.get('likes', '—')}")
                            st.caption(f"Published: {fmt_date(meta.get('post_date') or asset.get('upload_date'))}")
                            if asset.get("source_url"):
                                st.link_button("Open source ↗", asset["source_url"], use_container_width=True)
                            # Expensive carousel child-file and sidecar inspection happens only on demand.
                            bundle = instagram_media_bundle(asset)
                            if bundle["media"]:
                                if bundle["expected"] > 1:
                                    st.caption(f"Carousel contents · {len(bundle['media'])} downloaded of {bundle['expected']} total")
                                    media_cols = st.columns(3, gap="small")
                                    for media_index, media_path in enumerate(bundle["media"]):
                                        with media_cols[media_index % 3]:
                                            if media_path.suffix.lower() in {".mp4", ".mov", ".webm", ".m4v"}:
                                                st.video(str(media_path))
                                            else:
                                                st.image(str(media_path), use_container_width=True)
                                            st.caption(media_path.name)
                                else:
                                    media_path = bundle["media"][0]
                                    if media_path.suffix.lower() in {".mp4", ".mov", ".webm", ".m4v"}:
                                        st.video(str(media_path))
                                    else:
                                        st.image(str(media_path), use_container_width=True)
                            elif str(asset.get("status") or "").lower() == "downloaded":
                                st.caption("No local media file was found for this catalogue entry.")
                            if asset.get("error"):
                                st.error(asset["error"][:1000])
        else:
            st.warning("No assets match these filters. Try broadening your search.")

# ---------- Downloads ----------
elif page == "Downloads":
    page_header("THE ACQUISITION STATION", "Queue it. Batch it. Own it.", "Downloads run locally and sequentially. Each batch finishes before you start the next.")
    queued = get_queued_assets()
    failed = get_failed_assets()
    c1, c2, c3 = st.columns(3)
    with c1: metric_card("WAITING IN QUEUE", len(queued), "blue")
    with c2: metric_card("FAILED / RETRY", len(failed), "coral")
    with c3: metric_card("BATCH SIZE", st.session_state.get("batch_size", 10), "lime")
    st.write("")
    batch_size = st.number_input("ITEMS PER BATCH", min_value=1, max_value=50, value=10, step=1, key="batch_size")
    qtab, ftab = st.tabs([f"QUEUE · {len(queued)}", f"FAILED · {len(failed)}"])
    with qtab:
        queue_widget_version = st.session_state.get("queue_widget_version", 0)
        select_all_key = f"queue_select_all_{queue_widget_version}"
        editor_key = f"queue_editor_{queue_widget_version}"
        remove_confirm_key = f"confirm_remove_queue_items_{queue_widget_version}"
        if queued:
            queue_df = pd.DataFrame([{
                "Select": False, "id": item["id"], "platform": item.get("platform"),
                "creator": item.get("creator"), "title": item.get("title"),
                "source_url": item.get("source_url")
            } for item in queued])
            select_all = st.checkbox("SELECT ALL QUEUED VIDEOS", key=select_all_key)
            if select_all:
                queue_df["Select"] = True
            edited_queue = st.data_editor(
                queue_df, hide_index=True, use_container_width=True,
                disabled=["id", "platform", "creator", "title", "source_url"],
                column_config={
                    "Select": st.column_config.CheckboxColumn("Select"),
                    "id": st.column_config.NumberColumn("ID", width="small"),
                    "source_url": st.column_config.LinkColumn("Source URL")
                }, key=editor_key
            )
            selected_ids = edited_queue.loc[edited_queue["Select"], "id"].astype(int).tolist()
            st.caption(f"{len(selected_ids)} selected · {len(queued) - len(selected_ids)} unselected · Batch cap {int(batch_size)}")
            remove_confirm = st.checkbox("I confirm I want to remove the selected items from the queue", key=remove_confirm_key, disabled=not selected_ids)
            if st.button(f"✕  Remove selected from queue ({len(selected_ids)})", disabled=not selected_ids or not remove_confirm, use_container_width=True):
                removed = delete_queued_assets(selected_ids)
                sync_sheets_if_connected()
                st.session_state["queue_widget_version"] = queue_widget_version + 1
                st.session_state["queue_notice"] = f"Removed {removed} queued item(s). Downloaded media files were not touched."
                st.rerun()
        else:
            selected_ids = []
            st.markdown('<div class="panel panel-lime"><h3>Queue is clear.</h3><p>Find something worth collecting and send it here.</p></div>', unsafe_allow_html=True)
        queue_notice = st.session_state.pop("queue_notice", None)
        if queue_notice:
            st.success(queue_notice)
    with ftab:
        if failed:
            for item in failed:
                with st.expander(f"#{item['id']} · {item.get('title') or 'Untitled'}"):
                    st.write(item.get("source_url"))
                    st.code(item.get("error") or "No error recorded.")
        else:
            st.markdown('<div class="panel panel-lime">No failed downloads. Nothing to retry.</div>', unsafe_allow_html=True)

    a, b = st.columns(2)
    with a:
        start = st.button("↓  Download selected batch", type="primary", disabled=not selected_ids, use_container_width=True)
    with b:
        retry = st.button("↻  Retry failed batch", disabled=not failed, use_container_width=True)
    if start or retry:
        if retry:
            retry_ids = st.multiselect("Select failed items to retry (empty = none)", [x["id"] for x in failed], default=[x["id"] for x in failed], format_func=lambda x: next((f"#{x} · {a.get('title') or 'Untitled'}" for a in failed if a["id"] == x), str(x)))
            items = [x for x in failed if x["id"] in retry_ids][:int(batch_size)]
        else:
            items = [x for x in queued if x["id"] in selected_ids][:int(batch_size)]
        if not items:
            st.warning("No items selected for this batch.")
        else:
            progress = st.progress(0, text="Starting batch…")
            for i, asset in enumerate(items, 1):
                if (asset.get("platform") or "").lower() == "unknown" and ("youtube.com" in (asset.get("source_url") or "") or "youtu.be" in (asset.get("source_url") or "")):
                    asset["platform"] = "YouTube"
                    if not asset.get("creator") or asset.get("creator") == "Unknown Creator":
                        asset_meta = parse_json(asset.get("metadata_json"))
                        asset["creator"] = asset_meta.get("channel") or asset_meta.get("uploader") or "Unknown Creator"
                    update_asset_identity(asset["id"], platform="YouTube", creator=asset.get("creator"))
                update_asset_status(asset["id"], "In Progress", error=None)
                try:
                    path = download_asset(asset, instagram_browser_cookies=False, instagram_cookies_file=None)
                    update_asset_status(asset["id"], "Downloaded", file_path=path, error=None)
                    st.success(f"Downloaded · {asset.get('title') or asset['id']}")
                except Exception as exc:
                    update_asset_status(asset["id"], "Failed", error=str(exc)[:3000])
                    st.error(f"Failed · {asset.get('title') or asset['id']}: {exc}")
                progress.progress(i / len(items), text=f"Processed {i}/{len(items)}")
            sync_sheets_if_connected()
            st.success(f"Batch complete: {len(items)} processed.")
            st.rerun()

# ---------- Add content ----------
elif page == "Add content":
    page_header("THE COLLECTION DESK", "Find it. Bring it in.", "Collect through your normal browser session or discover public YouTube sources.")
    left, right = st.columns([1.05, .95], gap="large")
    with left:
        st.markdown('<div class="panel panel-blue"><div class="section-kicker">01 / INSTAGRAM</div><h3>Bring your browser along.</h3><p>Use your existing Chrome login. ContentForge imports links collected by its local extension.</p></div>', unsafe_allow_html=True)
        if bridge_ok:
            st.success("Chrome bridge connected · 127.0.0.1:8765")
        else:
            st.error("Chrome bridge unavailable. Restart ContentForge and check port 8765.")
        st.markdown("**Collect in Chrome**")
        st.markdown("1. Open Instagram in your normal Chrome profile.\n2. Visit a creator profile and scroll to load posts/Reels.\n3. Click the ContentForge extension → **Collect visible Instagram links**.")
        pending = read_inbox()
        st.markdown(f'<div class="metric-card lime"><div class="metric-label">LINKS WAITING TO IMPORT</div><div class="metric-value">{len(pending)}</div></div>', unsafe_allow_html=True)
        if st.button("Import Chrome links  ↗", type="primary", disabled=not pending, use_container_width=True):
            added = skipped = 0
            for item in pending:
                if add_asset(item):
                    added += 1
                else:
                    skipped += 1
            clear_inbox()
            sync_sheets_if_connected()
            st.success(f"Imported {added} new items · {skipped} duplicates skipped.")
            st.rerun()
        with st.expander("Chrome extension setup + privacy"):
            st.markdown("1. Open `chrome://extensions`.\n2. Enable Developer mode.\n3. Choose **Load unpacked** and select the `chrome_extension` folder.\n4. Pin ContentForge Instagram Collector.")
            st.warning("Instagram session cookies are transferred to the local-only bridge and stored in data/instagram_session_cookies.txt. Treat this file like a password. Never share it.")
    with right:
        st.markdown('<div class="panel panel-lime"><div class="section-kicker">02 / YOUTUBE</div><h3>Drop a source. Build a queue.</h3><p>Paste a channel, playlist or individual video URL to catalogue accessible items.</p></div>', unsafe_allow_html=True)
        url = st.text_input("YOUTUBE SOURCE URL", placeholder="https://www.youtube.com/@creator/shorts")
        limit = st.number_input("MAXIMUM ITEMS TO CATALOGUE", 1, 500, 50, 10)
        if st.button("Discover YouTube content", type="primary", disabled=not url.strip(), use_container_width=True):
            with st.spinner("Discovering accessible content…"):
                try:
                    found = discover_url(url.strip(), int(limit), False, None)
                    added = sum(1 for item in found if add_asset(item))
                    sync_sheets_if_connected()
                    st.success(f"Discovered {len(found)} entries · {added} new items added.")
                except DiscoveryError as exc:
                    st.error(str(exc))
                except Exception as exc:
                    st.exception(exc)
        st.caption("Discovery limits apply to the current scan. Re-running a source may return already catalogued items.")

# ---------- Settings ----------
elif page == "Settings":
    page_header("UNDER THE HOOD", "Your setup. Your machine.", "ContentForge keeps its catalogue and downloaded media on this PC.")
    st.markdown('<div class="panel panel-blue"><div class="section-kicker">LOCAL STORAGE</div><h3>Where everything lives</h3></div>', unsafe_allow_html=True)
    st.code(f"Database: {ROOT / 'data' / 'contentforge.db'}\nDownloads: {DOWNLOAD_ROOT}\nLogs: {ROOT / 'logs'}")
    st.markdown('<div class="panel"><div class="section-kicker">ENGINE ROOM</div><p><b>Instagram</b> · Chrome extension collects visible links; gallery-dl handles media downloads.</p><p><b>YouTube</b> · yt-dlp discovers and downloads accessible videos.</p><p><b>Catalogue</b> · SQLite stores asset metadata, queue status and local file paths.</p></div>', unsafe_allow_html=True)
    st.markdown("### GOOGLE SHEETS · MASTER CATALOGUE")
    st.caption("SQLite remains the local source of truth. This action mirrors all catalogue records (including queued and failed items) into your shared spreadsheet; it does not move or delete media.")
    st.code(f"OAuth client JSON: {CLIENT_FILE}\nLocal token: {TOKEN_FILE}\nSpreadsheet ID: {SPREADSHEET_ID}")
    if TOKEN_FILE.exists():
        st.success("Google authorization token found on this PC.")
    else:
        st.info("Google authorization has not been completed on this PC yet.")
    if st.button("Connect Google / Sync full catalogue", type="primary", use_container_width=True):
        try:
            with st.spinner("Opening Google authorization if needed, then syncing catalogue…"):
                result = sync_catalogue(get_assets())
            st.success(f"Sync complete · {result['total']} records checked · ALL CONTENT: {result['master_added']} added, {result['master_updated']} updated · Creator tabs: {result['creator_tabs']}.")
        except Exception as exc:
            st.error(f"Google Sheets sync failed: {exc}")
    if TOKEN_FILE.exists():
        st.markdown("### SHEET → LOCAL DELETION REQUESTS")
        st.caption("In ALL CONTENT, set Sheet Action to DELETE REQUESTED. ContentForge will ask for confirmation before deleting the local record and media.")
        try:
            pending_deletes = get_delete_requests()
            if not pending_deletes:
                st.caption("No pending deletion requests.")
            for request in pending_deletes:
                match = next((a for a in get_assets() if _content_id(a, _metadata(a)) == str(request["content_id"])), None)
                if not match:
                    st.warning(f"{request['content_id']} is not present in the local catalogue.")
                    if st.button("Clear stale request", key=f"clear_sheet_delete_{request['row']}"):
                        mark_delete_request(request["row"], "NOT FOUND LOCALLY")
                        st.rerun()
                    continue
                with st.container(border=True):
                    st.write(f"**{request['title']}** · {request['creator']} · {request['content_id']}")
                    st.caption(request.get("url", ""))
                    confirm_sheet_delete = st.checkbox("I confirm deletion of this catalogue entry and its local media", key=f"confirm_sheet_delete_{request['row']}")
                    cdel, ckeep = st.columns(2)
                    if cdel.button("Confirm delete", key=f"do_sheet_delete_{request['row']}", disabled=not confirm_sheet_delete, type="primary"):
                        remove_local_asset_files(match)
                        delete_asset(match["id"])
                        mark_delete_request(request["row"], "CONFIRMED DELETED")
                        sync_sheets_if_connected()
                        st.success("Local record and media deleted; catalogue synced.")
                        st.rerun()
                    if ckeep.button("Cancel request", key=f"cancel_sheet_delete_{request['row']}"):
                        mark_delete_request(request["row"], "DELETE CANCELLED")
                        st.rerun()
        except Exception as exc:
            st.warning(f"Could not check Sheet deletion requests: {exc}")
    st.caption("First place your downloaded OAuth JSON at data/google_oauth_client.json. The authorization token stays locally in data/google_token.json. Neither file should be committed to GitHub.")
    if TOKEN_FILE.exists():
        try:
            live_settings = get_settings()
            st.markdown("### REMOTE SETTINGS · GOOGLE SHEETS")
            st.caption(f"Batch size: {live_settings['batch_size']} · Poll interval: 30 sec · Concurrent downloads: 1")
            st.caption("Edit Batch Size (1–50) in the SETTINGS tab. ContentForge validates and applies it on its next poll. Downloads remain single-threaded for reliability.")
            live_control = get_control().get("Global Command", "RUN")
            st.caption(f"Global command: {live_control}")
        except Exception as exc:
            st.warning(f"Could not read remote settings: {exc}")
    st.info("Only download and republish content you are authorised to use. Access to a public post does not automatically grant reuse rights.")
    st.caption("ContentForge · Local-first content workspace")

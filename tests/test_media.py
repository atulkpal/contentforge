"""Delete keeps the record: media goes, the post is never downloaded again.

Covers the app's Delete (core/media.py), INBOX DELETE / FORCE DOWNLOAD, and
the per-post Sheet Action column in ALL CONTENT and the creator tabs.
"""
from __future__ import annotations

import json

import pytest

import database
import sheet_tasks
import sheets_sync
import task_store
from core import acquisition, media
from test_worker_execution import Env, fake_downloads

PROFILE = "https://www.instagram.com/alice/"


@pytest.fixture
def env(tmp_path, monkeypatch):
    environment = Env(tmp_path, monkeypatch)
    root = tmp_path / "downloads"
    root.mkdir()
    monkeypatch.setattr(media, "DOWNLOAD_ROOT", root)
    monkeypatch.setattr(media, "find_ffmpeg", lambda: None)  # no ffmpeg in tests
    environment.root = root
    return environment


def reel(env, code, creator="alice", status="Downloaded", slides=1):
    """An Instagram post with media and sidecars on disk."""
    folder = env.root / "Instagram" / creator
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for n in range(1, slides + 1):
        suffix = ".mp4" if n == 1 else ".jpg"
        path = folder / f"{code}_{n}{suffix}"
        path.write_bytes(b"x" * 1000)
        (folder / f"{path.name}.json").write_text("{}", encoding="utf-8")
        files.append(path)
    assert database.add_asset({
        "platform": "Instagram", "creator": creator, "requested_creator": creator,
        "title": code, "source_url": f"https://www.instagram.com/reel/{code}/",
        "extractor_id": code, "metadata_json": json.dumps({"shortcode": code}),
    })
    asset = next(a for a in database.get_assets() if a["extractor_id"] == code)
    if status != "Queued":
        database.update_asset_status(asset["id"], status, file_path=str(files[0]))
    return next(a for a in database.get_assets() if a["id"] == asset["id"])


def by_code(code):
    return next(a for a in database.get_assets() if a["extractor_id"] == code)


# -- what Delete removes -----------------------------------------------------


def test_delete_removes_every_slide_and_keeps_the_sidecars_and_the_record(env):
    asset = reel(env, "AAA", slides=3)
    folder = env.root / "Instagram" / "alice"

    outcome = media.remove_media(asset)

    assert outcome == {"removed": True, "files": 3, "bytes": 3000}
    assert sorted(p.name for p in folder.iterdir()) == [
        "AAA_1.mp4.json", "AAA_2.jpg.json", "AAA_3.jpg.json"]
    row = by_code("AAA")
    assert row["status"] == media.MEDIA_REMOVED
    assert row["media_removed_at"]
    assert row["title"] == "AAA" and row["file_path"], "the record is untouched"


def test_delete_keeps_a_youtube_thumbnail_and_info_sidecar(env):
    folder = env.root / "YouTube" / "Chan"
    folder.mkdir(parents=True)
    video = folder / "Clip [V1].webm"
    video.write_bytes(b"v" * 500)
    (folder / "Clip [V1].webp").write_bytes(b"t")
    (folder / "Clip [V1].info.json").write_text("{}", encoding="utf-8")
    asset = env.asset("V1", status="Downloaded")
    database.update_asset_status(asset["id"], "Downloaded", file_path=str(video))

    media.remove_media(by_code("V1"))

    assert sorted(p.name for p in folder.iterdir()) == ["Clip [V1].info.json", "Clip [V1].webp"]


def test_a_post_never_downloaded_is_not_marked_removed(env):
    asset = reel(env, "NEW", status="Queued")
    assert media.remove_media(asset)["removed"] is False
    assert by_code("NEW")["status"] == "Queued"


def test_files_outside_the_downloads_folder_are_never_touched(env, tmp_path):
    outside = tmp_path / "elsewhere.mp4"
    outside.write_bytes(b"keep")
    asset = env.asset("OUT", status="Downloaded")
    database.update_asset_status(asset["id"], "Downloaded", file_path=str(outside))

    media.remove_media(by_code("OUT"))

    assert outside.exists()


# -- a removed post is never downloaded again ----------------------------------


def test_rediscovering_a_removed_post_keeps_it_removed(env):
    media.remove_media(reel(env, "AAA"))

    imported = acquisition.import_items([{
        "platform": "Instagram", "creator": "alice", "title": "AAA",
        "source_url": "https://www.instagram.com/p/AAA/", "extractor_id": "AAA",
    }])

    assert imported["added"] == 0 and imported["skipped"] == 1
    assert by_code("AAA")["status"] == media.MEDIA_REMOVED
    assert database.get_queued_assets() == []


def test_download_skips_removed_posts_and_says_how_to_get_them(env, monkeypatch):
    media.remove_media(reel(env, "AAA"))
    reel(env, "BBB", status="Queued")
    calls = fake_downloads(monkeypatch)
    env.task("t1", PROFILE, "DOWNLOAD", content_ids="AAA, BBB")
    env.worker().tick()
    assert calls == ["BBB"]

    sheet_tasks.reconcile()
    env.sheet.update(range="'INBOX'!C2", body={"values": [["DOWNLOAD"]]})
    sheet_tasks.reconcile()
    env.worker().tick()

    assert calls == ["BBB"]
    assert "1 with media removed; choose FORCE DOWNLOAD" in env.row_of(PROFILE)["Result"]


# -- INBOX DELETE and FORCE DOWNLOAD --------------------------------------------


def test_inbox_delete_on_a_profile_row_removes_all_of_that_creators_media(env):
    for code in ("A1", "A2", "A3"):
        reel(env, code)
    reel(env, "A4", status="Queued")
    reel(env, "B1", creator="bob")
    env.task("t1", PROFILE, "DELETE", content_ids="A3")  # the row lists only the last batch

    env.worker().tick()

    assert [by_code(c)["status"] for c in ("A1", "A2", "A3")] == [media.MEDIA_REMOVED] * 3
    assert by_code("A4")["status"] == "Queued", "never-downloaded posts are left as they were"
    assert by_code("B1")["status"] == "Downloaded", "another creator is untouched"
    row = env.row_of(PROFILE)
    assert row["Status"] == "MEDIA REMOVED"
    assert row["Command"] == ""
    assert row["Result"].startswith("Media removed for 3 post(s) · 2.9 KB freed · records kept")
    assert "1 not downloaded yet" in row["Result"]


def test_inbox_delete_on_a_single_reel_link_removes_only_that_reel(env):
    reel(env, "A1")
    reel(env, "A2")
    url = "https://www.instagram.com/reel/A1/?igsh=abc"
    env.task("t1", url, "DELETE")

    env.worker().tick()

    assert by_code("A1")["status"] == media.MEDIA_REMOVED
    assert by_code("A2")["status"] == "Downloaded"


def test_inbox_force_download_brings_removed_media_back(env, monkeypatch):
    for code in ("A1", "A2"):
        media.remove_media(reel(env, code))
    calls = fake_downloads(monkeypatch)
    env.task("t1", PROFILE, "FORCE DOWNLOAD")

    env.worker().tick()

    assert sorted(calls) == ["A1", "A2"]
    assert [by_code(c)["status"] for c in ("A1", "A2")] == ["Downloaded", "Downloaded"]
    row = env.row_of(PROFILE)
    assert row["Status"] == "DOWNLOADED"
    assert sorted(row["Content IDs"].split(", ")) == ["A1", "A2"]


def test_force_download_in_batches_continues_as_download(env, monkeypatch):
    for code in ("A1", "A2"):
        media.remove_media(reel(env, code))
    calls = fake_downloads(monkeypatch)
    env.task("t1", PROFILE, "FORCE DOWNLOAD")
    w = env.worker(batch_size=1)

    w.tick()
    sheet_tasks.reconcile()
    assert task_store.get_task("t1")["command"] == "DOWNLOAD"
    w.tick()

    assert sorted(calls) == ["A1", "A2"]
    assert task_store.get_task("t1")["status"] == "DONE"


def test_a_youtube_channel_row_is_not_mistaken_for_an_instagram_profile(env):
    reel(env, "A1", creator="moneysimplified")
    scope = media.assets_for_row(database.get_assets(), "https://youtube.com/@moneysimplified", "")
    assert scope == []


# -- Sheet Action in ALL CONTENT and the creator tabs --------------------------


def catalogue_tab(env, title, rows):
    env.sheet.add_tab(title, [sheets_sync.HEADERS] + rows)


def action_row(content_id, action):
    row = [""] * len(sheets_sync.HEADERS)
    row[0], row[sheets_sync.ACTION_COL] = content_id, action
    return row


def sheet_worker(env, monkeypatch):
    monkeypatch.setattr(sheets_sync, "_service", lambda: env.sheet)
    monkeypatch.setattr(sheets_sync, "_execute_with_backoff", lambda request, attempts=5: request.execute())
    monkeypatch.setattr(sheets_sync, "_ACTION_DROPDOWNS", set())
    monkeypatch.setattr(sheets_sync, "set_control_status", lambda *a, **k: None)
    monkeypatch.setattr(sheet_tasks, "reconcile", lambda dry_run=False: {})
    w = env.worker(remote_enabled=True)
    monkeypatch.setattr(w, "control", lambda: "RUN")
    return w


def test_sheet_action_delete_and_force_download_act_and_clear_the_cell(env, monkeypatch):
    reel(env, "A1")
    media.remove_media(reel(env, "A2"))
    reel(env, "A3")
    catalogue_tab(env, "ALL CONTENT", [
        action_row("A1", "DELETE"), action_row("A2", "FORCE DOWNLOAD"), action_row("A3", "")])
    catalogue_tab(env, "alice", [action_row("A1", "DELETE"), action_row("A3", "")])
    calls = fake_downloads(monkeypatch)
    w = sheet_worker(env, monkeypatch)

    w.tick()

    assert by_code("A1")["status"] == media.MEDIA_REMOVED
    assert by_code("A3")["status"] == "Downloaded"
    assert calls == ["A2"], "FORCE DOWNLOAD queued a download the worker ran"
    assert by_code("A2")["status"] == "Downloaded"
    for title in ("ALL CONTENT", "alice"):
        column = env.sheet.read_range(f"'{title}'!S2:S")
        assert all(cell == [""] for cell in column), title
    dropdowns = [c for c in env.sheet.calls if c[0] == "batchUpdate" and "requests" in (c[2] or {})]
    assert dropdowns, "column S gets the DELETE / FORCE DOWNLOAD dropdown"


def test_an_action_is_not_cleared_from_a_row_that_moved(env, monkeypatch):
    reel(env, "A1")
    catalogue_tab(env, "ALL CONTENT", [action_row("A1", "DELETE")])
    monkeypatch.setattr(sheets_sync, "_service", lambda: env.sheet)
    monkeypatch.setattr(sheets_sync, "_execute_with_backoff", lambda request, attempts=5: request.execute())
    entries = sheets_sync.get_sheet_actions()
    assert entries == [{"tab": "ALL CONTENT", "row": 2, "content_id": "A1", "action": "DELETE"}]

    env.sheet.insert_row("ALL CONTENT", 1, action_row("OTHER", "DELETE"))  # a sort moved A1 down

    assert sheets_sync.clear_sheet_actions(entries) == 0
    assert env.sheet.read_range("'ALL CONTENT'!S2:S3") == [["DELETE"], ["DELETE"]]


def test_the_old_delete_requested_value_still_works(env, monkeypatch):
    reel(env, "A1")
    catalogue_tab(env, "ALL CONTENT", [action_row("A1", "DELETE REQUESTED")])
    w = sheet_worker(env, monkeypatch)

    w.tick()

    assert by_code("A1")["status"] == media.MEDIA_REMOVED


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg is optional")
def test_a_small_thumbnail_is_kept_when_ffmpeg_is_installed(env, monkeypatch):
    import shutil
    import subprocess

    monkeypatch.setattr(media, "find_ffmpeg", lambda: shutil.which("ffmpeg"))
    asset = reel(env, "VID")
    video = env.root / "Instagram" / "alice" / "VID_1.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=red:s=640x360:d=1", str(video)], check=True, timeout=60)

    media.remove_media(asset)

    thumb = media.thumbnail_path(asset)
    assert thumb.is_file() and thumb.stat().st_size > 0
    assert not video.exists()

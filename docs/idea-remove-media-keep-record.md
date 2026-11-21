# Idea (not built yet): "Remove media, keep record"

Status: **built 2026-11-21** (`core/media.py`). Delete everywhere now means "remove media, keep record";
see the README section on Delete. The notes below are the original design.

## Why
Downloads are inspiration: once a concept has been taken (e.g. for The Awake Soul reels, see
`C:\Users\Atul\projects\unkindreels\reels-lantern\`), the video only takes disk space
(`downloads/Instagram/unkindtruth_` ≈ 206 MB, `unstuck_stick` ≈ 362 MB, `mumtahinaaa_` ≈ 1.5 GB on 2026-11-16).
But the record must stay: likes, date, caption and shortcode are how concepts are ranked and how we know a post was
already collected.

## What deleting does today (checked in the code on 2026-11-16)
- Library delete and Settings → Sheet deletion requests call `remove_local_asset_files()` (`app.py`), which removes
  the media **and** the `.json` sidecar, then `delete_asset()` (`database.py`), which removes the catalogue row
  (`DELETE FROM assets`). The worker then mirrors the Sheet, so the row disappears there too.
- Nothing remembers the post existed. `add_asset()` uses `INSERT OR IGNORE`, so the next discover of that creator
  re-adds the post as new and it gets **downloaded again**.

## The feature
A new action next to Delete: **Remove media, keep record**.
1. Delete only the media files (`.mp4`, images); keep the `.json` / `.info.json` sidecars.
2. Keep the `assets` row; set `status = 'Media removed'` (new status), `file_path` kept or cleared, add
   `media_removed_at` (timestamp) and optionally a short reason (e.g. "used for Awake Soul #19").
3. Discover / acquisition must treat `Media removed` as already collected (it is, since the row exists; add a test so a
   future change can't break it), and the download queue must never pick it up.
4. Library: these items stay searchable and show likes/caption/date, with a "media removed" label instead of a player.
5. Sheet (ALL CONTENT): the row stays, status shows `Media removed`.
6. Bulk use: per item, per creator ("remove media for all posts of this creator"), and a selection.
7. Optional: a "Re-download" button that flips it back to `Queued` if the media is ever needed again.

## Tests to add
- a rescan of a creator with `Media removed` posts queues nothing;
- sidecar `.json` survives and metadata still reads;
- the Sheet mirror keeps the row with the new status;
- `Re-download` re-queues exactly that post.

## Then
Run it on `unkindtruth_` and `unstuck_stick` once their new concepts are transcribed
(4 new as of 2026-11-16: In-Group Bias, Crab Mentality, Dunning-Kruger, Backfire Effect).

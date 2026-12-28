# Running ContentForge

ContentForge has two processes:

| Process | Started by | Purpose |
|---|---|---|
| Worker | `run_contentforge.bat`, or the logon Scheduled Task | Polls the Sheet, owns the queue, discovers and downloads |
| UI | `run_contentforge.bat` (`streamlit run app.py`) | Catalogue, add content, downloads, settings |

The worker is what makes remote work survive a closed browser. The UI can be
opened and closed at any time; it never owns a download.

## The worker

```
python worker.py                  # run until stopped
python worker.py --once           # one pass, then exit
python worker.py --dry-run        # read the Sheet, report, write nothing
python worker.py --poll 30        # seconds between passes (default 15)
python worker.py --log-level DEBUG
```

### What the worker runs

Each pass claims at most one task and runs it to a stopping point:

| Command | Behaviour |
|---|---|
| `DISCOVER` (one post or video URL) | Discovers links, imports new catalogue rows, writes `IMPORTED` and the new `Content IDs` |
| `DISCOVER` (Instagram profile URL) | Queues `data/scan_requests/<task_id>.json` for the dedicated Chrome, waits for `data/scan_results/<task_id>.json`, imports up to *Batch Size* new links owned by the requested creator, writes `IMPORTED`. Run DISCOVER again for the next batch |
| `DOWNLOAD` | Downloads one batch of queued items, then releases the task for the next pass and shows `DOWNLOADING` with the remaining count |
| `RETRY` | Requeues only this task's failed items, then downloads them |
| `DELETE` | Removes the media of every post the row stands for (a profile or channel: all of that creator's posts); records, sidecars and thumbnails stay; status `MEDIA REMOVED` |
| `FORCE DOWNLOAD` | Puts the row's media-removed posts back in the queue and downloads them; later batches run as `DOWNLOAD` |
| `CANCEL` | Checked between files; finished files stay, remaining items stay `Queued` |

`PAUSE` and `STOP` in the control panel are also honoured between files: the
task returns to the queue and the row shows `PAUSED` or `STOPPED`. Nothing is
cancelled in the middle of a file, and a failed Sheet write never discards a
finished download.

### One instance

On start the worker creates `data/worker.lock` with its PID and start time. A
second launch reads the PID, checks whether that process is alive and was
started no later than the lock (plus a few seconds of slack), and exits with:

```
Another ContentForge worker is already running (pid 1234). Exiting.
```

If the previous worker crashed, the lock is reclaimed automatically, including
when Windows has since given the old PID to an unrelated program: that program
started after the lock was written, so it does not count as the worker. You
never need to delete the lock by hand.

### Heartbeat

Every ten seconds the worker rewrites `data/worker_heartbeat.json` atomically
(written to a temporary file, flushed to disk, then swapped in, so a power cut
cannot leave a half-written or zero-filled file):

| Field | Meaning |
|---|---|
| `pid`, `worker_id` | The owning process |
| `started_at`, `started_at_epoch`, `updated_at`, `updated_at_epoch` | When it started and last spoke. The UI's online check and **Stop** button use the start time to ignore a reused PID |
| `status` | `STARTING`, `POLLING`, `IDLE`, `STOPPED` |
| `queue_depth` | Tasks waiting to run |
| `current_task` | The claimed task, if any |
| `last_error` | The most recent reconcile or reaper failure |
| `dry_run`, `remote_enabled` | How this instance is configured |

The UI treats a heartbeat older than 30 seconds as offline. A task whose lease
expired becomes `STALLED` and is requeued by the next pass.

### Logs

`logs/worker.log`, rotated at 1 MB with five backups. Cookies, tokens and
authorisation headers are never logged.

### Dry run

`--dry-run` reads `INBOX` without creating or repairing the tab, reports which
rows would receive a Task ID and which tasks it would create, and writes nothing
to the Sheet or to the queue. Reaping and execution are skipped. Use it before
the first live run.

## Starting and stopping

- **Start:** double-click `run_contentforge.bat`, or let the logon Scheduled
  Task start the worker.
- **Stop:** close the console window or press `Ctrl+C`. The current file is
  allowed to finish; the lock is released and a `STOPPED` heartbeat is written.
- **Restart:** stop, then start again. Queued work resumes; completed assets are
  not downloaded twice.

## Google configuration

The worker only polls the Sheet when `data/google_token.json` exists. Without
it, the worker still drains tasks created by the local UI and logs
`remote_enabled=false`. Nothing in the UI is blocked.

## Sheet rollback

The Task ID change is additive. To go back to the old layout:

1. Stop the worker.
2. Move the panels from `K:N` back to `J:M` and help from `O` back to `N`.
3. Delete column `I`.

The catalogue and `downloads/` are not involved. See
`docs/baseline.md` for database rollback.

## Troubleshooting

| Symptom | Cause | Action |
|---|---|---|
| Worker exits immediately | Another worker holds the lock | Check `data/worker.lock` and Task Manager for a running `python.exe worker.py`; stop the old process |
| Heartbeat stays `POLLING` | A pass is waiting on Google | Check network and `logs/worker.log` |
| Heartbeat missing | Worker is not running | Start it; the UI will show offline |
| Task `STALLED` | The worker stopped mid-task | The next pass requeues it, up to three attempts |
| `reconcile failed` in `last_error` | Sheets auth, quota or network | Re-authorise in the UI; check the log |
| Row shows `Duplicate Task ID` | Two rows share column I | Clear column I on the copy; the next pass issues a new ID |

## Data safety

- `downloads/` is never deleted by the worker.
- Existing `assets` rows are never removed or rewritten by the migration.
- A deleted Sheet row never rolls back the catalogue; it records `ROW_LOST`.
- Backups live in `backups/` and are never committed.

## The Instagram browser

Profile scans run in a dedicated Chrome window with its own profile
(`data/instagram_browser_profile`), never your everyday Chrome.

- Each scan is a request file named after its task, served oldest first, one at a
  time. Two DISCOVERs queued together both complete, in order.
- After a successful scan Chrome stays open while more scans are queued, then
  closes itself after 60 seconds idle. The next DISCOVER reopens it.
- A window opened for signing in, or after a failed scan, stays open.
- Closing the window yourself is safe; the next scan relaunches it, and a scan
  in progress is retried once in a new window before its row is failed.
- A result older than 30 minutes is discarded and the row fails with
  `scan result expired`.

## Catalogue sync

After the queue drains the worker updates `ALL CONTENT` and the tabs of the
creators that changed, sending only rows whose values changed. It no longer
rewrites every creator tab after every task.

## Starting automatically at logon

```
powershell -ExecutionPolicy Bypass -File .\install_scheduled_task.ps1
```

This registers a per-user Scheduled Task, **ContentForge Worker**, and starts it.
It runs `worker.py` with `pythonw.exe` (no console window) 30 seconds after you
sign in, only while you are signed in, so the Instagram Chrome window can still
appear on your desktop. No administrator rights are needed. If the worker
crashes, Windows restarts it up to three times, a minute apart; on restart it
marks the interrupted row `STALLED` and resumes it.

Check it:

```
Get-ScheduledTask -TaskName "ContentForge Worker" | Get-ScheduledTaskInfo
Get-Content logs\worker.log -Tail 20
```

`-NoStart` registers it without starting it now.

### Uninstall

```
powershell -ExecutionPolicy Bypass -File .\install_scheduled_task.ps1 -Uninstall
```

This stops the worker and removes the task. Nothing in `data/`, `downloads/` or
the Sheet is touched. You can also delete the task in Task Scheduler
(`taskschd.msc`, Task Scheduler Library → ContentForge Worker).

### With the launcher

`run_contentforge.bat` starts a worker in a minimised console, then the UI.
If the logon task already runs one, the launcher's copy sees the lock and exits;
double-clicking the batch file twice is safe for the same reason.

## Downloader updates

Instagram and YouTube change often, and an old `yt-dlp` or `gallery-dl` then
fails on every post. Once a day (and within the hour when a whole batch fails)
the worker reads the newest version numbers from PyPI. It installs nothing
until you say yes:

- **In the Sheet:** Last Message says "Update ready: …". Set **Global Command**
  to `UPDATE`. The worker puts the command back to what it was.
- **In the app:** Overview → System panel → **Install update**.

The worker installs between batches, checks that the new versions start, and
restarts itself (through the logon task when there is one, otherwise without a
window). If anything fails, it puts the old versions back and carries on.

The versions in `requirements.txt` are not changed, so running
`setup_windows.bat` again can bring an older version back; the worker then
offers the update again. To turn the daily look off, add
`"update_check": false` to `data/config.json`.

## The UI and the worker

The UI never downloads, discovers or calls Google. It queues work and shows it:

| In the UI | What happens |
|---|---|
| Downloads → Download selected / Retry all failed | A `DOWNLOAD` / `RETRY` task is queued; the worker runs it in batches. Close the tab any time. |
| Add content → Discover YouTube content | A `DISCOVER` task with your "maximum items" limit |
| Overview → System panel | Worker online/offline (from its heartbeat and PID), state, queue, last error; Start / Stop / Restart |
| Delete media / Force download in the Library | Done locally at once; the worker mirrors the Sheet when idle (`data/catalogue_sync_request.json`) |
| Sheet Action `DELETE` / `FORCE DOWNLOAD` (ALL CONTENT or a creator tab) | The worker reads column S of every catalogue tab about every 30 seconds, acts at once, and clears each cell it handled (only if the row still holds the same Content ID). A `FORCE DOWNLOAD` becomes a local download task. The old value `DELETE REQUESTED` is treated as `DELETE` |
| Settings → Connect Google account | The only Google call the UI makes: the first sign-in, shown only when there is no token |

Tasks started in the UI have no Sheet row; their progress is stored on the task
and shown in the Tasks table on the Downloads and Add content pages.

## INBOX layout (Task ID column)

Since 2026-11-12 the INBOX tab is laid out as: `A:H` inbox, `I` Task ID
(filled in by ContentForge), `J` blank gutter, `K:N` settings and control
panels, `O` help.

```
python inbox_layout_migrate.py --check   # which layout is this sheet in? writes nothing
python inbox_layout_migrate.py --apply   # move an old sheet to this layout (stop the worker first)
```

The move inserts one column before J, so panels keep their values, dropdowns
and formatting. ContentForge reads either layout, and refuses to write panels
when the layout is not recognised. **Rollback:** delete column J; the panels
move back to J:N and the old layout is recognised again (the Task ID header in
I1 can stay).

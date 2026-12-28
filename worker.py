"""The detached ContentForge worker (contract §4, §8; plan D4).

One process owns polling and acquisition, so closing the Streamlit tab no
longer stops remote work. The worker takes an exclusive lock, writes a
heartbeat every ten seconds, and keeps a rotating log.

``--dry-run`` reads the sheet and reports what it would do, writing nothing to
the Sheet and nothing to the queue.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

import instagram
import sheet_tasks
import sheets_sync
import task_store
from core import acquisition, media, ui_tasks, updates, worker_requests
from core.osutil import pid_alive, process_started_at, write_json_atomic  # noqa: F401 - re-exported
from redact import RedactingFilter
from database import get_assets, initialize, recover_interrupted_downloads, update_asset_status

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
LOGS = ROOT / "logs"
LOCK_FILE = DATA / "worker.lock"
HEARTBEAT_FILE = DATA / "worker_heartbeat.json"
LOG_FILE = LOGS / "worker.log"

HEARTBEAT_INTERVAL = 10.0
DEFAULT_POLL = 15.0
SCAN_TIMEOUT = 300.0
SETTINGS_REFRESH_INTERVAL = 300.0  # seconds between control/batch-size reads when idle
SHEET_ACTION_INTERVAL = 30.0  # seconds between reads of the Sheet Action column
UPDATE_ANSWER_INTERVAL = 30.0  # seconds between looks for UPDATE while one is on offer
SCAN_POLL = 2.0
# After a scan wait times out, other rows get a turn for this long before the
# scan is waited on again; after SCAN_MAX_TIMEOUTS waits it fails (review #1).
SCAN_RETRY_AFTER = 120.0
SCAN_MAX_TIMEOUTS = 3
READY_STATUSES = ("RECEIVED", "QUEUED", "STALLED")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def worker_alive(heartbeat_path=HEARTBEAT_FILE, max_age=HEARTBEAT_INTERVAL * 3) -> bool:
    """True when a worker process is running and its heartbeat is fresh.

    The UI uses this to stay out of the INBOX while the worker owns it.
    """
    try:
        beat = json.loads(Path(heartbeat_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if str(beat.get("status") or "").upper() == "STOPPED":
        return False
    try:
        fresh = time.time() - float(beat.get("updated_at_epoch") or 0) <= max_age
    except (TypeError, ValueError):
        return False
    return fresh and pid_alive(beat.get("pid"), beat.get("started_at_epoch"))


class WorkerLock:
    """A PID file that a crashed process cannot keep forever."""

    def __init__(self, path=LOCK_FILE, pid_checker=pid_alive):
        self.path = Path(path)
        self.pid_checker = pid_checker
        self.acquired = False
        self.holder = {}

    def read(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(3):
            try:
                handle = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                holder = self.read()
                pid = holder.get("pid")
                if pid and self.pid_checker(pid, holder.get("started_at_epoch")):
                    self.holder = holder
                    return False
                # The owner is gone. Remove the stale file and try again; the
                # exclusive create makes exactly one process win the retry.
                try:
                    self.path.unlink()
                except FileNotFoundError:
                    pass
                continue
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(
                    {"pid": os.getpid(), "started_at": now_iso(), "started_at_epoch": time.time()},
                    stream,
                )
            self.acquired = True
            self.holder = {"pid": os.getpid()}
            return True
        return False

    def release(self) -> bool:
        if not self.acquired:
            return False
        holder = self.read()
        if int(holder.get("pid") or 0) == os.getpid():
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
        self.acquired = False
        return True


def configure_logging(log_path=LOG_FILE, level="INFO", console=True):
    """Rotating file log plus an optional console copy for the launcher."""
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("contentforge.worker")
    logger.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    file_handler = RotatingFileHandler(
        log_path, maxBytes=1_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    # Credentials never reach a log, even inside a downloader's error text.
    for existing in list(logger.filters):
        if isinstance(existing, RedactingFilter):
            logger.removeFilter(existing)
    logger.addFilter(RedactingFilter())
    if console:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        logger.addHandler(stream_handler)
    logger.propagate = False
    return logger


class Worker:
    """Poll, reconcile and execute one task at a time."""

    def __init__(self, *, poll_interval=DEFAULT_POLL, dry_run=False, remote_enabled=None,
                 lock_path=LOCK_FILE, heartbeat_path=HEARTBEAT_FILE, logger=None,
                 batch_size=None, catalogue_sync=None, scan_timeout=SCAN_TIMEOUT,
                 scan_poll=SCAN_POLL, scan_retry_after=SCAN_RETRY_AFTER):
        self.poll_interval = float(poll_interval)
        self.dry_run = bool(dry_run)
        # None means "follow the configuration": checked on every pass, so
        # connecting Google or choosing a spreadsheet needs no restart.
        self._remote_override = None if remote_enabled is None else bool(remote_enabled)
        self._google_disconnected = False
        self.worker_id = f"worker-{os.getpid()}"
        self.lock = WorkerLock(lock_path)
        self.heartbeat_path = Path(heartbeat_path)
        self.log = logger or logging.getLogger("contentforge.worker")
        self.stop_event = threading.Event()
        self.started_at = now_iso()
        self.started_at_epoch = time.time()
        self.status = "NEW"
        self.started = False
        self.queue_depth = 0
        self.current_task = None
        self.last_error = None
        self.last_summary = {}
        self.batch_size = int(batch_size) if batch_size else None
        self.catalogue_sync = catalogue_sync
        self._dirty_content_ids = set()
        self._reclaim_orphans = True
        self._last_settings_refresh = -math.inf
        self._last_action_check = -math.inf
        self._last_control = None
        self._last_update_look = -math.inf
        self._update_wanted = False
        self._batch_all_failed = False
        self.restart_requested = False
        self._published = None
        self.scan_timeout = float(scan_timeout)
        self.scan_poll = float(scan_poll)
        self.scan_retry_after = float(scan_retry_after)
        # task_id -> monotonic time before which a timed-out scan is skipped.
        self._scan_backoff = {}

    @property
    def remote_enabled(self) -> bool:
        if self._remote_override is not None:
            return self._remote_override
        return sheets_sync.TOKEN_FILE.exists() and bool(sheets_sync.spreadsheet_id())

    @remote_enabled.setter
    def remote_enabled(self, value) -> None:
        self._remote_override = None if value is None else bool(value)

    def _note_google_disconnected(self) -> None:
        """Say once, loudly, that the Sheet is off; local work carries on.

        Before, the worker went quiet for days when Google refused the
        sign-in: it only stopped writing ``reconcile`` lines.
        """
        self.last_error = sheets_sync.DISCONNECTED_MESSAGE
        if not self._google_disconnected:
            self._google_disconnected = True
            self.log.warning(sheets_sync.DISCONNECTED_MESSAGE)

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> bool:
        if not self.lock.acquire():
            holder = self.lock.holder or self.lock.read()
            self.log.error(
                "Another ContentForge worker is already running (pid %s). Exiting.",
                holder.get("pid", "unknown"),
            )
            return False
        self.status = "STARTING"
        self.started = True
        try:
            initialize()
            # The lock proves no other worker is downloading (review #6).
            recovered = recover_interrupted_downloads()
            if recovered:
                self.log.warning("requeued %d file(s) left In Progress by a stopped worker", recovered)
        except Exception:  # noqa: BLE001 - a busy database must not stop startup
            self.log.exception("could not recover interrupted downloads")
        self.heartbeat()
        self.log.info(
            "worker started pid=%s poll=%.0fs dry_run=%s remote=%s",
            os.getpid(), self.poll_interval, self.dry_run, self.remote_enabled,
        )
        return True

    def stop(self) -> None:
        if not self.started:
            return
        self.status = "STOPPED"
        self.publish_status("STOPPED", "Worker stopped. Remote commands wait until it starts again.")
        try:
            self.flush_catalogue()
        except Exception:  # noqa: BLE001 - stopping must not fail on Sheets
            self.log.exception("final catalogue sync failed")
        try:
            self.heartbeat()
        except OSError:
            self.log.exception("could not write the final heartbeat")
        self.started = False
        if self.lock.release():
            self.log.info("worker stopped pid=%s", os.getpid())

    def install_signal_handlers(self) -> None:
        def handle(signum, _frame):
            self.log.info("signal %s received; stopping between steps", signum)
            self.stop_event.set()

        for name in ("SIGINT", "SIGTERM"):
            number = getattr(signal, name, None)
            if number is None:
                continue
            try:
                signal.signal(number, handle)
            except (ValueError, OSError):
                pass

    # -- heartbeat ----------------------------------------------------------

    def heartbeat(self, status=None, **extra) -> None:
        self.status = status or self.status
        payload = {
            "worker_id": self.worker_id,
            "pid": os.getpid(),
            "started_at": self.started_at,
            "started_at_epoch": self.started_at_epoch,
            "updated_at": now_iso(),
            "updated_at_epoch": time.time(),
            "status": self.status,
            "queue_depth": self.queue_depth,
            "current_task": self.current_task,
            "last_error": self.last_error,
            "dry_run": self.dry_run,
            "remote_enabled": self.remote_enabled,
            "poll_interval": self.poll_interval,
            "global_command": self._last_control,
            # The UI shows this instead of asking Google for the setting.
            "batch_size": getattr(self, "_batch_cache", (0, None))[1] or self.batch_size,
        }
        payload.update(extra)
        try:
            write_json_atomic(self.heartbeat_path, payload)
        except OSError:
            # A missed beat only makes the UI's view a little older; it must
            # never stop the worker (the UI may hold the file open).
            self.log.exception("could not write the heartbeat")

    # -- one pass -----------------------------------------------------------

    def control(self) -> str:
        """The sheet's global RUN/PAUSE/STOP, defaulting to RUN.

        A local task must still run when Google is not configured, and a
        transient read failure must not wedge the queue.
        """
        if not self.remote_enabled:
            return "RUN"
        try:
            value = str(sheets_sync.get_control().get("Global Command", "RUN")).strip().upper()
        except Exception:
            self.log.exception("could not read the global control")
            return "RUN"
        if value == "UPDATE":
            # A yes to the offered update, not a state: keep the one before it.
            self._update_wanted = True
            value = self._last_control or "RUN"
        value = value if value in {"RUN", "PAUSE", "STOP"} else "RUN"
        self._last_control = value
        return value

    def batch_size_for_tasks(self) -> int:
        if self.batch_size:
            return self.batch_size
        cached = getattr(self, "_batch_cache", None)
        if cached and time.monotonic() - cached[0] < 60:
            return cached[1]
        value = self._read_batch_size()
        self._batch_cache = (time.monotonic(), value)
        return value

    def _read_batch_size(self) -> int:
        if self.remote_enabled:
            try:
                value = int(sheets_sync.get_settings().get("batch_size") or 10)
                if value > 0:
                    return value
            except Exception:
                self.log.exception("could not read the batch size")
        return 10

    def tick(self):
        """Reconcile, reap stalls, then run at most one task."""
        self.heartbeat(status="POLLING")
        summary = {}
        if self.remote_enabled:
            try:
                summary = sheet_tasks.reconcile(dry_run=self.dry_run)
                self.last_error = None
                self.log.info(
                    "reconcile%s rows=%s assigned=%s created=%s queued=%s reopened=%s cancelled=%s",
                    " (dry run)" if self.dry_run else "",
                    summary.get("rows"), len(summary.get("assigned", [])),
                    len(summary.get("created", [])), len(summary.get("queued", [])),
                    len(summary.get("reopened", [])), len(summary.get("cancelled", [])),
                )
                if summary.get("repaired"):
                    self.log.info("rewrote the final status of %d stale row(s)", len(summary["repaired"]))
                if self._google_disconnected:
                    self._google_disconnected = False
                    self.log.info("Google is connected again; the phone INBOX is back on")
            except Exception as exc:  # noqa: BLE001 - the worker must survive one bad poll
                if isinstance(exc, sheets_sync.GoogleDisconnected) or sheets_sync._is_refused_sign_in(exc):
                    if not isinstance(exc, sheets_sync.GoogleDisconnected):
                        sheets_sync._set_aside_token()
                    self._note_google_disconnected()
                else:
                    self.last_error = f"reconcile failed: {exc}"[:2000]
                    self.log.exception("reconcile failed")
        elif self._remote_override is None and sheets_sync.needs_reconnect():
            self._note_google_disconnected()

        self.service_sheet_actions()

        reaped = []
        if not self.dry_run:
            try:
                # The lock proves no other worker is alive, so on the first
                # pass every RUNNING lease is an orphan from a killed worker:
                # reclaim it now instead of waiting out the lease.
                reaped = task_store.reap_expired(
                    now=math.inf if self._reclaim_orphans else None
                )
                self._reclaim_orphans = False
                self._report_reaped(reaped)
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"reaper failed: {exc}"[:2000]
                self.log.exception("lease reaper failed")

        if self.service_updates():
            # Python still holds the old downloader; the next process runs the queue.
            return self.last_summary

        ready = task_store.list_tasks(list(READY_STATUSES), limit=10000)
        self.queue_depth = len(ready)
        self.last_summary = {
            "reconcile": summary, "reaped": reaped,
            "queue_depth": self.queue_depth, "executed": None,
        }

        if self.dry_run or not ready:
            self.flush_catalogue()
            self.service_ui_requests()
            self.publish_status("IDLE", "Queue empty. Waiting for INBOX commands.")
            self.heartbeat(status="IDLE", reaped=reaped)
            self.log.info("queue ready=%d reaped=%d", self.queue_depth, len(reaped))
            return self.last_summary

        control = self.control()
        if control != "RUN":
            self.log.info("global control is %s; not claiming", control)
            self.publish_status(
                "PAUSED" if control == "PAUSE" else "STOPPED",
                f"{self.queue_depth} task(s) waiting; set Global Command to RUN to continue.",
            )
            self.heartbeat(status="PAUSED", reaped=reaped)
            return self.last_summary

        task = task_store.claim(self.worker_id, exclude=self._backed_off_scans())
        if task is None:
            # Only scans that are waiting for the browser are left.
            self.flush_catalogue()
            self.service_ui_requests()
            self.publish_status(
                "IDLE", f"{self.queue_depth} profile scan(s) waiting for the Instagram browser."
            )
            self.heartbeat(status="IDLE", reaped=reaped)
            return self.last_summary

        self.current_task = task["task_id"]
        self.last_summary["executed"] = task["task_id"]
        self.publish_status("RUNNING", self._describe(task))
        self.heartbeat(status="RUNNING", reaped=reaped)
        try:
            self.execute_one(task)
        except Exception as exc:  # noqa: BLE001 - one task must not kill the loop
            self.last_error = f"task {task['task_id']} crashed: {exc}"[:2000]
            self.log.exception("task crashed")
            try:
                task_store.fail(task["task_id"], self.worker_id, self.last_error)
                sheet_tasks.write_status(
                    task["task_id"], "FAILED", result=self.last_error,
                    content_ids=task.get("content_ids") or "", command="",
                )
            except Exception:
                self.log.exception("could not record the crashed task")
        finally:
            self.current_task = None

        ready = task_store.list_tasks(list(READY_STATUSES), limit=10000)
        self.queue_depth = len(ready)
        if not ready:
            # The burst is over: one catalogue write for everything it changed.
            self.flush_catalogue()
            self.service_ui_requests()
            message = (f"Last error: {self.last_error}" if self.last_error
                       else "Queue empty. Waiting for INBOX commands.")
            self.publish_status("IDLE", message)
        self.heartbeat(status="IDLE", reaped=reaped)
        return self.last_summary

    # -- task execution -----------------------------------------------------

    def execute_one(self, task) -> None:
        command = str(task.get("command") or "").upper()
        if command == "DISCOVER":
            url = str(task.get("source_url") or "").strip()
            if url and instagram.is_profile_url(url) and "instagram.com" in url.lower():
                self._run_profile_discover(task)
            else:
                self._run_discover(task)
            return
        if command in {"DOWNLOAD", "RETRY"}:
            self._run_download(task, only_failed=command == "RETRY")
            return
        if command == "DELETE":
            self._run_delete(task)
            return
        if command == "FORCE DOWNLOAD":
            self._run_force_download(task)
            return
        self._fail_task(task, f"Unknown command: {command or '(empty)'}")

    def _write(self, task, status, result, content_ids=None, command=None):
        """Mirror a status to the Sheet without letting Sheets stop the work.

        The queue is authoritative; a transient Sheet failure is logged and
        retried by the next status write instead of failing a valid task.
        A task queued from the UI has no row: its progress is kept on the task
        itself, where the UI reads it, and the Sheet is not touched.
        """
        try:
            task_store.note(task["task_id"], f"{status} · {result}" if result else status)
        except Exception:  # noqa: BLE001
            self.log.exception("could not record progress for %s", task["task_id"])
        if task.get("sheet_row") is None and "sheet_row" in task:
            return True
        try:
            return sheet_tasks.write_status(
                task["task_id"], status, result=result,
                content_ids=str(task.get("content_ids") or "") if content_ids is None else content_ids,
                command=command,
                # Keep a command the user typed while this task ran, except
                # the CANCEL this write is answering.
                expect_command=(task.get("command")
                                if command is not None and status != "CANCELLED" else None),
            )
        except Exception as exc:  # noqa: BLE001 - the Sheet must not own the queue
            self.last_error = f"sheet write failed for {task['task_id']}: {exc}"[:2000]
            self.log.exception("could not write the status of task %s", task["task_id"])
            return False

    def _fail_task(self, task, message) -> None:
        error = str(message or "Task failed")[:2000]
        self.log.warning("task %s failed: %s", task["task_id"], error)
        if task_store.fail(task["task_id"], self.worker_id, error):
            self._write(task, "FAILED", error, command="")

    @staticmethod
    def _describe(task) -> str:
        row = task.get("sheet_row")
        where = f"row {row}" if row else "local task"
        command = str(task.get("command") or "").upper()
        return f"{command} {where}: {str(task.get('source_url') or '')[:120]}"

    def publish_status(self, status, message) -> None:
        """Mirror the worker state to the INBOX ``Worker Status`` cells.

        Written only when it changes, so an idle worker costs no Sheet calls.
        """
        if not self.remote_enabled or self.dry_run:
            return
        if status in {"IDLE", "PAUSED"}:
            found = updates.available()
            if found:
                if updates.last_result().startswith("Update failed"):
                    message += " The last update try failed; details are in the app."
                message = (f"{message} Update ready: {updates.describe(found)}. "
                           "Set Global Command to UPDATE to install it.")
        value = (str(status), str(message))
        if value == self._published:
            return
        try:
            sheets_sync.set_control_status(*value)
            self._published = value
        except Exception:  # noqa: BLE001 - the panel must never stop the work
            self.log.exception("could not update the Worker Status cells")

    def _report_reaped(self, reaped) -> None:
        """Tell each reaped task's own row what happened to it."""
        for task_id in reaped:
            task = task_store.get_task(task_id) or {"task_id": task_id}
            status = str(task.get("status") or "").upper()
            if status == "FAILED":
                message = task.get("error") or "Lease expired after repeated attempts"
                self._write(task, "FAILED", message, command="")
            else:
                self._write(
                    task, "STALLED",
                    "The worker stopped during this task; it resumes on the next pass.",
                    command=task.get("command") or None,
                )
            self.log.warning("task %s %s after a stopped worker", task_id, status.lower())

    def _mirror_catalogue(self, content_ids="") -> None:
        """Remember which catalogue rows changed; ``flush_catalogue`` writes them.

        Syncing after every task held up the next row for minutes, so the
        Sheet is brought up to date once the queue has drained.
        """
        if not self.remote_enabled:
            return
        ids = content_ids.split(",") if isinstance(content_ids, str) else list(content_ids or [])
        self._dirty_content_ids.update(v.strip() for v in ids if str(v).strip())

    def service_ui_requests(self) -> None:
        """Do the Sheet work the UI asked for; the UI itself never calls Google."""
        if not self.remote_enabled or self.dry_run:
            return
        request = worker_requests.full_sync_requested()
        if request is not None:
            asked = float(request.get("requested_at") or time.time())
            sync = self.catalogue_sync or sheets_sync.sync_catalogue
            started = time.monotonic()
            try:
                sync(get_assets())
                self._dirty_content_ids.clear()
                worker_requests.clear_full_sync(asked)
                self.log.info("full catalogue sync for the UI in %.1fs", time.monotonic() - started)
            except Exception:  # noqa: BLE001 - retried on the next idle pass
                self.log.exception("full catalogue sync requested by the UI failed")

        if time.monotonic() - self._last_settings_refresh < SETTINGS_REFRESH_INTERVAL:
            return
        self._last_settings_refresh = time.monotonic()
        self.control()  # keeps global_command in the heartbeat fresh
        self.batch_size_for_tasks()  # and batch_size, for the UI's Downloads card

    # -- downloader updates ---------------------------------------------------

    def service_updates(self) -> bool:
        """Look for downloader updates; install one the user said yes to.

        Runs between tasks, so no download is ever cut off. True when an
        update was installed and this worker must make way for a new one.
        """
        if self.dry_run:
            return False
        if updates.check_due(urgent=self._batch_all_failed):
            self._batch_all_failed = False
            try:
                found = updates.check()
                self.log.info("update check: %s", updates.describe(found) or "up to date")
            except Exception as exc:  # noqa: BLE001 - offline is normal; tried again later
                self.log.info("update check did not get through: %s", exc)

        found = updates.available()
        if (found and self.remote_enabled
                and time.monotonic() - self._last_update_look >= UPDATE_ANSWER_INTERVAL):
            self._last_update_look = time.monotonic()
            self.control()  # notices UPDATE
        from_app = updates.install_requested()
        if not (self._update_wanted or from_app):
            return False
        return self._install_update(found)

    def _install_update(self, found) -> bool:
        # Take the yes back first: a failing update must not repeat forever.
        if self._update_wanted:
            try:
                sheets_sync.set_global_command(self._last_control or "RUN")
            except Exception:  # noqa: BLE001 - asked again on the next pass
                self.log.exception("could not reset the Global Command; the update waits")
                return False
            self._update_wanted = False
        updates.clear_request()
        if not found:
            updates.record_result("The downloaders are already up to date.")
            self.log.info("update requested; already up to date")
            return False
        what = updates.describe(found)
        self.publish_status("UPDATING", f"Installing {what}…")
        self.heartbeat(status="UPDATING")
        self.log.info("installing update: %s", what)
        beating = threading.Event()

        def beat():
            while not beating.wait(HEARTBEAT_INTERVAL):
                self.heartbeat(status="UPDATING")

        beater = threading.Thread(target=beat, daemon=True)
        beater.start()
        try:
            updates.install(found)
        except Exception as exc:  # noqa: BLE001 - the old versions are back; carry on
            self.last_error = f"Update failed: {exc}"[:2000]
            updates.record_result(f"Update failed, still on the old version: {exc}"[:500])
            self.log.exception("update failed")
            return False
        finally:
            beating.set()
            beater.join()
        updates.record_result(f"Updated {what}.")
        self.log.info("updated %s; restarting", what)
        self.restart_requested = True
        self.stop_event.set()
        return True

    # -- per-post Sheet Actions (ALL CONTENT and creator tabs) ---------------

    def service_sheet_actions(self) -> None:
        """Act on DELETE / FORCE DOWNLOAD in column S straight away.

        Read every ``SHEET_ACTION_INTERVAL`` seconds, also while a long
        download is queued; each cell is cleared once its post is handled.
        """
        if not self.remote_enabled or self.dry_run:
            return
        if time.monotonic() - self._last_action_check < SHEET_ACTION_INTERVAL:
            return
        self._last_action_check = time.monotonic()
        try:
            entries = sheets_sync.get_sheet_actions()
        except Exception:  # noqa: BLE001 - retried on the next pass
            self.log.exception("could not read the Sheet Action column")
            return
        if not entries:
            return
        try:
            outcome = self.apply_sheet_actions(entries)
            sheets_sync.clear_sheet_actions(entries)
        except Exception:  # noqa: BLE001
            self.log.exception("could not apply Sheet Actions")
            return
        self.log.info("sheet actions: %s", outcome)
        self.flush_catalogue()

    def apply_sheet_actions(self, entries) -> dict:
        """Remove media for DELETE posts, queue a download for FORCE DOWNLOAD ones."""
        assets = get_assets()
        wanted = {}
        for entry in entries:
            wanted.setdefault(str(entry["content_id"]), set()).add(entry["action"])
        to_delete, to_fetch = [], []
        for content_id, actions in wanted.items():
            matched = acquisition.select_assets(assets, [content_id])
            # The same post can sit in ALL CONTENT and its creator tab; a
            # FORCE DOWNLOAD anywhere wins over a DELETE.
            if "FORCE DOWNLOAD" in actions:
                to_fetch.extend(matched)
            else:
                to_delete.extend(matched)
        removed = media.remove_media_for(to_delete)
        queued = media.requeue(to_fetch)
        task_id = None
        if queued:
            ids = ui_tasks.content_ids_for([a["id"] for a in queued])
            task_id = task_store.new_task_id()
            task_store.create_task(
                task_id, f"Sheet: force download {len(ids)} item(s)", "DOWNLOAD",
                content_ids=", ".join(ids), sheet_row=None,
            )
            task_store.enqueue(task_id)
        self._mirror_catalogue(ui_tasks.content_ids_for(
            [a["id"] for a in to_delete] + [a["id"] for a in to_fetch]))
        return {
            "deleted": removed["removed"], "freed": media.human_size(removed["bytes"]),
            "force_download": len(queued), "download_task": task_id,
        }

    def flush_catalogue(self) -> None:
        """Write the changed creators' tabs and the master tab, if anything changed."""
        if not self.remote_enabled or not self._dirty_content_ids:
            return
        pending = set(self._dirty_content_ids)
        sync = self.catalogue_sync or sheets_sync.sync_catalogue
        started = time.monotonic()
        try:
            sync(get_assets(), only_content_ids=pending)
        except Exception:
            self.log.exception("catalogue sync failed; it will be retried")
            return
        self._dirty_content_ids -= pending
        self.log.info(
            "catalogue synced for %d changed items in %.1fs",
            len(pending), time.monotonic() - started,
        )

    def _run_discover(self, task) -> None:
        url = str(task.get("source_url") or "").strip()
        if not url:
            self._fail_task(task, "Source URL is empty")
            return
        self._write(task, "DISCOVERING", "Discovering source…", command="")
        try:
            # A UI task carries its own "maximum items" in batch_size.
            found = acquisition.discover_source(url, int(task.get("batch_size") or 500))
            imported = acquisition.import_items(found)
        except Exception as exc:
            self._fail_task(task, str(exc))
            return
        result = (
            f"Discovered {len(found)} · {imported['added']} new · "
            f"{imported['skipped']} already catalogued"
        )
        content_ids = acquisition.merge_row_content_ids(
            get_assets(), task.get("content_ids"), imported["ids"])
        if task_store.complete(task["task_id"], self.worker_id, result=result, content_ids=content_ids):
            self._write(task, "IMPORTED", result, content_ids=content_ids, command="")
            self._mirror_catalogue(content_ids)

    def _cancel_requested(self, task) -> bool:
        """The task's row now says CANCEL (checked at most every few seconds)."""
        if task.get("sheet_row") is None:
            return False
        now = time.monotonic()
        if now < getattr(self, "_next_cancel_check", 0.0):
            return False
        self._next_cancel_check = now + 5.0
        try:
            live = next(
                (r for r in sheet_tasks.read_inbox(ensure=False)
                 if str(r.get("Task ID") or "") == task["task_id"]),
                None,
            )
        except Exception:  # noqa: BLE001 - a read failure must not end the wait
            self.log.exception("could not read the inbox while waiting for a scan")
            return False
        return bool(live) and str(live.get("Command") or "").strip().upper() == "CANCEL"

    def _backed_off_scans(self):
        """Timed-out scans to skip this pass, so the rest of the queue moves.

        A scan whose result has landed in the meantime is never skipped.
        """
        now = time.monotonic()
        skip = []
        for task_id, until in list(self._scan_backoff.items()):
            if until <= now or instagram.read_scan_result(task_id) is not None:
                del self._scan_backoff[task_id]
            else:
                skip.append(task_id)
        return skip

    @staticmethod
    def _scan_timeouts(task_id) -> int:
        """Scan waits that timed out since this task was last (re)started."""
        count = 0
        for event in task_store.events(task_id):
            name = str(event.get("event") or "")
            if name == "SCAN_TIMEOUT":
                count += 1
            elif name in {"RECEIVED", "REOPENED", "SUPERSEDED", "CANCELLED"}:
                count = 0
        return count

    @staticmethod
    def _scan_in_flight(task_id) -> bool:
        """This execution of the task asked the browser for a scan.

        True when the latest ``SCAN_REQUESTED`` event is not followed by a
        reopen, cancel or supersede, i.e. the result on disk answers this run.
        """
        in_flight = False
        for event in task_store.events(task_id):
            name = str(event.get("event") or "")
            if name == "SCAN_REQUESTED":
                in_flight = True
            elif name in {"REOPENED", "CANCELLED", "SUPERSEDED"}:
                in_flight = False
        return in_flight

    def _run_profile_discover(self, task) -> None:
        """Scan a profile through the dedicated browser, one request per task."""
        task_id = task["task_id"]
        url = str(task.get("source_url") or "").strip()
        if not url:
            self._fail_task(task, "Source URL is empty")
            return

        result = instagram.read_scan_result(task_id)
        if result is not None and not self._scan_in_flight(task_id):
            # Left over from an execution that was cancelled or reopened
            # since; it must never be applied to this run.
            instagram.clear_scan_result(task_id)
            result = None
        if result is None:
            # New links per scan follow the sheet's Batch Size, like the old app.
            scan_limit = self.batch_size_for_tasks()
            task_store.record_event(task_id, "SCAN_REQUESTED", url)
            self._write(
                task, "DISCOVERING", "Scanning this profile in the dedicated browser…",
                command="",
            )
            try:
                instagram.request_automatic_profile_scan(url, scan_limit, task_id=task_id)
            except Exception as exc:
                self._fail_task(task, str(exc))
                return
            deadline = time.monotonic() + self.scan_timeout
            relaunches = 0
            while time.monotonic() < deadline:
                if self.stop_event.is_set():
                    task_store.release(
                        task_id, self.worker_id,
                        reason="worker stopping while the browser scans", event="SCAN_PENDING",
                    )
                    self._write(
                        task, "QUEUED",
                        "Worker stopped while waiting for the browser; the scan request is kept.",
                        command="DISCOVER",
                    )
                    return
                if not task_store.renew_lease(task_id, self.worker_id):
                    return
                result = instagram.read_scan_result(task_id)
                if result is not None:
                    break
                if self._cancel_requested(task):
                    instagram.finish_scan_request(task_id)
                    if task_store.cancel(task_id):
                        self._write(task, "CANCELLED", sheet_tasks.CANCELLED_MESSAGE, command="")
                    return
                # Only a dead browser fails this task. An ``error`` status
                # from another queued request belongs to that request's
                # result file, not to this task.
                if instagram.browser_is_down():
                    # The request file is still queued, so one relaunch lets
                    # the new browser pick it up. Fail only if that dies too.
                    if relaunches < 1:
                        relaunches += 1
                        self.log.warning("browser down during %s; relaunching once", task_id)
                        try:
                            instagram.request_automatic_profile_scan(url, scan_limit, task_id=task_id)
                            continue
                        except Exception as exc:  # noqa: BLE001
                            self._fail_task(task, str(exc))
                            return
                    browser = instagram.get_browser_state()
                    self._fail_task(
                        task, browser.get("message") or "The Instagram browser stopped."
                    )
                    return
                control = self.control()
                if control != "RUN":
                    task_store.release(
                        task_id, self.worker_id, reason=f"control is {control}"
                    )
                    self._write(
                        task, "PAUSED" if control == "PAUSE" else "STOPPED",
                        "Paused while waiting for the browser; the scan request is kept.",
                        command="DISCOVER",
                    )
                    return
                self.heartbeat(status="RUNNING")
                time.sleep(self.scan_poll)
            else:
                timeouts = self._scan_timeouts(task_id) + 1
                browser = instagram.get_browser_state()
                hint = (
                    " Log in to Instagram in the ContentForge browser window."
                    if str(browser.get("status") or "").lower() == "login_required" else ""
                )
                if timeouts >= SCAN_MAX_TIMEOUTS:
                    task_store.record_event(task_id, "SCAN_TIMEOUT", f"wait {timeouts}, giving up")
                    instagram.finish_scan_request(task_id)
                    self._fail_task(
                        task,
                        f"The Instagram browser did not finish this scan after {timeouts} "
                        f"waits.{hint or ' Check the ContentForge browser is open and logged in.'}"
                        " Then choose DISCOVER again.",
                    )
                    return
                task_store.record_event(task_id, "SCAN_TIMEOUT", f"wait {timeouts}")
                task_store.release(
                    task_id, self.worker_id,
                    reason="the browser did not finish this scan", event="SCAN_PENDING",
                )
                # Let every other row run before this scan is waited on again.
                self._scan_backoff[task_id] = time.monotonic() + self.scan_retry_after
                self._write(
                    task, "QUEUED",
                    "Waiting for the dedicated Instagram browser to finish this scan."
                    + hint,
                    command="DISCOVER",
                )
                return

        instagram.clear_scan_result(task_id)
        if instagram.scan_result_expired(result):
            self._fail_task(task, "scan result expired")
            return
        status = str(result.get("status") or "").lower()
        items = list(result.get("items") or [])
        message = str(result.get("message") or "")
        if status != "scanned":
            self._fail_task(task, message or "The profile scan failed.")
            return
        if not items:
            # A fully scanned profile is a finished task, not a failure.
            result_text = message or "Profile scan: no new links."
            content_ids = acquisition.merge_row_content_ids(get_assets(), task.get("content_ids"), [])
            if task_store.complete(task_id, self.worker_id, result=result_text, content_ids=content_ids):
                self._write(task, "IMPORTED", result_text, content_ids=content_ids, command="")
            return

        # The requested creator owns every asset from this profile (§10).
        creator = instagram.profile_username(url)
        if creator:
            for item in items:
                item.setdefault("requested_creator", creator)
        try:
            imported = acquisition.import_items(items)
        except Exception as exc:  # noqa: BLE001
            self._fail_task(task, str(exc))
            return

        content_ids = acquisition.merge_row_content_ids(
            get_assets(), task.get("content_ids"), imported["ids"])
        result_text = (
            f"Profile scan: {len(items)} links · {imported['added']} new · "
            f"{imported['skipped']} already catalogued"
        )
        if result.get("note"):
            result_text += f" · {result['note']}"
        if task_store.complete(
            task_id, self.worker_id, result=result_text, content_ids=content_ids
        ):
            self._write(task, "IMPORTED", result_text, content_ids=content_ids, command="")
            self._mirror_catalogue(content_ids)

    def _row_assets(self, task):
        return media.assets_for_row(get_assets(), task.get("source_url"), task.get("content_ids"))

    def _run_delete(self, task) -> None:
        """INBOX DELETE: remove the media of everything this row stands for."""
        scope = self._row_assets(task)
        if not scope:
            self._fail_task(task, "Nothing from this row is in the library yet. Run DISCOVER first.")
            return
        summary = media.remove_media_for(scope)
        result = media.describe_removal(summary)
        if task_store.complete(task["task_id"], self.worker_id, result=result):
            self._write(task, "MEDIA REMOVED", result, command="")
            self._mirror_catalogue(ui_tasks.content_ids_for([a["id"] for a in scope]))

    def _run_force_download(self, task) -> None:
        """INBOX FORCE DOWNLOAD: requeue removed media for this row, then download."""
        scope = self._row_assets(task)
        if not scope:
            self._fail_task(task, "Nothing from this row is in the library yet. Run DISCOVER first.")
            return
        queued = media.requeue(scope)
        if not queued:
            result = f"Nothing to download: all {len(scope)} post(s) from this row are on this PC"
            if task_store.complete(task["task_id"], self.worker_id, result=result):
                self._write(task, "DOWNLOADED", result, command="")
            return
        content_ids = ", ".join(ui_tasks.content_ids_for([a["id"] for a in queued]))
        if not task_store.set_content_ids(task["task_id"], self.worker_id, content_ids):
            return
        self._mirror_catalogue(content_ids)
        # The rest is an ordinary download; later batches run as DOWNLOAD.
        self._run_download({**task, "content_ids": content_ids})

    def _run_download(self, task, only_failed=False) -> None:
        task_id = task["task_id"]
        content_ids = str(task.get("content_ids") or "")
        wanted = [value.strip() for value in content_ids.split(",") if value.strip()]
        if not wanted:
            # Contract §9 I5: never re-discover from a DOWNLOAD row.
            self._fail_task(task, "No Content IDs on this row. Run DISCOVER first.")
            return

        assets = acquisition.select_assets(get_assets(), wanted)
        if not assets:
            self._fail_task(task, "No catalogue row matches this task's Content IDs.")
            return

        # A profile or channel row stands for every post of that creator, not
        # only the few IDs the last DISCOVER wrote into the cell. Without this a
        # profile with 80 queued posts downloaded 2 and reported "all done".
        scope = (media.assets_for_row(get_assets(), task.get("source_url"), content_ids)
                 if task.get("sheet_row") and not only_failed else [])
        if len(scope) > len(assets):
            content_ids = ", ".join(ui_tasks.content_ids_for([a["id"] for a in scope]))
            wanted = [value.strip() for value in content_ids.split(",") if value.strip()]
            assets = acquisition.select_assets(get_assets(), wanted)

        # A new DOWNLOAD on a row with nothing left but failures means "try
        # again". It used to repeat the old failure without trying anything.
        statuses = {str(a.get("status") or "").lower() for a in assets}
        if only_failed or ("failed" in statuses and "queued" not in statuses):
            for asset in assets:
                if str(asset.get("status") or "").lower() == "failed":
                    update_asset_status(asset["id"], "Queued", error=None)
            assets = acquisition.select_assets(get_assets(), wanted)

        pending = [a for a in assets if str(a.get("status") or "").lower() == "queued"]
        if not pending:
            removed = sum(1 for a in assets if str(a.get("status") or "") == media.MEDIA_REMOVED)
            result = f"All {len(assets)} item(s) already downloaded"
            if removed:
                result += (f" ({removed} with media removed; choose FORCE DOWNLOAD"
                           " to get them again)")
            if task_store.complete(task_id, self.worker_id, result=result):
                self._write(task, "DOWNLOADED", result, content_ids=content_ids, command="")
            return

        batch_size = self.batch_size_for_tasks()
        batch = pending[:batch_size]
        self._write(
            task, "DOWNLOADING",
            f"Processing batch of {len(batch)} · configured batch size {batch_size}",
            content_ids=content_ids, command="DOWNLOAD",
        )

        stop = {}

        def should_stop():
            if not task_store.renew_lease(task_id, self.worker_id):
                stop["reason"] = "LEASE_LOST"
                return True
            try:
                live = next(
                    (row for row in sheet_tasks.read_inbox() if str(row.get("Task ID") or "") == task_id),
                    None,
                )
            except Exception:  # noqa: BLE001 - a read failure must not abort a batch
                self.log.exception("could not read the inbox while downloading; continuing")
                live = None
            if live and str(live.get("Command") or "").strip().upper() == "CANCEL":
                stop["reason"] = "CANCEL"
                return True
            control = self.control()
            if control != "RUN":
                stop["reason"] = control
                return True
            return False

        acquisition.run_batch(batch, should_stop=should_stop, pause=2.0)

        if stop:
            reason = stop.get("reason")
            if reason == "CANCEL":
                task_store.cancel(task_id)
                self._write(
                    task, "CANCELLED",
                    "Cancelled between files; completed downloads are retained and "
                    "remaining items stay queued.",
                    content_ids=content_ids, command="",
                )
            elif reason in {"PAUSE", "STOP"}:
                task_store.release(task_id, self.worker_id, reason=f"control is {reason}")
                self._write(
                    task, "PAUSED" if reason == "PAUSE" else "STOPPED",
                    "Stopped between files; remaining items remain queued.",
                    content_ids=content_ids, command="DOWNLOAD",
                )
            else:
                self.log.info("task %s lost its lease; no result written", task_id)
            return

        self._finish_download(task, assets, content_ids)

    def _finish_download(self, task, assets, content_ids) -> None:
        task_id = task["task_id"]
        refreshed = acquisition.select_assets(get_assets(), content_ids.split(","))
        total = len(assets)
        downloaded = sum(1 for a in refreshed if str(a.get("status") or "").lower() == "downloaded")
        failed = sum(1 for a in refreshed if str(a.get("status") or "").lower() == "failed")
        pending = sum(1 for a in refreshed if str(a.get("status") or "").lower() == "queued")

        if pending:
            task_store.release(task_id, self.worker_id, reason=f"{pending} items remain", event="BATCHED")
            self._write(
                task, "DOWNLOADING",
                f"Downloaded {downloaded}/{total} · {pending} remaining · {failed} failed",
                content_ids=content_ids.strip(), command="DOWNLOAD",
            )
        elif failed:
            # Everything failing usually means the site changed: look for an update.
            self._batch_all_failed = downloaded == 0
            error = f"Downloaded {downloaded}/{total} · {failed} failed"
            if task_store.fail(task_id, self.worker_id, error):
                self._write(task, "FAILED", error, content_ids=content_ids, command="")
        else:
            result = f"Downloaded {downloaded}/{total} successfully"
            if task_store.complete(task_id, self.worker_id, result=result):
                self._write(task, "DOWNLOADED", result, content_ids=content_ids, command="")
        self._mirror_catalogue(content_ids)

    def _wait(self, seconds) -> None:
        """Sleep in slices so a stop signal and the heartbeat stay responsive."""
        deadline = time.monotonic() + float(seconds)
        next_beat = time.monotonic() + HEARTBEAT_INTERVAL
        while not self.stop_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(remaining, 0.5))
            if time.monotonic() >= next_beat:
                self.heartbeat()
                next_beat = time.monotonic() + HEARTBEAT_INTERVAL

    def run_forever(self) -> None:
        while not self.stop_event.is_set():
            self.tick()
            self._wait(self.poll_interval)


def build_parser():
    parser = argparse.ArgumentParser(description="ContentForge detached worker")
    parser.add_argument("--once", action="store_true", help="run a single pass and exit")
    parser.add_argument("--dry-run", action="store_true",
                        help="reconcile and report without writing to the sheet or the queue")
    parser.add_argument("--poll", type=float, default=DEFAULT_POLL,
                        help=f"seconds between passes (default {DEFAULT_POLL:.0f})")
    parser.add_argument("--replace", type=int, metavar="PID",
                        help="take over from this worker once it has ended (used after an update)")
    parser.add_argument("--log-level", default="INFO", help="DEBUG, INFO, WARNING, ERROR")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    # Under pythonw (the logon task) there is no console; log to the file only.
    logger = configure_logging(level=args.log_level, console=sys.stderr is not None)
    if args.replace and updates.hand_over(args.replace, worker_alive):
        return 0
    worker = Worker(poll_interval=args.poll, dry_run=args.dry_run, logger=logger)
    if not worker.start():
        return 1
    worker.install_signal_handlers()
    try:
        if args.once:
            worker.tick()
        else:
            worker.run_forever()
    except KeyboardInterrupt:
        worker.stop_event.set()
    finally:
        worker.stop()
    if worker.restart_requested:
        updates.spawn_successor()
    return 0


if __name__ == "__main__":
    sys.exit(main())

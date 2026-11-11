"""The detached ContentForge worker (contract §4, §8; plan D4).

One process owns polling and acquisition, so closing the Streamlit tab no
longer stops remote work. The worker takes an exclusive lock, writes a
heartbeat every ten seconds, and keeps a rotating log.

``--dry-run`` reads the sheet and reports what it would do, writing nothing to
the Sheet and nothing to the queue. Command execution is added in Task 14; this
module is deliberately safe to launch before then: it will reconcile and report,
never claim work it cannot finish.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

import sheet_tasks
import sheets_sync
import task_store

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
LOGS = ROOT / "logs"
LOCK_FILE = DATA / "worker.lock"
HEARTBEAT_FILE = DATA / "worker_heartbeat.json"
LOG_FILE = LOGS / "worker.log"

HEARTBEAT_INTERVAL = 10.0
DEFAULT_POLL = 15.0
STILL_ACTIVE = 259
READY_STATUSES = ("RECEIVED", "QUEUED", "STALLED")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def pid_alive(pid) -> bool:
    """True when a process with this PID exists.

    Windows has no signal 0, so the process handle is opened with the smallest
    right that answers the question. A stale lock is the normal outcome of a
    crash, not an error.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def write_json_atomic(path, payload) -> None:
    """Write a small state file without ever exposing a half-written one."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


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
                if pid and self.pid_checker(pid):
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
    if console:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        logger.addHandler(stream_handler)
    logger.propagate = False
    return logger


class Worker:
    """Poll, reconcile and (from Task 14) execute one task at a time."""

    def __init__(self, *, poll_interval=DEFAULT_POLL, dry_run=False, remote_enabled=None,
                 lock_path=LOCK_FILE, heartbeat_path=HEARTBEAT_FILE, logger=None):
        self.poll_interval = float(poll_interval)
        self.dry_run = bool(dry_run)
        self.remote_enabled = (
            sheets_sync.TOKEN_FILE.exists() if remote_enabled is None else bool(remote_enabled)
        )
        self.worker_id = f"worker-{os.getpid()}"
        self.lock = WorkerLock(lock_path)
        self.heartbeat_path = Path(heartbeat_path)
        self.log = logger or logging.getLogger("contentforge.worker")
        self.stop_event = threading.Event()
        self.started_at = now_iso()
        self.status = "NEW"
        self.started = False
        self.queue_depth = 0
        self.current_task = None
        self.last_error = None
        self.last_summary = {}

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
            "updated_at": now_iso(),
            "updated_at_epoch": time.time(),
            "status": self.status,
            "queue_depth": self.queue_depth,
            "current_task": self.current_task,
            "last_error": self.last_error,
            "dry_run": self.dry_run,
            "remote_enabled": self.remote_enabled,
            "poll_interval": self.poll_interval,
        }
        payload.update(extra)
        write_json_atomic(self.heartbeat_path, payload)

    # -- one pass -----------------------------------------------------------

    def tick(self):
        """Reconcile the sheet, reap stalls, report the queue. Never claims."""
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
            except Exception as exc:  # noqa: BLE001 - the worker must survive one bad poll
                self.last_error = f"reconcile failed: {exc}"[:2000]
                self.log.exception("reconcile failed")

        reaped = []
        if not self.dry_run:
            try:
                reaped = task_store.reap_expired()
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"reaper failed: {exc}"[:2000]
                self.log.exception("lease reaper failed")

        ready = task_store.list_tasks(list(READY_STATUSES), limit=10000)
        self.queue_depth = len(ready)
        self.current_task = None
        self.heartbeat(status="IDLE", reaped=reaped)
        self.last_summary = {"reconcile": summary, "reaped": reaped, "queue_depth": self.queue_depth}
        self.log.info("queue ready=%d reaped=%d", self.queue_depth, len(reaped))
        return self.last_summary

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
    parser.add_argument("--log-level", default="INFO", help="DEBUG, INFO, WARNING, ERROR")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    logger = configure_logging(level=args.log_level)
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
    return 0


if __name__ == "__main__":
    sys.exit(main())

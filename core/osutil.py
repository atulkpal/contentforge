"""Process and state-file helpers shared by the worker, the browser and the UI.

Both answer questions that behave differently on Windows: whether a PID is
alive (``os.kill(pid, 0)`` sends CTRL+C there, and fails outright from a
process without a console, such as ``pythonw``), and whether a file can be
replaced (``os.replace`` fails while another process has the target open).
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

# Console tools (gallery-dl, ffprobe, a python.exe helper) started from the
# windowless worker would each open a console that flashes up and steals the
# focus. Every child process ContentForge starts passes this flag.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
STILL_ACTIVE = 259
# A process may start a moment before it records its start time, and clock
# rounding differs between the two sources.
START_SLACK = 5.0
REPLACE_ATTEMPTS = 20
REPLACE_PAUSE = 0.05


def process_started_at(pid):
    """When the process with this PID was created, as epoch seconds, or None."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return None
    try:
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not ctypes.windll.kernel32.GetProcessTimes(
            handle, ctypes.byref(created), ctypes.byref(exited),
            ctypes.byref(kernel), ctypes.byref(user),
        ):
            return None
        ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
        return ticks / 10_000_000 - 11_644_473_600  # FILETIME epoch is 1601
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def pid_alive(pid, started_at_epoch=None) -> bool:
    """True when a process with this PID exists.

    Windows has no signal 0, so the process handle is opened with the smallest
    right that answers the question. A stale PID is the normal outcome of a
    crash, not an error.

    Windows reuses PIDs, so after a crash an unrelated program can hold the
    old PID. When ``started_at_epoch`` (the time the process recorded at
    startup) is given, a process created after that moment is a newcomer and
    does not count.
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
            if code.value != STILL_ACTIVE:
                return False
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
        if started_at_epoch:
            created = process_started_at(pid)
            try:
                if created is not None and created > float(started_at_epoch) + START_SLACK:
                    return False
            except (TypeError, ValueError):
                pass
        return True
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def replace_with_retry(source, target, attempts=REPLACE_ATTEMPTS, pause=REPLACE_PAUSE) -> None:
    """``os.replace`` that waits out a reader holding ``target`` open.

    On Windows the replace fails with ``PermissionError`` for the moment
    another process (the UI reading the heartbeat) has the file open.
    """
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(pause)


def write_json_atomic(path, payload, *, fsync=True) -> None:
    """Write a small state file without ever exposing a half-written one."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # One temporary per process, so two writers never share a half file.
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with open(temporary, "w", encoding="utf-8") as stream:
        stream.write(json.dumps(payload, indent=2, ensure_ascii=False))
        stream.flush()
        if fsync:
            # Without this a power cut can leave the file full of zero bytes.
            os.fsync(stream.fileno())
    try:
        replace_with_retry(temporary, path)
    except OSError:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise

"""Find updates for the downloaders, and install them once the user says yes.

Instagram and YouTube change often, and an old downloader then fails on every
post. The worker looks on PyPI (the official package index) once a day, says
so in the Sheet and the app, and installs nothing until the user approves:
Global Command ``UPDATE`` in the Sheet, or the button in the app.

Only the version numbers PyPI publishes are read; nothing about the user, the
PC or the library is sent. ``"update_check": false`` in data/config.json turns
the daily look off.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from importlib import metadata
from pathlib import Path

import config
from core.osutil import NO_WINDOW, pid_alive, write_json_atomic

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "data" / "updates.json"
REQUEST_FILE = ROOT / "data" / "update_request.json"
TOOLS = {"yt-dlp": "yt-dlp[default]", "gallery-dl": "gallery-dl"}  # name -> what pip installs
CHECK_INTERVAL = 24 * 3600.0
RECHECK_INTERVAL = 3600.0  # after a failed look, or when a whole batch failed
INSTALL_TIMEOUT = 600
TASK_NAME = "ContentForge Worker"
VERSION_RE = re.compile(r"\d+(\.\d+)+")


def _read(path) -> dict:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _key(version):
    return tuple(int(part) for part in str(version).split("."))


def installed_version(name) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return ""


def latest_version(name) -> str:
    """The newest stable version on PyPI."""
    request = urllib.request.Request(
        f"https://pypi.org/pypi/{name}/json", headers={"User-Agent": "ContentForge"})
    with urllib.request.urlopen(request, timeout=10) as response:
        version = str(json.load(response)["info"]["version"])
    if not VERSION_RE.fullmatch(version):
        raise ValueError(f"unexpected version for {name}: {version[:40]!r}")
    return version


# -- looking ------------------------------------------------------------------

def check_due(urgent=False) -> bool:
    if config.load().get("update_check") is False:
        return False
    state = _read(STATE_FILE)
    gap = RECHECK_INTERVAL if urgent or state.get("check_failed") else CHECK_INTERVAL
    age = time.time() - float(state.get("checked_at") or 0)
    return age < 0 or age >= gap


def check() -> dict:
    """Ask PyPI and remember the answer. Raises when PyPI cannot be reached."""
    state = {**_read(STATE_FILE), "checked_at": time.time(), "check_failed": True}
    try:
        state["latest"] = {name: latest_version(name) for name in TOOLS}
        state["check_failed"] = False
    finally:
        write_json_atomic(STATE_FILE, state, fsync=False)
    return available()


def available() -> dict:
    """``{name: (installed, latest)}`` for each tool that is behind."""
    found = {}
    latest = _read(STATE_FILE).get("latest")
    for name in TOOLS if isinstance(latest, dict) else ():
        have, new = installed_version(name), str(latest.get(name) or "")
        try:
            if have and VERSION_RE.fullmatch(new) and _key(new) > _key(have):
                found[name] = (have, new)
        except ValueError:
            continue  # a hand-installed development build: leave it alone
    return found


def describe(found) -> str:
    return ", ".join(f"{name} {have} → {new}" for name, (have, new) in found.items())


def last_result() -> str:
    return str(_read(STATE_FILE).get("result") or "")


def record_result(text) -> None:
    write_json_atomic(STATE_FILE, {**_read(STATE_FILE), "result": str(text), "result_at": time.time()})


# -- the app's yes --------------------------------------------------------------

def request_install() -> None:
    write_json_atomic(REQUEST_FILE, {"requested_at": time.time()}, fsync=False)


def install_requested() -> bool:
    return REQUEST_FILE.exists()


def clear_request() -> None:
    try:
        REQUEST_FILE.unlink()
    except FileNotFoundError:
        pass


# -- installing -------------------------------------------------------------------

def _python() -> str:
    """The console interpreter of this environment (the worker runs pythonw)."""
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return str(console if console.is_file() else exe)


def _run(*args):
    return subprocess.run(
        [_python(), *args], cwd=str(ROOT), stdin=subprocess.DEVNULL, capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=INSTALL_TIMEOUT, creationflags=NO_WINDOW)


def _pip_install(versions) -> None:
    done = _run("-m", "pip", "install", "--disable-pip-version-check", "--no-input",
                *(f"{TOOLS[name]}=={version}" for name, version in versions.items()))
    if done.returncode:
        raise RuntimeError((done.stderr or done.stdout or "pip failed").strip()[-600:])


def _verify(versions) -> None:
    """A fresh interpreter must load both tools at the versions asked for."""
    done = _run("-c", "import json, yt_dlp, gallery_dl.version as g; "
                      "print(json.dumps({'yt-dlp': yt_dlp.version.__version__, 'gallery-dl': g.__version__}))")
    if done.returncode:
        raise RuntimeError((done.stderr or "the updated tools do not start").strip()[-600:])
    loaded = json.loads(done.stdout.strip().splitlines()[-1])
    for name, version in versions.items():
        if _key(loaded[name]) != _key(version):
            raise RuntimeError(f"{name} is {loaded[name]}, expected {version}")


def install(found) -> None:
    """Install ``found``; put the old versions back when anything goes wrong."""
    new = {name: versions[1] for name, versions in found.items()}
    old = {name: versions[0] for name, versions in found.items()}
    try:
        _pip_install(new)
        _verify(new)
    except Exception as exc:
        try:
            _pip_install(old)
            _verify(old)
        except Exception as undo:  # noqa: BLE001
            raise RuntimeError(f"{exc} (the old versions could not be put back: {undo})") from exc
        raise


# -- restarting ---------------------------------------------------------------------

def spawn_successor() -> None:
    """Start the worker that takes over once this process has ended.

    Python keeps the old downloader in memory, so an update needs a new process.
    """
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        [sys.executable, str(ROOT / "worker.py"), "--replace", str(os.getpid())], cwd=str(ROOT),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=flags, close_fds=True)


def hand_over(old_pid, alive, wait=60.0, grace=20.0, sleep=time.sleep) -> bool:
    """Wait for the old worker to end, then let the logon task start the new one.

    True when the task did; False means the caller should be the worker itself
    (no logon task on this PC).
    """
    deadline = time.monotonic() + wait
    while pid_alive(old_pid) and time.monotonic() < deadline:
        sleep(0.5)
    sleep(2)  # Task Scheduler needs a moment to notice that its task ended
    if os.name != "nt":
        return False
    started = subprocess.run(["schtasks", "/Run", "/TN", TASK_NAME], stdin=subprocess.DEVNULL,
                             capture_output=True, creationflags=NO_WINDOW)
    if started.returncode:
        return False
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if alive():
            return True
        sleep(1)
    return False

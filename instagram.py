"""Instagram acquisition: browser-assisted profile discovery + gallery-dl media downloads.
The browser uses a dedicated local Chrome profile; login/session data never leaves this PC.
"""
import json, re, shutil, subprocess, time, os, uuid
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
DATA_ROOT = ROOT / "data"
DOWNLOAD_ROOT = ROOT / "downloads"
BROWSER_PROFILE = DATA_ROOT / "instagram_browser_profile"
SESSION_COOKIES = DATA_ROOT / "instagram_session_cookies.txt"
MEDIA_EXTS = {".mp4", ".m4v", ".mov", ".webm", ".jpg", ".jpeg", ".png", ".webp", ".gif"}
SHORTCODE_RE = re.compile(r"instagram\.com/(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)")
SCAN_REQUEST_DIR = "scan_requests"
SCAN_RESULT_DIR = "scan_results"
SCAN_RESULT_TTL = 30 * 60  # contract §6.4: an older result is discarded unread

class InstagramError(RuntimeError):
    pass

def is_instagram_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "instagram.com" or host.endswith(".instagram.com")

def is_profile_url(url: str) -> bool:
    parts = [x for x in urlparse(url).path.split("/") if x]
    return len(parts) == 1 and parts[0].lower() not in {"p", "reel", "reels", "tv", "stories", "explore"}

def _write_netscape_cookies(cookies, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Netscape HTTP Cookie File"]
    for c in cookies:
        domain = c.get("domain", "")
        include_subdomains = "TRUE" if domain.startswith(".") else "FALSE"
        secure = "TRUE" if c.get("secure") else "FALSE"
        expires = int(c.get("expires", 0) or 0)
        lines.append("\t".join([domain, include_subdomains, c.get("path", "/"), secure, str(expires), c.get("name", ""), c.get("value", "")]))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try: path.chmod(0o600)
    except OSError: pass

def _worker_paths():
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    return DATA_ROOT / "instagram_browser_state.json", DATA_ROOT / "instagram_browser_control.json", DATA_ROOT / "instagram_browser_worker.log"


def _scan_paths(create=True):
    """Request and result folders beside the browser state file.

    Deriving them from ``_worker_paths`` keeps tests and non-default data
    folders self-contained: patching the browser paths moves the scan files too.
    """
    state_path, _, _ = _worker_paths()
    request_dir = state_path.parent / SCAN_REQUEST_DIR
    result_dir = state_path.parent / SCAN_RESULT_DIR
    if create:
        request_dir.mkdir(parents=True, exist_ok=True)
        result_dir.mkdir(parents=True, exist_ok=True)
    return request_dir, result_dir


def profile_username(url: str) -> str:
    """The profile handle in ``instagram.com/<handle>/``, or an empty string."""
    parts = [part for part in urlparse(str(url or "")).path.split("/") if part]
    return parts[0].lstrip("@") if len(parts) == 1 else ""


def request_scan(task_id: str, url: str | None = None, limit: int = 50):
    """Queue one browser request under its own task ID (contract §6).

    A later request for the same task replaces the earlier one but keeps its
    place in the queue, and any result left over from a previous run is
    removed so it can never be mistaken for the fresh scan.
    """
    task_id = str(task_id or "").strip()
    if not task_id:
        raise InstagramError("A browser scan needs a task id.")
    request_dir, result_dir = _scan_paths()
    try:
        (result_dir / f"{task_id}.json").unlink()
    except FileNotFoundError:
        pass
    request_path = request_dir / f"{task_id}.json"
    requested_at = time.time()
    try:
        earlier = json.loads(request_path.read_text(encoding="utf-8"))
        requested_at = float(earlier.get("requested_at") or requested_at)
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    payload = {
        "task_id": task_id,
        "url": url,
        "limit": int(limit),
        "requested_at": requested_at,
    }
    _write_browser_state(request_path, payload)
    return payload


def read_scan_requests():
    """Every queued scan request, oldest first."""
    request_dir, _ = _scan_paths(create=False)
    requests = []
    for path in request_dir.glob("*.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        payload.setdefault("task_id", path.stem)
        payload.setdefault("requested_at", path.stat().st_mtime)
        requests.append(payload)
    return sorted(requests, key=lambda item: float(item.get("requested_at") or 0))


def next_scan_request():
    """The oldest request that has no result yet, or ``None``.

    Answered requests are removed here, so a crash mid-scan leaves the request
    on disk for the next browser worker to pick up.
    """
    request_dir, result_dir = _scan_paths(create=False)
    for payload in read_scan_requests():
        task_id = str(payload.get("task_id") or "")
        if not task_id:
            continue
        if (result_dir / f"{task_id}.json").exists():
            try:
                (request_dir / f"{task_id}.json").unlink()
            except FileNotFoundError:
                pass
            continue
        return payload
    return None


def write_scan_result(task_id: str, status: str, message: str, items=None):
    """Publish one scan's outcome under its task ID."""
    _, result_dir = _scan_paths()
    payload = {
        "task_id": str(task_id),
        "status": str(status),
        "message": str(message or ""),
        "items": list(items or []),
        "completed_at": time.time(),
    }
    _write_browser_state(result_dir / f"{str(task_id)}.json", payload)
    return payload


def read_scan_result(task_id: str):
    """The result for exactly this task, or ``None``."""
    _, result_dir = _scan_paths(create=False)
    path = result_dir / f"{str(task_id)}.json"
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict) or str(payload.get("task_id") or "") != str(task_id):
        return None
    return payload


def scan_result_expired(result, now=None) -> bool:
    """True when a result is older than ``SCAN_RESULT_TTL`` (contract §6.4)."""
    try:
        completed = float((result or {}).get("completed_at"))
    except (TypeError, ValueError):
        return True
    return (time.time() if now is None else now) - completed > SCAN_RESULT_TTL


def browser_is_down() -> bool:
    """The browser worker reported a failure or closed, and its process is gone.

    A transient ``error`` status from one scan is not enough: that error was
    already written to the scan's own result file, and the browser keeps
    serving the queue.
    """
    current = get_browser_state()
    status = str(current.get("status") or "").lower()
    return status in {"error", "closed"} and not _worker_is_alive(current)


def clear_scan_result(task_id: str) -> None:
    _, result_dir = _scan_paths(create=False)
    try:
        (result_dir / f"{str(task_id)}.json").unlink()
    except FileNotFoundError:
        pass


def finish_scan_request(task_id: str) -> None:
    request_dir, _ = _scan_paths(create=False)
    try:
        (request_dir / f"{str(task_id)}.json").unlink()
    except FileNotFoundError:
        pass


def get_browser_state():
    state_path, _, _ = _worker_paths()
    if not state_path.exists():
        return {"status": "stopped", "message": "No Instagram browser session is running."}
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        state = {"status": "unknown", "message": "Could not read browser status."}
    # Automatic Sheets-driven scans are handled by the dedicated Playwright worker.
    # The extension bridge is intentionally reserved for the separate manual workflow.
    return state


def _write_browser_state(state_path: Path, state: dict):
    """Write state atomically so the app and worker never read partial JSON."""
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = state_path.with_suffix(state_path.suffix + ".tmp")
    temp_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp_path, state_path)


def _worker_is_alive(state: dict) -> bool:
    """Check the Python worker PID; older releases stored it as browser_pid."""
    raw_pid = state.get("worker_pid") or state.get("browser_pid")
    try:
        pid = int(raw_pid)
        if pid <= 0:
            return False
        os.kill(pid, 0)
        return True
    except PermissionError:
        # The process exists, but Windows denied the liveness probe.
        return True
    except (TypeError, ValueError, OSError):
        return False


def start_browser_session(url: str | None = None, limit: int = 50):
    """Launch/reuse the dedicated ContentForge worker, rejecting stale state files."""
    import sys
    from subprocess import Popen, DEVNULL

    state_path, control_path, log_path = _worker_paths()
    current = get_browser_state()
    # ``closing`` counts as live: launching a second worker against a Chrome
    # that is shutting down would fail; the worker relaunches once it is gone.
    reusable_statuses = {"starting", "ready", "scanned", "login_required", "closing"}

    # A status file can outlive its process. Only reuse it when its worker PID
    # still exists; otherwise the old early-return left Sheets jobs stuck forever.
    if current.get("status") in reusable_statuses and _worker_is_alive(current):
        return current

    worker_script = ROOT / "instagram_worker.py"
    if not worker_script.is_file():
        message = f"Instagram browser worker not found: {worker_script}"
        _write_browser_state(state_path, {"status": "error", "message": message})
        raise InstagramError(message)

    _write_browser_state(state_path, {
        "status": "starting",
        "message": "Starting installed Google Chrome with a dedicated ContentForge profile…",
        "limit": int(limit),
    })
    _write_browser_state(control_path, {"action": None})

    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as log:
            log.write(f"\\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] Launching Instagram worker; limit={int(limit)}\\n")
            log.flush()
            process = Popen(
                [sys.executable, str(worker_script), "--limit", str(int(limit))],
                cwd=str(ROOT),
                stdin=DEVNULL,
                stdout=log,
                stderr=log,
                creationflags=flags,
                start_new_session=(os.name != "nt"),
            )

        # The worker may already have updated status. Merge the PID rather than
        # overwriting a faster startup transition such as ready/error.
        latest = get_browser_state()
        latest["worker_pid"] = process.pid
        if latest.get("status") not in {"ready", "scanned", "login_required", "error", "closed"}:
            latest["status"] = "starting"
        _write_browser_state(state_path, latest)
        return latest
    except Exception as exc:
        message = f"Could not launch Instagram browser worker: {exc}"
        try:
            with open(log_path, "a", encoding="utf-8") as log:
                log.write(f"\\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] STARTUP ERROR: {message}\\n")
            _write_browser_state(state_path, {"status": "error", "message": message})
        except OSError:
            pass
        raise InstagramError(message) from exc


def send_browser_action(action: str, url: str | None = None, task_id: str | None = None):
    """Ask the dedicated browser to scan.

    Scans are queued under a task ID so two requests never share a slot. The
    old single control file is kept for ``close`` only.
    """
    if action not in {"scan", "scan_profile", "close"}:
        raise InstagramError("Unsupported browser action.")
    if action in {"scan", "scan_profile"}:
        request_scan(task_id or uuid.uuid4().hex, url=url)
        return
    _, control_path, _ = _worker_paths()
    control_path.write_text(json.dumps({"action": action, "requested_at": time.time()}), encoding="utf-8")


def request_automatic_profile_scan(url: str, limit: int = 50, task_id: str | None = None):
    """Ask the installed ContentForge Chrome worker to scan a profile automatically."""
    if not is_profile_url(url):
        raise InstagramError("The submitted Instagram URL is not a profile URL.")
    state = start_browser_session(limit=limit)
    if str(state.get("status", "")).lower() in {"error", "closed"}:
        raise InstagramError(state.get("message", "Instagram Chrome worker could not start."))
    # The dedicated worker owns this request and navigates directly to the URL.
    request_scan(task_id or uuid.uuid4().hex, url=url, limit=limit)
    return {
        "status": "scanning",
        "message": "Automatic profile scan queued for the dedicated ContentForge browser. Opening the requested profile…",
    }


def clear_browser_results():
    state_path, _, _ = _worker_paths()
    current = get_browser_state()
    current["result"] = []
    current["status"] = "ready"
    state_path.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")


def scan_instagram_profile(url: str, limit: int = 50, scroll_rounds: int = 18):
    raise InstagramError("Use the persistent ContentForge Chrome browser and scan the currently open Instagram profile.")

def _link_to_asset(url, username="Unknown Creator"):
    match = SHORTCODE_RE.search(url)
    if not match: raise InstagramError(f"Not a supported Instagram media URL: {url}")
    shortcode = match.group(1)
    kind = "Reel" if "/reel" in url else ("Video" if "/tv/" in url else "Post")
    row = {"id": shortcode, "shortcode": shortcode, "username": username, "subcategory": kind.lower(), "url": url}
    return {"platform":"Instagram", "creator":username, "title":f"Instagram {kind} {shortcode}", "source_url":url,
            "extractor_id":shortcode, "upload_date":None, "duration":None, "view_count":None,
            "description":None, "thumbnail":None, "metadata_json":json.dumps(row, ensure_ascii=False)}

def discover_instagram(url: str, limit: int = 50, use_chrome_cookies: bool = True, cookies_file: str | None = None):
    if is_profile_url(url):
        return scan_instagram_profile(url, limit)
    return [_link_to_asset(url)]

def _cmd_base(use_chrome_cookies: bool, cookies_file: str | None = None):
    exe = shutil.which("gallery-dl")
    if not exe: raise InstagramError("gallery-dl is not installed. Run: pip install -U gallery-dl")
    cmd = [exe, "--no-colors"]
    chosen = cookies_file if cookies_file and Path(cookies_file).is_file() else (str(SESSION_COOKIES) if SESSION_COOKIES.is_file() else None)
    if chosen:
        cmd += ["--cookies", str(Path(chosen).resolve())]
    elif use_chrome_cookies:
        cmd += ["--cookies-from-browser", "chrome"]
    return cmd

def download_instagram(asset: dict, use_chrome_cookies: bool = False, cookies_file: str | None = None) -> str:
    """Download one Instagram media URL to a shortcode-unique filename.

    The Chrome extension writes the authenticated session to SESSION_COOKIES.
    That local cookie file is preferred automatically; no browser cookie
    extraction is attempted by this downloader.
    """
    creator = (asset.get("creator") or "Unknown Creator").strip()
    safe = "".join(c if c.isalnum() or c in " ._-'"
                   else "_" for c in creator).strip(" .")[:80] or "Unknown Creator"
    target = DOWNLOAD_ROOT / "Instagram" / safe
    target.mkdir(parents=True, exist_ok=True)

    shortcode = str(asset.get("extractor_id") or asset.get("shortcode") or "").strip()
    if not shortcode:
        match = SHORTCODE_RE.search(asset.get("source_url", ""))
        shortcode = match.group(1) if match else ""
    if not shortcode:
        raise InstagramError("Cannot determine Instagram shortcode; refusing to use a shared filename.")

    # IMPORTANT: gallery-dl's {id} field is not populated for this Instagram
    # extractor result. Using it produced the same _None_1.mp4 for every Reel.
    # A literal shortcode prefix gives every post/Reel its own filename;
    # {num} still distinguishes carousel slides.
    filename_format = f"{shortcode}_{{num}}.{{extension}}"
    before = {p.resolve() for p in target.rglob("*") if p.is_file()}

    cmd = _cmd_base(use_chrome_cookies, cookies_file) + [
        "--directory", str(target),
        "--filename", filename_format,
        "--write-metadata",
        asset["source_url"],
    ]

    log_dir = ROOT / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "instagram_downloads.log"
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        proc = subprocess.run(
            cmd, cwd=ROOT, capture_output=True, text=True, timeout=900
        )
    except subprocess.TimeoutExpired as exc:
        with log_path.open("a", encoding="utf-8") as log:
            log.write(f"\n[{started}] TIMEOUT shortcode={shortcode} url={asset['source_url']}\n")
            log.write(str(exc) + "\n")
        raise InstagramError(f"Instagram download timed out for {shortcode}.") from exc

    # Log each attempt so future failures can be diagnosed without screenshots.
    with log_path.open("a", encoding="utf-8") as log:
        log.write(f"\n[{started}] shortcode={shortcode} creator={safe}\n")
        log.write(f"URL: {asset['source_url']}\n")
        log.write(f"Command: gallery-dl --directory {target} --filename {filename_format} --write-metadata [URL]\n")
        log.write(f"Exit code: {proc.returncode}\n")
        if proc.stdout:
            log.write("--- stdout ---\n" + proc.stdout[-12000:] + "\n")
        if proc.stderr:
            log.write("--- stderr ---\n" + proc.stderr[-12000:] + "\n")

    created = [
        p for p in target.rglob("*")
        if p.is_file()
        and p.resolve() not in before
        and p.suffix.lower() in MEDIA_EXTS
        and shortcode in p.name
    ]

    # A retry may encounter a file that already exists. If gallery-dl skips
    # it as already downloaded, accept that exact shortcode's existing media.
    if not created:
        created = [
            p for p in target.rglob("*")
            if p.is_file()
            and p.suffix.lower() in MEDIA_EXTS
            and p.stem.startswith(shortcode + "_")
        ]

    if not created:
        detail = (proc.stderr or proc.stdout or "No media file was produced.").strip()[-3000:]
        raise InstagramError(
            f"gallery-dl did not produce a media file for {shortcode} "
            f"(exit code {proc.returncode}). Details: {detail}"
        )

    # For carousels, return the newest media file; the full set remains in the
    # creator folder and is logged. Individual Reel/post URLs normally yield one.
    return str(max(created, key=lambda p: p.stat().st_mtime).resolve())

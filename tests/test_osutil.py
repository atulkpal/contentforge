"""Process liveness and state-file writes on Windows (review bugs #2 and #9)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import instagram
from core import osutil


def test_replace_waits_out_a_reader_holding_the_target(tmp_path, monkeypatch):
    target = tmp_path / "beat.json"
    real_replace = os.replace
    failures = {"left": 3}

    def busy_then_free(src, dst):
        if failures["left"]:
            failures["left"] -= 1
            raise PermissionError(5, "Access is denied")
        real_replace(src, dst)

    monkeypatch.setattr(osutil.os, "replace", busy_then_free)
    osutil.write_json_atomic(target, {"ok": 1}, fsync=False)

    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": 1}
    assert list(tmp_path.glob("*.tmp")) == []


def test_a_target_that_stays_busy_raises_and_leaves_no_temporary(tmp_path, monkeypatch):
    def always_busy(src, dst):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(osutil.os, "replace", always_busy)
    monkeypatch.setattr(osutil, "REPLACE_PAUSE", 0)
    with pytest.raises(PermissionError):
        osutil.write_json_atomic(tmp_path / "beat.json", {}, fsync=False)
    assert list(tmp_path.glob("*.tmp")) == []


def test_a_heartbeat_that_cannot_be_written_does_not_stop_the_worker(tmp_path, monkeypatch):
    import worker

    w = worker.Worker(heartbeat_path=tmp_path / "beat.json", lock_path=tmp_path / "lock",
                      remote_enabled=False)

    def busy(*args, **kwargs):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(worker, "write_json_atomic", busy)
    w.heartbeat(status="POLLING")  # must not raise


def test_browser_liveness_uses_the_process_handle_not_a_signal():
    assert instagram._worker_is_alive({"worker_pid": os.getpid()}) is True
    assert instagram._worker_is_alive({"browser_pid": os.getpid()}) is True
    assert instagram._worker_is_alive({"worker_pid": 0}) is False
    assert instagram._worker_is_alive({}) is False


@pytest.mark.skipif(os.name != "nt", reason="pythonw exists only on Windows")
def test_browser_liveness_works_from_a_process_without_a_console():
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.exists():
        pytest.skip("pythonw.exe not found next to the interpreter")
    root = Path(__file__).resolve().parents[1]
    code = (
        "import os, sys; sys.path.insert(0, %r); import instagram; "
        "open(sys.argv[1], 'w').write(str(instagram._worker_is_alive({'worker_pid': os.getppid()})))"
        % str(root)
    )
    out = Path(os.environ.get("TEMP", ".")) / f"cf_alive_{os.getpid()}.txt"
    try:
        subprocess.run([str(pythonw), "-c", code, str(out)], timeout=60, check=True, cwd=root)
        assert out.read_text() == "True"
    finally:
        out.unlink(missing_ok=True)

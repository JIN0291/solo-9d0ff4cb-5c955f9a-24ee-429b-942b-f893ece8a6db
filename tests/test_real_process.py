"""Integration tests against real processes and the real /proc.

Builds two .so versions, starts a Python ctypes worker that maps v1, then
exercises the real code paths: current mapping, same-path replacement (old
mapping becomes deleted/stale), process exit, and replacement *during* a scan.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.library import stat_disk_version
from app.models import ProcessState, ScanRequest
from app.scanner import run_scan

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo"
WORKER = DEMO / "worker.py"
pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def build_dir(tmp_path_factory):
    out = tmp_path_factory.mktemp("real-demo")
    subprocess.run(
        ["gcc", "-O2", "-fPIC", "-shared", "-DLIB_VERSION=1",
         "-o", str(out / "v1.so"), str(DEMO / "libdemo.c")],
        check=True,
    )
    subprocess.run(
        ["gcc", "-O2", "-fPIC", "-shared", "-DLIB_VERSION=2",
         "-o", str(out / "v2.so"), str(DEMO / "libdemo.c")],
        check=True,
    )
    lib = out / "libdemo.so"
    shutil.copy2(out / "v1.so", lib)
    return out, lib


def _start_worker(lib: Path) -> subprocess.Popen:
    proc = subprocess.Popen(
        [sys.executable, str(WORKER), str(lib)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    ready = proc.stdout.readline()
    assert ready.startswith("READY"), ready
    return proc


def _atomic_swap(src: Path, dst: Path) -> int:
    tmp = dst.with_name(dst.name + ".swap")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)
    return dst.stat().st_ino


def test_real_current_then_replaced_then_restarted(build_dir):
    out, lib = build_dir
    worker = _start_worker(lib)
    try:
        pid = worker.pid
        v1 = stat_disk_version(str(lib))

        # 1) freshly started -> current
        report = run_scan(ScanRequest(library_path=str(lib), pids=[pid]))
        proc = report.library.processes[0]
        assert proc.state == ProcessState.CURRENT, proc.detail
        assert report.baseline_disk_version.identity() == v1.identity()

        # 2) replace same path with a new inode
        new_inode = _atomic_swap(out / "v2.so", lib)
        assert new_inode != v1.inode

        report = run_scan(ScanRequest(library_path=str(lib), pids=[pid]))
        proc = report.library.processes[0]
        assert proc.needs_restart is True
        assert report.library.pids_needing_restart == [pid]
        # the still-mapped old file is now unlinked -> (deleted) in real maps
        assert any(g.deleted for g in proc.mappings), proc.mappings
        assert any(g.state.value == "deleted" for g in proc.mappings)

        # 3) restart the worker -> maps the new version, current again
        worker.send_signal(signal.SIGTERM)
        worker.wait(timeout=10)
        worker = _start_worker(lib)
        report = run_scan(ScanRequest(library_path=str(lib), pids=[worker.pid]))
        assert report.library.processes[0].state == ProcessState.CURRENT
    finally:
        if worker.poll() is None:
            worker.send_signal(signal.SIGTERM)
            worker.wait(timeout=10)


def test_real_process_exit_is_recheck(build_dir):
    _, lib = build_dir
    worker = _start_worker(lib)
    pid = worker.pid
    worker.send_signal(signal.SIGTERM)
    worker.wait(timeout=10)
    report = run_scan(ScanRequest(library_path=str(lib), pids=[pid]))
    assert report.library.processes[0].state == ProcessState.RECHECK
    assert "exited" in report.library.processes[0].recheck_reason


def test_real_replace_during_scan_rescans(build_dir, monkeypatch):
    out, lib = build_dir
    worker = _start_worker(lib)
    old_inode = lib.stat().st_ino
    try:
        calls = {"n": 0}
        import app.scanner as scanner

        real_stat = scanner.stat_disk_version

        def swap_once(path, hash_content=False):
            calls["n"] += 1
            if calls["n"] == 2:  # post-scan stat of attempt 1
                _atomic_swap(out / "v2.so", lib)
            return real_stat(path, hash_content=hash_content)

        monkeypatch.setattr(scanner, "stat_disk_version", swap_once)
        report = run_scan(
            ScanRequest(library_path=str(lib), pids=[worker.pid], max_retries=2)
        )
        assert report.scan_attempts == 2
        assert report.stale is False
        assert len(report.rescan_reasons) == 1
        assert report.baseline_disk_version.inode == lib.stat().st_ino
        proc = report.library.processes[0]
        assert proc.needs_restart is True
        assert proc.mappings[0].inode == old_inode
    finally:
        if worker.poll() is None:
            worker.send_signal(signal.SIGTERM)
            worker.wait(timeout=10)


def test_real_content_hash_identity(build_dir):
    _, lib = build_dir
    worker = _start_worker(lib)
    try:
        report = run_scan(
            ScanRequest(library_path=str(lib), pids=[worker.pid], hash_content=True)
        )
        assert report.baseline_disk_version.sha256 is not None
        assert len(report.baseline_disk_version.sha256) == 64
    finally:
        worker.send_signal(signal.SIGTERM)
        worker.wait(timeout=10)

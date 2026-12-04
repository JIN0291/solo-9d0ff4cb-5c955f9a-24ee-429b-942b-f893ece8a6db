"""In-process demo helpers.

These endpoints exist solely so the whole workflow can be driven from the
Swagger UI at /docs:

1. start a long-lived worker that dlopen()s the demo library
2. scan it -> every mapping is current
3. atomically replace the library at the same path (new inode)
4. scan again -> the worker now shows deleted/stale mappings and needs a
   restart
5. stop and restart the worker -> mappings match the new inode
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import HTTPException
from pydantic import BaseModel

DEMO_DIR = Path(os.environ.get("DEMO_DIR", "/tmp/libcheck-demo"))
DEMO_DIR.mkdir(parents=True, exist_ok=True)
LIB_PATH = DEMO_DIR / "libdemo.so"
LIB_V1 = DEMO_DIR / "libdemo.v1.so"
LIB_V2 = DEMO_DIR / "libdemo.v2.so"
WORKER = Path(__file__).resolve().parent.parent / "demo" / "worker.py"


class DemoStatus(BaseModel):
    demo_dir: str
    lib_path: str
    lib_exists: bool
    lib_v1_exists: bool
    lib_v2_exists: bool
    workers: List[dict]


class StartWorkerResponse(BaseModel):
    pid: int
    ready_line: str


class ReplaceResponse(BaseModel):
    replaced_with: str
    lib_path: str
    new_inode: int
    old_inode: Optional[int]
    note: str


_workers: Dict[int, subprocess.Popen] = {}
_lock = threading.Lock()


def _ensure_libs() -> None:
    if not LIB_V1.exists() or not LIB_V2.exists():
        raise HTTPException(
            status_code=409,
            detail=(
                "demo libraries are not built yet; run "
                "demo/build_demo.sh (or the container entrypoint builds them on start)"
            ),
        )


def _worker_info(pid: int, proc: subprocess.Popen) -> dict:
    return {
        "pid": pid,
        "alive": proc.poll() is None,
        "returncode": proc.returncode,
    }


def status() -> DemoStatus:
    with _lock:
        # reap anything that exited on its own
        dead = [pid for pid, p in _workers.items() if p.poll() is not None]
        for pid in dead:
            _workers.pop(pid, None)
        return DemoStatus(
            demo_dir=str(DEMO_DIR),
            lib_path=str(LIB_PATH),
            lib_exists=LIB_PATH.exists(),
            lib_v1_exists=LIB_V1.exists(),
            lib_v2_exists=LIB_V2.exists(),
            workers=[_worker_info(pid, p) for pid, p in sorted(_workers.items())],
        )


def start_worker() -> StartWorkerResponse:
    _ensure_libs()
    if not LIB_PATH.exists():
        shutil.copy2(LIB_V1, LIB_PATH)
    with _lock:
        proc = subprocess.Popen(
            [sys.executable, str(WORKER), str(LIB_PATH)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        _workers[proc.pid] = proc
    # Wait for the READY banner so the caller knows the library is mapped.
    ready = proc.stdout.readline().strip() if proc.stdout else ""
    if proc.poll() is not None or not ready.startswith("READY"):
        with _lock:
            _workers.pop(proc.pid, None)
        raise HTTPException(
            status_code=500,
            detail=f"worker failed to start; output: {ready!r}",
        )
    return StartWorkerResponse(pid=proc.pid, ready_line=ready)


def replace_library() -> ReplaceResponse:
    """Atomically swap the on-disk file at the same path.

    rename(2) is atomic: existing processes keep their mapping to the old, now
    unlinked inode (maps shows ``(deleted)``), while new openers get the new
    inode.
    """
    _ensure_libs()
    old_inode = LIB_PATH.stat().st_ino if LIB_PATH.exists() else None
    shutil.copy2(LIB_V2, LIB_PATH.with_suffix(".so.tmp"))
    os.replace(LIB_PATH.with_suffix(".so.tmp"), LIB_PATH)
    new_inode = LIB_PATH.stat().st_ino
    return ReplaceResponse(
        replaced_with=str(LIB_V2),
        lib_path=str(LIB_PATH),
        new_inode=new_inode,
        old_inode=old_inode,
        note="same path, new inode; running workers still map the old deleted file",
    )


def stop_worker(pid: int) -> dict:
    with _lock:
        proc = _workers.get(pid)
        if proc is None:
            raise HTTPException(status_code=404, detail=f"unknown demo worker pid {pid}")
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        _workers.pop(pid, None)
    return {"pid": pid, "returncode": proc.returncode, "stopped": True}

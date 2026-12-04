"""FastAPI entrypoint.

Endpoints
---------
GET  /health
POST /scan                      — main report endpoint
GET  /demo/status               — demo library / worker state
POST /demo/workers              — start a worker that maps the demo library
POST /demo/replace-library      — atomically swap the library at the same path
POST /demo/workers/{pid}/stop   — stop a demo worker
"""
from __future__ import annotations

import os

from fastapi import FastAPI, HTTPException

from . import demo
from .models import ScanReport, ScanRequest
from .scanner import run_scan

app = FastAPI(
    title="Shared-library restart inspector",
    version="1.0.0",
    description=(
        "After a shared library is patched, report which Linux processes still "
        "run old code. Reads real /proc/<pid>/maps, distinguishes same-path old "
        "and new mappings by device number and inode, verifies mappings marked "
        "(deleted), marks processes that exit or whose PID is reused for "
        "re-check, and re-scans (or marks the report stale) if the on-disk "
        "version changes during the scan."
    ),
)


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "proc_root": os.environ.get("PROC_ROOT", "/proc")}


@app.post("/scan", response_model=ScanReport, tags=["scan"])
def scan(req: ScanRequest) -> ScanReport:
    if not os.path.isabs(req.library_path):
        raise HTTPException(
            status_code=422,
            detail=f"library_path must be absolute, got: {req.library_path!r}",
        )
    return run_scan(req)


@app.get("/demo/status", response_model=demo.DemoStatus, tags=["demo"])
def demo_status() -> demo.DemoStatus:
    return demo.status()


@app.post("/demo/workers", response_model=demo.StartWorkerResponse, tags=["demo"])
def demo_start_worker() -> demo.StartWorkerResponse:
    return demo.start_worker()


@app.post("/demo/replace-library", response_model=demo.ReplaceResponse, tags=["demo"])
def demo_replace_library() -> demo.ReplaceResponse:
    return demo.replace_library()


@app.post("/demo/workers/{pid}/stop", tags=["demo"])
def demo_stop_worker(pid: int) -> dict:
    return demo.stop_worker(pid)

"""HTTP-level tests with a fabricated procfs."""
from __future__ import annotations

import importlib
import os

from fastapi.testclient import TestClient

from tests.conftest import maps_line


def _client():
    import app.procfs
    importlib.reload(app.procfs)
    import app.scanner
    importlib.reload(app.scanner)
    import app.main
    importlib.reload(app.main)
    return TestClient(app.main.app)


def test_health(fake_proc):
    client = _client()
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_scan_rejects_relative_path(fake_proc, fake_lib):
    client = _client()
    r = client.post("/scan", json={"library_path": "relative/lib.so", "pids": [1]})
    assert r.status_code == 422


def test_scan_end_to_end(fake_proc, fake_lib):
    client = _client()
    st = os.stat(fake_lib)
    dev = f"{os.major(st.st_dev):x}:{os.minor(st.st_dev):x}"
    fake_proc.add_pid(
        2001,
        maps=maps_line("7f0000001000", "7f0000004000", "r-xp", "1000",
                       dev, st.st_ino, str(fake_lib), deleted=True),
    )
    r = client.post(
        "/scan",
        json={"library_path": str(fake_lib), "pids": [2001, 9999]},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["stale"] is False
    assert body["baseline_disk_version"]["inode"] == st.st_ino
    by_pid = {p["pid"]: p for p in body["library"]["processes"]}
    assert by_pid[2001]["state"] == "needs_restart"
    assert by_pid[9999]["state"] == "recheck"
    assert body["library"]["pids_needing_restart"] == [2001]
    assert body["library"]["pids_to_recheck"] == [9999]


def test_openapi_has_demo_and_scan_tags(fake_proc):
    client = _client()
    paths = client.get("/openapi.json").json()["paths"]
    assert "/scan" in paths
    assert "/demo/workers" in paths

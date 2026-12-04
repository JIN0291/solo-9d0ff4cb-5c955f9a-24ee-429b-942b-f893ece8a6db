"""Fixtures building a fabricated procfs tree.

Layout per PID:
  <root>/<pid>/stat     (starttime = field 22)
  <root>/<pid>/comm
  <root>/<pid>/cmdline  (NUL-separated)
  <root>/<pid>/exe      (symlink, may end in ' (deleted)')
  <root>/<pid>/maps
"""
from __future__ import annotations

import importlib
import os
from pathlib import Path

import pytest


def _stat_line(pid: int, comm: str, starttime: int) -> str:
    # Only fields 1 (pid), 2 (comm), 3 (state) and 22 (starttime) are read.
    # After "S" we need 18 filler fields (4..21) before field 22.
    filler = " ".join(["0"] * 18)
    return f"{pid} ({comm}) S {filler} {starttime}\n"


class FakeProc:
    def __init__(self, root: Path):
        self.root = root

    def add_pid(
        self,
        pid: int,
        *,
        comm: str = "worker",
        starttime: int = 1000,
        cmdline: str = "/usr/bin/worker --daemon",
        exe: str = "/usr/bin/worker",
        maps: str = "",
    ) -> Path:
        pdir = self.root / str(pid)
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "stat").write_text(_stat_line(pid, comm, starttime))
        (pdir / "comm").write_text(comm + "\n")
        (pdir / "cmdline").write_bytes(
            b"\x00".join(part.encode() for part in cmdline.split()) + b"\x00"
        )
        exe_link = pdir / "exe"
        try:
            exe_link.symlink_to(exe)
        except FileExistsError:
            exe_link.unlink()
            exe_link.symlink_to(exe)
        (pdir / "maps").write_text(maps)
        return pdir

    def remove_pid(self, pid: int) -> None:
        import shutil

        shutil.rmtree(self.root / str(pid), ignore_errors=True)

    def set_starttime(self, pid: int, starttime: int) -> None:
        pdir = self.root / str(pid) / "stat"
        text = pdir.read_text()
        parts = text.split()
        parts[-1] = f"{starttime}\n"
        pdir.write_text(" ".join(parts))


def maps_line(start, end, perms, offset, dev, inode, path, *, deleted=False):
    suffix = " (deleted)" if deleted else ""
    return f"{start}-{end} {perms} {offset} {dev} {inode} {path}{suffix}\n"


@pytest.fixture()
def fake_proc(tmp_path, monkeypatch):
    root = tmp_path / "proc"
    root.mkdir()
    monkeypatch.setenv("PROC_ROOT", str(root))
    import app.procfs as procfs

    importlib.reload(procfs)
    yield FakeProc(root)
    monkeypatch.delenv("PROC_ROOT", raising=False)
    importlib.reload(procfs)


@pytest.fixture()
def fake_lib(tmp_path):
    lib = tmp_path / "libdemo.so"
    lib.write_bytes(b"original-bytes-v1")
    return lib

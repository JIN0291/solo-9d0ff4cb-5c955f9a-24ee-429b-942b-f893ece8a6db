"""Unit tests against a fabricated procfs tree."""
from __future__ import annotations

import importlib
import os

from app.models import (
    MappingState,
    ProcessState,
    ScanRequest,
)
from app.scanner import run_scan
from tests.conftest import maps_line


def _reload_scanner():
    # Pick up the PROC_ROOT-env-dependent module-level path in app.procfs.
    import app.procfs
    importlib.reload(app.procfs)
    import app.scanner
    importlib.reload(app.scanner)
    return app.scanner


def _dev_of(path) -> str:
    st = os.stat(path)
    return f"{os.major(st.st_dev):x}:{os.minor(st.st_dev):x}"


def test_current_mapping_matches_disk_inode(fake_proc, fake_lib):
    scanner = _reload_scanner()
    st = os.stat(fake_lib)
    maps = (
        maps_line("7f0000000000", "7f0000001000", "r--p", "0", _dev_of(fake_lib), st.st_ino, str(fake_lib))
        + maps_line("7f0000001000", "7f0000004000", "r-xp", "1000", _dev_of(fake_lib), st.st_ino, str(fake_lib))
    )
    fake_proc.add_pid(111, maps=maps)

    report = scanner.run_scan(ScanRequest(library_path=str(fake_lib), pids=[111]))
    proc = report.library.processes[0]
    assert report.stale is False
    assert proc.state == ProcessState.CURRENT
    assert proc.needs_restart is False
    assert proc.mappings[0].state == MappingState.CURRENT
    assert len(proc.mappings[0].segments) == 2


def test_deleted_mapping_is_verified_and_requires_restart(fake_proc, fake_lib):
    scanner = _reload_scanner()
    st = os.stat(fake_lib)
    maps = maps_line(
        "7f0000001000", "7f0000004000", "r-xp", "1000",
        _dev_of(fake_lib), st.st_ino, str(fake_lib), deleted=True,
    )
    fake_proc.add_pid(222, maps=maps)

    report = scanner.run_scan(ScanRequest(library_path=str(fake_lib), pids=[222]))
    proc = report.library.processes[0]
    assert proc.state == ProcessState.NEEDS_RESTART
    assert proc.mappings[0].state == MappingState.DELETED
    assert proc.mappings[0].deleted is True
    assert report.library.pids_needing_restart == [222]


def test_same_path_old_inode_is_stale_after_replace(fake_proc, fake_lib):
    """The maps line carries the OLD inode; the disk file now has a new one."""
    scanner = _reload_scanner()
    st = os.stat(fake_lib)
    old_inode = st.st_ino
    maps = maps_line(
        "7f0000001000", "7f0000004000", "r-xp", "1000",
        _dev_of(fake_lib), old_inode, str(fake_lib),
    )
    fake_proc.add_pid(333, maps=maps)

    # Simulate in-place replacement via rename: same path, new inode.
    tmp = fake_lib.with_name("libdemo.new")
    tmp.write_bytes(b"patched-bytes-v2")
    os.replace(tmp, fake_lib)
    assert os.stat(fake_lib).st_ino != old_inode

    report = scanner.run_scan(ScanRequest(library_path=str(fake_lib), pids=[333]))
    proc = report.library.processes[0]
    assert proc.state == ProcessState.NEEDS_RESTART
    assert proc.mappings[0].state == MappingState.STALE_INODE
    assert proc.mappings[0].inode == old_inode
    # report baseline is the NEW version
    assert report.baseline_disk_version.inode == os.stat(fake_lib).st_ino


def test_both_old_deleted_and_new_mapping_coexist(fake_proc, fake_lib):
    """A process that dlopen()ed the library again after replacement maps
    both inodes at once."""
    scanner = _reload_scanner()
    st = os.stat(fake_lib)
    old_inode = st.st_ino
    tmp = fake_lib.with_name("libdemo.new")
    tmp.write_bytes(b"patched-bytes-v2")
    os.replace(tmp, fake_lib)
    new_inode = os.stat(fake_lib).st_ino
    maps = (
        maps_line("7f0000001000", "7f0000004000", "r-xp", "1000",
                  _dev_of(fake_lib), old_inode, str(fake_lib), deleted=True)
        + maps_line("7f0000101000", "7f0000104000", "r-xp", "1000",
                    _dev_of(fake_lib), new_inode, str(fake_lib))
    )
    fake_proc.add_pid(444, maps=maps)

    report = scanner.run_scan(ScanRequest(library_path=str(fake_lib), pids=[444]))
    states = {g.state for g in report.library.processes[0].mappings}
    assert states == {MappingState.DELETED, MappingState.CURRENT}
    assert report.library.processes[0].needs_restart is True


def test_process_exits_mid_scan_is_recheck(fake_proc, fake_lib, monkeypatch):
    scanner = _reload_scanner()
    fake_proc.add_pid(555, maps="")

    real_read_maps = scanner.procfs.read_maps

    def flaky_read_maps(pid):
        result = real_read_maps(pid)
        fake_proc.remove_pid(pid)  # vanishes between maps read and identity check
        return result

    monkeypatch.setattr(scanner.procfs, "read_maps", flaky_read_maps)
    report = scanner.run_scan(ScanRequest(library_path=str(fake_lib), pids=[555]))
    proc = report.library.processes[0]
    assert proc.state == ProcessState.RECHECK
    assert "exited" in proc.recheck_reason
    assert report.library.pids_to_recheck == [555]


def test_pid_reuse_detected_via_starttime(fake_proc, fake_lib, monkeypatch):
    scanner = _reload_scanner()
    st = os.stat(fake_lib)
    fake_proc.add_pid(
        666, starttime=1111,
        maps=maps_line("7f0000001000", "7f0000004000", "r-xp", "1000",
                       _dev_of(fake_lib), st.st_ino, str(fake_lib)),
    )

    real_read_maps = scanner.procfs.read_maps

    def reused_read_maps(pid):
        result = real_read_maps(pid)
        fake_proc.set_starttime(pid, 9999)  # same PID, new process
        return result

    monkeypatch.setattr(scanner.procfs, "read_maps", reused_read_maps)
    report = scanner.run_scan(ScanRequest(library_path=str(fake_lib), pids=[666]))
    proc = report.library.processes[0]
    assert proc.state == ProcessState.RECHECK
    assert "PID reuse" in proc.recheck_reason


def test_missing_pid_at_start_is_recheck(fake_proc, fake_lib):
    scanner = _reload_scanner()
    report = scanner.run_scan(ScanRequest(library_path=str(fake_lib), pids=[777]))
    assert report.library.processes[0].state == ProcessState.RECHECK


def test_not_loaded_process(fake_proc, fake_lib):
    scanner = _reload_scanner()
    other = fake_lib.parent / "libother.so"
    other.write_bytes(b"x")
    st = os.stat(other)
    fake_proc.add_pid(
        888,
        maps=maps_line("7f0000001000", "7f0000004000", "r-xp", "1000",
                       _dev_of(other), st.st_ino, str(other)),
    )
    report = scanner.run_scan(ScanRequest(library_path=str(fake_lib), pids=[888]))
    assert report.library.processes[0].state == ProcessState.NOT_LOADED
    assert report.library.pids_not_loaded == [888]


def test_disk_change_triggers_rescan_against_single_version(fake_proc, fake_lib, monkeypatch):
    scanner = _reload_scanner()
    old_inode = os.stat(fake_lib).st_ino
    st = os.stat(fake_lib)
    fake_proc.add_pid(
        999,
        maps=maps_line("7f0000001000", "7f0000004000", "r-xp", "1000",
                       _dev_of(fake_lib), old_inode, str(fake_lib)),
    )

    calls = {"n": 0}
    real_stat = scanner.stat_disk_version

    def swapping_stat(path, hash_content=False):
        calls["n"] += 1
        if calls["n"] == 2:  # the post-scan stat of attempt 1
            tmp = fake_lib.with_name("libdemo.new")
            tmp.write_bytes(b"patched-bytes-v2")
            os.replace(tmp, fake_lib)
        return real_stat(path, hash_content=hash_content)

    monkeypatch.setattr(scanner, "stat_disk_version", swapping_stat)

    report = scanner.run_scan(
        ScanRequest(library_path=str(fake_lib), pids=[999], max_retries=2)
    )
    assert report.scan_attempts == 2
    assert report.stale is False
    assert len(report.rescan_reasons) == 1
    # All results compare against the NEW baseline only
    assert report.baseline_disk_version.inode == os.stat(fake_lib).st_ino
    proc = report.library.processes[0]
    assert proc.state == ProcessState.NEEDS_RESTART
    assert proc.mappings[0].inode == old_inode


def test_stale_report_when_disk_keeps_changing(fake_proc, fake_lib, monkeypatch):
    scanner = _reload_scanner()
    old_inode = os.stat(fake_lib).st_ino
    fake_proc.add_pid(
        1010,
        maps=maps_line("7f0000001000", "7f0000004000", "r-xp", "1000",
                       _dev_of(fake_lib), old_inode, str(fake_lib)),
    )

    counter = {"n": 0}
    real_stat = scanner.stat_disk_version

    def always_changing(path, hash_content=False):
        counter["n"] += 1
        if counter["n"] >= 2:
            tmp = fake_lib.with_name(f"libdemo.{counter['n']}.tmp")
            tmp.write_bytes(f"bytes-{counter['n']}".encode())
            os.replace(tmp, fake_lib)
        return real_stat(path, hash_content=hash_content)

    monkeypatch.setattr(scanner, "stat_disk_version", always_changing)
    report = scanner.run_scan(
        ScanRequest(library_path=str(fake_lib), pids=[1010], max_retries=1)
    )
    assert report.stale is True
    assert report.scan_attempts == 2
    assert "retry budget" in report.stale_reason


def test_disk_file_missing(fake_proc, tmp_path):
    scanner = _reload_scanner()
    missing = tmp_path / "gone.so"
    fake_proc.add_pid(1111, maps="")
    report = scanner.run_scan(ScanRequest(library_path=str(missing), pids=[1111]))
    assert report.library.disk_present is False
    assert report.library.library_path == str(missing)
    assert report.baseline_disk_version is None

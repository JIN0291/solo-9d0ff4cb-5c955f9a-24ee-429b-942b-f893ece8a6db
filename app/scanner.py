"""Scan orchestration.

The report is always produced against *one* concrete on-disk version of the
library (device + inode + size + mtime, optional sha256).  If that version
changes while PIDs are being inspected, the whole scan is repeated against the
new version; once the retry budget is exhausted the report is explicitly
marked ``stale`` instead of silently mixing comparisons against two versions.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from . import procfs
from .library import DiskVersion, LibraryMissing, stat_disk_version
from .models import (
    LibraryReport,
    MapSegment,
    MappingGroup,
    MappingState,
    ProcResult,
    ProcessState,
    ScanReport,
    ScanRequest,
)


def _dev_match(maps_dev: str, st_dev: int) -> bool:
    """Device numbers in /proc maps are hexadecimal major:minor (the kernel
    zero-pads the width, e.g. tmpfs shows ``00:41`` while a disk shows
    ``08:01``), so compare numerically rather than as formatted strings."""
    try:
        major_s, minor_s = maps_dev.split(":")
        return int(major_s, 16) == os.major(st_dev) and int(minor_s, 16) == os.minor(st_dev)
    except ValueError:
        return False


def _group_mappings(
    entries: List[procfs.MapEntry],
    library_path: str,
    disk: Optional[DiskVersion],
) -> List[MappingGroup]:
    wanted = os.path.realpath(library_path)
    matched = [
        e
        for e in entries
        if e.is_file_backed
        and (e.raw_path == library_path or os.path.realpath(e.raw_path) == wanted)
    ]

    groups: Dict[Tuple[str, int], List[procfs.MapEntry]] = {}
    for e in matched:
        groups.setdefault((e.dev, e.inode), []).append(e)

    out: List[MappingGroup] = []
    for (dev, inode), segs in sorted(groups.items()):
        deleted = any(s.deleted for s in segs)
        if deleted:
            state = MappingState.DELETED
        elif disk is not None and _dev_match(dev, disk.dev) and inode == disk.inode:
            state = MappingState.CURRENT
        else:
            # Same path, but the on-disk file is a different inode (or the
            # disk file is gone entirely): this is the old, replaced library.
            state = MappingState.STALE_INODE
        out.append(
            MappingGroup(
                state=state,
                dev=dev,
                inode=inode,
                mapped_path=segs[0].raw_path,
                deleted=deleted,
                segments=[
                    MapSegment(
                        start=f"{s.start:016x}",
                        end=f"{s.end:016x}",
                        perms=s.perms,
                        offset=f"{s.offset:x}",
                        deleted=s.deleted,
                    )
                    for s in segs
                ],
            )
        )
    return out


def _inspect_pid(pid: int, library_path: str, disk: Optional[DiskVersion]) -> ProcResult:
    base = ProcResult(pid=pid, state=ProcessState.RECHECK, needs_restart=False)

    if not procfs.pid_exists(pid):
        base.recheck_reason = "pid not present at scan start (exited or never existed)"
        return base

    try:
        starttime_before = procfs.read_starttime(pid)
        base.starttime = starttime_before
        base.comm = procfs.read_comm(pid)
        base.exe = procfs.read_exe(pid)
        base.cmdline = procfs.read_cmdline(pid)
        entries = procfs.read_maps(pid)
        # Re-check identity: the process may have exited and its PID been
        # reused while we were reading.
        if not procfs.pid_exists(pid):
            base.recheck_reason = "process exited while its mappings were being read"
            return base
        starttime_after = procfs.read_starttime(pid)
    except procfs.ProcessGone:
        base.recheck_reason = "process exited during scan"
        return base
    except procfs.PermissionDenied:
        base.recheck_reason = "permission denied reading /proc entries (run as root or same user)"
        return base

    if starttime_after != starttime_before:
        base.recheck_reason = (
            f"PID reuse detected: starttime changed {starttime_before} -> {starttime_after}"
        )
        return base

    groups = _group_mappings(entries, library_path, disk)
    base.mappings = groups

    if not groups:
        base.state = ProcessState.NOT_LOADED
        base.detail = "no mapping of this library path found"
        return base

    bad = [g for g in groups if g.state != MappingState.CURRENT]
    if bad:
        base.state = ProcessState.NEEDS_RESTART
        base.needs_restart = True
        kinds = sorted({g.state.value for g in bad})
        base.detail = (
            "holds pre-patch mappings: " + ", ".join(kinds)
            + ("; disk file currently missing" if disk is None else "")
        )
    else:
        base.state = ProcessState.CURRENT
        base.detail = "all mappings match the current on-disk version"
    return base


def _safe_stat(path: str, hash_content: bool) -> Tuple[Optional[DiskVersion], bool]:
    try:
        return stat_disk_version(path, hash_content=hash_content), True
    except LibraryMissing:
        return None, False


def run_scan(req: ScanRequest) -> ScanReport:
    library_path = os.path.abspath(req.library_path)
    pids = list(dict.fromkeys(req.pids))  # de-duplicate, keep order

    baseline, present = _safe_stat(library_path, req.hash_content)
    attempts = 0
    reasons: List[str] = []
    results: List[ProcResult] = []

    while True:
        # Test/observability hook: sleep between inspecting PIDs and the
        # post-scan stat so a concurrent library swap is deterministically
        # caught. Disabled unless SCAN_RACE_DELAY_MS is set.
        delay_ms = int(os.environ.get("SCAN_RACE_DELAY_MS", "0"))
        if delay_ms > 0:
            import time

            time.sleep(delay_ms / 1000.0)
        attempts += 1
        results = [_inspect_pid(pid, library_path, baseline) for pid in pids]

        after, after_present = _safe_stat(library_path, req.hash_content)
        changed = (
            (after is None) != (baseline is None)
            or (after is not None and baseline is not None and after.identity() != baseline.identity())
        )
        if not changed:
            break

        old_id = "missing" if baseline is None else f"inode={baseline.inode}"
        new_id = "missing" if after is None else f"inode={after.inode}"
        reasons.append(
            f"on-disk version changed during attempt {attempts} ({old_id} -> {new_id})"
        )
        if attempts <= req.max_retries:
            baseline, present = after, after_present
            continue
        # Budget exhausted: return what we have but flag it.
        return _build_report(
            library_path, results, baseline, present, attempts, reasons,
            stale=True,
            stale_reason="disk version changed during scan and retry budget is exhausted",
        )

    return _build_report(library_path, results, baseline, present, attempts, reasons, stale=False)


def _build_report(
    library_path: str,
    results: List[ProcResult],
    baseline: Optional[DiskVersion],
    present: bool,
    attempts: int,
    reasons: List[str],
    stale: bool,
    stale_reason: Optional[str] = None,
) -> ScanReport:
    lib_report = LibraryReport(
        library_path=library_path,
        disk_version=baseline,
        disk_present=present,
        on_disk_changed_during_scan=bool(reasons),
        processes=results,
        pids_needing_restart=[r.pid for r in results if r.needs_restart],
        pids_to_recheck=[r.pid for r in results if r.state == ProcessState.RECHECK],
        pids_current=[r.pid for r in results if r.state == ProcessState.CURRENT],
        pids_not_loaded=[r.pid for r in results if r.state == ProcessState.NOT_LOADED],
    )
    return ScanReport(
        generated_at=datetime.now(timezone.utc).isoformat(),
        scan_attempts=attempts,
        rescan_reasons=reasons,
        stale=stale,
        stale_reason=stale_reason,
        baseline_disk_version=baseline,
        library=lib_report,
    )

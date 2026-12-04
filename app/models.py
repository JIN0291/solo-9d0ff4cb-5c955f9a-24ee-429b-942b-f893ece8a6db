"""Pydantic models for the scan API and the report."""
from __future__ import annotations

from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field

from .library import DiskVersion


class MappingState(str, Enum):
    """State of one inode/device group of mappings of a target library."""

    CURRENT = "current"
    # mapping path is marked "(deleted)" — old file unlinked, process still
    # holds the old bytes
    DELETED = "deleted"
    # same path, but device/inode no longer match the on-disk library
    STALE_INODE = "stale_inode"


class ProcessState(str, Enum):
    NOT_LOADED = "not_loaded"          # no mapping of this library at all
    CURRENT = "current"                # only up-to-date mappings
    NEEDS_RESTART = "needs_restart"    # holds old/deleted/stale mappings
    RECHECK = "recheck"                # exited / reused / unreadable mid-scan


class ScanRequest(BaseModel):
    library_path: str = Field(
        ...,
        description="Absolute path of the shared library that was patched.",
    )
    pids: List[int] = Field(
        ...,
        min_length=1,
        description="Candidate PIDs to inspect.",
    )
    hash_content: bool = Field(
        default=False,
        description="Also sha256 the on-disk library (slower, strongest identity).",
    )
    max_retries: int = Field(
        default=2,
        ge=0,
        le=5,
        description="Rescan attempts if the on-disk version changes while scanning.",
    )


class MapSegment(BaseModel):
    start: str
    end: str
    perms: str
    offset: str
    deleted: bool


class MappingGroup(BaseModel):
    state: MappingState
    dev: str
    inode: int
    mapped_path: str
    deleted: bool
    segments: List[MapSegment]


class ProcResult(BaseModel):
    pid: int
    state: ProcessState
    needs_restart: bool
    comm: Optional[str] = None
    exe: Optional[str] = None
    cmdline: Optional[str] = None
    recheck_reason: Optional[str] = None
    starttime: Optional[int] = None
    mappings: List[MappingGroup] = Field(default_factory=list)
    detail: Optional[str] = None


class LibraryReport(BaseModel):
    library_path: str
    disk_version: Optional[DiskVersion]
    disk_present: bool
    on_disk_changed_during_scan: bool
    processes: List[ProcResult]
    pids_needing_restart: List[int]
    pids_to_recheck: List[int]
    pids_current: List[int]
    pids_not_loaded: List[int]


class ScanReport(BaseModel):
    generated_at: str
    scan_attempts: int
    rescan_reasons: List[str]
    stale: bool = Field(
        description="True when the disk version changed after the final scan; "
        "the report must not be relied on without re-scanning.",
    )
    stale_reason: Optional[str] = None
    baseline_disk_version: Optional[DiskVersion] = Field(
        description="The single on-disk version every result in this report was "
        "compared against.",
    )
    library: LibraryReport

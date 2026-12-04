"""Low-level /proc reading helpers.

Every read goes through :data:`PROC_ROOT` so unit tests can point the code at a
fabricated procfs tree.  In production the default is the real ``/proc``.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

PROC_ROOT = Path(os.environ.get("PROC_ROOT", "/proc"))

# 7f...-7f... r-xp 00001000 08:01 12345  /usr/lib/libfoo.so (deleted)
_MAPS_RE = re.compile(
    r"^(?P<start>[0-9a-f]+)-(?P<end>[0-9a-f]+)\s+"
    r"(?P<perms>\S+)\s+"
    r"(?P<offset>[0-9a-f]+)\s+"
    r"(?P<dev>\d+:\d+)\s+"
    r"(?P<inode>\d+)\s*"
    r"(?P<path>.*)$"
)


class ProcError(Exception):
    """Base class for /proc access problems."""


class ProcessGone(ProcError):
    """The PID disappeared (process exited) between calls."""


class PermissionDenied(ProcError):
    """We cannot read the required /proc entries."""


@dataclass(frozen=True)
class MapEntry:
    start: int
    end: int
    perms: str
    offset: int
    dev: str          # e.g. "08:01"
    inode: int
    raw_path: str     # path as printed in maps, without " (deleted)"
    deleted: bool

    @property
    def is_file_backed(self) -> bool:
        return self.inode != 0 and bool(self.raw_path) and not self.raw_path.startswith("[")


def _proc_path(pid: int, name: str = "") -> Path:
    return PROC_ROOT / str(pid) / name if name else PROC_ROOT / str(pid)


def pid_exists(pid: int) -> bool:
    return _proc_path(pid).is_dir()


def read_cmdline(pid: int) -> Optional[str]:
    try:
        data = (_proc_path(pid, "cmdline")).read_bytes()
    except FileNotFoundError:
        raise ProcessGone(pid)
    except PermissionError as exc:
        raise PermissionDenied(pid) from exc
    parts = [p.decode("utf-8", "replace") for p in data.split(b"\x00") if p]
    return " ".join(parts) or None


def read_comm(pid: int) -> Optional[str]:
    try:
        return _proc_path(pid, "comm").read_text().strip()
    except FileNotFoundError:
        raise ProcessGone(pid)
    except PermissionError as exc:
        raise PermissionDenied(pid) from exc


def read_exe(pid: int) -> Optional[str]:
    """Return the resolved exe path.  A deleted exe still resolves and is
    reported with its ``deleted`` flag."""
    link = _proc_path(pid, "exe")
    try:
        target = os.readlink(link)
    except FileNotFoundError:
        raise ProcessGone(pid)
    except PermissionError as exc:
        raise PermissionDenied(pid) from exc
    deleted = target.endswith(" (deleted)")
    if deleted:
        target = target[: -len(" (deleted)")]
    return target + (" (deleted)" if deleted else "")


def read_starttime(pid: int) -> int:
    """Field 22 of /proc/<pid>/stat (starttime in clock ticks since boot).

    Comparing this across two reads detects PID reuse.
    """
    try:
        text = _proc_path(pid, "stat").read_text()
    except FileNotFoundError:
        raise ProcessGone(pid)
    except PermissionError as exc:
        raise PermissionDenied(pid) from exc
    # comm may contain spaces/parens, so split around the last ')'.
    rest = text[text.rindex(")") + 2 :].split()
    # field 22 overall -> index 22-3 = 19 after removing pid/comm
    return int(rest[19])


def parse_maps(text: str) -> list[MapEntry]:
    entries: list[MapEntry] = []
    for line in text.splitlines():
        m = _MAPS_RE.match(line)
        if not m:
            continue
        raw = m.group("path")
        deleted = raw.endswith(" (deleted)")
        if deleted:
            raw = raw[: -len(" (deleted)")]
        entries.append(
            MapEntry(
                start=int(m.group("start"), 16),
                end=int(m.group("end"), 16),
                perms=m.group("perms"),
                offset=int(m.group("offset"), 16),
                dev=m.group("dev"),
                inode=int(m.group("inode")),
                raw_path=raw.strip(),
                deleted=deleted,
            )
        )
    return entries


def read_maps(pid: int) -> list[MapEntry]:
    try:
        text = _proc_path(pid, "maps").read_text()
    except FileNotFoundError:
        raise ProcessGone(pid)
    except PermissionError as exc:
        raise PermissionDenied(pid) from exc
    return parse_maps(text)

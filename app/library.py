"""Disk identity for shared libraries.

A path is *not* an identity: replacing ``libfoo.so`` in place keeps the path
but creates a brand-new inode.  The identity tuple (device, inode, size,
mtime_ns, optional content hash) therefore identifies one concrete on-disk
version of a library and lets us tell old and new mappings of the same path
apart.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, asdict
from typing import Optional


class LibraryMissing(Exception):
    """The library path does not exist on disk at scan time."""


@dataclass(frozen=True)
class DiskVersion:
    path: str
    dev: int
    inode: int
    size: int
    mtime_ns: int
    sha256: Optional[str] = None  # only when content hashing is requested

    def to_dict(self) -> dict:
        return asdict(self)

    def identity(self) -> tuple:
        """Everything except the path: two versions with the same identity
        tuple are the same on-disk content."""
        return (self.dev, self.inode, self.size, self.mtime_ns, self.sha256)


def stat_disk_version(path: str, hash_content: bool = False) -> DiskVersion:
    try:
        st = os.stat(path)
    except FileNotFoundError as exc:
        raise LibraryMissing(path) from exc
    digest: Optional[str] = None
    if hash_content:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        digest = h.hexdigest()
    return DiskVersion(
        path=path,
        dev=st.st_dev,
        inode=st.st_ino,
        size=st.st_size,
        mtime_ns=st.st_mtime_ns,
        sha256=digest,
    )

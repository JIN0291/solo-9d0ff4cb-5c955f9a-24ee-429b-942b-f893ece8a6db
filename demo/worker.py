#!/usr/bin/env python3
"""Demo long-running process that dlopen()s a shared library and keeps it
mapped for the rest of its life.  Replacing the library file on disk while
this process runs leaves the old (deleted) inode mapped — exactly the
situation the scanner is built to detect.

Usage: worker.py <absolute-path-to-libdemo.so>
"""
import ctypes
import signal
import sys
import time

running = True


def _stop(signum, frame):
    global running
    running = False


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: worker.py <lib path>", flush=True)
        return 2
    lib_path = sys.argv[1]
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    lib = ctypes.CDLL(lib_path)
    lib.lib_version.restype = ctypes.c_int
    lib.lib_message.restype = ctypes.c_char_p
    version = lib.lib_version()
    print(
        f"READY pid={os_getpid()} lib={lib_path} version={version} "
        f"message={lib.lib_message().decode()}",
        flush=True,
    )
    while running:
        # Touch the library periodically; the mapped file never changes even
        # though the path on disk may point at a new inode.
        _ = lib.lib_version()
        time.sleep(1)
    print("STOPPED", flush=True)
    return 0


def os_getpid() -> int:
    import os

    return os.getpid()


if __name__ == "__main__":
    sys.exit(main())

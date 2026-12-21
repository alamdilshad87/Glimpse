"""Only one indexer at a time (command line or the search page's auto-update).

Uses an OS file lock, so it is released automatically if the process dies or the
window is closed; there is never a stale lock to clean up.
"""
from __future__ import annotations

import msvcrt
import os
import time

from .. import config


class IndexLock:
    def __init__(self):
        self.path = config.DATA_DIR / "index.lock"
        self.fd = None

    def acquire(self) -> bool:
        config.ensure_dirs()
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT)
        try:
            os.lseek(fd, 0, 0)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            os.close(fd)
            return False
        self.fd = fd
        return True

    def release(self) -> None:
        if self.fd is not None:
            try:
                os.lseek(self.fd, 0, 0)
                msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
            finally:
                os.close(self.fd)
                self.fd = None

    def __enter__(self):
        if not self.acquire():
            raise RuntimeError("Another Glimpse scan is already running.")
        return self

    def __exit__(self, *exc):
        self.release()


def recent_unfinished_run(con, hours: float = 2.0) -> bool:
    """True if a scan started recently and has not finished (e.g. one started by an
    older Glimpse version that did not take the lock)."""
    r = con.execute(
        "SELECT COUNT(*) FROM index_runs WHERE finished_at IS NULL AND started_at > ?",
        (time.time() - hours * 3600,)).fetchone()
    return r[0] > 0

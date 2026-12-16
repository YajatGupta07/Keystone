"""Single-writer lock: one process at a time may write a run directory's ledger.

An OS byte-range lock on a sibling file ``<run_dir>.lock`` (a sibling, so archiving the run
directory never moves it). The OS drops the lock when the process dies, so there is no stale
lock to clean up.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

__all__ = ["LockHeld", "single_writer"]


class LockHeld(RuntimeError):
    """Another Keystone process is already writing this state directory."""


def _try_lock(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def single_writer(run_dir: Path, wait: float = 0) -> Iterator[None]:
    """Hold the lock for the block; retry for up to ``wait`` seconds, then raise ``LockHeld``."""
    run_dir = Path(run_dir).resolve()  # "." has no name to suffix
    path = run_dir.with_name(run_dir.name + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT)
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                _try_lock(fd)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise LockHeld(
                        f"another keystone process holds {path}; stop it (or use a different "
                        "KEYSTONE_HOME / --workdir) and retry"
                    ) from None
                time.sleep(0.25)
        yield
    finally:
        os.close(fd)  # closing the handle releases the lock on both platforms

"""Single-writer lock: one process at a time may write a run directory's ledger.

An OS byte-range lock on a sibling file ``<run_dir>.lock`` (a sibling, so archiving the run
directory never moves it). The OS drops the lock when the process dies, so there is no stale
lock to clean up.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

__all__ = ["LockHeld", "single_writer"]


class LockHeld(RuntimeError):
    """Another Keystone process is already writing this state directory."""


@contextmanager
def single_writer(run_dir: Path) -> Iterator[None]:
    path = Path(run_dir).with_name(Path(run_dir).name + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT)
    try:
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise LockHeld(
                f"another keystone process holds {path}; stop it (or use a different "
                "KEYSTONE_HOME / --workdir) and retry"
            ) from None
        yield
    finally:
        os.close(fd)  # closing the handle releases the lock on both platforms

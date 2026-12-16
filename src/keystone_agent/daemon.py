"""The background loop: each tick polls the channels and wakes what is due by the wall clock."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime

from keystone_agent.lock import LockHeld
from keystone_agent.logs import log

__all__ = ["run_loop", "utc_now"]

MAX_BACKOFF_S = 3600


def utc_now() -> datetime:
    """Naive UTC, the clock the poller compares real times with."""
    return datetime.now(UTC).replace(tzinfo=None)


def _wait(stop: threading.Event, seconds: float) -> None:
    # short slices: on Windows a long Event.wait is not cut short by Ctrl-C
    end = time.monotonic() + seconds
    while not stop.is_set() and (left := end - time.monotonic()) > 0:
        stop.wait(min(1.0, left))


def run_loop(
    tick: Callable[[], str],
    interval: float,
    stop: threading.Event,
    max_iterations: int | None = None,
) -> int:
    """Call ``tick`` every ``interval`` seconds until ``stop`` or ``max_iterations``; returns the
    ticks run. A tick that fails is logged and retried with the wait doubling per consecutive
    failure (capped at an hour); the ERROR is logged once per streak. A tick that finds the run
    locked by another process (an approval in progress) is skipped quietly."""
    ticks = failures = 0
    while not stop.is_set() and (max_iterations is None or ticks < max_iterations):
        ticks += 1
        try:
            log.info("tick %d: %s", ticks, tick())
            if failures:
                log.info("tick %d: recovered after %d failure(s)", ticks, failures)
            failures = 0
        except LockHeld:
            log.info("tick %d: run is locked by another process; skipped", ticks)
        except Exception:  # noqa: BLE001 - a daemon keeps going; the traceback is scrubbed in the log
            failures += 1
            if failures == 1:
                log.exception("tick %d failed; backing off (further failures in this streak are not logged)", ticks)
        if max_iterations is None or ticks < max_iterations:
            _wait(stop, min(interval * 2**min(failures, 20), MAX_BACKOFF_S) if failures else interval)
    return ticks

"""The background loop: poll the channels, wake what is due by the wall clock, sleep, repeat."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime

from keystone_agent.logs import log

__all__ = ["run_loop"]


def run_loop(
    sim,
    interval: float,
    stop: threading.Event,
    max_iterations: int | None = None,
    now: Callable[[], datetime] = datetime.now,
) -> int:
    """One tick = ``sim.step_until(now())`` (which polls connectors first, then handles every
    due timer). A failing tick is logged and retried next interval, never fatal. Stops on
    ``stop`` or after ``max_iterations``; returns the ticks run."""
    ticks = 0
    while not stop.is_set() and (max_iterations is None or ticks < max_iterations):
        ticks += 1
        try:
            res = sim.step_until(now())
            log.info("tick %d: %s, %d approval(s) waiting", ticks, res["stopped"], len(sim.awaiting_approvals()))
        except Exception:  # noqa: BLE001 - a daemon keeps going; the traceback is scrubbed in the log
            log.exception("tick %d failed; retrying in %ss", ticks, interval)
        if max_iterations is None or ticks < max_iterations:
            stop.wait(interval)
    return ticks

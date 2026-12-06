"""Deterministic virtual clock for the simulation harness.

The clock never reads wall time. The harness advances it explicitly and pops
timers that have come due, so weeks of project time replay the same way every
run. Datetimes may be naive or aware, but a single clock or call must not mix
the two.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass
from datetime import date, datetime, timedelta


@dataclass(frozen=True)
class Timer:
    timer_id: int
    at: datetime
    payload: dict


class VirtualClock:
    def __init__(self, start: datetime) -> None:
        self._now = start
        self._next_id = 1
        # Heap entries are (at, timer_id, Timer). timer_id is unique, so the
        # Timer objects themselves are never compared.
        self._heap: list[tuple[datetime, int, Timer]] = []

    def now(self) -> datetime:
        return self._now

    def advance_to(self, t: datetime) -> None:
        if t < self._now:
            raise ValueError(f"cannot move clock backwards from {self._now} to {t}")
        self._now = t

    def schedule(self, at: datetime, payload: dict) -> int:
        timer_id = self._next_id
        self._next_id += 1
        timer = Timer(timer_id=timer_id, at=at, payload=payload)
        heapq.heappush(self._heap, (at, timer_id, timer))
        return timer_id

    def pop_due(self, upto: datetime) -> list[Timer]:
        due: list[Timer] = []
        while self._heap and self._heap[0][0] <= upto:
            _, _, timer = heapq.heappop(self._heap)
            due.append(timer)
        return due

    def timers(self) -> list[Timer]:
        """The pending timers, earliest first (for saving the run)."""
        return [t for _, _, t in sorted(self._heap)]

    def next_at(self) -> datetime | None:
        return self._heap[0][0] if self._heap else None


def add_business_days(
    start: datetime, n: int, holidays: set[date] | frozenset[date] = frozenset()
) -> datetime:
    """Return the datetime `n` business days after `start`, keeping its time of day.

    Saturdays, Sundays and dates in `holidays` are not business days. If `start`
    falls on a non-business day, counting begins from the next business day.
    """
    if n < 0:
        raise ValueError("n must be non-negative")
    current = start
    counted = 0
    while counted < n:
        current = current + timedelta(days=1)
        if current.weekday() < 5 and current.date() not in holidays:
            counted += 1
    return current

"""Deterministic fault injection for the simulated tool surface.

A rule matches one tool by exact name and is active while
``start <= now`` and (``end is None`` or ``now < end``) and it has raises left.
Each raise consumes one from the rule's count, so a transient outage is
``count=N`` and a window-bounded outage is ``end=...``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


class ToolUnavailable(Exception):
    """The tool is temporarily down; the caller may retry."""


class SimulatedCrash(Exception):
    """The process 'dies' at a named point (used by crash/resume tests)."""

    def __init__(self, point: str) -> None:
        super().__init__(f"simulated crash at {point}")
        self.point = point


@dataclass
class FaultRule:
    tool: str
    start: datetime
    end: datetime | None
    count: int
    uid: str | None = None  # the inject timer that added it (replay guard)


class FaultInjector:
    def __init__(self, rules: list[FaultRule]) -> None:
        self._rules = rules

    def add(self, rule: FaultRule) -> None:
        """Add a rule at run time (an injected outage, ruling R46)."""
        self._rules.append(rule)

    def snapshot(self) -> list[dict]:
        """The rules as they stand (counts used up included), for saving the run."""
        return [
            {"tool": r.tool, "start": r.start.isoformat(), "count": r.count,
             "end": r.end.isoformat() if r.end else None, "uid": r.uid}
            for r in self._rules
        ]

    def restore(self, rules: list[dict]) -> None:
        self._rules[:] = [
            FaultRule(r["tool"], datetime.fromisoformat(r["start"]),
                      datetime.fromisoformat(r["end"]) if r["end"] else None, int(r["count"]),
                      r.get("uid"))
            for r in rules
        ]

    def before_tool(self, tool: str, now: datetime) -> None:
        for rule in self._rules:
            if rule.tool != tool or rule.count <= 0:
                continue
            if now < rule.start or (rule.end is not None and now >= rule.end):
                continue
            rule.count -= 1
            raise ToolUnavailable(f"{tool} is unavailable")

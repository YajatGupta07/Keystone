"""Scenario runner: plays a whole scenario on the virtual clock, then grades it.

Everything that happens is a clock timer: scripted NPC replies (scheduled by the
NpcEngine), timed scenario events, auto-approvals (``delay_hours`` after an approval
is requested) and job wakes (at ``Engine.next_wake_at``). The loop pops the earliest
instant, handles every timer due then, and wakes the job once if any of them asked
for it. It stops at the scenario ``end``, or once the job is done with no NPC reply or
approval still to come.

Crashes: ``crash_at="<point>:<action type>#<n>"`` (``#n`` defaults to 1) makes the
outbox crash hook raise ``SimulatedCrash`` on the n-th matching call, once per run.
A ``crash_point`` scenario event crashes on the spot. Either way the runner appends
only ``restart`` (it tells the engine nothing about the dead process: the engine finds a
wake that died by its missing ``wake_end`` marker, as after a real kill), throws away
every Engine/Outbox/Gate/WorldService/store/ledger object, reopens the same database
files, and wakes the job. The clock, fault injector, NPC engine and crash hook are the
simulated outside world, so they survive.

Outcomes are graded by ``check_invariants`` and ``evaluate_checkpoints``.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from keystone.harness.checkpoints import CheckpointReport, evaluate_checkpoints
from keystone.harness.clock import Timer, VirtualClock
from keystone.harness.faults import FaultInjector, FaultRule, SimulatedCrash
from keystone.harness.invariants import InvariantReport, check_invariants
from keystone.harness.scenario import Scenario, parse_offset
from keystone.llm.gateway import Gateway
from keystone.runtime.engine import Engine
from keystone.runtime.gate import Gate
from keystone.runtime.ledger import EventKind, Ledger
from keystone.runtime.outbox import Outbox
from keystone.runtime.state import JobState
from keystone.world.npc import NpcEngine
from keystone.world.seed import load_seed
from keystone.world.service import WorldService
from keystone.world.store import WorldStore

__all__ = ["CrashHook", "RunResult", "run_scenario"]

REPO_ROOT = Path(__file__).resolve().parents[3]
MAX_ITERATIONS = 500
_CRASH_SPEC = re.compile(r"^([a-z_]+):([A-Za-z_]+)(?:#(\d+))?$")
_BLOCKING_KINDS = ("npc_reply", "approve")  # a done job still waits for these


class RunResult(BaseModel):
    job_id: str
    final_state: JobState
    invariants: InvariantReport
    checkpoints: CheckpointReport
    restarts: int
    llm_calls: list[dict]


class CrashHook:
    """Outbox crash hook that raises on the n-th call matching ``<point>:<type>``, once."""

    def __init__(self, spec: str | None) -> None:
        self.target: str | None = None
        self.n = 1
        self.calls = 0
        self.fired = False
        if spec is not None:
            m = _CRASH_SPEC.match(spec)
            if m is None:
                raise ValueError(f"bad crash_at {spec!r}: expected '<point>:<type>#<n>'")
            self.target = f"{m.group(1)}:{m.group(2)}"
            self.n = int(m.group(3) or 1)

    def __call__(self, point: str) -> None:
        if self.fired or point != self.target:
            return
        self.calls += 1
        if self.calls == self.n:
            self.fired = True
            raise SimulatedCrash(point)


class _TrackingClock(VirtualClock):
    """A VirtualClock that knows how many timers of each kind are still pending."""

    def __init__(self, start: datetime) -> None:
        super().__init__(start)
        self.pending: Counter[str] = Counter()

    def schedule(self, at: datetime, payload: dict) -> int:
        self.pending[payload.get("kind", "")] += 1
        return super().schedule(at, payload)

    def pop_due(self, upto: datetime) -> list[Timer]:
        due = super().pop_due(upto)
        for timer in due:
            self.pending[timer.payload.get("kind", "")] -= 1
        return due


def run_scenario(
    scenario: Scenario,
    *,
    workdir: Path,
    planner: Gateway,
    extractor: Gateway,
    crash_at: str | None = None,
    branch_id: str = "main",
    repo_root: Path | None = None,
) -> RunResult:
    """Run ``scenario`` to its end in ``workdir`` (world.db + ledger.db) and grade it.

    ``ReplayMiss`` / ``LLMUnavailable`` from the gateways propagate to the caller.
    """
    runner = _Runner(
        scenario,
        workdir=Path(workdir),
        planner=planner,
        extractor=extractor,
        crash_hook=CrashHook(crash_at),
        branch_id=branch_id,
        repo_root=Path(repo_root) if repo_root is not None else REPO_ROOT,
    )
    try:
        return runner.run()
    finally:
        runner.close()


class _Runner:
    def __init__(
        self,
        scenario: Scenario,
        *,
        workdir: Path,
        planner: Gateway,
        extractor: Gateway,
        crash_hook: CrashHook,
        branch_id: str,
        repo_root: Path,
    ) -> None:
        self.scenario = scenario
        self.workdir = workdir
        self.planner = planner
        self.extractor = extractor
        self.crash_hook = crash_hook
        self.branch_id = branch_id
        self.repo_root = repo_root
        self.start = scenario.start
        self.end = parse_offset(scenario.end, self.start)

        # The simulated outside world: survives restarts.
        self.clock = _TrackingClock(self.start)
        self.faults = FaultInjector(
            [
                FaultRule(
                    tool=ev.data["tool"],
                    start=parse_offset(ev.at, self.start),
                    end=parse_offset(ev.data["until"], self.start) if "until" in ev.data else None,
                    count=int(ev.data.get("count", 1)),
                )
                for ev in scenario.events
                if ev.kind == "fault"
            ]
        )
        self.npc: NpcEngine | None = None
        self.restarts = 0
        self.job_id = ""
        self._approvals_scheduled: set[str] = set()
        self._wake_times: set[datetime] = set()

        # The process: rebuilt from disk on every restart.
        self.store: WorldStore
        self.ledger: Ledger
        self.service: WorldService
        self.engine: Engine

    # ---- process lifecycle ------------------------------------------------------

    def _open(self) -> None:
        self.store = WorldStore(self.workdir / "world.db", branch_id=self.branch_id)
        self.ledger = Ledger(self.workdir / "ledger.db", branch_id=self.branch_id)
        self.service = WorldService(
            self.store, self.clock, self.faults, on_outbound=self._on_outbound
        )
        if self.npc is None:
            self.npc = NpcEngine(self.scenario, self.service, self.clock)
        else:  # the NPCs outlive the process; point them at the new service
            self.npc._service = self.service
        self.engine = Engine(
            self.ledger,
            self.service,
            self.planner,
            self.extractor,
            self.clock,
            Outbox(self.ledger, self.service, self.crash_hook),
            Gate(),
            self.start.date(),
        )

    def _on_outbound(self, msg: Any) -> None:
        assert self.npc is not None
        self.npc.on_outbound(msg)

    def close(self) -> None:
        for resource in ("ledger", "store"):
            if hasattr(self, resource):
                getattr(self, resource).close()

    def _restart(self) -> None:
        # Only the restart itself is logged: the engine detects a dead wake on its own
        # (no wake_end marker), exactly as after a real kill (ruling R24c).
        self.ledger.append(self.job_id, EventKind.restart, {}, self.clock.now())
        self.close()
        self._open()
        self.restarts += 1
        self._wake_times.clear()  # the new process schedules its own next wake
        self._call(lambda e: e.wake(self.job_id, "restart"))

    def _call(self, fn: Callable[[Engine], object]) -> None:
        """Run one engine call; on a simulated crash restart from disk. Then schedule
        whatever approvals and wakes the job now needs."""
        try:
            fn(self.engine)
        except SimulatedCrash:
            self._restart()
            return  # the restart's own wake already scheduled the follow-ups
        self._schedule_followups()

    def _schedule_followups(self) -> None:
        now = self.clock.now()
        approvals = self.scenario.approvals
        if approvals.mode == "auto_after":
            for intent in self.engine.state(self.job_id).intents.values():
                aid = intent.approval_id
                if intent.status != "awaiting_approval" or aid is None:
                    continue
                if aid in self._approvals_scheduled:
                    continue
                self._approvals_scheduled.add(aid)
                self.clock.schedule(
                    now + timedelta(hours=approvals.delay_hours),
                    {"kind": "approve", "approval_id": aid},
                )
        at = self.engine.next_wake_at(self.job_id)
        if at is not None:
            at = max(at, now)
            if at not in self._wake_times:
                self._wake_times.add(at)
                self.clock.schedule(at, {"kind": "wake"})

    # ---- the loop -----------------------------------------------------------------

    def run(self) -> RunResult:
        self._open()
        load_seed(self.store, self.repo_root / self.scenario.seed_file, self.start)
        for ev in self.scenario.events:
            if ev.kind != "fault":
                self.clock.schedule(
                    parse_offset(ev.at, self.start), {"kind": ev.kind, "data": dict(ev.data)}
                )
        self.job_id = self.engine.start_job(self.scenario.job)
        self._call(lambda e: e.wake(self.job_id, "start"))

        for _ in range(MAX_ITERATIONS):
            if self._finished():
                break
            at = self.clock.next_at()
            if at is None or at > self.end:
                break
            self.clock.advance_to(at)
            reasons = [r for timer in self.clock.pop_due(at) if (r := self._handle(timer))]
            if reasons:  # coalesce: one wake for everything due at this instant
                reason = reasons[0]
                self._call(lambda e, reason=reason: e.wake(self.job_id, reason))
        else:
            raise RuntimeError(f"scenario {self.scenario.id} did not settle in {MAX_ITERATIONS}")
        return self._result()

    def _finished(self) -> bool:
        if self.engine.state(self.job_id).status != "done":
            return False
        return not any(self.clock.pending[kind] > 0 for kind in _BLOCKING_KINDS)

    def _handle(self, timer: Timer) -> str | None:
        """Apply one due timer; return the wake reason it calls for, if any."""
        p = timer.payload
        now = self.clock.now()
        kind = p["kind"]
        if kind == "npc_reply":
            assert self.npc is not None
            self.npc.fire(p)
            return "inbound"
        if kind == "approve":
            awaiting = any(
                i.approval_id == p["approval_id"] and i.status == "awaiting_approval"
                for i in self.engine.state(self.job_id).intents.values()
            )
            if not awaiting:
                return None
            self._call(lambda e: e.approve(p["approval_id"], by="auto"))
            return "approval"
        if kind == "wake":
            return "timer"
        if kind == "duplicate_delivery":
            mid = p["data"]["message_id"]
            message = self.store.get("message", mid)
            if message is None:
                raise ValueError(f"duplicate_delivery of unknown message {mid!r}")
            self.store.append(
                "message_delivered", {"message": message}, now, cause="duplicate_delivery"
            )
            return "inbound"
        if kind == "world_patch":
            d = p["data"]
            self.store.append(
                "entity_patch",
                {"entity": d["entity"], "id": d["id"], "patch": d["patch"]},
                now,
                cause="scenario",
            )
            return "world_change"
        if kind == "crash_point":
            self._restart()
            return None
        raise ValueError(f"unknown timer kind {kind!r}")

    def _result(self) -> RunResult:
        llm_calls = [
            dict(record)
            for e in self.ledger.events()
            for record in e.payload.get("llm", [])
        ]
        return RunResult(
            job_id=self.job_id,
            final_state=self.engine.state(self.job_id),
            invariants=check_invariants(self.ledger, self.store),
            checkpoints=evaluate_checkpoints(self.scenario, self.store, self.ledger, self.job_id),
            restarts=self.restarts,
            llm_calls=llm_calls,
        )

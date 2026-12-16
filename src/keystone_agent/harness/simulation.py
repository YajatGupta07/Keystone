"""One simulated Project Alpha run on the virtual clock, steppable from outside.

``Simulation`` owns the simulated world (store, NPC vendors, fault injector, clock) and
the Keystone process (ledger, engine, outbox, gate), and is the ONE stepping loop that the
scenario runner, the tests and the MCP host all drive.

Everything that happens is a clock timer: scripted NPC replies (scheduled by the
NpcEngine), timed scenario events, auto-approvals (``delay_hours`` after an approval is
requested), human approvals (the job wakes at the next step) and job wakes (at
``Engine.next_wake_at``). The loop pops the earliest instant, handles every timer due
then, and wakes the job once if any of them asked for it.

Stopping: ``step_until()`` with no arguments runs to the scenario ``end`` (or until the
job is done with no NPC reply or auto-approval still to come). ``step_until(t)`` handles
the timers due at or before ``t``, then sets the clock to ``t`` (never past ``end``).
``until_quiet=True`` also stops when the job is waiting on a human: an approval is
awaiting (and nothing else is due at the current instant), unless approvals are automatic.

Crashes: ``crash_at="<point>:<action type>#<n>"`` (``#n`` defaults to 1) makes the
outbox crash hook raise ``SimulatedCrash`` on the n-th matching call, once per run.
A ``crash_point`` scenario event crashes on the spot, and ``restart()`` restarts on
demand. Either way only ``restart`` is appended (the engine finds a wake that died by
its missing ``wake_end`` marker, as after a real kill; ruling R24c), every
Engine/Outbox/Gate/WorldService/store/ledger object is thrown away, the same database
files are reopened, and the job is woken. The clock, fault injector, NPC engine and
crash hook are the simulated outside world, so they survive.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from keystone_agent.connectors.base import ChannelAdapter
from keystone_agent.connectors.config import ConnectorConfig
from keystone_agent.connectors.poller import Poller
from keystone_agent.connectors.router import ChannelRouter
from keystone_agent.connectors.shadow import ShadowRouter
from keystone_agent.harness.clock import Timer, VirtualClock, add_business_days
from keystone_agent.harness.faults import FaultInjector, FaultRule, SimulatedCrash
from keystone_agent.harness.inject import (
    ApproverAway,
    DateSlip,
    Duplicate,
    KillRestart,
    PriceChange,
    ToolOutage,
    VendorReply,
    parse_event,
    render_message,
    validate_against_world,
)
from keystone_agent.harness.scenario import Scenario, parse_offset
from keystone_agent.llm.gateway import Gateway, LLMUnavailable
from keystone_agent.logs import log, set_run
from keystone_agent.runtime.decisions import Action, EvidenceRef
from keystone_agent.runtime.engine import Engine
from keystone_agent.runtime.gate import Gate
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.runtime.outbox import Outbox, Outcome
from keystone_agent.runtime.scope import classify_goal
from keystone_agent.world.models import Message
from keystone_agent.world.npc import NpcEngine
from keystone_agent.world.seed import load_seed
from keystone_agent.world.service import AGENT_ID, WorldService
from keystone_agent.world.store import WorldStore

__all__ = ["REPO_ROOT", "CrashHook", "Simulation"]

REPO_ROOT = Path(__file__).resolve().parents[3]
MAX_ITERATIONS = 500
_CRASH_SPEC = re.compile(r"^([a-z_]+):([A-Za-z_]+)(?:#(\d+))?$")
_STATE_FILE = "sim_state.json"
_BLOCKING_KINDS = ("npc_reply", "approve", "inject", "rsvp")  # a done job still waits for these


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
        self.next_uid = 1  # deterministic: the same run gives the same uids

    def schedule(self, at: datetime, payload: dict) -> int:
        if "uid" not in payload:  # names the timer across a resume (a replayed handler checks it)
            payload["uid"] = f"u{self.next_uid}"
            self.next_uid += 1
        self.pending[payload.get("kind", "")] += 1
        return super().schedule(at, payload)

    def pop_due(self, upto: datetime) -> list[Timer]:
        due = super().pop_due(upto)
        for timer in due:
            self.pending[timer.payload.get("kind", "")] -= 1
        return due


class Simulation:
    """A scenario's world plus one Keystone process, stepped on the virtual clock.

    ``auto_approve``: None follows ``scenario.approvals.mode``; True approves every
    request ``delay_hours`` after it is made; False never approves (a human calls
    ``approve`` / ``reject``).
    """

    def __init__(
        self,
        scenario: Scenario,
        workdir: Path,
        planner: Gateway,
        extractor: Gateway,
        crash_at: str | None = None,
        auto_approve: bool | None = None,
        repo_root: Path | None = None,
        branch_id: str = "main",
        learned_dir: Path | None = None,
        specialists: Any = None,
        late_mode: str | None = None,
        approval_window_days: int | None = None,
        connectors: tuple[ConnectorConfig, dict[str, ChannelAdapter]] | None = None,
        shadow: bool = False,
        _resume: bool = False,
    ) -> None:
        from keystone_agent.config import load_config  # local: config reads keystone.toml

        # explicit argument, then the scenario's pin, then the config
        cfg = load_config()
        self.late_mode = late_mode or scenario.late_submittals_mode or cfg.late_submittals_mode
        self.approval_window_days = approval_window_days or cfg.approval_overdue_business_days
        self.specialists = specialists  # R77a: shared by every engine a restart builds; the caller closes it
        # R72d: learned playbooks live in the run directory unless told otherwise, never the repo
        self.learned_dir = Path(learned_dir) if learned_dir is not None else Path(workdir) / "playbooks" / "learned"
        if learned_dir is None and not _resume:  # a run starts clean like its databases; a restart (``_open``) keeps it
            shutil.rmtree(self.learned_dir, ignore_errors=True)
            for path in scenario.learned_playbooks:  # R75a: playbooks learned on an earlier job
                self.learned_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy(Path(repo_root or REPO_ROOT) / path, self.learned_dir)
        self.scenario = scenario
        self.workdir = Path(workdir)
        self.planner = planner
        self.extractor = extractor
        self.crash_hook = CrashHook(crash_at)
        self.branch_id = branch_id
        self.repo_root = Path(repo_root) if repo_root is not None else REPO_ROOT
        # Shadow (zero-risk pilot): nothing leaves, so every approval is granted automatically
        self.shadow = shadow
        self.auto_approve = shadow or (
            scenario.approvals.mode == "auto_after" if auto_approve is None else auto_approve
        )
        self.start = scenario.start
        self.end = parse_offset(scenario.end, self.start)

        # The simulated outside world: survives restarts.
        self._clock = _TrackingClock(self.start)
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
        self._restarts = 0
        self._job_id = ""
        self.last_stop: str | None = None  # ``stopped`` of the latest step_until
        self._approvals_scheduled: set[str] = set()
        self._overdue_scheduled: set[str] = set()
        self._wake_times: set[datetime] = set()
        self._done_uids: set[str] = set()  # timers whose effect is already in the world (resume)
        self._unhandled: list[Timer] = []  # popped, handler not finished (see ``_save_state``)

        # The process: rebuilt from disk on every restart.
        self._store: WorldStore
        self._ledger: Ledger
        self._service: WorldService
        self._engine: Engine

        self.workdir.mkdir(parents=True, exist_ok=True)
        self.run_id = (
            json.loads((self.workdir / "run.json").read_text())["run_id"] if _resume
            else self._new_run_id(connectors is not None, shadow)
        )
        set_run(self.run_id)
        log.info("run %s scenario=%s", "resumed" if _resume else "started", scenario.id)
        self._router = (
            ChannelRouter(connectors[0], connectors[1], self.run_id) if connectors else None
        )
        if shadow and self._router is not None:
            self._router = ShadowRouter(self._router)  # reads stay; delivery raises
        self._poller: Poller | None = None
        self._mapped = frozenset(self._router.config.parties) if self._router else frozenset()
        try:  # a failed start (bad seed) must not leave the databases open
            self._open()
            if _resume:  # the world and ledger are on disk; ``resume`` restores the rest
                return
            load_seed(self._store, self.repo_root / scenario.seed_file, self.start)
            overlays = scenario.seed_overlay or []  # R69, R72b: stacked in order
            for overlay in [overlays] if isinstance(overlays, str) else overlays:
                load_seed(self._store, self.repo_root / overlay, self.start)
            for policy in scenario.policies:  # R44: scenario rules, after the seed's
                self._store.append(
                    "entity_upsert",
                    {"entity": "policy", "id": policy["id"], "data": policy},
                    self.start,
                    cause="scenario",
                )
            for party in scenario.parties:  # R46: e.g. a delegate on file
                self._store.append(
                    "entity_upsert",
                    {"entity": "party", "id": party["id"], "data": party},
                    self.start,
                    cause="scenario",
                )
            for rp in scenario.record_patches:  # R46: e.g. a submittal's required_docs
                if self._store.get(rp.entity, rp.id) is None:
                    raise ValueError(f"record_patches: unknown {rp.entity} {rp.id!r}")
                self._store.append(
                    "entity_patch",
                    {"entity": rp.entity, "id": rp.id, "patch": rp.patch},
                    self.start,
                    cause="scenario",
                )
            for i, rsvp in enumerate(scenario.rsvps):
                if rsvp.party_id in self._mapped:  # a real party RSVPs for itself
                    continue
                self._clock.schedule(
                    parse_offset(rsvp.at, self.start), {"kind": "rsvp", "index": i, "tries": 0}
                )
            for ev in scenario.events:
                if self._router is not None and ev.kind == "inject":
                    continue  # a live run's inbound traffic is real: no scripted injections
                if ev.kind == "inject":  # R46: a scripted injection; its ids must exist now
                    validate_against_world(parse_event(ev.data), self._store)
                if ev.kind != "fault":
                    self._clock.schedule(
                        parse_offset(ev.at, self.start), {"kind": ev.kind, "data": dict(ev.data)}
                    )
            self._save_state()
        except BaseException:
            self.close()
            raise


    @classmethod
    def resume(
        cls, workdir: Path, planner: Gateway, extractor: Gateway, **kw: Any
    ) -> Simulation:
        """Reopen a run whose process is gone (a real kill): same databases, same run id (so
        the external keys match what the dead process sent), clock and timers from
        ``sim_state.json``, router rebuilt from ``connectors=`` for a live run. The job is then
        woken with ``restart``, which reconciles first (spec 6.3). Errors are ``ValueError``.

        ``recover=False`` (a keyword) skips that restart and wake: for reopening a run this same
        process closed cleanly a moment ago (the daemon's later ticks), where nothing died."""
        recover = kw.pop("recover", True)
        readonly = kw.pop("readonly", False)  # explain/refusals: open the stores, touch nothing
        workdir = Path(workdir)
        try:
            meta = json.loads((workdir / "run.json").read_text())
        except (OSError, ValueError):
            raise ValueError(f"no run to resume in {workdir}") from None
        if meta.get("live_channels") and kw.get("connectors") is None:
            raise ValueError(
                f"the run in {workdir} used live channels: resume needs the connectors config "
                "(~/.config/keystone/connectors.toml); it will not resume simulated"
            )
        if not meta.get("live_channels"):
            kw["connectors"] = None
        kw["shadow"] = bool(meta.get("shadow"))  # a shadow run stays shadow: no caller may lift it
        try:
            state = json.loads((workdir / _STATE_FILE).read_text())
            now = datetime.fromisoformat(state["now"])
            pending = [(datetime.fromisoformat(t["at"]), t["payload"]) for t in state["timers"]]
            job_id, restarts = state["job_id"], int(state["restarts"])
            npc_done = {(str(a), int(b)) for a, b in state["npc_scheduled"]}
            fault_rules = state["faults"]
            kw.setdefault("auto_approve", bool(state["auto_approve"]))
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise ValueError(f"cannot resume: {workdir / _STATE_FILE} is missing or torn ({e!r})") from None
        if "scenario" not in kw:
            from keystone_agent.host import find_scenario  # late: host imports this module

            kw["scenario"] = find_scenario(kw.get("repo_root") or REPO_ROOT, meta["scenario"])
        sim = cls(workdir=workdir, planner=planner, extractor=extractor, _resume=True, **kw)
        if readonly:  # no restore: no wake, no request processing, no state write
            return sim
        try:
            sim._restore(now, pending, job_id, restarts, npc_done, fault_rules, recover)
        except BaseException:
            sim.close()
            raise
        return sim

    def _restore(
        self, now: datetime, pending: list, job_id: str, restarts: int, npc_done: set,
        fault_rules: list[dict], recover: bool = True,
    ) -> None:
        self._clock.advance_to(now)
        for at, payload in pending:
            self._clock.schedule(at, payload)
        self.faults.restore(fault_rules)
        self._done_uids = {
            e.payload["timer_uid"] for e in self._store.events() if e.payload.get("timer_uid")
        }
        seen = (
            [p["uid"] for _, p in pending if "uid" in p] + list(self._done_uids)
            + [r["uid"] for r in fault_rules if r.get("uid")]  # an outage's uid is not reused
        )
        self._clock.next_uid = 1 + max((int(u[1:]) for u in seen if u[1:].isdigit()), default=0)
        self._job_id, self._restarts = job_id, restarts
        assert self.npc is not None
        self.npc._scheduled |= npc_done
        for m in self._store.query("message", from_party=AGENT_ID):  # replies the dead process
            self.npc.on_outbound(Message.model_validate(m))  # never got to schedule (idempotent)
        for meeting in self._store.query("meeting"):
            if not meeting.get("external_id"):  # a real meeting never reaches a scripted NPC
                self.npc.on_meeting(meeting)
        if job_id:
            # an approval is "scheduled" if its timer is back or it is no longer awaiting; an
            # awaiting one with neither (killed inside the approve handler) is rescheduled below
            awaiting = set(self.awaiting_approvals())
            self._approvals_scheduled = {
                i.approval_id for i in self._engine.state(job_id).intents.values()
                if i.approval_id and i.approval_id not in awaiting
            } | {p["approval_id"] for _, p in pending if p["kind"] == "approve"}
            self._overdue_scheduled = {p["approval_id"] for _, p in pending if p["kind"] == "overdue"}
            if recover:
                self.restart()  # logs ``restart``, wakes the job: the outbox reconciles first
        if self._poller is not None:
            self._process_requests()  # a request left ``starting``, acks still owed
        self._save_state()

    def _save_state(self) -> None:
        """Atomically write ``sim_state.json`` (temp file, fsync, rename): what ``resume``
        needs that the world and ledger do not hold. A kill mid-write leaves the old file."""
        assert self.npc is not None
        state = {
            "job_id": self._job_id,
            "auto_approve": self.auto_approve,
            "restarts": self._restarts,
            "now": self._clock.now().isoformat(),
            # popped but not yet handled timers stay pending: a kill inside handler k must not
            # lose timers k+1..n (each is dropped from the file only after its handler returns)
            "timers": [
                {"at": t.at.isoformat(), "payload": t.payload}
                for t in [*self._unhandled, *self._clock.timers()]
            ],
            "npc_scheduled": sorted([p, i] for p, i in self.npc._scheduled),
            "faults": self.faults.snapshot(),
        }
        path = self.workdir / _STATE_FILE
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w") as f:
            f.write(json.dumps(state, default=str))  # shortcut: non-JSON payload values become text
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    # ---- read-only views ------------------------------------------------------

    @property
    def engine(self) -> Engine:
        return self._engine

    @property
    def ledger(self) -> Ledger:
        return self._ledger

    @property
    def world(self) -> WorldService:
        return self._service

    @property
    def store(self) -> WorldStore:
        return self._store

    @property
    def clock(self) -> VirtualClock:
        return self._clock

    @property
    def job_id(self) -> str:
        return self._job_id

    @property
    def restarts(self) -> int:
        return self._restarts

    @property
    def pending_timers(self) -> int:
        return sum(n for n in self._clock.pending.values() if n > 0)

    # ---- process lifecycle ------------------------------------------------------

    def _new_run_id(self, live_channels: bool, shadow: bool = False) -> str:
        """A fresh id for every Simulation (always a fresh seed), so a new rehearsal never
        finds the previous run's real sends. Restarts inside this run reuse ``self.run_id``."""
        run_id = uuid.uuid4().hex
        meta = {"run_id": run_id, "scenario": self.scenario.id, "live_channels": live_channels}
        if shadow:
            meta["shadow"] = True
        (self.workdir / "run.json").write_text(json.dumps(meta))
        return run_id

    def _open(self) -> None:
        self._store = WorldStore(self.workdir / "world.db", branch_id=self.branch_id)
        self._ledger = Ledger(self.workdir / "ledger.db", branch_id=self.branch_id)
        self._service = WorldService(
            self._store, self._clock, self.faults, on_outbound=self._on_outbound,
            on_meeting=self._on_meeting, router=self._router, crash_hook=self.crash_hook,
        )
        if self._router is not None:
            self._poller = Poller(self._router, self._store, self._clock, self._router.config)
        if self.npc is None:
            self.npc = NpcEngine(self.scenario, self._service, self._clock, self._mapped)
        else:  # the NPCs outlive the process; point them at the new service
            self.npc._service = self._service
        self._engine = Engine(
            self._ledger,
            self._service,
            self.planner,
            self.extractor,
            self._clock,
            Outbox(self._ledger, self._service, self.crash_hook, shadow=self.shadow),
            Gate(),
            self.start.date(),
            learned_dir=self.learned_dir,
            specialists=self.specialists,
            late_mode=self.late_mode,
            approval_window_days=self.approval_window_days,
        )

    def _on_outbound(self, msg: Any) -> None:
        assert self.npc is not None
        self.npc.on_outbound(msg)

    def _on_meeting(self, meeting: dict) -> None:
        assert self.npc is not None
        self.npc.on_meeting(meeting)

    def _fire_rsvp(self, p: dict, now: datetime) -> str | None:
        """A scripted RSVP: patch the newest meeting the party attends whose ``about`` intersects the script's
        (newest = highest MTG number). No such meeting yet: try again one business day later,
        at most 5 tries in all, then drop it with a ``sim_event``."""
        r = self.scenario.rsvps[p["index"]]
        found = [
            m for m in self._store.query("meeting")
            if set(m.get("about") or []) & set(r.about) and r.party_id in m["attendees"]
        ]
        if not found:
            if p["tries"] + 1 >= 5:
                self._store.append(
                    "sim_event",
                    {"rsvp_dropped": {"party_id": r.party_id, "about": r.about, "tries": 5}},
                    now, cause="npc",
                )
            else:
                self._clock.schedule(
                    add_business_days(now, 1),
                    {**{k: v for k, v in p.items() if k != "uid"}, "tries": p["tries"] + 1}
                )
            return None
        m = max(found, key=lambda x: int(re.sub(r"\D", "", x["id"]) or 0))
        self._service.unfaulted().records_update(  # the sim's act, never Keystone's outage
            "meeting", m["id"], {"rsvps": {**m["rsvps"], r.party_id: r.response}},
            f"rsvp:{p['index']}:{m['id']}", [], cause="npc",
        )
        return "inbound"

    def close(self) -> None:
        for resource in ("_ledger", "_store"):
            if hasattr(self, resource):
                getattr(self, resource).close()

    def restart(self) -> None:
        """Kill the Keystone process and start a new one from the same database files."""
        self._require_job()
        # Only the restart itself is logged: the engine detects a dead wake on its own
        # (no wake_end marker), exactly as after a real kill (ruling R24c).
        self._ledger.append(self._job_id, EventKind.restart, {}, self._clock.now())
        self.close()
        self._open()
        self._restarts += 1
        self._wake_times.clear()  # the new process schedules its own next wake
        self._call(lambda e: e.wake(self._job_id, "restart"))

    def _call(self, fn: Callable[[Engine], object]) -> None:
        """Run one engine call; on a simulated crash restart from disk. Then schedule
        whatever approvals and wakes the job now needs."""
        try:
            fn(self._engine)
        except SimulatedCrash:
            self.restart()
            return  # the restart's own wake already scheduled the follow-ups
        except LLMUnavailable:  # incl. ReplayMiss: the engine logged a wake_error
            self.last_stop = "provider_unavailable"
            self._schedule_followups()  # ...so its 1h retry wake must still be scheduled
            raise
        self._schedule_followups()

    def _real_party(self, action: Action) -> bool:
        """The action's recipient or any attendee is a mapped (real) party."""
        if self.shadow:
            return False  # nothing leaves, so no real person is affected: auto-approval is safe
        ids = {action.target.get("party_id"), *action.args.get("attendees", [])}
        return bool(ids & self._mapped)

    @property
    def live(self) -> bool:
        return self._router is not None

    def _schedule_followups(self) -> None:
        now = self._clock.now()
        if self.auto_approve:
            delay = timedelta(hours=self.scenario.approvals.delay_hours)
            for intent in self._engine.state(self._job_id).intents.values():
                aid = intent.approval_id
                if intent.status != "awaiting_approval" or aid is None:
                    continue
                if aid in self._approvals_scheduled or self._real_party(intent.action):
                    continue  # a mapped party is a real person: only a human may approve
                self._approvals_scheduled.add(aid)
                self._clock.schedule(now + delay, {"kind": "approve", "approval_id": aid})
        for aid, due in self._engine.approval_deadlines(self._job_id):  # an approver may be away
            if aid not in self._overdue_scheduled:
                self._overdue_scheduled.add(aid)
                self._clock.schedule(max(due, now), {"kind": "overdue", "approval_id": aid})
        at = self._engine.next_wake_at(self._job_id)
        self._wake_times = {t for t in self._wake_times if t >= now}  # past ones fired
        if at is not None:
            at = max(at, now)
            if at not in self._wake_times:
                self._wake_times.add(at)
                self._clock.schedule(at, {"kind": "wake"})
        self._save_state()

    def _require_job(self) -> None:
        if not self._job_id:
            raise ValueError("no job started yet: call start_job first")

    # ---- driving the job ----------------------------------------------------------

    def start_job(self, goal: str | None = None, request_id: str | None = None) -> str:
        """Create the job (``scenario.job`` by default) and run its first wake. One job at a
        time: a new one may start once the current one is done."""
        if self._job_running():
            raise ValueError(f"job {self._job_id} is already running in this simulation")
        self._job_id = self._engine.start_job(
            goal if goal is not None else self.scenario.job, request_id
        )
        self._save_state()  # before the first wake: a kill in it must still find the job
        self._call(lambda e: e.wake(self._job_id, "start"))
        return self._job_id

    def approve(
        self, approval_id: str, by: str = "human", digest: str | None = None,
        claimed_by: str | None = None,
    ) -> Outcome | None:
        """Approve an awaiting Tier-2 action; the job wakes at the next step. ``digest``: the
        reviewed action digest (R45); a mismatch raises ``ValueError``.

        Returns the outbox outcome, or None when the process crashed on the way
        (it has then restarted and will finish the action itself).
        """
        self._require_job()
        outcome: list[Outcome] = []
        self._call(lambda e: outcome.append(e.approve(approval_id, by=by, digest=digest, claimed_by=claimed_by)))
        self._clock.schedule(self._clock.now(), {"kind": "approval"})
        self._save_state()  # a close() right after must not lose the timer
        return outcome[0] if outcome else None

    def reject(self, approval_id: str, note: str, by: str = "human",
               claimed_by: str | None = None) -> str | None:
        """Deny an awaiting (or failed) Tier-2 action; the job wakes at the next step. A message
        comes back when the cancel could only be recorded (the delivery check is down)."""
        self._require_job()
        msg = self._engine.reject(approval_id, note, by=by, claimed_by=claimed_by)
        self._clock.schedule(self._clock.now(), {"kind": "approval"})
        self._save_state()
        return msg

    def override_scope(self, note: str, by: str = "human") -> None:
        """A human lifts the scope refusal (R43 review); the job wakes at the next step."""
        self._require_job()
        self._engine.override_scope(self._job_id, by=by, note=note)
        self._clock.schedule(self._clock.now(), {"kind": "scope_override"})
        self._save_state()

    def answer(self, ref: str, text: str, by: str = "human", claimed_by: str | None = None) -> bool:
        """A human answers one of the job's questions; a job that acts on it wakes at the next step."""
        self._require_job()
        acts = self._engine.answer(self._job_id, ref, text, by=by, claimed_by=claimed_by)
        if acts:
            self._clock.schedule(self._clock.now(), {"kind": "human_answer"})
        self._save_state()
        return acts

    def cancel(self, by: str = "human") -> None:
        self._require_job()
        self._engine.cancel(self._job_id, by=by)
        self._save_state()

    def inject(self, event: dict | BaseModel) -> dict:
        """Drop ONE judge event into the running world (ruling R46, ``harness/inject.py``).

        The event is validated (schema, then every id against the world) and scheduled as a
        timer at the current sim time or its ``at`` offset (not before now, not after the
        scenario end); it fires at the next step. Returns ``{kind, at, note}``. Raises
        ``ValueError`` for a bad event; nothing is scheduled then."""
        self._require_job()
        ev = parse_event(event)
        validate_against_world(ev, self._store)
        self._refuse_fabricated(ev)
        now = self._clock.now()
        at = now if ev.at is None else parse_offset(ev.at, self.start)
        if at < now:
            raise ValueError(f"at {ev.at!r} ({at.isoformat()}) is before now ({now.isoformat()})")
        if at > self.end:
            raise ValueError(f"at {ev.at!r} is after the scenario end ({self.end.isoformat()})")
        self._clock.schedule(at, {"kind": "inject", "event": ev.model_dump(mode="json")})
        note = None
        if self._engine.state(self._job_id).status == "done":
            note = "the job is done and no longer wakes; the event only reaches the world"
        return {"kind": ev.kind, "at": at.isoformat(), "note": note}

    def _refuse_fabricated(self, ev: Any) -> None:
        """Hard rule 1: in a live run a mapped party is a real person, so nobody may make up
        their email (reply, date slip, price change, away notice) or re-deliver their message."""
        if isinstance(ev, VendorReply | ApproverAway):
            pid = ev.party_id
        elif isinstance(ev, DateSlip | PriceChange):
            pid = ev.party_id or self._store.get("submittal", ev.submittal_id)["vendor_id"]
        elif isinstance(ev, Duplicate):
            pid = self._store.get("message", ev.message_id)["from_party"]
        else:
            return
        if pid in self._mapped:
            raise ValueError(
                f"{ev.kind} would fabricate an email from {pid}, a real party in this live run"
            )

    def _fire_injection(self, data: dict, uid: str | None = None) -> str | None:
        """Apply a fired ``inject`` timer; return the wake reason it calls for, if any."""
        ev = parse_event(data)
        now = self._clock.now()
        record = {"inject": ev.model_dump(mode="json", exclude_none=True), "timer_uid": uid}
        if isinstance(ev, ToolOutage):
            # no timer_uid: the saved faults, not this event, decide whether the outage applied
            record["outage_uid"] = record.pop("timer_uid")
            if any(r["uid"] == uid for r in self.faults.snapshot() if uid):
                return None  # the rule came back with the saved faults
            self.faults.add(
                FaultRule(tool=ev.tool, start=now, end=now + timedelta(hours=ev.hours),
                          count=10**9, uid=uid)
            )
            if uid is None or not any(e.kind == "sim_event" and e.payload.get("outage_uid") == uid
                       for e in self._store.events()):  # a replay after a kill logs it once
                self._store.append("sim_event", record, now, cause="inject")
            return None
        if isinstance(ev, KillRestart):
            self._store.append("sim_event", record, now, cause="inject")  # before the restart
            self.restart()
            return None
        if isinstance(ev, Duplicate):
            message = self._store.get("message", ev.message_id)
            if message is None:  # validated at inject time; the world never deletes mail
                raise ValueError(f"duplicate of unknown message {ev.message_id!r}")
            self._store.append(
                "message_delivered", {"message": message, "timer_uid": uid}, now, cause="inject"
            )
            return "inbound"
        sender, subject, body, language = render_message(ev, self._store)
        # reply on Keystone's latest thread to that party, as a real reply would
        last = max(
            (
                m
                for m in self._store.query("message", to_party=sender)
                if m["from_party"] == AGENT_ID
            ),
            key=lambda m: (m["sent_at"], m["id"]),
            default=None,
        )
        if subject is None:
            prefix = "Automatic reply: " if isinstance(ev, ApproverAway) else ""
            subject = prefix + (f"Re: {last['subject']}" if last else "(no subject)")
        mid = self._service.next_message_id()
        msg = Message(
            id=mid,
            channel="email",
            thread_id=last["thread_id"] if last else f"T-{mid}",
            from_party=sender,
            to_party=AGENT_ID,
            sent_at=now,
            subject=subject,
            body=body,
            language=language,
        )
        self._store.append(
            "message_delivered",
            {"message": msg.model_dump(mode="json"), "timer_uid": uid}, now, cause="inject",
        )
        return "inbound"

    def awaiting_approvals(self) -> list[str]:
        if not self._job_id:
            return []
        return [
            i.approval_id
            for i in self._engine.state(self._job_id).intents.values()
            if i.status == "awaiting_approval" and i.approval_id
        ]

    def finished(self) -> bool:
        """The job is done and no NPC reply or auto-approval is still to come."""
        if not self._job_id or self._engine.state(self._job_id).status != "done":
            return False
        return not any(self._clock.pending[kind] > 0 for kind in _BLOCKING_KINDS)

    def step_until(self, t: datetime | None = None, until_quiet: bool = False) -> dict:
        """Handle timers in order until ``t`` / the scenario end / the job is finished,
        or (``until_quiet``) control passes to a human. Returns ``{sim_time, stopped}``:

        - ``finished``: the job is done and no NPC reply or auto-approval is to come;
        - ``awaiting_human``: (until_quiet) approvals are pending and nothing else is due
          now; the caller must approve or reject before time can move on;
        - ``end``: the next timer lies beyond the scenario end;
        - ``idle``: no timers left at all (nothing will happen by itself);
        - ``until``: the next timer lies beyond ``t``.

        ``LLMUnavailable`` propagates, with the engine's retry wake already scheduled.

        With connectors the poller runs first, even before any job exists (a channel request
        can start it); without a job the clock just moves to ``t`` and ``stopped`` is ``idle``."""
        if self._poller is None:
            self._require_job()
        else:
            self.poll_now()
            if not self._job_id:
                if t is not None and min(t, self.end) > self._clock.now():
                    self._clock.advance_to(min(t, self.end))
                self.last_stop = "idle"
                return {"sim_time": self._clock.now(), "stopped": "idle"}
        stopped = ""
        for _ in range(MAX_ITERATIONS):
            if self._poller is not None:
                self._advance_queue()
            if self.finished():
                stopped = "finished"
                break
            if until_quiet and self._waiting_on_human():
                stopped = "awaiting_human"
                break
            at = self._clock.next_at()
            if at is None:
                stopped = "idle"
                break
            if at > self.end:
                stopped = "end"
                break
            if t is not None and at > t:
                stopped = "until"
                break
            self._clock.advance_to(at)
            reasons: list[str] = []
            failed: LLMUnavailable | None = None
            self._unhandled = self._clock.pop_due(at)
            self._save_state()
            try:
                for timer in list(self._unhandled):  # popped timers are gone: handle every one
                    try:
                        if r := self._handle(timer):
                            reasons.append(r)
                    except LLMUnavailable as e:
                        failed = failed or e
                    self._unhandled.remove(timer)
                    self._save_state()
            finally:
                self._unhandled = []  # an error in flight: the in-memory timers are gone, as before
            if failed is not None:  # no merged wake: it would hit the same dead model; the retry wake covers it
                raise failed
            if reasons:  # coalesce: one wake for everything due at this instant
                reason = reasons[0]
                self._call(lambda e, reason=reason: e.wake(self._job_id, reason))
        else:
            raise RuntimeError(f"scenario {self.scenario.id} did not settle in {MAX_ITERATIONS}")
        if t is not None and stopped != "awaiting_human":
            target = min(t, self.end)
            if target > self._clock.now():
                self._clock.advance_to(target)
        self.last_stop = stopped
        self._save_state()
        return {"sim_time": self._clock.now(), "stopped": stopped}

    # ---- channels: poll, job requests, queue ------------------------------------------

    def poll_now(self) -> dict:
        """Poll every enabled channel once, start or queue channel job requests, and wake the
        job if real messages or RSVPs arrived. Returns the poll counts."""
        if self._poller is None:
            raise ValueError("no connectors configured: nothing to poll")
        res = self._poller.poll()
        self._process_requests()
        if (res.messages or res.rsvps) and self._job_id:
            self._clock.schedule(self._clock.now(), {"kind": "inbound"})
        return {"messages": res.messages, "rsvps": res.rsvps,
                "job_requests": res.job_requests, "unmapped": res.unmapped}

    def channel_errors(self) -> dict[str, str]:
        """Latest trouble per channel, from the logs: ``poll_error`` (a ConnectorAuthError is
        ``auth_error``, anything else ``unreachable``) and a delivery that failed on
        ``connector_auth`` until a later effect succeeds."""
        out: dict[str, str] = {}
        for e in self._store.events():
            p = e.payload
            if e.kind == "sim_event" and p.get("type") == "poll_error":
                err = p["error"]
                if err is None:
                    out.pop(p["channel"], None)
                else:
                    out[p["channel"]] = (
                        "auth_error" if err.startswith("ConnectorAuthError") else "unreachable"
                    )
        via: dict[str, str] = {}  # idempotency key -> the real channel that carried it
        for e in self._store.events():
            x = e.payload.get("external")
            rec = e.payload.get("message") or e.payload.get("data") or {}
            if isinstance(x, dict) and rec.get("idempotency_key") and "channel" in x:
                via[rec["idempotency_key"]] = x["channel"]
        sent: dict[str, str] = {}
        for e in self._ledger.events():
            if e.kind is EventKind.effect_failed and e.payload.get("error") == "connector_auth":
                if ch := e.payload.get("channel"):
                    sent[ch] = "auth_error"
            elif e.kind is EventKind.effect_executed:
                sent.pop(via.get(e.payload["key"], ""), None)  # only that channel recovered
        return {**sent, **out}

    def _job_running(self) -> bool:
        if not self._job_id:
            return False
        state = self._engine.state(self._job_id)
        return state.status != "done" and not state.refused

    def _requests(self, status: str | None = None) -> list[dict]:
        return [r for r in self._store.query("job_request") if status in (None, r["status"])]

    def _patch_request(self, rid: str, **patch: object) -> None:
        self._store.append(
            "entity_patch", {"entity": "job_request", "id": rid, "patch": patch},
            self._clock.now(), cause="connector",
        )

    def _advance_queue(self) -> None:
        """Start the oldest queued request when no job is running."""
        if (self._requests("queued") or self._requests("starting")) and not self._job_running():
            self._process_requests()

    def _process_requests(self) -> None:
        """Refuse out-of-scope requests, start the oldest queued one when idle, and send each
        request its one acknowledgement (``ack-<request id>``, exactly-once)."""
        for r in self._requests("starting"):  # the process died between job_created and the patch
            job = next(
                (e.job_id for e in self._ledger.events()
                 if e.kind is EventKind.job_created and e.payload.get("request_id") == r["id"]),
                None,
            )
            if job is None:
                self._patch_request(r["id"], status="queued")  # nothing was created: start fresh
                continue
            self._patch_request(r["id"], status="started", job_id=job)
            if self._job_id != job:
                self._job_id = job
                if not any(e.kind is EventKind.wake for e in self._ledger.events(job)):
                    self._call(lambda e, job=job: e.wake(job, "start"))
        for r in self._requests("queued"):
            verdict = classify_goal(r["goal"])
            if not verdict.in_scope:
                reason = f"{verdict.category}: {', '.join(verdict.matched)}"
                self._patch_request(r["id"], status="refused", reason=reason)
        for r in self._requests("queued"):
            if self._job_running():
                break
            self._patch_request(r["id"], status="starting")
            before = self._job_id
            try:
                self.start_job(r["goal"], r["id"])
            finally:  # the job exists even if its first wake hit an outage
                if self._job_id != before:
                    self._patch_request(r["id"], status="started", job_id=self._job_id)
        queue = [r["id"] for r in self._requests("queued")]
        for r in self._requests():
            if r["acked"]:
                continue
            text = r.get("ack_text")
            if text is None:  # frozen now: a retry must send the same text (same exactly-once key)
                if r["status"] == "refused":
                    text = f"Refused: {r['reason']}"
                elif r["status"] == "started":
                    text = f"Started {r['job_id']}: {r['goal']}"
                else:
                    text = f"Queued behind {self._job_id} (position {queue.index(r['id']) + 1}): {r['goal']}"
                self._patch_request(r["id"], ack_text=text)
            ack = Action(
                type="post_team_update", step_id=f"ack-{r['id']}",
                target={"party_id": r["from_party"]}, args={"text": text, "about": []},
                evidence=[EvidenceRef(kind="record", id=r["id"])],
                confidence=1.0, rationale="acknowledge the job request where it came from",
            )
            status = self._engine.submit_intake(ack)
            if status == "blocked":  # a rule may lift: retried next poll, recorded once
                if not r.get("ack_blocked"):
                    self._patch_request(r["id"], ack_blocked=True)
                    self._store.append(
                        "sim_event", {"type": "ack_blocked", "request": r["id"]},
                        self._clock.now(), cause="connector",
                    )
            elif status not in ("recorded", "failed"):
                self._patch_request(r["id"], acked=True)  # a failed send is retried next poll

    def _waiting_on_human(self) -> bool:
        """An approval awaits a human, and nothing else is due at the current instant."""
        if not self._job_id:
            return False
        waiting = any(
            i.status == "awaiting_approval" and i.approval_id
            and (not self.auto_approve or self._real_party(i.action))  # auto skips real parties
            for i in self._engine.state(self._job_id).intents.values()
        )
        if not waiting:
            return False
        at = self._clock.next_at()
        return at is None or at > self._clock.now()

    def _handle(self, timer: Timer) -> str | None:
        """Apply one due timer; return the wake reason it calls for, if any."""
        p = timer.payload
        now = self._clock.now()
        kind = p["kind"]
        if p.get("uid") in self._done_uids:
            return None  # a restored timer whose handler the dead process had already finished
        self._done_uids.add(p.get("uid", ""))
        if kind == "npc_reply":
            assert self.npc is not None
            self.npc.fire(p)
            return "inbound"
        if kind == "rsvp":
            return self._fire_rsvp(p, now)
        if kind == "approve":
            awaiting = [
                i for i in self._engine.state(self._job_id).intents.values()
                if i.approval_id == p["approval_id"] and i.status == "awaiting_approval"
            ]
            if not awaiting or self._real_party(awaiting[0].action):
                return None  # a mapped party is a real person: only a human may approve
            self._call(lambda e: e.approve(
                p["approval_id"], by="shadow-auto (nothing is sent)" if self.shadow else "auto"))
            return "approval"
        if kind == "overdue":  # wake only if the approval is still unanswered and not yet escalated
            due = [a for a, _ in self._engine.approval_deadlines(self._job_id)]
            return "approval_overdue" if p["approval_id"] in due else None
        if kind == "approval":  # a human approved or rejected since the last step
            return "approval"
        if kind == "wake":
            return "timer"
        if kind == "inbound":  # the poller wrote real messages or RSVPs
            return "inbound"
        if kind == "scope_override":  # a human lifted the scope refusal since the last step
            return "scope_override"
        if kind == "human_answer":  # a person answered one of the job's questions
            return "human_answer"
        if kind == "duplicate_delivery":
            mid = p["data"]["message_id"]
            message = self._store.get("message", mid)
            if message is None:
                raise ValueError(f"duplicate_delivery of unknown message {mid!r}")
            if message["from_party"] in self._mapped:
                return None  # a real party's message is never replayed by the simulation
            self._store.append(
                "message_delivered", {"message": message, "timer_uid": p.get("uid")}, now,
                cause="duplicate_delivery",
            )
            return "inbound"
        if kind == "world_patch":
            d = p["data"]
            self._store.append(
                "entity_patch",
                {"entity": d["entity"], "id": d["id"], "patch": d["patch"]},
                now,
                cause="scenario",
            )
            return "world_change"
        if kind == "crash_point":
            self._store.append(  # before the restart: a replay of this timer must skip it
                "sim_event", {"type": "timer_handled", "timer_uid": p.get("uid")}, now, cause="scenario"
            )
            self.restart()
            return None
        if kind == "inject":  # sim_inject puts "event"; a scenario's inject event "data"
            return self._fire_injection(p["event"] if "event" in p else p["data"], p.get("uid"))
        raise ValueError(f"unknown timer kind {kind!r}")

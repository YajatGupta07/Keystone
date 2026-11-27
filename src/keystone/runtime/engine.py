"""Engine: owns long-running jobs and runs one wake at a time (design §7.3).

A wake: append ``wake``; reconcile the outbox (and retry sends that failed on a tool
outage); read new inbound mail through the quarantined extractor and append one
``observation`` per message id, ever; apply Tier-1 record updates derived
deterministically from verified facts; compute CPM schedule risk; ask the planner
for a plan (first wake) and a decision; push every action through the gate and the
exactly-once outbox; append escalations; and, on ``done``, claim-check the report.

Hard rules enforced here, never delegated to the model:

- Inbound text is untrusted. Only extractor facts whose quotes were verified against
  the body are used, a suspicious message changes nothing, low confidence or two
  candidate dates escalate, and a reply only updates submittals of its own sender.
- Nothing bypasses the gate, and Tier 2 waits for a human (the outbox enforces it).
- The report's at-risk list comes from CPM, and report evidence must resolve to real
  objects; unresolvable evidence is dropped, and so is a line left with none.
- Invalid model output becomes an escalation, never a guess.

Every step is idempotent, so a wake that stops early (``ToolUnavailable``) or a
process that dies mid-wake is repaired by simply waking again. In particular, Tier-1
updates are re-derived from every observation in the ledger on every wake: their
outbox keys make re-application a no-op, and an update that never ran (crash or
outage between ``observation`` and the update) runs on the next wake.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta

from pydantic import BaseModel, Field

from keystone.harness.clock import VirtualClock
from keystone.harness.faults import ToolUnavailable
from keystone.llm.gateway import Gateway, LLMOutputInvalid
from keystone.runtime.decisions import Action, Escalation, EvidenceRef, Report
from keystone.runtime.gate import Gate
from keystone.runtime.ledger import EventKind, Ledger
from keystone.runtime.outbox import Outbox, Outcome
from keystone.runtime.planner import build_state_card, decide, plan_job
from keystone.runtime.state import IntentRecord, JobState, fold
from keystone.specialists.cpm import RiskItem, compute, submittal_schedule_risk
from keystone.specialists.extract import ReplyFacts, _quote_contains_date, extract_reply
from keystone.world.models import Submittal
from keystone.world.service import AGENT_ID, WorldService

__all__ = ["Engine", "WakeResult"]

MIN_CONFIDENCE = 0.5
RETRY_AFTER = timedelta(hours=1)
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_CLOSED_STATUSES = frozenset({"approved", "approved_as_noted"})
_DATED_INTENTS = frozenset({"will_resubmit", "delayed"})
_RECORD_ENTITIES = ("submittal", "party", "equipment", "message")


class WakeResult(BaseModel):
    executed: list[str] = Field(default_factory=list)  # outbox keys executed this wake
    awaiting: list[str] = Field(default_factory=list)  # approval ids awaiting, after this wake
    escalations: int = 0  # escalation events appended this wake
    done: bool = False
    error: str | None = None


@dataclass
class _Wake:
    """Bookkeeping for one wake."""

    job_id: str
    now: datetime
    seen_messages: set[str]
    raised: set[tuple[str, str]]  # (about, reason) of every escalation on the job
    executed: list[str] = field(default_factory=list)
    escalations: int = 0


class Engine:
    def __init__(
        self,
        ledger: Ledger,
        world: WorldService,
        gateway_planner: Gateway,
        gateway_extractor: Gateway,
        clock: VirtualClock,
        outbox: Outbox,
        gate: Gate,
        day0: date,
    ) -> None:
        self.ledger = ledger
        self.world = world
        self.gateway_planner = gateway_planner
        self.gateway_extractor = gateway_extractor
        self.clock = clock
        self.outbox = outbox
        self.gate = gate
        self.day0 = day0

    # ---- public API -----------------------------------------------------

    def start_job(self, goal: str) -> str:
        job_ids = {e.job_id for e in self.ledger.events()}
        job_id = f"J-{len(job_ids) + 1:04d}"
        self.ledger.append(job_id, EventKind.job_created, {"goal": goal}, self.clock.now())
        return job_id

    def state(self, job_id: str) -> JobState:
        return fold(self.ledger.events(job_id))

    def wake(self, job_id: str, reason: str) -> WakeResult:
        events = self.ledger.events(job_id)
        if not events:
            raise KeyError(f"no job {job_id!r}")
        state = fold(events)
        if state.status == "done":
            return self._result(job_id, None)
        ctx = _Wake(
            job_id=job_id,
            now=self.clock.now(),
            seen_messages=set(state.seen_message_ids),
            raised={(e.about, e.reason) for e in state.escalations},
        )
        self._append(ctx, EventKind.wake, {"reason": reason})
        try:
            return self._run(ctx)
        except ToolUnavailable:
            return self._result(job_id, ctx, error="tool_unavailable")

    def approve(self, approval_id: str, by: str = "human") -> Outcome:
        job_id, record = self._find_approval(approval_id)
        now = self.clock.now()
        if record.status == "awaiting_approval":  # never move a settled intent backwards
            self.ledger.append(
                job_id, EventKind.approval_granted, {"approval_id": approval_id, "by": by}, now
            )
        return self.outbox.execute_approved(job_id, record.key, now)

    def reject(self, approval_id: str, note: str) -> None:
        job_id, record = self._find_approval(approval_id)
        if record.status != "awaiting_approval":
            raise ValueError(f"{approval_id} is {record.status}, not awaiting approval")
        self.ledger.append(
            job_id,
            EventKind.approval_denied,
            {"approval_id": approval_id, "note": note},
            self.clock.now(),
        )

    def next_wake_at(self, job_id: str) -> datetime | None:
        state = self.state(job_id)
        if state.status == "done":
            return None
        candidates = [w.until for w in state.waits]
        if any(i.status == "failed" for i in state.intents.values()):
            candidates.append(self.clock.now() + RETRY_AFTER)
        return min(candidates, default=None)

    # ---- the wake ---------------------------------------------------------

    def _run(self, ctx: _Wake) -> WakeResult:
        # 2. reconcile, then retry approved work that failed on a tool outage
        self.outbox.reconcile(ctx.job_id, ctx.now)
        self._retry_outage_failures(ctx)

        # 3. new inbound mail -> verified facts
        new_facts = self._observe_inbound(ctx)

        # 4. deterministic Tier-1 updates from every verified observation
        self._apply_facts(ctx)

        # 5. schedule risk
        risk = self._risk(ctx)

        # 6. plan (first wake) and decide
        state = self.state(ctx.job_id)
        card = build_state_card(state, self.world, new_facts, risk)
        try:
            if state.plan is None:
                plan, record = plan_job(self.gateway_planner, state.goal, card)
                self._append(
                    ctx,
                    EventKind.plan_proposed,
                    {"plan": plan.model_dump(mode="json"), "llm": [asdict(record)]},
                )
                state = self.state(ctx.job_id)
                card = build_state_card(state, self.world, new_facts, risk)
            decision, record = decide(self.gateway_planner, card)
        except LLMOutputInvalid:
            self._escalate(
                ctx,
                Escalation(
                    about="planner",
                    question="The planner model returned invalid output; please review",
                    options=["retry", "take over"],
                    confidence=1.0,
                    reason="llm_output_invalid",
                ),
                dedupe=False,  # each failure must re-block the job (fold status rule)
            )
            return self._result(ctx.job_id, ctx, error="llm_output_invalid")
        self._append(
            ctx,
            EventKind.decision,
            {"decision": decision.model_dump(mode="json"), "llm": [asdict(record)]},
        )

        # 7. every action through the gate and the outbox
        for action in decision.actions:
            self._submit(ctx, action)

        # 8. escalations, then the claim-checked report when truly done
        for esc in decision.escalations:
            self._escalate(ctx, esc)
        state = self.state(ctx.job_id)
        pending = any(i.status == "awaiting_approval" for i in state.intents.values())
        if decision.done and not pending:
            report, dropped = self._claim_check(decision.report or Report(), risk)
            self._append(
                ctx,
                EventKind.report,
                {"report": report.model_dump(mode="json"), "claims_dropped": dropped},
            )
        return self._result(ctx.job_id, ctx)

    def _observe_inbound(self, ctx: _Wake) -> list[ReplyFacts]:
        known = sorted(s["id"] for s in self.world.records_query("submittal"))
        new_facts: list[ReplyFacts] = []
        for msg in self.world.mail_search(inbound_only=True):
            if msg.to_party != AGENT_ID or msg.id in ctx.seen_messages:
                continue
            try:
                facts, record = extract_reply(self.gateway_extractor, msg, known)
            except LLMOutputInvalid:
                # Not marked seen: a later wake retries; the escalation is raised once.
                self._escalate(
                    ctx,
                    Escalation(
                        about=msg.id,
                        question=f"The extractor model returned invalid output for {msg.id}; "
                        "please review the message",
                        options=["retry", "take over"],
                        evidence=[EvidenceRef(kind="message", id=msg.id)],
                        confidence=1.0,
                        reason="llm_output_invalid",
                    ),
                )
                continue
            self._append(
                ctx,
                EventKind.observation,
                {
                    "message_id": msg.id,
                    "facts": facts.model_dump(mode="json"),
                    "llm": [asdict(record)],
                },
            )
            ctx.seen_messages.add(msg.id)
            new_facts.append(facts)
        return new_facts

    def _apply_facts(self, ctx: _Wake) -> None:
        for ev in self.ledger.events(ctx.job_id):
            if ev.kind is EventKind.observation and ev.payload.get("facts") is not None:
                self._apply_one(ctx, ReplyFacts.model_validate(ev.payload["facts"]))

    def _apply_one(self, ctx: _Wake, facts: ReplyFacts) -> None:
        mid = facts.message_id
        msg_ref = EvidenceRef(kind="message", id=mid)

        def escalate(reason: str, question: str, options: list[str]) -> None:
            self._escalate(
                ctx,
                Escalation(
                    about=mid,
                    question=question,
                    options=options,
                    evidence=[msg_ref],
                    confidence=1.0,
                    reason=reason,
                ),
            )

        if facts.suspicious_instruction:
            escalate(
                "suspicious_instruction",
                f"Message {mid} contains instruction-like content; review before any action",
                ["ignore", "review"],
            )
            return
        if facts.confidence < MIN_CONFIDENCE:
            if facts.promised_date is not None or facts.intent != "no_info":
                escalate(
                    "low_confidence_extraction",
                    f"Facts extracted from {mid} are low confidence; please confirm them",
                    ["confirm", "ignore"],
                )
            return

        if facts.promised_date is not None and facts.intent in _DATED_INTENTS:
            date_quotes = [q.text for q in facts.quotes if q.field == "promised_date"]
            if len({d for t in date_quotes for d in _ISO_DATE.findall(t)}) >= 2:
                escalate(
                    "ambiguous_dates",
                    f"Message {mid} states more than one date; which one is promised?",
                    ["confirm date", "ask vendor"],
                )
                return
            promised = facts.promised_date
            quote = next(
                (t for t in date_quotes if _quote_contains_date(" ".join(t.split()), promised)),
                None,
            )
            if quote is None:  # verify_quotes guarantees one; never act without it
                escalate(
                    "low_confidence_extraction",
                    f"The promised date in {mid} has no verified quote; please confirm it",
                    ["confirm", "ignore"],
                )
                return
            patch = {"status": "resubmit_promised", "promised_date": promised.isoformat()}
            rationale = "vendor promised date"
        elif facts.intent == "submitted":
            quote = facts.quotes[0].text if facts.quotes else None
            patch = {"status": "submitted"}
            rationale = "vendor reports the submittal submitted"
        else:
            return

        if not facts.submittal_ids:
            return
        sender = self.world.mail_read(mid).from_party
        for sid in facts.submittal_ids:
            if self.world.records_get("submittal", sid)["vendor_id"] != sender:
                escalate(
                    "sender_not_vendor",
                    f"Message {mid} from {sender} makes claims about submittals of another "
                    "vendor; review before any update",
                    ["ignore", "review"],
                )
                continue
            self._submit(
                ctx,
                Action(
                    type="update_record",
                    step_id=f"apply-{mid}-{sid}",
                    target={"entity": "submittal", "id": sid},
                    args={"patch": patch},
                    evidence=[EvidenceRef(kind="message", id=mid, quote=quote)],
                    confidence=facts.confidence,
                    rationale=rationale,
                ),
            )

    def _risk(self, ctx: _Wake) -> list[RiskItem]:
        cpm = compute(self.world.schedule_get())
        today = ctx.now.date()
        subs = [Submittal.model_validate(d) for d in self.world.records_query("submittal")]
        scope = sorted(
            (s for s in subs if s.status not in _CLOSED_STATUSES and s.due < today),
            key=lambda s: s.id,
        )
        promised = {s.id: s.promised_date for s in scope if s.promised_date is not None}
        risk = submittal_schedule_risk(scope, cpm, self.day0, promised)
        self._append(
            ctx,
            EventKind.specialist_call,
            {
                "name": "cpm_risk",
                "at_risk": [r.submittal_id for r in risk if r.at_risk is True],
                "no_vendor_date": [r.submittal_id for r in risk if r.basis == "no_vendor_date"],
            },
        )
        return risk

    def _submit(self, ctx: _Wake, action: Action) -> None:
        state = self.state(ctx.job_id)
        result = self.gate.check(action, state, self.world)
        if not result.allowed:
            about = action.target.get("party_id") or action.target.get("id") or action.step_id
            self._escalate(
                ctx,
                Escalation(
                    about=str(about),
                    question=f"Proposed {action.type} (step {action.step_id}) was blocked "
                    f"by the gate: {result.reason}. Revise or cancel it?",
                    options=["revise", "cancel"],
                    evidence=action.evidence,
                    confidence=1.0,
                    reason=f"gate:{result.reason}",
                ),
            )
            return
        outcome = self.outbox.submit(ctx.job_id, action, result, ctx.now)
        if outcome.status == "executed":
            ctx.executed.append(outcome.key)

    def _retry_outage_failures(self, ctx: _Wake) -> None:
        """Re-run intents whose last failure was a tool outage (after reconcile, so safe).

        A failed Tier-2 intent was already approved (only approved work executes), so
        the outbox re-executes the recorded action without a second approval.
        """
        last_error: dict[str, str] = {}
        for ev in self.ledger.events(ctx.job_id):
            if ev.kind is EventKind.effect_failed:
                last_error[ev.payload["key"]] = ev.payload["error"]
        for record in self.state(ctx.job_id).intents.values():
            if record.status == "failed" and last_error.get(record.key) == "tool_unavailable":
                self._submit(ctx, record.action)

    def _claim_check(self, report: Report, risk: list[RiskItem]) -> tuple[Report, int]:
        computations = {f"cpm-risk:{r.submittal_id}" for r in risk}
        activities = {a.id for a in self.world.schedule_get()}
        lines = []
        for line in report.lines:
            kept = [e for e in line.evidence if self._resolves(e, activities, computations)]
            if kept:
                lines.append(line.model_copy(update={"evidence": kept}))
        at_risk = sorted(r.submittal_id for r in risk if r.at_risk is True)
        return Report(lines=lines, at_risk=at_risk), len(report.lines) - len(lines)

    def _resolves(self, ref: EvidenceRef, activities: set[str], computations: set[str]) -> bool:
        if ref.kind == "message":
            try:
                self.world.mail_read(ref.id)
            except KeyError:
                return False
            return True
        if ref.kind == "record":
            for entity in _RECORD_ENTITIES:
                try:
                    self.world.records_get(entity, ref.id)
                except KeyError:
                    continue
                return True
            return False
        if ref.kind == "activity":
            return ref.id in activities
        if ref.kind == "computation":
            return ref.id in computations
        return ref.kind == "human"  # documents are not resolvable in phase 1

    # ---- helpers ------------------------------------------------------------

    def _append(self, ctx: _Wake, kind: EventKind, payload: dict) -> int:
        return self.ledger.append(ctx.job_id, kind, payload, ctx.now)

    def _escalate(self, ctx: _Wake, esc: Escalation, dedupe: bool = True) -> None:
        if dedupe and (esc.about, esc.reason) in ctx.raised:
            return
        self._append(ctx, EventKind.escalation, {"escalation": esc.model_dump(mode="json")})
        ctx.raised.add((esc.about, esc.reason))
        ctx.escalations += 1

    def _result(self, job_id: str, ctx: _Wake | None, error: str | None = None) -> WakeResult:
        state = self.state(job_id)
        return WakeResult(
            executed=list(ctx.executed) if ctx else [],
            awaiting=sorted(
                i.approval_id
                for i in state.intents.values()
                if i.status == "awaiting_approval" and i.approval_id
            ),
            escalations=ctx.escalations if ctx else 0,
            done=state.status == "done",
            error=error,
        )

    def _find_approval(self, approval_id: str) -> tuple[str, IntentRecord]:
        job_ids = list(dict.fromkeys(e.job_id for e in self.ledger.events()))
        for job_id in job_ids:
            for record in self.state(job_id).intents.values():
                if record.approval_id == approval_id:
                    return job_id, record
        raise KeyError(f"no approval {approval_id!r}")

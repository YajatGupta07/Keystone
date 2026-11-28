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
  candidate dates escalate, and a reply only updates submittals of its own sender
  (the sender recorded at observe time, never re-read live).
- Submittal status and dates are engine-owned: the planner may only write a
  submittal's ``notes`` (non-empty, with evidence that resolves); anything else is escalated as
  ``gate:engine_owned_field``. The engine never reopens a closed submittal
  (``conflicts_with_record``) and never lets an older reply overwrite a newer one.
- Nothing bypasses the gate, and Tier 2 waits for a human (the outbox enforces it).
- The report's at-risk list comes from CPM, and report evidence must resolve to real
  objects (a message quote must appear in the body; a human ref must be an approval
  a human granted or denied in this job); unresolvable evidence is dropped, and so is
  a line left with none.
- Invalid model output becomes an escalation, never a guess.

Every step is idempotent, so a wake that stops early (``ToolUnavailable``) or a
process that dies mid-wake is repaired by simply waking again: every wake finishes
intents left "recorded" or "approved" (after reconcile, so nothing is sent twice),
Tier-1 updates are re-derived from every observation in the ledger, after a wake that
stopped early or died its decision's actions that never reached the outbox are
submitted again, and a decision's escalations are logged before its actions. The
engine itself detects a dead wake, with no help from whoever restarts it: every wake
ends with ``engine_note {wake_end}``, so a wake with neither that nor a ``wake_error``
died. Engine bookkeeping fold ignores is logged as ``engine_note`` (ruling R38;
``policy_eval`` is kept for real policy-rule evaluations): ``{wake_end}``;
``{wake_error}`` when a wake stopped early or the planner output was invalid
(``next_wake_at`` then retries in an hour, except after three invalid outputs in a row,
which wait for a human; it also retries an hour after a wake that died), and
``{key, outcome}`` when an unfinished engine update is abandoned as superseded or
conflicting (so it is no reason to wake).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta

from pydantic import BaseModel, Field

from keystone.harness.clock import VirtualClock
from keystone.harness.faults import ToolUnavailable
from keystone.llm.gateway import Gateway, LLMOutputInvalid, LLMUnavailable
from keystone.runtime.decisions import Action, Escalation, EvidenceRef, Report
from keystone.runtime.gate import Gate, idempotency_key
from keystone.runtime.ledger import EventKind, Ledger
from keystone.runtime.outbox import Outbox, Outcome
from keystone.runtime.planner import build_state_card, decide, plan_job
from keystone.runtime.state import IntentRecord, JobState, fold
from keystone.specialists.cpm import RiskItem, compute, submittal_schedule_risk
from keystone.specialists.extract import (
    ReplyFacts,
    extract_reply,
    normalize_text,
    quote_contains_date,
    quote_dates,
)
from keystone.world.models import Submittal
from keystone.world.service import AGENT_ID, WorldService

__all__ = ["Engine", "WakeResult"]

MIN_CONFIDENCE = 0.5
RETRY_AFTER = timedelta(hours=1)
WAKE_DIED = "died"  # wake outcome: no wake_end and no wake_error (ruling R24a)
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_CLOSED_STATUSES = frozenset({"approved", "approved_as_noted"})
_DATED_INTENTS = frozenset({"will_resubmit", "delayed"})
_RECORD_ENTITIES = ("submittal", "party", "equipment", "message")
_LLM_PATCHABLE = frozenset({"notes"})  # every other submittal field is engine-owned
_SETTLED = frozenset({"executed", "confirmed"})


def _is_permanent_failure(outcome: Outcome) -> bool:
    """The world refused the effect for a reason a retry cannot fix (not an outage)."""
    return outcome.status == "failed" and outcome.error not in (None, "tool_unavailable")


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
    error: str | None = None  # the wake_error this wake stopped early with, if any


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
            self._run(ctx)
        except ToolUnavailable:
            self._mark_wake_error(ctx, "tool_unavailable")
        except LLMUnavailable as exc:  # includes ReplayMiss: recorded, then re-raised
            self._mark_wake_error(ctx, type(exc).__name__)
            raise
        # The terminal marker (ruling R24a): a wake with neither this nor a wake_error
        # died with its process, and the next wake finishes its decision.
        self._append(ctx, EventKind.engine_note, {"wake_end": True})
        return self._result(job_id, ctx, error=ctx.error)

    def approve(self, approval_id: str, by: str = "human") -> Outcome:
        job_id, record = self._find_approval(approval_id)
        now = self.clock.now()
        if record.status == "awaiting_approval":  # never move a settled intent backwards
            self.ledger.append(
                job_id, EventKind.approval_granted, {"approval_id": approval_id, "by": by}, now
            )
        outcome = self.outbox.execute_approved(job_id, record.key, now)
        if _is_permanent_failure(outcome):
            esc = self._failure_escalation(record.action, outcome)
            raised = {(e.about, e.reason) for e in self.state(job_id).escalations}
            if (esc.about, esc.reason) not in raised:
                self.ledger.append(
                    job_id, EventKind.escalation, {"escalation": esc.model_dump(mode="json")}, now
                )
        return outcome

    def reject(self, approval_id: str, note: str) -> None:
        job_id, record = self._find_approval(approval_id)
        if record.status not in ("awaiting_approval", "failed"):
            raise ValueError(f"{approval_id} is {record.status}; only awaiting or failed")
        self.ledger.append(
            job_id,
            EventKind.approval_denied,
            {"approval_id": approval_id, "note": note},
            self.clock.now(),
        )

    def next_wake_at(self, job_id: str) -> datetime | None:
        events = self.ledger.events(job_id)
        state = fold(events)
        if state.status == "done":
            return None
        candidates = [w.until for w in state.waits]
        closed = self._closed(job_id)
        # Only an outage is worth retrying on a timer; any other failure was escalated.
        last_error = {
            e.payload["key"]: e.payload["error"]
            for e in events
            if e.kind is EventKind.effect_failed
        }
        retry = any(
            i.status == "failed"
            and i.key not in closed
            and last_error.get(i.key) == "tool_unavailable"
            for i in state.intents.values()
        )
        # The latest wake stopped early: retry it in an hour. After three invalid planner
        # outputs in a row, stop retrying and wait for a human.
        errors = self._wake_errors(events)
        if len(errors) >= 3 and all(e == "llm_output_invalid" for e in errors[-3:]):
            return None
        if errors and errors[-1] is not None:
            retry = True
        if retry:
            candidates.append(self.clock.now() + RETRY_AFTER)
        return min(candidates, default=None)

    # ---- the wake ---------------------------------------------------------

    def _run(self, ctx: _Wake) -> None:
        # 2. reconcile; finish intents a dead process left recorded or approved; retry
        #    approved work that failed on a tool outage; finish the latest decision's
        #    actions that a stopped or dead wake never submitted
        self.outbox.reconcile(ctx.job_id, ctx.now)
        self._resubmit_open_intents(ctx)
        self._retry_outage_failures(ctx)
        self._resubmit_latest_decision(ctx)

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
            self._mark_wake_error(ctx, "llm_output_invalid")
            return
        self._append(
            ctx,
            EventKind.decision,
            {"decision": decision.model_dump(mode="json"), "llm": [asdict(record)]},
        )

        # 7. escalations first (an outage while submitting must not lose them), then
        #    every action through the engine guard, the gate and the outbox
        for esc in decision.escalations:
            self._escalate(ctx, esc)
        for action in decision.actions:
            self._submit_proposed(ctx, action)

        # 8. the claim-checked report, only when truly done
        state = self.state(ctx.job_id)
        pending = any(i.status == "awaiting_approval" for i in state.intents.values())
        if decision.done and not pending:
            report, dropped = self._claim_check(
                ctx.job_id, decision.report or Report(), risk
            )
            self._append(
                ctx,
                EventKind.report,
                {"report": report.model_dump(mode="json"), "claims_dropped": dropped},
            )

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
                    # sender and time as observed now; later wakes never re-read them live
                    "from_party": msg.from_party,
                    "sent_at": msg.sent_at.isoformat(),
                    "facts": facts.model_dump(mode="json"),
                    "llm": [asdict(record)],
                },
            )
            ctx.seen_messages.add(msg.id)
            new_facts.append(facts)
        return new_facts

    def _apply_facts(self, ctx: _Wake) -> None:
        observed: dict[str, tuple[datetime, str]] = {}  # message id -> (sent_at, id), all jobs
        apply_keys: set[str] = set()  # outbox keys of engine apply- updates, all jobs
        mine: list[dict] = []
        for ev in self.ledger.events():
            p = ev.payload
            if ev.kind is EventKind.intent:
                if p["action"]["step_id"].startswith("apply-"):
                    apply_keys.add(p["key"])
                continue
            if ev.kind is not EventKind.observation:
                continue
            observed[p["message_id"]] = (datetime.fromisoformat(p["sent_at"]), p["message_id"])
            if ev.job_id == ctx.job_id and p.get("facts") is not None:
                mine.append(p)
        for p in mine:
            self._apply_one(
                ctx,
                ReplyFacts.model_validate(p["facts"]),
                p["from_party"],
                observed,
                apply_keys,
            )

    def _apply_one(
        self,
        ctx: _Wake,
        facts: ReplyFacts,
        sender: str,
        observed: dict[str, tuple[datetime, str]],
        apply_keys: set[str],
    ) -> None:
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
            iso_dates = {d for t in date_quotes for d in _ISO_DATE.findall(t)}
            month_days = {d for t in date_quotes for d in quote_dates(normalize_text(t))}
            if len(iso_dates) >= 2 or len(month_days) >= 2:
                escalate(
                    "ambiguous_dates",
                    f"Message {mid} states more than one date; which one is promised?",
                    ["confirm date", "ask vendor"],
                )
                return
            promised = facts.promised_date
            quote = next(
                (t for t in date_quotes if quote_contains_date(normalize_text(t), promised)),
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
            if not facts.quotes:  # every quote failed verification: nothing backs the claim
                escalate(
                    "low_confidence_extraction",
                    f"{mid} reportedly says a submittal was submitted, but no quote could be "
                    "verified; please confirm it",
                    ["confirm", "ignore"],
                )
                return
            quote = facts.quotes[0].text
            patch = {"status": "submitted"}
            rationale = "vendor reports the submittal submitted"
        else:
            return

        intents = self.state(ctx.job_id).intents
        for sid in facts.submittal_ids:
            action = Action(
                type="update_record",
                step_id=f"apply-{mid}-{sid}",
                target={"entity": "submittal", "id": sid},
                args={"patch": patch},
                evidence=[EvidenceRef(kind="message", id=mid, quote=quote)],
                confidence=facts.confidence,
                rationale=rationale,
            )
            key = self._key(ctx.job_id, action)
            existing = intents.get(key)
            if existing is not None and existing.status in _SETTLED:
                continue  # already applied; later changes to the record are not conflicts
            sub = self.world.records_get("submittal", sid)
            if sub["vendor_id"] != sender:
                escalate(
                    "sender_not_vendor",
                    f"Message {mid} from {sender} makes claims about submittals of another "
                    "vendor; review before any update",
                    ["ignore", "review"],
                )
                continue
            if sub["status"] in _CLOSED_STATUSES:
                self._close_out(ctx, existing, "conflicts_with_record")
                escalate(
                    "conflicts_with_record",
                    f"Message {mid} says {sid} will be resubmitted or was submitted, but the "
                    f"record is {sub['status']}; which is right?",
                    ["keep record", "reopen"],
                )
                continue
            if self._superseded(sub, observed.get(mid), observed, apply_keys):
                # a newer reply already set this record; never go back in time
                self._close_out(ctx, existing, "superseded")
                continue
            self._submit(ctx, action)

    @staticmethod
    def _wake_errors(events: list) -> list[str | None]:
        """Per ``wake`` event in order: None if it finished (``wake_end``, no error), the
        ``wake_error`` it stopped early with, or ``WAKE_DIED`` if it has neither marker (its
        process died mid-wake; while a wake runs, its own entry also reads ``WAKE_DIED``)."""
        errors: list[str | None] = []
        for e in events:
            if e.kind is EventKind.wake:
                errors.append(WAKE_DIED)
            elif e.kind is EventKind.engine_note and errors:
                if "wake_error" in e.payload:
                    errors[-1] = e.payload["wake_error"]
                elif e.payload.get("wake_end") and errors[-1] == WAKE_DIED:
                    errors[-1] = None
        return errors

    @staticmethod
    def _last_finished_wake_end(events: list) -> int:
        """Seq of the ``wake_end`` of the most recent wake that finished (no ``wake_error``);
        0 if none has. The wake in progress has no ``wake_end`` yet, so it never counts."""
        last, errored = 0, False
        for e in events:
            if e.kind is EventKind.wake:
                errored = False
            elif e.kind is EventKind.engine_note:
                if "wake_error" in e.payload:
                    errored = True
                elif e.payload.get("wake_end") and not errored:
                    last = e.seq
        return last

    def _mark_wake_error(self, ctx: _Wake, error: str) -> None:
        """Log that this wake stopped early (``engine_note {wake_error}``; fold ignores it)."""
        self._append(ctx, EventKind.engine_note, {"wake_error": error})
        ctx.error = error

    def _close_out(self, ctx: _Wake, intent: IntentRecord | None, outcome: str) -> None:
        """Mark an unfinished engine update as abandoned, so it is no reason to wake again.

        Logged as ``engine_note {key, outcome}`` (fold ignores it; ``next_wake_at`` reads it).
        """
        if intent is None or intent.status in _SETTLED or intent.key in self._closed(ctx.job_id):
            return
        self._append(ctx, EventKind.engine_note, {"key": intent.key, "outcome": outcome})

    def _closed(self, job_id: str) -> set[str]:
        return {
            e.payload["key"]
            for e in self.ledger.events(job_id)
            if e.kind is EventKind.engine_note and "key" in e.payload
        }

    @staticmethod
    def _superseded(
        sub: dict,
        this: tuple[datetime, str] | None,
        observed: dict[str, tuple[datetime, str]],
        apply_keys: set[str],
    ) -> bool:
        """True if any engine apply on the record cites a message observed after this one.

        Only engine applies count (an ``apply-`` intent's key, or a patch of status or
        promised_date), and all of them, not just the latest entry: a later notes update
        must neither hide a newer apply nor, by citing a newer message, stand in for one.
        """
        if this is None:
            return False
        for entry in sub.get("history") or []:
            patch = entry.get("patch") or {}
            is_apply = (
                entry.get("idempotency_key") in apply_keys
                or "status" in patch
                or "promised_date" in patch
            )
            if is_apply and any(
                ref.get("kind") == "message"
                and ref.get("id") in observed
                and observed[ref["id"]] > this
                for ref in entry.get("evidence", [])
            ):
                return True
        return False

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

    def _submit_proposed(self, ctx: _Wake, action: Action) -> None:
        """Submit a planner-proposed action. The planner may only write a submittal's notes;
        statuses and dates are engine-owned, set only from verified facts."""
        if action.type == "update_record":
            patch = action.args.get("patch")
            if (
                action.target.get("entity") != "submittal"
                or not isinstance(patch, dict)
                or not patch
                or not set(patch) <= _LLM_PATCHABLE
                or action.step_id.startswith("apply-")
            ):
                self._block(ctx, action, "engine_owned_field")
                return
            resolves = self._evidence_checker(ctx.job_id, self._all_computation_ids())
            if not all(resolves(e) for e in action.evidence):
                self._block(ctx, action, "unresolved_evidence")
                return
        self._submit(ctx, action)

    def _resubmit_latest_decision(self, ctx: _Wake) -> None:
        """Finish the latest decision iff it was made after the most recent FINISHED wake
        (ruling R26): submit its actions that never got an intent (half-done intents were
        already finished by ``_resubmit_open_intents``).

        A decision older than the last finished wake was fully handled by that wake (its
        blocked actions stay blocked), so it is never replayed. A decision made since then
        belongs to a wake that stopped early or died, however many stopped or dead wakes
        followed it, so it is replayed until a wake gets through it.
        """
        events = self.ledger.events(ctx.job_id)
        latest = None
        for ev in events:
            if ev.kind is EventKind.decision:
                latest = ev
        if latest is None or latest.seq < self._last_finished_wake_end(events):
            return
        intents = self.state(ctx.job_id).intents
        for raw in latest.payload["decision"].get("actions", []):
            action = Action.model_validate(raw)
            if self._key(ctx.job_id, action) not in intents:
                self._submit_proposed(ctx, action)

    def _resubmit_open_intents(self, ctx: _Wake) -> None:
        """Finish intents a dead process left half-done (ruling R24b), whichever decision or
        approval produced them: a "recorded" intent never reached the outbox's next step (a
        Tier-2 one never got its approval request) and an "approved" one never executed.
        Reconcile has run, so any whose effect already exists is confirmed and skipped here;
        the outbox continues the RECORDED action without a new intent event. Engine
        ``apply-`` updates are left to ``_apply_facts``, which re-checks them first.
        """
        for record in self.state(ctx.job_id).intents.values():
            if record.status not in ("recorded", "approved"):
                continue
            if record.action.step_id.startswith("apply-"):
                continue
            self._submit(ctx, record.action)

    @staticmethod
    def _key(job_id: str, action: Action) -> str:
        return idempotency_key(job_id, action.step_id, action.type, action.target, action.args)

    @staticmethod
    def _about(action: Action) -> str:
        return str(action.target.get("party_id") or action.target.get("id") or action.step_id)

    @classmethod
    def _failure_escalation(cls, action: Action, outcome: Outcome) -> Escalation:
        """A human must look at an action the world rejected for a reason retrying won't fix."""
        return Escalation(
            about=cls._about(action),
            question=f"{action.type} (step {action.step_id}) failed with {outcome.error}; "
            "revise or cancel it?",
            options=["revise", "cancel"],
            evidence=action.evidence,
            confidence=1.0,
            reason="effect_failed",
        )

    def _block(self, ctx: _Wake, action: Action, reason: str) -> None:
        self._escalate(
            ctx,
            Escalation(
                about=self._about(action),
                question=f"Proposed {action.type} (step {action.step_id}) was blocked "
                f"by the gate: {reason}. Revise or cancel it?",
                options=["revise", "cancel"],
                evidence=action.evidence,
                confidence=1.0,
                reason=f"gate:{reason}",
            ),
        )

    def _submit(self, ctx: _Wake, action: Action) -> None:
        state = self.state(ctx.job_id)
        result = self.gate.check(action, state, self.world)
        if not result.allowed:
            self._block(ctx, action, result.reason)
            return
        outcome = self.outbox.submit(ctx.job_id, action, result, ctx.now)
        if outcome.status == "executed":
            ctx.executed.append(outcome.key)
        elif _is_permanent_failure(outcome):
            self._escalate(ctx, self._failure_escalation(action, outcome))

    def _retry_outage_failures(self, ctx: _Wake) -> None:
        """Re-run intents whose last failure was a tool outage (after reconcile, so safe).

        A failed Tier-2 intent was already approved (only approved work executes), so
        the outbox re-executes the recorded action without a second approval. Engine
        ``apply-`` updates are skipped here: ``_apply_facts`` retries them after its
        conflict and staleness checks.
        """
        last_error: dict[str, str] = {}
        for ev in self.ledger.events(ctx.job_id):
            if ev.kind is EventKind.effect_failed:
                last_error[ev.payload["key"]] = ev.payload["error"]
        for record in self.state(ctx.job_id).intents.values():
            if record.action.step_id.startswith("apply-"):
                continue
            if record.status == "failed" and last_error.get(record.key) == "tool_unavailable":
                self._submit(ctx, record.action)

    def _claim_check(
        self, job_id: str, report: Report, risk: list[RiskItem]
    ) -> tuple[Report, int]:
        resolves = self._evidence_checker(job_id, {f"cpm-risk:{r.submittal_id}" for r in risk})
        lines = []
        for line in report.lines:
            kept = [e for e in line.evidence if resolves(e)]
            if kept:
                lines.append(line.model_copy(update={"evidence": kept}))
        at_risk = sorted(r.submittal_id for r in risk if r.at_risk is True)
        return Report(lines=lines, at_risk=at_risk), len(report.lines) - len(lines)

    def _all_computation_ids(self) -> set[str]:
        return {f"cpm-risk:{s['id']}" for s in self.world.records_query("submittal")}

    def _evidence_checker(
        self, job_id: str, computations: set[str]
    ) -> Callable[[EvidenceRef], bool]:
        """Build a predicate: does this evidence ref resolve to something real?

        message: exists, and a quote (if any) appears in its body (whitespace-normalised);
        record: an entity id; activity: in the schedule; computation: in ``computations``;
        human: an approval id a human granted or denied in this job; document: never.
        """
        activities = {a.id for a in self.world.schedule_get()}
        humans = {
            e.payload["approval_id"]
            for e in self.ledger.events(job_id)
            if e.kind in (EventKind.approval_granted, EventKind.approval_denied)
        }

        def resolves(ref: EvidenceRef) -> bool:
            if ref.kind == "message":
                try:
                    body = self.world.mail_read(ref.id).body
                except KeyError:
                    return False
                quote = normalize_text(ref.quote or "")
                return not quote or quote in normalize_text(body)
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
            if ref.kind == "human":
                return ref.id in humans
            return False

        return resolves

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

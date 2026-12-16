"""``explain`` and ``list_refusals``: "why did you do that?" answered from the record (R49).

Everything here is read-only and deterministic, and only ever reports what the ledger and the
world hold: a decision's actions, escalations, rationale and model confidence as logged; the
computed confidence the engine logged (``engine_note {confidence}``); the gate's verdict
(``engine_note {blocked}``, else the intent the outbox recorded); the policy verdicts logged
as ``policy_eval``; the outbox lifecycle of the action's key; and the freshness reasons an
approval was voided for. Nothing is re-computed or guessed: a fact the ledger does not hold
is left empty (and, where useful, named in ``notes``), and an unknown ref is a ``ValueError``.

Refs ``explain`` accepts:

- ``D-<seq>``: the ``decision`` event with that ledger seq;
- ``E-<seq>``: the ``escalation`` event with that seq (``list_refusals`` hands these out);
- ``AP-...``: an approval id;
- ``CAS-<seq>``: the cascade (R69) started by the observation with that seq, as a tree of
  its specialist calls, policy evaluations and alert linked by ``parent_seq``;
- an intent key (64 hex chars) or a unique prefix of at least 8 chars of one. Keys the
  engine logged for actions that never became intents (blocked or low confidence) count.

Evidence refs are resolved with ``claims.EvidenceResolver.text_of`` against the world as it is
NOW (messages never change; a record may have changed since the decision) and truncated.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection
from typing import Literal

from pydantic import BaseModel, Field

from keystone_agent.runtime.claims import EvidenceResolver, cited_content_sha256
from keystone_agent.runtime.decisions import Action, Escalation, EvidenceRef
from keystone_agent.runtime.gate import ENGINE_STEPS, idempotency_key
from keystone_agent.runtime.ledger import INTAKE_JOB, EventKind, Ledger, LedgerEvent
from keystone_agent.runtime.policy import PolicyRecord, RuleVerdict
from keystone_agent.runtime.state import (
    APPROVAL_STALE,
    OUT_OF_SCOPE_PREFIX,
    UNSUPPORTED_REASONS,
    IntentRecord,
    JobState,
)
from keystone_agent.world.service import WorldService

__all__ = [
    "TEXT_LIMIT",
    "ActionExplanation",
    "EscalationView",
    "EvidenceView",
    "Explainer",
    "Explanation",
    "Refusal",
]

TEXT_LIMIT = 300  # characters of resolved evidence text shown per ref
_HEX = re.compile(r"[0-9a-f]+")
_REKEYED = re.compile(r"^(?P<base>.+)~r\d+$")
_LIFECYCLE_KINDS = frozenset(
    {
        EventKind.intent,
        EventKind.approval_requested,
        EventKind.effect_executed,
        EventKind.effect_confirmed,
        EventKind.effect_failed,
    }
)


# ---- the typed answers ----------------------------------------------------------------------


class EvidenceView(BaseModel):
    kind: str
    id: str
    quote: str | None = None
    resolves: bool  # the ref points at something real and its quote is in it
    # what it points at NOW (normalised, truncated); None: nothing, or withheld
    text: str | None = None
    # a bank-change request / frozen sender: the planner never saw it, so its text is redacted
    withheld: bool = False
    note: str | None = None
    # a record/activity changed since the decision cited it (True), unchanged (False), or no
    # hash was logged (None: an old decision, an engine step, a message or a computation)
    changed_since_decision: bool | None = None
    sender: str | None = None  # messages: who sent it and when
    sent_at: str | None = None


class ConfidenceView(BaseModel):
    value: float
    basis: str  # deterministic | extraction | planner
    signals: dict[str, float]
    model_confidence: float | None = None


class GateView(BaseModel):
    # True: admitted; False: blocked; None: the action never reached the gate
    allowed: bool | None
    reason: str | None = None


class LifecycleStep(BaseModel):
    seq: int
    sim_time: str
    kind: str  # intent, approval_requested, approval_granted, effect_executed, ...
    detail: str | None = None


class EscalationView(BaseModel):
    escalation_id: str  # E-<seq>
    job_id: str
    sim_time: str
    about: str
    reason: str
    question: str
    options: list[str] = Field(default_factory=list)
    confidence: float
    confidence_signals: dict[str, float] = Field(default_factory=dict)
    evidence: list[EvidenceView] = Field(default_factory=list)


class ActionExplanation(BaseModel):
    step_id: str
    type: str
    target: dict
    about: list[str] = Field(default_factory=list)
    rationale: str
    origin: Literal["planner", "engine"]
    key: str  # the exactly-once identity of the action
    evidence: list[EvidenceView] = Field(default_factory=list)
    model_confidence: float | None = None  # what the model said
    confidence: ConfidenceView | None = None  # what the engine computed and acted on
    gate: GateView
    policy: list[RuleVerdict] = Field(default_factory=list)
    provenance: str | None = None  # the provenance block, if that is what stopped it
    intent_status: str | None = None
    approval_id: str | None = None
    lifecycle: list[LifecycleStep] = Field(default_factory=list)
    stale_reasons: list[str] = Field(default_factory=list)  # why its approval was voided
    escalations: list[EscalationView] = Field(default_factory=list)  # tied to its key
    # engine steps only: the guard escalation raised in the same wake about the same party
    # and message (freeze-/callback- -> fraud_guard:*, reroute- -> auto_reply:*)
    related_escalations: list[EscalationView] = Field(default_factory=list)
    # A3: a rate_limit block that only delayed a chase already sent (this message id or intent
    # key); logged as engine_note {redundant_proposal}, never escalated
    redundant_of: str | None = None


class WakeView(BaseModel):
    seq: int
    sim_time: str
    reason: str


class LLMCall(BaseModel):
    role: str | None = None
    provider: str | None = None
    model: str | None = None
    latency_ms: float | None = None
    cost_usd: float | None = None
    cassette_hit: bool | None = None


class CascadeNode(BaseModel):
    """One event of a cascade (R69): the fact that started it, a specialist call, a policy
    evaluation or the escalation it ended in. ``parent_seq`` is the event that caused it."""

    seq: int
    parent_seq: int | None = None
    depth: int
    kind: str
    name: str
    verdict: str | None = None
    detail: str = ""


class Explanation(BaseModel):
    ref: str
    resolved_as: Literal["decision", "approval", "intent", "escalation", "cascade"]
    cascade: list[CascadeNode] = Field(default_factory=list)
    job_id: str
    decision_id: str | None = None  # D-<seq> of the decision behind it, if any
    sim_time: str | None = None  # of the decision (or of the escalation)
    wake: WakeView | None = None  # the wake the decision was made in
    card_sha256: str | None = None  # the state card the decision was made from
    actions: list[ActionExplanation] = Field(default_factory=list)
    escalations: list[EscalationView] = Field(default_factory=list)
    waits: list[dict] = Field(default_factory=list)
    done: bool | None = None
    llm: list[LLMCall] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)  # what the record does not hold


class Refusal(BaseModel):
    ref: str  # E-<seq> (pass it to explain) or the voided approval's id
    job_id: str
    seq: int
    sim_time: str
    category: Literal[
        "scope_refusal",
        "plan_rejected",
        "forbidden_action",
        "policy_block",
        "provenance_block",
        "gate_block",
        "fraud",
        "low_confidence",
        "suspicious_instruction",
        "not_applied",
        "stale_approval",
        "approval_refused",
    ]
    reason: str
    about: str
    summary: str
    rule: str | None = None  # the rule or clause that fired, as logged
    evidence: list[EvidenceView] = Field(default_factory=list)


# ---- helpers ---------------------------------------------------------------------------------


def _about(action: Action) -> str:
    """The escalation ``about`` of an action (``Engine._about``)."""
    return str(action.target.get("party_id") or action.target.get("id") or action.step_id)


def _items(action: Action) -> list[str]:
    about = action.args.get("about")
    return [str(a) for a in about] if isinstance(about, list) else []


def _iso(ev: LedgerEvent) -> str:
    return ev.sim_time.isoformat()


def _seq_ref(ref: str, prefix: str) -> int | None:
    if ref.startswith(prefix) and ref[len(prefix) :].isdigit():
        return int(ref[len(prefix) :])
    return None


_REFUSAL_EXACT = {
    "suspicious_instruction": "suspicious_instruction",
    "auto_reply:suspicious_instruction": "suspicious_instruction",
    "sender_not_vendor": "not_applied",
    "conflicts_with_record": "not_applied",
    "price_change": "not_applied",
    "ambiguous_dates": "not_applied",
}

# Escalation reasons the engine raises that are NOT refusals, and why (R49 review). Planner
# escalations (free-form reasons such as reviewer_silent) are questions and also excluded.
EXCLUDED_REASONS: dict[str, str] = {
    "llm_output_invalid": "a model failure; the job retries or waits for a human",
    "date_slipped": "the later date was applied; the slip is only reported",
    "effect_failed": "the world refused the effect, not Keystone",
    "vendor_silent": "a twice-chased vendor stayed silent; a question to the PM (R53)",
    "reviewer_silent": "a twice-nudged reviewer stayed silent; a question to the PM (R53)",
    "extraction_abandoned": "a vendor email the model could not read, handed to a human (R50)",
    "retry_cap_reached": "a failing engine update gave up retrying (R50), not a refusal",
    "incomplete_done": "the engine would not accept done with late items uncovered (R52)",
    "planner_flag": "the late-submittal choice step handed an item to the PM instead of chasing; a question",
    "late_stalled": "a late-submittal item with nothing left Keystone may do; a question to the PM",
    "no_progress": "the planner proposed nothing twice in a row (R52); a model failure",
    "item_silent": "a twice-chased item holder stayed silent; a question to the PM (R68)",
    "item_unverified": "a reply about a tracked item could not be verified; a question (R68)",
    "fat_slip": "a failed factory test and what it does to the schedule; told to the PM (R69)",
    "fat_unverified": "a factory test reply that could not be verified; a question (R69)",
    "cascade_limit": "a follow-up cascade hit its safety limit; handed to a human (R69)",
    # R72c: the procurement reconcile rules; each is a question with both sides cited
    "disagreement:cheapest_noncompliant": "the cheapest bid fails the spec; an order for the next is drafted",
    "disagreement:price_mismatch": "a quote's stated total or line total is not qty x unit; excluded",
    "disagreement:vendor_quotes_conflict": "one vendor's quotes disagree; the vendor is excluded",
    "over_budget": "the best compliant bid exceeds the budget; no order drafted",
    "order_late": "today is past the order-by date; no order drafted",
    "late_delivery": "the quoted lead time or the confirmed ship date misses the job's need-by date; escalated",
    "currency_mismatch": "a quote in another currency than the package's; excluded, never converted",
    "mixed_currency": "a quote naming more than one currency; excluded, never guessed",
    "stray_amount": "a quote states money on lines Keystone does not sum (freight, tax, subtotals, milestones); excluded, full price to confirm",
    "quote_unverified": "a quote that failed parsing or verification; excluded (R72c)",
    "no_compliant_bid": "no usable bid for the package; no order drafted",
    # R75b: the RFQ gather rules
    "too_few_quotes": "fewer than 2 verified quotes after the requests; no order drafted",
    "no_time_for_quotes": "a quote request cannot be answered before the need-by date; none was sent",
    "late_quote": "a vendor quoted after its request was given up on; not stored or compared",
    "approval_overdue": "a Tier-2 approval waited past the policy window; escalated once, routed to the delegate on file if any, never auto-approved",
    "quote_overdue": "a requested quote had not come by quotes_due; compared without it",
    "quote_unreadable": "a vendor's reply to a quote request could not be read as a quote; its text is shown",
    # R77: specialists behind MCP, and the vendor/carrier date cross-check
    "specialist_unavailable": "a specialist could not answer (server down or no tool fits); no order is placed on it",
    "disagreement:specialist_output": "a specialist's answer failed the engine's own check or had the wrong shape; no order is placed on it",
    "disagreement:ship_vs_freight": "the vendor's ship date and the carrier's pickup date disagree; both cited, none picked",
}


def refusal_category(reason: str) -> str | None:
    """The refusal category of an escalation reason, or None if it is not a refusal."""
    if reason == "plan_rejected":  # R72d: a PM's no to a composed plan, not a scope refusal
        return "plan_rejected"
    if reason.startswith(OUT_OF_SCOPE_PREFIX) or reason in UNSUPPORTED_REASONS:
        return "scope_refusal"
    if reason == "gate:out_of_scope_action":
        return "forbidden_action"
    if reason.startswith("gate:policy:"):
        return "policy_block"
    if reason.startswith("gate:provenance:"):
        return "provenance_block"
    if reason == "gate:fraud_withheld" or reason.startswith("fraud_guard:"):
        return "fraud"
    if reason.startswith("gate:"):
        return "gate_block"
    if reason.startswith("low_confidence"):
        return "low_confidence"
    if reason in _REFUSAL_EXACT:
        return _REFUSAL_EXACT[reason]
    if reason.startswith("auto_reply:suspicious_instruction"):  # per-message suffix
        return "suspicious_instruction"
    if reason.startswith("auto_reply:"):  # nothing from an auto-reply is ever applied
        return "not_applied"
    return None


# ---- the explainer ---------------------------------------------------------------------------


class Explainer:
    """Answers over one ledger and world. ``state_of`` folds a job (``Engine.state``) and
    ``withheld`` gives a job's withheld message ids (``Engine.withheld``)."""

    def __init__(
        self,
        ledger: Ledger,
        world: WorldService,
        state_of: Callable[[str], JobState],
        withheld: Callable[[str], Collection[str]],
    ) -> None:
        self.ledger = ledger
        self.world = world
        self.state_of = state_of
        self.withheld = withheld
        self._resolvers: dict[str, EvidenceResolver] = {}

    # ---- shared pieces -----------------------------------------------------------------

    def _jobs(self, job_id: str | None) -> list[str]:
        jobs = [j for j in dict.fromkeys(e.job_id for e in self.ledger.events()) if j != INTAKE_JOB]
        if job_id is None:
            return jobs
        if job_id not in jobs:
            raise ValueError(f"unknown job {job_id!r}")
        return [job_id]

    def _resolver(self, job_id: str) -> EvidenceResolver:
        if job_id not in self._resolvers:
            cpm = {f"cpm-risk:{s['id']}" for s in self.world.records_query("submittal")}
            texts = {  # R69: the computations a cascade logged with its slip_impact call
                e.payload["computation"]["id"]: e.payload["computation"]["text"]
                for e in self.ledger.events(job_id)
                if e.kind is EventKind.specialist_call and "computation" in e.payload
            }
            self._resolvers[job_id] = EvidenceResolver(
                self.world, self.ledger, job_id, cpm | set(texts), texts
            )
        return self._resolvers[job_id]

    def _evidence(
        self, job_id: str, refs: list[EvidenceRef], hashes: dict | None = None
    ) -> list[EvidenceView]:
        """``hashes``: the decision's ``cited_sha256`` (None: not logged)."""
        resolver, hidden = self._resolver(job_id), set(self.withheld(job_id))
        now = cited_content_sha256(self.world.store, refs)
        out = []
        for ref in refs:
            withheld = ref.id in hidden
            text = None if withheld else resolver.text_of(ref)
            if text is not None and len(text) > TEXT_LIMIT:
                text = text[: TEXT_LIMIT - 3] + "..."
            view = EvidenceView(
                kind=ref.kind,
                id=ref.id,
                quote=None if withheld else ref.quote,
                resolves=resolver.resolves(ref),
                text=text,
                withheld=withheld,
                note="content withheld (fraud guard)" if withheld else None,
            )
            name = f"{ref.kind}:{ref.id}"
            if hashes is not None and name in hashes and name in now:
                view.changed_since_decision = hashes[name] != now[name]
            if ref.kind == "message":
                msg = self.world.store.get("message", ref.id)
                if msg is not None:
                    view.sender, view.sent_at = msg.get("from_party"), str(msg.get("sent_at"))
            out.append(view)
        return out

    def _hashes(self, job_id: str, decision_seq: int | None) -> dict | None:
        if decision_seq is None:
            return None
        ev = next((e for e in self.ledger.events(job_id) if e.seq == decision_seq), None)
        return None if ev is None else ev.payload.get("cited_sha256")

    def _escalation_view(self, ev: LedgerEvent, hashes: dict | None = None) -> EscalationView:
        esc = Escalation.model_validate(ev.payload["escalation"])
        return EscalationView(
            escalation_id=f"E-{ev.seq}",
            job_id=ev.job_id,
            sim_time=_iso(ev),
            about=esc.about,
            reason=esc.reason,
            question=esc.question,
            options=esc.options,
            confidence=esc.confidence,
            confidence_signals=ev.payload.get("confidence_signals") or {},
            evidence=self._evidence(ev.job_id, esc.evidence, hashes),
        )

    @staticmethod
    def _note(events: list[LedgerEvent], name: str) -> list[tuple[LedgerEvent, dict]]:
        return [
            (e, e.payload[name])
            for e in events
            if e.kind is EventKind.engine_note and isinstance(e.payload.get(name), dict)
        ]

    def _escalation_by(self, events: list[LedgerEvent], about: str, reason: str):
        """Escalations dedupe on (about, reason), so the first one is THE escalation."""
        return next(
            (
                e
                for e in events
                if e.kind is EventKind.escalation
                and e.payload["escalation"]["about"] == about
                and e.payload["escalation"]["reason"] == reason
            ),
            None,
        )

    # ---- one action --------------------------------------------------------------------

    def _action(
        self, job_id: str, action: Action, decision_seq: int | None
    ) -> ActionExplanation:
        events = self.ledger.events(job_id)
        intents = self.state_of(job_id).intents
        key = idempotency_key(job_id, action.step_id, action.type, action.target, action.args)
        live = action
        if key in intents and intents[key].status == "stale" and decision_seq is not None:
            # R45: a re-proposal of a stale action was re-keyed <step>~r<n> by the engine
            rekeyed = self._rekeyed(job_id, action, key, decision_seq, intents)
            if rekeyed is not None:
                live, key = rekeyed.action, rekeyed.key
        intent = intents.get(key)
        origin: Literal["planner", "engine"] = (
            "engine" if action.step_id.startswith(ENGINE_STEPS) else "planner"
        )

        confidence = None
        for _, note in self._note(events, "confidence"):
            if note.get("key") == key:
                confidence = ConfidenceView(
                    value=note["value"],
                    basis=note["basis"],
                    signals=note.get("signals") or {},
                    model_confidence=note.get("model_confidence"),
                )
        policy: list[RuleVerdict] = []
        for e in events:
            if e.kind is EventKind.policy_eval and e.payload.get("key") == key:
                policy = [RuleVerdict.model_validate(v) for v in e.payload["verdicts"]]

        escalations: list[LedgerEvent] = []
        block = next(
            (note for _, note in self._note(events, "blocked") if note.get("key") == key), None
        )
        low = self._escalation_by(events, _about(live), f"low_confidence:{key[:12]}")
        redundant = next(
            (n for _, n in self._note(events, "redundant_proposal") if n.get("key") == key), None
        )
        if redundant is not None and block is None:
            gate = GateView(allowed=False, reason=redundant["reason"])
        elif block is not None:
            gate = GateView(allowed=False, reason=block["reason"])
            esc = self._escalation_by(events, _about(live), f"gate:{block['reason']}")
            if esc is not None:
                escalations.append(esc)
        elif intent is not None:
            gate = GateView(allowed=True, reason="ok")
        elif low is not None:
            gate = GateView(allowed=None, reason="not_reached:low_confidence")
        else:
            gate = GateView(allowed=None, reason="not_reached")
        if low is not None:
            escalations.append(low)

        lifecycle, stale = self._lifecycle(events, key, intent)
        failed = self._escalation_by(events, _about(live), "effect_failed")
        if failed is not None and f"(step {live.step_id})" in failed.payload["escalation"][
            "question"
        ]:
            escalations.append(failed)
        related = self._engine_escalations(events, live, key) if origin == "engine" else []
        hashes = self._hashes(job_id, decision_seq)

        reason = gate.reason or ""
        return ActionExplanation(
            step_id=live.step_id,
            type=live.type,
            target=dict(live.target),
            about=_items(live),
            rationale=live.rationale,
            origin=origin,
            key=key,
            evidence=self._evidence(job_id, live.evidence, hashes),
            model_confidence=action.confidence if origin == "planner" else None,
            confidence=confidence,
            gate=gate,
            policy=policy,
            provenance=reason if reason.startswith("provenance:") else None,
            intent_status=intent.status if intent else None,
            approval_id=intent.approval_id if intent else None,
            lifecycle=lifecycle,
            stale_reasons=stale,
            escalations=[
                self._escalation_view(e, hashes)
                for e in sorted({e.seq: e for e in escalations}.values(), key=lambda e: e.seq)
            ],
            related_escalations=[self._escalation_view(e) for e in related],
            redundant_of=redundant["prior"] if redundant else None,
        )

    def _rekeyed(
        self,
        job_id: str,
        action: Action,
        key: str,
        decision_seq: int,
        intents: dict[str, IntentRecord],
    ) -> IntentRecord | None:
        """The ``<step>~r<n>`` intent a decision's action became, if it was re-keyed."""
        first = {
            e.payload["key"]: e.seq
            for e in reversed(self.ledger.events(job_id))
            if e.kind is EventKind.intent
        }
        for rec in sorted(intents.values(), key=lambda r: first.get(r.key, 0)):
            m = _REKEYED.match(rec.action.step_id)
            if m and m.group("base") == action.step_id and first.get(rec.key, 0) > decision_seq:
                return rec
        return None

    @staticmethod
    def _lifecycle(
        events: list[LedgerEvent], key: str, intent: IntentRecord | None
    ) -> tuple[list[LifecycleStep], list[str]]:
        steps: list[LifecycleStep] = []
        stale: list[str] = []
        approval = intent.approval_id if intent else None
        for e in events:
            p = e.payload
            detail: str | None = None
            if e.kind in _LIFECYCLE_KINDS and p.get("key") == key:
                kind = str(e.kind)
                if e.kind is EventKind.approval_requested:
                    detail = p.get("approval_id")
                elif e.kind is EventKind.effect_failed:
                    detail = p.get("error")
                    if p.get("error") == APPROVAL_STALE:
                        stale = list(p.get("stale") or [])
                        kind = "stale"
                        detail = ", ".join(stale) or APPROVAL_STALE
            elif e.kind is EventKind.approval_granted and approval and p.get("approval_id") == approval:
                kind, detail = str(e.kind), f"by {p.get('by')}"
            elif e.kind is EventKind.approval_denied and approval and p.get("approval_id") == approval:
                kind, detail = str(e.kind), p.get("note")
            elif e.kind is EventKind.engine_note and p.get("key") == key and "outcome" in p:
                kind, detail = "closed_out", p["outcome"]
            elif (
                e.kind is EventKind.engine_note
                and approval
                and (p.get("approval_refused") or {}).get("approval_id") == approval
            ):
                kind, detail = "approval_refused", p["approval_refused"].get("reason")
            else:
                continue
            steps.append(LifecycleStep(seq=e.seq, sim_time=_iso(e), kind=kind, detail=detail))
        return steps, stale

    def _engine_escalations(
        self, events: list[LedgerEvent], action: Action, key: str
    ) -> list[LedgerEvent]:
        """The guard escalation an engine step belongs to (R49 review: scoped, not any
        escalation that shares an id). Only freeze-/callback- (reasons ``fraud_guard:*``)
        and reroute- (``auto_reply:*``) steps have one; it must cite a message the step
        cites, be in the same wake as the step's first intent, and (fraud guard) be about
        the same party. Other engine steps link nothing here."""
        step = action.step_id
        if step.startswith(("freeze-", "callback-")):
            prefix, same_about = "fraud_guard:", True
        elif step.startswith("reroute-"):
            prefix, same_about = "auto_reply:", False  # escalated about the away sender
        else:
            return []
        first = next(
            (e.seq for e in events if e.kind is EventKind.intent and e.payload["key"] == key),
            None,
        )
        if first is None:
            return []
        start = max((e.seq for e in events if e.kind is EventKind.wake and e.seq <= first), default=0)
        end = min((e.seq for e in events if e.kind is EventKind.wake and e.seq > first), default=None)
        ids = {e.id for e in action.evidence if e.kind == "message"}
        about = _about(action)
        out = []
        for e in events:
            if e.kind is not EventKind.escalation or e.seq < start or (end and e.seq >= end):
                continue
            esc = e.payload["escalation"]
            if not esc["reason"].startswith(prefix) or (same_about and esc["about"] != about):
                continue
            if ids & {r["id"] for r in esc.get("evidence", []) if r.get("kind") == "message"}:
                out.append(e)
        return out

    # ---- explain -----------------------------------------------------------------------

    def explain(self, ref: str, job_id: str | None = None) -> Explanation:
        out = self._explain(ref, job_id)
        views = [
            *(v for a in out.actions for v in a.evidence),
            *(v for a in out.actions for x in a.escalations for v in x.evidence),
            *(v for x in out.escalations for v in x.evidence),
        ]
        changed = sorted({v.id for v in views if v.changed_since_decision})
        for id_ in changed:
            out.notes.append(
                f"{id_} changed since the decision cited it: its text shows the current "
                "values, not what the model saw"
            )
        events = self.ledger.events(out.job_id) if out.job_id else []
        for e in events:
            if e.kind is EventKind.plan_proposed and e.payload.get("routed_by"):
                out.notes.append(
                    f"job routed by {e.payload['routed_by']} to playbook {e.payload.get('playbook')}"
                )
                if (e.payload.get("jobspec") or {}).get("steps") is not None:  # R72d: a composed plan
                    out.notes.append(self._compose_note(e, events))
                if e.payload["routed_by"] == "learned":  # R75a
                    out.notes.append(self._learned_note(e))
        if any(v.withheld for v in views):
            out.notes.append("content withheld (fraud guard): message text is not shown")
        return out

    @staticmethod
    def _learned_note(plan: LedgerEvent) -> str:
        """Which learned playbook was reused, with which params, and where it came from."""
        p = plan.payload
        params = p.get("params") or {}
        origin = f" (learned from job {p['learned_from']}, approved by {p.get('approved_by') or 'an unrecorded approver'})" if p.get("learned_from") else ""
        same = ("the records it was approved with: no new plan approval" if params == (p.get("example") or {})
                else "different records: read-only steps run without approval, every send still needs its own approval")
        return f"reused learned playbook {p['playbook']}{origin} with {params or 'no params'}; {same}"

    @staticmethod
    def _compose_note(plan: LedgerEvent, events: list[LedgerEvent]) -> str:
        """Which composition, who chose it, what the validator said and what the human decided."""
        steps = ", ".join(s["specialist"] for s in plan.payload["jobspec"]["steps"])
        learned = plan.payload["routed_by"] == "learned"
        by = "a learned playbook (matched by rule, approved earlier)" if learned else "the model, then checked by code"
        check = next((e.payload for e in events if e.kind is EventKind.specialist_call
                      and e.payload.get("name") == "jobspec_validate"), {})
        verdict = check.get("verdict", "unknown") + (f" ({check['error']})" if check.get("error") else "")
        if learned:
            approval = "no new approval (the plan was approved when it was learned)"
        else:
            asked = next((e for e in events if e.kind is EventKind.plan_approval_requested), None)
            granted = [e for e in events if e.kind is EventKind.approval_granted]
            denied = [e for e in events if e.kind is EventKind.approval_denied]
            approval = ("rejected: " + str(denied[-1].payload.get("note", "")) if denied
                        else f"granted by {granted[0].payload.get('by')}" if granted and asked
                        else "awaiting a human" if asked else "not asked yet")
        return f"composed plan [{steps}] chosen by {by}; validator: {verdict}; plan approval: {approval}"

    def _explain(self, ref: str, job_id: str | None = None) -> Explanation:
        ref = ref.strip()
        if not ref:
            raise ValueError("ref is empty: pass D-<seq>, E-<seq>, an approval id or an intent key")
        jobs = self._jobs(job_id)
        seq = _seq_ref(ref, "D-")
        if seq is not None:
            ev = self._event(jobs, seq, EventKind.decision, ref)
            return self._explain_decision(ref, ev)
        seq = _seq_ref(ref, "E-")
        if seq is not None:
            return self._explain_escalation(ref, self._event(jobs, seq, EventKind.escalation, ref))
        seq = _seq_ref(ref, "CAS-")
        if seq is not None:
            return self._explain_cascade(ref, jobs, seq)
        if ref.startswith("AP-"):
            for job in jobs:
                for rec in self.state_of(job).intents.values():
                    if rec.approval_id == ref:
                        return self._explain_intent(ref, "approval", job, rec.key)
            raise ValueError(f"unknown approval id {ref!r}")
        if ref.startswith(("M-", "MTG-")):  # a message or meeting the agent made: explain its intent
            for job in jobs:
                for e in self.ledger.events(job):
                    r = e.payload.get("result") if e.kind is EventKind.effect_executed else None
                    if isinstance(r, dict) and ref in (r.get("message_id"), r.get("meeting_id")):
                        out = self._explain_intent(ref, "intent", job, e.payload["key"])
                        if ref.startswith("MTG-"):
                            out.notes.append(self._meeting_note(ref))
                        return out
            if ref.startswith("M-"):
                inbound = self._explain_inbound(ref, jobs)
                if inbound is not None:
                    return inbound
            raise ValueError(f"unknown ref {ref!r}: no action of the agent produced it")
        lowered = ref.lower()
        if len(lowered) >= 8 and _HEX.fullmatch(lowered):
            matches = sorted(
                {(job, k) for job in jobs for k in self._known_keys(job) if k.startswith(lowered)}
            )
            if len(matches) == 1:
                return self._explain_intent(ref, "intent", *matches[0])
            if len(matches) > 1:
                raise ValueError(f"intent key prefix {ref!r} is ambiguous ({len(matches)} keys)")
            raise ValueError(f"unknown intent key {ref!r}")
        raise ValueError(
            f"unknown ref {ref!r}: pass D-<decision seq>, E-<escalation seq>, an AP- approval "
            "id, an MTG- meeting id, an M- message id the agent sent or received, or an intent key (or a unique prefix of at least 8 characters)"
        )

    def _explain_inbound(self, ref: str, jobs: list[str]) -> Explanation | None:
        """An inbound message: the action(s) that cited it as evidence, else what happened to it."""
        for job in jobs:
            events = self.ledger.events(job)
            obs = next((e for e in events if e.kind is EventKind.observation
                        and e.payload.get("message_id") == ref), None)
            if obs is None:
                continue
            party = obs.payload.get("from_party") or "an unrecorded sender"
            keys = [  # intent keys in ledger order whose action cites the message
                e.payload["key"] for e in events
                if e.kind is EventKind.intent and any(
                    v.kind == "message" and v.id == ref
                    for v in Action.model_validate(e.payload["action"]).evidence)
            ]
            keys = list(dict.fromkeys(keys))
            if keys:
                out = self._explain_intent(ref, "intent", job, keys[0])
                out.notes.append(
                    f"{ref} is an inbound message from {party}; the action explained here "
                    f"(intent {keys[0][:8]}) used it as evidence"
                )
                if len(keys) > 1:
                    out.notes.append(
                        f"{len(keys) - 1} other action(s) also cite {ref}: "
                        + ", ".join(k[:8] for k in keys[1:])
                    )
                return out
            out = Explanation(ref=ref, resolved_as="intent", job_id=job)
            out.notes.append(f"{ref} is an inbound message from {party}; it was read and no action used it")
            reasons = [f"{a.get('item_id')}: {a.get('reason')}" for a in obs.payload.get("item_answers") or []
                       if a.get("ok") is False]
            if obs.payload.get("error"):
                reasons.append(str(obs.payload["error"]))
            reasons += [e.payload["escalation"]["reason"] for e in events
                        if e.kind is EventKind.escalation and e.payload["escalation"].get("about") == ref]
            if reasons:
                out.notes.append("nothing was applied: " + "; ".join(reasons))
            return out
        return None

    def _meeting_note(self, ref: str) -> str:
        m = self.world.records_get("meeting", ref)
        rsvps = ", ".join(f"{p}: {r}" for p, r in (m.get("rsvps") or {}).items()) or "none yet"
        return (f"meeting {ref} '{m.get('title')}' {m.get('start')} to {m.get('end')}, "
                f"attendees {', '.join(m.get('attendees') or [])}, status {m.get('status')}, RSVPs {rsvps}")

    def _event(self, jobs: list[str], seq: int, kind: EventKind, ref: str) -> LedgerEvent:
        for job in jobs:
            for e in self.ledger.events(job):
                if e.seq == seq:
                    if e.kind is not kind:
                        raise ValueError(f"{ref} is a {e.kind} event, not a {kind}")
                    return e
        raise ValueError(f"unknown ref {ref!r}: no {kind} with seq {seq}")

    def _known_keys(self, job_id: str) -> set[str]:
        keys = set(self.state_of(job_id).intents)
        events = self.ledger.events(job_id)
        keys |= {n["key"] for _, n in self._note(events, "blocked") if n.get("key")}
        keys |= {n["key"] for _, n in self._note(events, "confidence") if n.get("key")}
        keys |= {n["key"] for _, n in self._note(events, "redundant_proposal") if n.get("key")}
        return keys

    def _decision_frame(self, ev: LedgerEvent, out: Explanation) -> None:
        """Fill the decision-level fields of ``out`` from decision event ``ev``."""
        events = self.ledger.events(ev.job_id)
        out.decision_id = f"D-{ev.seq}"
        out.sim_time = _iso(ev)
        wake = next(
            (e for e in reversed(events) if e.kind is EventKind.wake and e.seq < ev.seq), None
        )
        if wake is not None:
            out.wake = WakeView(seq=wake.seq, sim_time=_iso(wake), reason=wake.payload["reason"])
        out.card_sha256 = ev.payload.get("card_sha256")
        if out.card_sha256 is None:
            out.notes.append("decision made before R49: its state card hash was not logged")
        decision = ev.payload["decision"]
        out.waits = list(decision.get("waits", []))
        out.done = bool(decision.get("done"))
        out.llm = [LLMCall.model_validate(c) for c in ev.payload.get("llm", [])]

    def _explain_decision(self, ref: str, ev: LedgerEvent) -> Explanation:
        out = Explanation(ref=ref, resolved_as="decision", job_id=ev.job_id)
        self._decision_frame(ev, out)
        actions = [Action.model_validate(a) for a in ev.payload["decision"].get("actions", [])]
        out.actions = [self._action(ev.job_id, a, ev.seq) for a in actions]
        # every escalation raised after the decision in its own wake (the planner's own, then
        # gate blocks and low confidence for its actions)
        events = self.ledger.events(ev.job_id)
        after = [e for e in events if e.seq > ev.seq]
        end = next((e.seq for e in after if e.kind in (EventKind.wake, EventKind.decision)), None)
        out.escalations = [
            self._escalation_view(e, ev.payload.get("cited_sha256"))
            for e in after
            if e.kind is EventKind.escalation and (end is None or e.seq < end)
        ]
        return out

    def _origin_decision(self, job_id: str, rec: IntentRecord) -> LedgerEvent | None:
        """The latest decision before the intent that proposed its action (or the action it
        was re-keyed from)."""
        events = self.ledger.events(job_id)
        first = next(
            (e.seq for e in events if e.kind is EventKind.intent and e.payload["key"] == rec.key),
            None,
        )
        m = _REKEYED.match(rec.action.step_id)
        base = m.group("base") if m else rec.action.step_id
        for e in reversed(events):
            if e.kind is not EventKind.decision or (first is not None and e.seq > first):
                continue
            for raw in e.payload["decision"].get("actions", []):
                a = Action.model_validate(raw)
                k = idempotency_key(job_id, a.step_id, a.type, a.target, a.args)
                if k == rec.key or (m and a.step_id == base and a.type == rec.action.type):
                    return e
        return None

    def _explain_intent(
        self, ref: str, kind: Literal["approval", "intent"], job_id: str, key: str
    ) -> Explanation:
        out = Explanation(ref=ref, resolved_as=kind, job_id=job_id)
        rec = self.state_of(job_id).intents.get(key)
        if rec is None:  # a key the engine logged for an action that never became an intent
            action, decision = self._action_for_key(job_id, key)
            if decision is not None:
                self._decision_frame(decision, out)
            if action is None:
                raise ValueError(f"intent key {ref!r} is logged but its action is not in the record")
            out.actions = [self._action(job_id, action, decision.seq if decision else None)]
            out.escalations = list(out.actions[0].escalations)
            return out
        decision = self._origin_decision(job_id, rec)
        if decision is not None:
            self._decision_frame(decision, out)
            # explain the action as the decision proposed it (it may have been re-keyed)
            proposed = next(
                (
                    Action.model_validate(raw)
                    for raw in decision.payload["decision"].get("actions", [])
                    if idempotency_key(
                        job_id, raw["step_id"], raw["type"], raw.get("target", {}),
                        raw.get("args", {}),
                    )
                    == key
                ),
                None,
            )
            expl = self._action(job_id, proposed or rec.action, decision.seq)
            if expl.key != key:  # the proposal's other incarnation; explain this one
                expl = self._action(job_id, rec.action, None)
        else:
            if not rec.action.step_id.startswith(ENGINE_STEPS):
                out.notes.append("no decision in the record proposed this action")
            expl = self._action(job_id, rec.action, None)
        out.actions = [expl]
        out.escalations = list(expl.escalations)
        return out

    def _action_for_key(self, job_id: str, key: str) -> tuple[Action | None, LedgerEvent | None]:
        """The decision action whose key (or whose re-keyed ``~r<n>`` block) is ``key``."""
        events = self.ledger.events(job_id)
        rekeyed = [
            n for _, n in self._note(events, "blocked")
            if n.get("key") == key and _REKEYED.match(n["step_id"])
        ]  # fmt: skip
        for e in reversed(events):
            if e.kind is not EventKind.decision:
                continue
            for raw in e.payload["decision"].get("actions", []):
                a = Action.model_validate(raw)
                if idempotency_key(job_id, a.step_id, a.type, a.target, a.args) == key:
                    return a, e
                for n in rekeyed:
                    m = _REKEYED.match(n["step_id"])
                    if m and m.group("base") == a.step_id:
                        return a.model_copy(update={"step_id": n["step_id"]}), e
        return None, None

    def _explain_escalation(self, ref: str, ev: LedgerEvent) -> Explanation:
        out = Explanation(ref=ref, resolved_as="escalation", job_id=ev.job_id)
        events = self.ledger.events(ev.job_id)
        view = self._escalation_view(ev)
        out.escalations = [view]
        out.sim_time = view.sim_time
        # the decision of the same wake, if the escalation came after it
        before = [e for e in events if e.seq < ev.seq]
        last = next(
            (e for e in reversed(before) if e.kind in (EventKind.wake, EventKind.decision)), None
        )
        decision = last if last is not None and last.kind is EventKind.decision else None
        if decision is not None:
            self._decision_frame(decision, out)
        # the action it is about: a gate block (logged note) or a low-confidence key prefix
        action: Action | None = None
        if view.reason.startswith("gate:"):
            # the engine logs the block note right AFTER its escalation (so a crash repeats
            # the question rather than losing it); older ledgers logged it just before.
            # Take the nearest matching note after the escalation, else the latest before.
            matches = [
                (e.seq, n)
                for e, n in self._note(events, "blocked")
                if f"gate:{n['reason']}" == view.reason
                and self._about_of_key(ev.job_id, n["key"]) == view.about
            ]
            after = [m for m in matches if m[0] > ev.seq]
            prior = [m for m in matches if m[0] < ev.seq]
            pick = min(after)[1] if after else (max(prior)[1] if prior else None)
            note = pick
            if note is not None:
                action, _ = self._action_for_key(ev.job_id, note["key"])
                if action is None:
                    rec = self.state_of(ev.job_id).intents.get(note["key"])
                    action = rec.action if rec else None
        elif view.reason.startswith("low_confidence:"):
            prefix = view.reason.split(":", 1)[1]
            keys = [k for k in self._known_keys(ev.job_id) if k.startswith(prefix)]
            if len(keys) == 1:
                action, _ = self._action_for_key(ev.job_id, keys[0])
        if action is not None:
            out.actions = [self._action(ev.job_id, action, decision.seq if decision else None)]
        if view.reason.startswith(OUT_OF_SCOPE_PREFIX):
            verdict = self._scope_verdict(ev.job_id)
            if verdict:
                out.notes.append(f"scope check: {verdict}")
        return out

    def _explain_cascade(self, ref: str, jobs: list[str], seq: int) -> Explanation:
        """``CAS-<seq>``: the cascade the observation with that seq started, as a tree built
        from ``parent_seq`` (a policy evaluation hangs under the call that caused it, the
        alert under the call that raised it)."""
        try:
            trigger = self._event(jobs, seq, EventKind.observation, ref)
            root = "a verified vendor reply"
        except ValueError:  # R72c: a procurement job's tree hangs from its plan
            trigger = self._event(jobs, seq, EventKind.plan_proposed, ref)
            root = "the job's plan"
        out = Explanation(ref=ref, resolved_as="cascade", job_id=trigger.job_id, sim_time=_iso(trigger))
        events = self.ledger.events(trigger.job_id)
        cid = f"CAS-{seq}"
        calls = {
            e.payload["name"]: e for e in events
            if e.kind is EventKind.specialist_call and e.payload.get("cascade_id") == cid
        }
        nodes: list[tuple[LedgerEvent, int | None, str, str | None, str]] = [
            (trigger, None, "observation", None, root)
        ]
        for e in events:
            p = e.payload
            if e.kind is EventKind.specialist_call and p.get("cascade_id") == cid:
                nodes.append((e, e.parent_seq, p["name"], p["verdict"], p["detail"] or p["rule"]))
            elif e.kind is EventKind.policy_eval and p.get("cascade_id") == cid:
                for v in p["verdicts"]:
                    nodes.append((e, e.parent_seq, p["action_type"], v["verdict"], v["detail"]))
            elif e.kind is EventKind.escalation and p["escalation"]["reason"].endswith(f":{cid}"):
                cause = calls.get("pm_alert") or calls.get("fat_apply")
                reason = p["escalation"]["reason"].split(":")[0]
                nodes.append((e, cause.seq if cause else seq, reason, None, p["escalation"]["question"]))
        parent_of = {e.seq: parent for e, parent, *_ in nodes[1:]}

        def depth_of(at: int) -> int:  # a child may precede its cause in the log (the alert)
            return 0 if at == seq or at not in parent_of else 1 + depth_of(parent_of[at])

        for e, parent, name, verdict, detail in nodes[1:]:
            out.cascade.append(
                CascadeNode(seq=e.seq, parent_seq=parent, depth=1 + depth_of(parent) if parent in parent_of else 1,
                            kind=str(e.kind), name=name, verdict=verdict, detail=detail)
            )
        out.cascade.insert(0, CascadeNode(seq=seq, depth=0, kind="observation", name="observation",
                                          detail=nodes[0][4]))
        return out

    def _about_of_key(self, job_id: str, key: str) -> str | None:
        rec = self.state_of(job_id).intents.get(key)
        if rec is not None:
            return _about(rec.action)
        action, _ = self._action_for_key(job_id, key)
        return _about(action) if action else None

    def _scope_verdict(self, job_id: str) -> str | None:
        for e in self.ledger.events(job_id):
            if e.kind is EventKind.specialist_call and e.payload.get("name") == "scope_check":
                v = e.payload["verdict"]
                spans = v.get("clauses") or v.get("matched") or []
                quoted = "; ".join(f'"{c}"' for c in spans)
                return f"category {v.get('category')}, fired on {quoted}"
        return None

    # ---- refusals ----------------------------------------------------------------------

    def refusals(self, job_id: str | None = None) -> list[Refusal]:
        """Every refusal and block across the job(s), in ledger order."""
        out: list[Refusal] = []
        for job in self._jobs(job_id):
            events = self.ledger.events(job)
            intents = self.state_of(job).intents
            for e in events:
                if e.kind is EventKind.escalation:
                    esc = Escalation.model_validate(e.payload["escalation"])
                    category = refusal_category(esc.reason)
                    if category is None:
                        continue
                    out.append(
                        Refusal(
                            ref=f"E-{e.seq}",
                            job_id=job,
                            seq=e.seq,
                            sim_time=_iso(e),
                            category=category,  # type: ignore[arg-type]
                            reason=esc.reason,
                            about=esc.about,
                            summary=esc.question,
                            rule=self._rule(job, e, events),
                            evidence=self._evidence(job, esc.evidence),
                        )
                    )
                elif e.kind is EventKind.effect_failed and e.payload.get("error") == APPROVAL_STALE:
                    rec = intents.get(e.payload["key"])
                    if rec is None:
                        continue
                    reasons = list(e.payload.get("stale") or [])
                    out.append(
                        Refusal(
                            ref=rec.approval_id or rec.key,
                            job_id=job,
                            seq=e.seq,
                            sim_time=_iso(e),
                            category="stale_approval",
                            reason=APPROVAL_STALE,
                            about=_about(rec.action),
                            summary=f"Approved {rec.action.type} (step {rec.action.step_id}) "
                            "was not sent: the world changed after the approval was asked.",
                            rule="R45 approval freshness: " + (", ".join(reasons) or "changed"),
                            evidence=self._evidence(job, rec.action.evidence),
                        )
                    )
                elif e.kind is EventKind.engine_note and isinstance(
                    e.payload.get("approval_refused"), dict
                ):
                    note = e.payload["approval_refused"]
                    rec = next(
                        (r for r in intents.values() if r.approval_id == note.get("approval_id")),
                        None,
                    )
                    out.append(
                        Refusal(
                            ref=str(note.get("approval_id")),
                            job_id=job,
                            seq=e.seq,
                            sim_time=_iso(e),
                            category="approval_refused",
                            reason=str(note.get("reason")),
                            about=_about(rec.action) if rec else str(note.get("approval_id")),
                            summary="An approval was refused: the digest given does not match "
                            "the action awaiting approval; nothing was approved.",
                            rule="R45 approval digest",
                        )
                    )
        return out

    def _rule(self, job_id: str, ev: LedgerEvent, events: list[LedgerEvent]) -> str | None:
        """The rule or clause that fired, from what the ledger and world hold."""
        reason = ev.payload["escalation"]["reason"]
        if reason.startswith(OUT_OF_SCOPE_PREFIX):
            return self._scope_verdict(job_id)
        if reason.startswith("gate:policy:"):
            rule_id = reason.removeprefix("gate:policy:")
            text = next(
                (
                    p["text"]
                    for p in self.world.store.query("policy")
                    if p.get("id") == rule_id
                ),
                None,
            )
            detail = None
            for e in events:
                if e.kind is EventKind.policy_eval and e.seq < ev.seq:
                    for v in e.payload["verdicts"]:
                        if v["rule_id"] == rule_id and v["verdict"] == "block":
                            detail = v["detail"]
            parts = [rule_id + (f' "{text}"' if text else "")]
            if detail:
                parts.append(detail)
            return ": ".join(parts)
        if reason == "gate:out_of_scope_action":
            note = next(
                (
                    n
                    for e, n in self._note(events, "blocked")
                    if e.seq < ev.seq and n["reason"] == "out_of_scope_action"
                ),
                None,
            )
            kind = note["type"] if note else "the action type"
            return f"R43 forbidden action: {kind} is in FORBIDDEN_ACTIONS"
        if reason.startswith("fraud_guard:bank_change"):
            mids = {r["id"] for r in ev.payload["escalation"].get("evidence", [])}
            spans = [
                s
                for e in events
                if e.kind is EventKind.observation and e.payload.get("message_id") in mids
                for s in (e.payload.get("signals") or {}).get("bank_change") or []
            ]
            if spans:
                quoted = "; ".join(f'"{s}"' for s in dict.fromkeys(spans))
                return f"fraud_guard (R42 bank-change signals): {quoted}"
        signals = ev.payload.get("confidence_signals") or {}
        rules = [s.removeprefix("rule:") for s in signals if s.startswith("rule:")]
        if rules:
            return ", ".join(rules)
        if signals:
            return ", ".join(f"{k}={v:g}" for k, v in signals.items())
        return None


def policy_records(world: WorldService) -> list[PolicyRecord]:
    """Every stored policy (any status), sorted by id."""
    records = [PolicyRecord.model_validate(p) for p in world.store.query("policy")]
    return sorted(records, key=lambda r: r.id)

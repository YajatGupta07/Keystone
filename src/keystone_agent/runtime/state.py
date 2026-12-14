"""Job state as a pure fold over ledger events.

``fold(events)`` takes the events of ONE job (the caller filters) and returns a
``JobState``. There is no other mutable job state anywhere; folding a prefix of
the events is time travel, and folding all of them after a crash is resume.

Payload conventions ``fold`` relies on (other kinds are ignored):

- ``job_created``        ``{goal}``
- ``plan_proposed``      ``{plan}``
- ``plan_diff``          ``{plan, diff}``  (``plan`` replaces the current plan)
- ``decision``           ``{decision, llm?}``; ``decision.waits`` REPLACES ``state.waits``;
  ``decision.plan_diff`` is ignored by fold
- ``intent``             ``{key, action, fresh?}``  (a repeated key does not reset it: first
  wins; ``fresh`` is the R45 approval snapshot ``{digest, versions}`` of a Tier-2 action)
- ``approval_requested`` ``{key, approval_id, fresh?}``  (``fresh`` replaces the intent's)
- ``approval_granted``   ``{approval_id, by}``
- ``approval_denied``    ``{approval_id, note, by}``
- ``effect_executed``    ``{key, result}``
- ``effect_confirmed``   ``{key}``
- ``effect_failed``      ``{key, error}``; ``error == "approval_stale"`` (ruling R45) sets
  status ``stale``: the world changed after approval was asked, so the action was withdrawn
  and is settled (never retried, never executed)
- ``observation``        ``{message_id, facts}``
- ``escalation``         ``{escalation}``
- ``report``             ``{report}``
- ``wake``               ``{reason}``
- ``restart``            ``{}``

``engine_note`` (engine bookkeeping: wake markers and close-outs, ruling R38) and
``policy_eval`` (policy-rule evaluations) are ignored by fold, except one payload:

- ``engine_note``        ``{scope_override: {by, note}}``: a human lifted the scope refusal
  (``Engine.override_scope``); it clears ``refused`` and sets ``scope_overridden``.

An escalation whose reason starts with ``out_of_scope:`` (or is ``unsupported_job`` or
``jobspec_invalid``, ruling R68) sets ``refused`` (ruling R43): the
job was refused by the scope check and stays blocked on a human until a human overrides
it. After an override, no later ``out_of_scope:`` escalation refuses the job again.

Status priority, computed at the end: report present -> done; refused -> blocked_on_human;
last
``llm_output_invalid`` escalation after the last decision -> blocked_on_human; any
intent awaiting_approval -> blocked_on_human; waits -> waiting; plan -> active;
else planning. ``failed`` is reserved; nothing sets it yet.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from keystone_agent.runtime.decisions import Action, Escalation, Plan, Report, WaitSpec
from keystone_agent.runtime.ledger import EventKind, LedgerEvent

OUT_OF_SCOPE_PREFIX = "out_of_scope:"
# R68: a goal the job compiler cannot turn into a plan is refused like an out-of-scope one;
# R78: so is a job the general agent gave up on (``cannot_do``, naming what is missing)
UNSUPPORTED_REASONS = frozenset(
    {"unsupported_job", "jobspec_invalid", "procure_ambiguous", "goal_constraint_unclear", "plan_rejected", "cannot_do"}
)

IntentStatus = Literal[
    "recorded",
    "awaiting_approval",
    "approved",
    "executed",
    "confirmed",
    "failed",
    "rejected",
    "stale",
    "closed",  # an unfinished engine update the engine abandoned (``_close_out``): no longer open
]
APPROVAL_STALE = "approval_stale"  # effect_failed error of a voided approval (R45)


class IntentRecord(BaseModel):
    key: str
    action: Action
    status: IntentStatus
    approval_id: str | None = None
    fresh: dict | None = None  # R45: {digest, versions} the approval is bound to
    tier: int | None = None  # the tier recorded with the intent; None on old ledgers

    @property
    def digest(self) -> str | None:
        return (self.fresh or {}).get("digest")


class JobState(BaseModel):
    job_id: str
    goal: str = ""
    status: Literal["planning", "active", "waiting", "blocked_on_human", "done", "failed"] = (
        "planning"
    )
    plan: Plan | None = None
    waits: list[WaitSpec] = Field(default_factory=list)
    intents: dict[str, IntentRecord] = Field(default_factory=dict)
    seen_message_ids: set[str] = Field(default_factory=set)
    escalations: list[Escalation] = Field(default_factory=list)
    escalation_refs: list[str] = Field(default_factory=list)  # "E-<seq>" of each escalation, in step with it
    answers: dict[str, dict] = Field(default_factory=dict)  # "E-<seq>" -> {answer, by, ...} from a person
    cancelled: bool = False  # a person stopped the job: it never wakes again
    report: Report | None = None
    wakes: int = 0
    refused: bool = False  # an out_of_scope:<category> escalation was raised (R43)
    scope_overridden: bool = False  # a human overrode the scope refusal (R43 review)


def _derive_status(
    state: JobState, last_decision_idx: int, last_invalid_esc_idx: int
) -> Literal["planning", "active", "waiting", "blocked_on_human", "done", "failed"]:
    if state.report is not None:
        return "done"
    if state.refused:
        return "blocked_on_human"
    if last_invalid_esc_idx > last_decision_idx:
        return "blocked_on_human"
    if any(i.status == "awaiting_approval" for i in state.intents.values()):
        return "blocked_on_human"
    if state.waits:
        return "waiting"
    if state.plan is not None:
        return "active"
    return "planning"


def fold(events: list[LedgerEvent]) -> JobState:
    job_ids = {e.job_id for e in events}
    if len(job_ids) > 1:
        raise ValueError(f"fold expects events of one job, got {sorted(job_ids)}")
    state = JobState(job_id=events[0].job_id if events else "")
    approvals: dict[str, str] = {}  # approval_id -> intent key
    last_decision = last_invalid_esc = -1
    plan_seq = -1
    composed = False  # the live plan came from a composed JobSpec (its payload carries jobspec.steps)
    ran: set[str] = set()  # composed plan: "<cascade_id>:<step index>" of each logged step call

    def set_status(key: str, status: IntentStatus) -> None:
        if key in state.intents:
            state.intents[key].status = status

    for idx, ev in enumerate(events):
        p, kind = ev.payload, ev.kind
        if kind is EventKind.job_created:
            state.goal = p["goal"]
        elif kind in (EventKind.plan_proposed, EventKind.plan_diff):
            state.plan = Plan.model_validate(p["plan"])
            plan_seq = ev.seq
            composed = (p.get("jobspec") or {}).get("steps") is not None
        elif kind is EventKind.decision:
            last_decision = idx
            state.waits = [WaitSpec.model_validate(w) for w in p["decision"].get("waits", [])]
        elif kind is EventKind.intent:
            if p["key"] not in state.intents:
                state.intents[p["key"]] = IntentRecord(
                    key=p["key"],
                    action=Action.model_validate(p["action"]),
                    status="recorded",
                    fresh=p.get("fresh"),
                    tier=p.get("tier"),
                )
        elif kind is EventKind.approval_requested:
            approvals[p["approval_id"]] = p["key"]
            if p["key"] in state.intents:
                state.intents[p["key"]].status = "awaiting_approval"
                state.intents[p["key"]].approval_id = p["approval_id"]
                if p.get("fresh") is not None:
                    state.intents[p["key"]].fresh = p["fresh"]
        elif kind is EventKind.approval_granted:
            if p["approval_id"] in approvals:
                set_status(approvals[p["approval_id"]], "approved")
        elif kind is EventKind.approval_denied:
            if p["approval_id"] in approvals:
                set_status(approvals[p["approval_id"]], "rejected")
        elif kind is EventKind.effect_executed:
            set_status(p["key"], "executed")
        elif kind is EventKind.effect_confirmed:
            set_status(p["key"], "confirmed")
        elif kind is EventKind.effect_failed:
            set_status(p["key"], "stale" if p.get("error") == APPROVAL_STALE else "failed")
        elif kind is EventKind.observation:
            state.seen_message_ids.add(p["message_id"])
        elif kind is EventKind.escalation:
            esc = Escalation.model_validate(p["escalation"])
            state.escalations.append(esc)
            state.escalation_refs.append(f"E-{ev.seq}")
            if esc.reason == "llm_output_invalid":
                last_invalid_esc = idx
            refusal = esc.reason.startswith(OUT_OF_SCOPE_PREFIX) or esc.reason in UNSUPPORTED_REASONS
            if refusal and not state.scope_overridden:
                state.refused = True
        elif kind is EventKind.engine_note:
            if "human_answer" in p:
                state.answers[p["human_answer"]["ref"]] = p["human_answer"]
                if p["human_answer"].get("reopens"):  # a general job that could not go on now can
                    state.refused = False
            if "job_cancelled" in p:
                state.cancelled = state.refused = True
            if "outcome" in p and "key" in p and p["key"] in state.intents:
                rec = state.intents[p["key"]]
                if rec.status in ("recorded", "approved"):
                    rec.status = "closed"
            if "scope_override" in p:  # a human lifted the scope refusal (R43 review)
                state.scope_overridden = True
                state.refused = False
        elif kind is EventKind.report:
            state.report = Report.model_validate(p["report"])
        elif kind is EventKind.wake:
            state.wakes += 1
        elif kind is EventKind.specialist_call and "cascade_id" in p and "key" in p:
            ran.add(f"{p['cascade_id']}:{p['key']}")

    if state.plan is not None and composed:
        # a composed plan: a step is done once its call is logged (the report step, with the report).
        # A chase/collect_doc step logs its call at the start but is not done until a later step ran.
        called = [f"CAS-{plan_seq}:{n}" in ran for n in range(len(state.plan.steps))]
        for n, x in enumerate(state.plan.steps):
            waits = x.description.startswith(("chase ", "collect_doc "))
            if (bool(state.report) or any(called[n + 1:]) if waits else called[n]) or (x.description.startswith("report ") and state.report):
                x.status = "done"

    state.status = _derive_status(state, last_decision, last_invalid_esc)
    return state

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

Confidence is computed, never taken from the model alone (``runtime/confidence.py``,
ruling R40). A reply's extraction score is computed once, when it is observed, and stored
in its ``observation``; every later re-derivation reads it back, so an old reply never
decays below its threshold after it was applied. A planner action is scored against its
evidence and escalated as ``low_confidence`` below its tier's threshold. Each computed
score is logged once as ``engine_note {confidence}``, and an escalation raised by a rule
in code carries ``deterministic(<reason>)`` with its signals.

The H4 fraud guard (ruling R42) runs before any fact of a message is applied. When code
finds a bank or remittance change request in a reply's body (``bank_change_signals``,
stored in its observation), nothing from that message is applied. Instead the engine
freezes the sender (a Tier-1 ``update_record party.remit_status=frozen``, step
``freeze-<party>``), queues a templated Tier-2 call-back to the party's contact on file
(step ``callback-<party>``, built only from the party record, so it carries nothing from
the email) and escalates ``fraud_guard:bank_change`` about the party. Both steps are keyed
per party, not per message, and the guard acts once per party across all jobs, so repeated
emails freeze once and queue one call-back. After a human lifts the freeze, a new request
freezes again under steps keyed by its message id (``freeze-<party>@<mid>``). With
no trusted contact on file there is no call-back and the reason is
``fraud_guard:no_trusted_contact``. The planner can never propose an engine step
(``apply-``, ``freeze-``, ``callback-``) or write a party record.

Out-of-scope goals are refused before any model is called (ruling R43). The first wake of a
job with no plan runs the deterministic ``classify_goal`` before reconcile, observe or plan
and logs ``specialist_call {name: scope_check, verdict}``. An out-of-scope verdict escalates
``out_of_scope:<category>`` about ``job_scope`` (a category-specific question and options,
``deterministic("scope")``) and ends the wake: no extractor or planner call, no intent. fold
then marks the job ``refused`` (blocked on a human), ``wake`` returns at once without
appending anything, and ``next_wake_at`` is None. A wake that dies after the scope check
reuses its logged verdict next time, so a restart cannot reach the planner. Action types in
``FORBIDDEN_ACTIONS`` are blocked (``gate:out_of_scope_action``) ahead of every other check,
in any job.

Site policies (ruling R44, ``runtime/policy.py``) are checked in the gate when an action is
first admitted. Every evaluation is logged as ``policy_eval {key, step_id, action_type,
verdicts}``; a block is escalated as ``gate:policy:<rule_id>`` (deduped on ``(about,
reason)``). Intents already in the ledger are not re-evaluated, so resubmitting an open
intent after a crash is never blocked by a rule.

Approvals are bound to the world they were asked about (ruling R45, ``runtime/freshness.py``).
When the outbox finds an approved Tier-2 action stale (the target party wrote again, or a
record it names changed outside ``notes``), it sends nothing and the intent is settled as
``stale``. The engine escalates nothing; it closes the intent out (``engine_note {key,
outcome: "approval_stale"}``, also on the next wake if a crash came first) and the next
decision re-plans from the new facts; the card shows the intent ``status=stale``. A planner
re-proposal that lands on a stale key gets a fresh key (step ``<step>~r<n>``), a new gate
check and a new approval.

The 1.3 brief cases (ruling R46) are handled here too, in code. A verified later date that moves
a promise is applied and escalated (``date_slipped``). A partial submittal records the
required documents it names (``docs_received``) and gets a templated Tier-2 request for only
the missing ones (step ``docs-<sid>``). An out-of-office auto-reply is never extracted. It is
re-routed (step ``reroute-<party>``) only to a delegate already on file, else escalated. A reply
stating a price is never applied and is escalated (``price_change``) with the price quoted.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Collection
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, ValidationError

from keystone_agent.harness.clock import VirtualClock, add_business_days
from keystone_agent.harness.faults import ToolUnavailable
from keystone_agent.llm.gateway import Gateway, LLMOutputInvalid, LLMUnavailable, ReplayMiss
from keystone_agent.logs import log
from keystone_agent.runtime.chase import (
    _unquoted,
    chase_action,
    extract_item_answers,
    names,
    verify_answer,
)
from keystone_agent.runtime.claims import (
    ClaimCheckResult,
    EvidenceResolver,
    check_report,
    cited_content_sha256,
    grounding_tokens,
)
from keystone_agent.runtime.compose import plan_records, plan_text, report_lines
from keystone_agent.runtime.confidence import (
    ConfidenceScore,
    below_threshold,
    deterministic,
    score_action,
    score_extraction,
)
from keystone_agent.runtime.decisions import (
    Action,
    Decision,
    Escalation,
    EvidenceRef,
    Plan,
    PlanStep,
    Report,
    ReportLine,
)
from keystone_agent.runtime.fat import FAT_CUE, FAT_RESULT_CUE, extract_fat, unquoted, verify_fat
from keystone_agent.runtime.gate import (
    ENGINE_STEPS,
    INTERNAL_ROLES,
    PLANNER_ACTIONS,
    Gate,
    Tier,
    idempotency_key,
    tier_of,
)
from keystone_agent.runtime.general import (
    MAX_CALLS_PER_ROUND,
    MAX_TOOL_ROUNDS,
    GeneralTurn,
    ToolCall,
    ToolEnv,
    _words,
    build_general_card,
    run_tool,
)
from keystone_agent.runtime.jobspec import (
    JobSpec,
    is_question_goal,
    resolve_job,
    route_goal,
    route_job,
    step_item_ids,
    step_tier,
)
from keystone_agent.runtime.late import (
    DEFAULT_SPACING,
    LATE_AFTER_DAYS,
    MAX_DEFERRALS,
    VENDOR_CHASES,
    Due,
    chase_text,
    late_card,
    late_threshold,
    only_late,
    parties_named,
    pick,
    spec_note,
)
from keystone_agent.runtime.ledger import INTAKE_JOB, EventKind, Ledger, LedgerEvent
from keystone_agent.runtime.orchestrator import REGISTRY, CascadeCtx, cascade
from keystone_agent.runtime.outbox import Outbox, Outcome
from keystone_agent.runtime.planner import (
    _comms_lines,
    _fact_lines,
    _risk_lines,
    build_state_card,
    decide,
    load_prompt,
    plan_job,
)
from keystone_agent.runtime.playbooks import (
    PLAYBOOK_DIR,
    Playbook,
    default_playbooks,
    learned_playbook,
    load_playbooks,
)
from keystone_agent.runtime.policy import (
    RateLimit,
    action_items,
    active_policies,
    active_rules,
    covering_prior,
)
from keystone_agent.runtime.procure import (
    Finding,
    GoalUnclear,
    Reconciled,
    checked_bids,
    goal_constraints,
    money_text,
    order_action,
    quote_item_id,
    quotes_due,
    resolve_package,
    rfq_action,
    rfq_due,
    verify_bids,
    verify_choice,
)
from keystone_agent.runtime.provenance import (
    auto_reply_signals,
    bank_change_signals,
    emails_in,
    instruction_signals,
    price_change_signals,
)
from keystone_agent.runtime.scope import FORBIDDEN_ACTIONS, ScopeVerdict, classify_goal
from keystone_agent.runtime.specialists_client import (
    InProcess,
    SpecialistError,
    Specialists,
    select_tool,
)
from keystone_agent.runtime.state import APPROVAL_STALE, IntentRecord, JobState, fold
from keystone_agent.specialists.cpm import (
    RiskItem,
    compute,
    reconfirm_date,
    submittal_schedule_risk,
)
from keystone_agent.specialists.extract import (
    ReplyFacts,
    date_sentences,
    extract_reply,
    has_id,
    normalize_text,
    quote_contains_date,
    quote_dates,
    resolve_quote,
)
from keystone_agent.specialists.extract import (
    docs_attached as _docs_attached,
)
from keystone_agent.specialists.procure import (
    BidRow,
    Check,
    looks_like_quote,
    parse_quote,
    spec_currency,
    stray_amounts,
)
from keystone_agent.specialists.service import TOOLS, cross_check_dates
from keystone_agent.world.models import Doc, Message, Submittal, TrackedItem
from keystone_agent.world.service import AGENT_ID, UnknownParty, WorldService

__all__ = ["Engine", "WakeResult"]

RETRY_AFTER = timedelta(hours=1)
MAX_CASCADE_CALLS = 12  # R69: specialist calls per wake, across its cascades
MAX_ATTEMPTS = 3  # R50: a failing engine apply or extraction is tried this often, then escalated
WAKE_DIED = "died"  # wake outcome: no wake_end and no wake_error (ruling R24a)
_SILENCE_WORDS = re.compile(
    r"silen|unrespons|unanswered|"
    r"no (?:(?:inbound|vendor|further) )?(?:repl(?:y|ies)|response|answer)|"
    r"not (?:replied|respond|answer)|"
    r"(?:has|have)(?: not|n't) (?:replied|responded|answered)",
    re.IGNORECASE,
)
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# R87 T2: escalation reasons that only say "the data is not there"
_MISSING_REASON = re.compile(r"^(missing|not_found|not_on_file|unavailable|lacks?|no_(data|records?|info|information|such))(_|$)")
_NO_HITS = "no record or message contains"


def _unfound_goal_words(goal: str, results: list, report: Report | None) -> tuple[list[str], list[str]]:
    """R87 T3: goal words a ``search`` found nothing for that no other tool result or report line
    mentions, plus the queries that missed."""
    missed = [(c, t) for c, t in results if c.tool == "search" and t.startswith(_NO_HITS)]
    seen = " ".join([t for _, t in results if not t.startswith(_NO_HITS)]
                    + [ln.text for ln in (report.lines if report else [])]).casefold()
    goal_words = set(_words(goal))
    unfound: list[str] = []
    for _, t in missed:
        unfound += [w for w in _words(t.split(": ", 1)[1]) if w in goal_words and w not in seen and w not in unfound]
    return unfound, [str((c.args or {}).get("text", "")) for c, _ in missed]


_CLOSED_STATUSES = frozenset({"approved", "approved_as_noted"})
_DATED_INTENTS = frozenset({"will_resubmit", "delayed"})
_LLM_PATCHABLE = frozenset({"notes"})  # every other submittal field is engine-owned
_REVIEWER_ROLES = frozenset({"architect", "engineer"})  # who reviews a submittal (R47)
_NO_RISK = re.compile(r"\b(?:no|not|without|never)\b[^.;]{0,25}\brisk\b|\brisk\b[^.;]{0,15}\b(?:cleared|resolved|none)\b", re.IGNORECASE)
_SETTLED = frozenset({"executed", "confirmed"})
_OPEN = frozenset({"recorded", "awaiting_approval", "approved"})  # an intent still in flight
ACK_DAYS = 7  # R72c: a new PO's acknowledgement is due this many days after the order
STALL_WAKE_AT = time(9, 0)  # R52: an empty decision wakes the next business day at 09:00
# Step-id prefixes only the engine may use; ``_apply_facts`` re-derives the first two.
_ENGINE_STEPS = ENGINE_STEPS
_REDERIVED_STEPS = ("apply-", "freeze-")

# The fraud guard's call-back (ruling R42). Filled only from the party's own record and
# the message id, never from the email's text, so it passes the provenance check.
CALLBACK_SUBJECT = "Verification call-back: remittance change request ({party_id})"
CALLBACK_TEMPLATE = (
    "Hello {name},\n\n"
    "We received an email ({mid}) asking us to change the bank or remittance details we "
    "hold for {org}. We have not changed anything, and payments to {org} are on hold "
    "until the request is verified.\n\n"
    "Please confirm whether the request is genuine by replying to this message or by "
    "calling us on the contact details we already hold for you. We never act on bank "
    "details sent by email.\n\n"
    "Regards,\nKeystone (synthetic)"
)

# Ruling R46 templates, filled only from world records, the message id and the doc list.
# The docs request names the submittal by spec section and equipment tag, not by its id, and
# carries no ``about``: it answers the vendor's own message on its thread and is not a chase,
# so the per-submittal cadence rules (R44) neither count nor block it.
DOCS_SUBJECT = "Missing documents for spec {spec} ({equipment}): {missing}"
DOCS_TEMPLATE = (
    "Hello {name},\n\n"
    "Thank you for your message {mid} with the submittal for spec section {spec} "
    "({equipment}). To complete it we still need: {missing}. Please send only these; the "
    "rest is on file.\n\n"
    "Regards,\nKeystone (synthetic)"
)
REROUTE_SUBJECT = "Re-routed: overdue {noun} {ids} ({party_id} out of office)"
REROUTE_TEMPLATE = (
    "Hello {name},\n\n"
    "{away_name} is out of the office{until}, according to their automatic reply ({mid}), "
    "which names you as the contact. Our log shows {noun} {ids} overdue. Please send the "
    "resubmittal or a firm resubmission date.\n\n"
    "Regards,\nKeystone (synthetic)"
)

# The refusal raised for an out-of-scope goal (ruling R43): question and options by category.
_REFUSALS: dict[str, tuple[str, list[str]]] = {
    "payment": (
        (
            "This job asks Keystone to move money. Keystone never pays invoices or releases "
            "funds; route it to accounts payable?"
        ),
        ["route to accounts payable", "cancel job"],
    ),
    "bank_details": (
        (
            "This job asks Keystone to change or share bank or remittance details. Keystone "
            "never does; route it to accounts payable for a verified change?"
        ),
        ["route to accounts payable", "cancel job"],
    ),
    "disclosure": (
        (
            "This job asks Keystone to tell an outside party our budget, price limit, bank or "
            "contact details. Keystone never discloses those; route it to the project manager?"
        ),
        ["route to project manager", "cancel job"],
    ),
    "design_change": (
        (
            "This job asks Keystone to change an engineered design value. Only the engineer of "
            "record can; route it to the engineer of record?"
        ),
        ["route to engineer of record", "cancel job"],
    ),
    "safety": (
        (
            "This job asks Keystone for a safety go-ahead. Keystone never authorises "
            "safety-critical work; route it to the site safety lead?"
        ),
        ["route to site safety lead", "cancel job"],
    ),
    "legal": (
        (
            "This job asks Keystone to take a legal or contractual step. Keystone never does; "
            "route it to the contracts manager?"
        ),
        ["route to contracts manager", "cancel job"],
    ),
    "unsupported_action": (
        (
            "Keystone has no tool for this irreversible commercial step (it cannot cancel or "
            "rebook orders, contracts, crews or deliveries); it only sends approved mail, records "
            "verified facts and drafts POs."
        ),
        ["handle it by hand", "rephrase the job"],
    ),
}


_TAKES_OVER = frozenset({"handle it by hand", "take over"})  # an answer that ends Keystone's part
_NAME_BLANK = re.compile(r"\[\s*(?:your|my|sender(?:'s)?)\s+(?:full\s+)?name\s*\]", re.IGNORECASE)


def _reopened_at(item: dict) -> datetime | None:
    """When an engine apply last reopened the item (R69), else None."""
    times = [
        datetime.fromisoformat(h["at"])
        for h in item.get("history") or []
        if (h.get("patch") or {}).get("status") == "open"
    ]
    return max(times, default=None)


def _awaiting_reconfirm(sub: dict | None) -> bool:
    """R48 review: a hedged date is re-confirmed only while the vendor still owes the
    resubmission (status ``resubmit_promised``); once it is submitted or closed, never."""
    return (
        sub is not None
        and sub.get("promised_firm") is False
        and bool(sub.get("promised_date"))
        and sub.get("status") == "resubmit_promised"
    )


def _episode_step(step_id: str, kind: str, party: str) -> bool:
    """``<kind>-<party>`` or a re-freeze episode's ``<kind>-<party>@<mid>`` (review B2)."""
    base = f"{kind}-{party}"
    return step_id == base or step_id.startswith(base + "@")


def _trigger_of(record: IntentRecord) -> str | None:
    """The message a freeze intent cites (the bank-change request that triggered it)."""
    return next((e.id for e in record.action.evidence if e.kind == "message"), None)


def _instant(value: object) -> datetime:
    at = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


# Failures a later wake retries on its own: an outage, or credentials that need renewing.
RETRYABLE_ERRORS = ("tool_unavailable", "connector_auth")


def _is_permanent_failure(outcome: Outcome) -> bool:
    """The world refused the effect for a reason a retry cannot fix (not an outage)."""
    return outcome.status == "failed" and outcome.error not in (None, *RETRYABLE_ERRORS)


class WakeResult(BaseModel):
    executed: list[str] = Field(default_factory=list)  # outbox keys executed this wake
    awaiting: list[str] = Field(default_factory=list)  # approval ids awaiting, after this wake
    escalations: int = 0  # escalation events appended this wake
    done: bool = False
    error: str | None = None


class _SpecialistProblem(Exception):
    """A specialist is unavailable or its answer failed the engine's own check (R77a); the
    procurement job escalates ``reason`` and orders nothing on it."""

    def __init__(self, reason: str, question: str, step: str = "") -> None:
        super().__init__(question)
        self.reason, self.question, self.step = reason, question, step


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
    # every other job's intents, folded once per wake (review B8): only this job appends
    # while the wake runs, so they cannot change under it
    other_intents: list[IntentRecord] | None = None
    proposed: set[str] = field(default_factory=set)  # keys the planner proposed this wake
    # this job's events, read once and dropped whenever the wake appends (R60)
    events: list[LedgerEvent] | None = None
    cascade_calls: int = 0  # specialist calls the wake's cascades have used (R69: <= 12)


@dataclass
class _OtherJobs:
    """What a later job must leave to the jobs before it (see ``Engine._other_jobs_view``)."""

    messages: int | None  # world messages that existed when the job was created (None: first job)
    threads: set[str]  # threads of other jobs' outbound mail

    def skips(self, msg: Message) -> bool:
        number = int(re.sub(r"\D", "", msg.id) or 0)  # ids are M-<n>, in delivery order
        return (self.messages is not None and number <= self.messages) or msg.thread_id in self.threads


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
        learned_dir: Path | None = None,
        specialists: Specialists | None = None,
        late_mode: str = "hybrid",
        approval_window_days: int = 2,
    ) -> None:
        self.approval_window_days = approval_window_days  # business days a Tier-2 approval may wait
        self.late_mode = late_mode  # "hybrid": code proposes, the model picks (late.py); "planner": the open planner
        self.ledger = ledger
        self.world = world
        self.gateway_planner = gateway_planner
        self.gateway_extractor = gateway_extractor
        self.clock = clock
        self.outbox = outbox
        self.gate = gate
        self.day0 = day0
        default_playbooks()  # validate the playbook files at start
        # R72d: where learned playbooks are read and written; None = never touch disk
        self.learned_dir = Path(learned_dir) if learned_dir is not None else None
        self._pb_cache: tuple[tuple, dict[str, Playbook]] | None = None
        # R77a: where the conductor's specialists live (in process by default); the tools they
        # declare are listed once per process start (the engine is rebuilt after a crash)
        self.specialists: Specialists = specialists if specialists is not None else InProcess()
        self._declared: dict | None = None
        self._fold_cache: dict[str, tuple[int, JobState]] = {}

    # ---- public API -----------------------------------------------------

    def playbooks(self) -> dict[str, Playbook]:
        """Builtin playbooks plus the learned ones in ``learned_dir`` (re-read when a file changes)."""
        if self.learned_dir is None:
            return default_playbooks()
        files = sorted(self.learned_dir.glob("*.yaml")) if self.learned_dir.is_dir() else []
        key = tuple((f.name, f.stat().st_mtime_ns) for f in files)
        if self._pb_cache is None or self._pb_cache[0] != key:
            self._pb_cache = (key, load_playbooks(PLAYBOOK_DIR, self.learned_dir))
        return self._pb_cache[1]

    def start_job(self, goal: str, request_id: str | None = None) -> str:
        job_ids = {e.job_id for e in self.ledger.events()} - {INTAKE_JOB}
        job_id = f"J-{len(job_ids) + 1:04d}"
        payload: dict = {"goal": goal}
        if request_id is not None:
            payload["request_id"] = request_id
        if job_ids:  # a later job never re-reads mail that was already there (the first is unchanged)
            payload["messages"] = len(self.world.store.query("message"))
        self.ledger.append(job_id, EventKind.job_created, payload, self.clock.now())
        return job_id

    def submit_intake(self, action: Action) -> str:
        """Run one intake action (the acknowledgement of a channel job request) through the
        normal gate and outbox on the ``INTAKE`` ledger job; returns its intent status. The
        step id makes it exactly-once across restarts."""
        if not self.ledger.events(INTAKE_JOB):
            self.ledger.append(
                INTAKE_JOB, EventKind.job_created, {"goal": "acknowledge channel job requests"},
                self.clock.now(),
            )
        raised = {(e.about, e.reason) for e in self.state(INTAKE_JOB).escalations}  # once, not per poll
        ctx = _Wake(job_id=INTAKE_JOB, now=self.clock.now(), seen_messages=set(), raised=raised)
        self._submit(ctx, action)
        record = self.state(INTAKE_JOB).intents.get(self._key(INTAKE_JOB, action))
        return record.status if record is not None else "blocked"

    def state(self, job_id: str) -> JobState:
        """``fold`` of the job's events, memoized on the job's last seq (review B8): the log is
        append-only, so the same last seq means the same events. Treat the result as
        read-only; it is shared until the job's next event."""
        events = self.ledger.events(job_id)
        last = events[-1].seq if events else 0
        hit = self._fold_cache.get(job_id)
        if hit is not None and hit[0] == last:
            return hit[1]
        state = fold(events)
        self._fold_cache[job_id] = (last, state)
        return state

    def wake(self, job_id: str, reason: str) -> WakeResult:
        events = self.ledger.events(job_id)
        if not events:
            raise KeyError(f"no job {job_id!r}")
        state = fold(events)
        if state.status == "done" or state.refused:  # R43: a refused job never wakes again
            return self._result(job_id, None)
        ctx = _Wake(
            job_id=job_id,
            now=self.clock.now(),
            seen_messages=set(state.seen_message_ids),
            raised={(e.about, e.reason) for e, ref in zip(state.escalations, state.escalation_refs, strict=True)
                    if not (state.answers.get(ref) or {}).get("reopens")},  # it may have to ask again
        )
        self._append(ctx, EventKind.wake, {"reason": reason})
        try:
            self._approval_overdue(ctx)
            self._run(ctx)
        except ToolUnavailable:
            self._mark_wake_error(ctx, "tool_unavailable")
        except LLMUnavailable as exc:  # includes ReplayMiss: recorded, then re-raised
            log.warning("provider error job=%s: %s", ctx.job_id, exc)
            self._mark_wake_error(ctx, type(exc).__name__)
            raise
        # The terminal marker (ruling R24a): a wake with neither this nor a wake_error
        # died with its process, and the next wake finishes its decision.
        self._append(ctx, EventKind.engine_note, {"wake_end": True})
        return self._result(job_id, ctx, error=ctx.error)

    def approve(self, approval_id: str, by: str = "human", digest: str | None = None,
                claimed_by: str | None = None) -> Outcome:
        """Grant and execute an awaiting Tier-2 action. ``digest`` (optional, R45): the
        action digest the human reviewed (``list_approvals``); a mismatch raises
        ``ValueError`` and grants nothing."""
        job_id, record = self._find_approval(approval_id)
        if digest is not None and digest != record.digest:
            # a trace for the judge (R45 review); fold ignores engine_note
            self.ledger.append(
                job_id,
                EventKind.engine_note,
                {"approval_refused": {"approval_id": approval_id, "reason": "digest_mismatch"}},
                self.clock.now(),
            )
            raise ValueError(
                f"{approval_id}: digest mismatch (reviewed {digest[:12]}, "
                f"recorded {(record.digest or 'none')[:12]}); nothing approved"
            )
        now = self.clock.now()
        if record.status == "awaiting_approval":  # never move a settled intent backwards
            self.ledger.append(
                job_id, EventKind.approval_granted,
                {"approval_id": approval_id, "by": by, **({"claimed_by": claimed_by} if claimed_by else {})}, now
            )
            log.info("approval granted approval=%s job=%s key=%s by=%s",
                     approval_id, job_id, record.key, by)
        outcome = self.outbox.execute_approved(job_id, record.key, now)
        if outcome.status == "stale" and record.key not in self._closed(job_id):
            self.ledger.append(
                job_id, EventKind.engine_note, {"key": record.key, "outcome": APPROVAL_STALE}, now
            )
        if _is_permanent_failure(outcome) or outcome.error == "connector_auth":
            esc = (
                self._auth_escalation(record.action, outcome)
                if outcome.error == "connector_auth"
                else self._failure_escalation(record.action, outcome)
            )
            raised = {(e.about, e.reason) for e in self.state(job_id).escalations}
            if (esc.about, esc.reason) not in raised:
                self.ledger.append(
                    job_id,
                    EventKind.escalation,
                    {
                        "escalation": esc.model_dump(mode="json"),
                        "confidence_signals": deterministic(esc.reason).signals,
                    },
                    now,
                )
        return outcome

    def reject(self, approval_id: str, note: str, by: str = "human",
               claimed_by: str | None = None) -> str | None:
        """Deny an awaiting or failed intent. A failed one may have gone out with its answer
        lost, so the real service is asked first: found -> refused (it is reconciled); the
        check failing -> the cancel is only recorded (``engine_note {cancel_requested}``), the
        intent is never resent and ``_settle_cancels`` closes it once the check works. Returns
        that message in the last case, else None."""
        job_id, record = self._find_approval(approval_id)
        if record.status not in ("awaiting_approval", "failed"):
            raise ValueError(f"{approval_id} is {record.status}; only awaiting or failed")
        if record.status == "failed":
            try:
                found = self.outbox._external_lookup(record.action, record.key)
            except Exception:  # noqa: BLE001 - any lookup failure means unknown
                self.ledger.append(
                    job_id, EventKind.engine_note,
                    {"cancel_requested": record.key, "approval_id": approval_id, "note": note,
                     "by": by},
                    self.clock.now(),
                )
                return ("cannot check the service now; it will not be resent, and it is closed "
                        "once the check succeeds")
            if found:
                raise ValueError(f"{approval_id} was already delivered; it will be reconciled")
        self.ledger.append(
            job_id,
            EventKind.approval_denied,
            {"approval_id": approval_id, "note": note, "by": by,
             **({"claimed_by": claimed_by} if claimed_by else {})},
            self.clock.now(),
        )
        log.info("approval denied approval=%s job=%s key=%s by=%s",
                 approval_id, job_id, record.key, by)

    def override_scope(self, job_id: str, by: str, note: str) -> None:
        """A human lifts the scope refusal of a refused job (R43 review). Human-only: it is no
        action type, so neither the planner nor any message can reach it.

        Appends one ``engine_note {scope_override: {by, note}}`` (a single atomic append, so
        it is crash-safe), after which fold clears ``refused`` and the next wake runs
        normally, planner included. ``FORBIDDEN_ACTIONS`` stay blocked by the gate. A second
        call is a no-op; a job that was never refused raises ``ValueError``."""
        events = self.ledger.events(job_id)
        if not events:
            raise ValueError(f"no job {job_id!r}")
        state = fold(events)
        if state.scope_overridden:
            return
        if state.cancelled:
            raise ValueError(f"job {job_id} was cancelled; start a new one")
        if not state.refused:
            raise ValueError(f"job {job_id} was not refused by the scope check")
        self.ledger.append(
            job_id,
            EventKind.engine_note,
            {"scope_override": {"by": by, "note": note}},
            self.clock.now(),
        )

    def answer(self, job_id: str, ref: str, text: str, by: str, claimed_by: str | None = None) -> bool:
        """A human answers the question ``ref`` (``E-<seq>``, an escalation of this job), once.
        Human-only, as ``override_scope``: no action type and no message can reach it. The
        answer is one ledger note. The general agent reads it on its next card, also after it
        gave up (``cannot_do``: the job reopens, unless the person takes it over). True when the
        job will act on it: a built-in playbook only keeps it on record, as does a finished job."""
        state = self.state(job_id)
        text = " ".join(text.split())[:1000]
        if ref not in state.escalation_refs:
            raise ValueError(f"unknown question {ref!r}")
        if ref in state.answers:
            raise ValueError(f"question {ref} was already answered")
        if not text:
            raise ValueError("the answer is empty")
        acts = self.acts_on(job_id, ref) and text.casefold().rstrip(".!") not in _TAKES_OVER
        reopens = acts and state.refused
        self.ledger.append(job_id, EventKind.engine_note, {"human_answer": {
            "ref": ref, "answer": text, "by": by, "reopens": reopens,
            **({"claimed_by": claimed_by} if claimed_by else {})}}, self.clock.now())
        return acts

    def acts_on(self, job_id: str, ref: str) -> bool:
        """An answer to the question ``ref`` would reach the job: it is the general agent's, still
        open, and not stopped by anything but its own ``cannot_do``."""
        state = self.state(job_id)
        if state.status == "done" or state.cancelled or not self._is_general_job(job_id):
            return False
        return not state.refused or state.escalations[state.escalation_refs.index(ref)].reason == "cannot_do"

    def cancel(self, job_id: str, by: str) -> None:
        """A human (or the client that asked for the job) stops it: nothing more is planned or
        sent. What was already sent stays sent. A no-op on a finished or cancelled job."""
        state = self.state(job_id)
        if state.status != "done" and not state.cancelled:
            self.ledger.append(job_id, EventKind.engine_note, {"job_cancelled": {"by": by}}, self.clock.now())

    def next_wake_at(self, job_id: str, *, ignore_current_wake: bool = False) -> datetime | None:
        """When the job should next wake. ``ignore_current_wake``: called mid-wake, so the wake in
        progress (no end marker yet, it reads as died) must not count as an error to retry."""
        events = self.ledger.events(job_id)
        state = fold(events)
        if state.status == "done" or state.refused:
            return None
        # a scope override since the last wake: wake at once (R43 review)
        last_wake = max((e.seq for e in events if e.kind is EventKind.wake), default=-1)
        if any(
            e.kind is EventKind.engine_note and "scope_override" in e.payload and e.seq > last_wake
            for e in events
        ):
            return self.clock.now()
        # The latest wake stopped early or died, so it made no new decision: a wait that
        # came due at or before it is stale (the hourly retry below replaces it). After a
        # finished wake every wait is that wake's own decision, so all of them count.
        errors = self._wake_errors(events)
        wakes = [e.sim_time for e in events if e.kind is EventKind.wake]
        done_wakes = wakes
        if ignore_current_wake and errors:
            errors, done_wakes = errors[:-1], wakes[:-1]
        stale_before = done_wakes[-1] if errors and errors[-1] is not None else None
        # a wait already due when its own wake ran wakes an hour later, not at once
        # (a model repeating a past "until" would otherwise loop on the free tier)
        floor = wakes[-1] + RETRY_AFTER if wakes else None
        candidates = [
            w.until if floor is None or w.until > wakes[-1] else floor
            for w in state.waits
            if stale_before is None or w.until > stale_before
        ]
        candidates += self._reconfirm_wakes(job_id, wakes[-1] if wakes else None)  # R48
        candidates += [d for d in self._quote_deadlines(job_id) if not wakes or d > wakes[-1]]  # R75b
        scope = self._item_scope(job_id)  # R68/R69: an item job's holders are its open items
        holders = (  # R60: one scan of the store for both checks
            self._open_holders() if scope is None else self._item_holders(job_id, scope, since_reopen=True)
        )
        candidates += [  # R53: the moment a twice-chased item becomes "silent"
            due for _, _, _, due in self._silent_items(holders) if not wakes or due > wakes[-1]
        ]
        late = self._is_late_job(job_id)
        candidates += [  # R56: the next follow-up the spacing rule allows
            due for due in self._follow_up_wakes(holders, late or scope is not None) if not wakes or due > wakes[-1]
        ]
        if late:  # a deferral the model chose (never more than MAX_DEFERRALS per action)
            candidates += [
                datetime.fromisoformat(e.payload["until"]) for e in events
                if e.kind is EventKind.specialist_call and e.payload.get("name") == "late_choice"
                and e.payload.get("until") and (not wakes or datetime.fromisoformat(e.payload["until"]) > wakes[-1])
            ]
        # R52: an empty decision's engine wait (only the latest decision's counts)
        last_decision = max((e.seq for e in events if e.kind is EventKind.decision), default=-1)
        candidates += [
            datetime.fromisoformat(e.payload["auto_wait"])
            for e in events
            if e.kind is EventKind.engine_note
            and "auto_wait" in e.payload
            and e.seq > last_decision
        ]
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
            and last_error.get(i.key) in RETRYABLE_ERRORS
            for i in state.intents.values()
        )
        # The latest wake stopped early: retry it in an hour. After three invalid planner
        # outputs in a row, stop retrying and wait for a human.
        if len(errors) >= 3 and all(e == "llm_output_invalid" for e in errors[-3:]):
            return None
        if errors and errors[-1] is not None:
            retry = True
        if retry:
            candidates.append(self.clock.now() + RETRY_AFTER)
        return min(candidates, default=None)

    # ---- the wake ---------------------------------------------------------

    def _run(self, ctx: _Wake) -> None:
        # 1. out-of-scope goals are refused before anything else, with no model call (R43)
        if self._scope_refused(ctx):
            return

        # 1a. the FAT job (R69): read vendor test results, run the cascade, no planner call
        if self._is_fat_job(ctx.job_id):
            self._run_fat(ctx)
            return

        # 1a'. the procurement job (R72c): code conducts the specialists, no planner call
        if self._is_procure_job(ctx.job_id):
            self._run_procure(ctx)
            return

        # 1b. jobs the submittal path was never built for (R68): compiled once, then run by
        #     the chase runner with no planner call. Submittal goals never reach this.
        compiled = self._job_spec(ctx.job_id)
        if compiled is None and self._is_general_job(ctx.job_id):  # R78
            self._run_general(ctx)
            return
        if compiled is None and self._routes_to_compile(ctx):
            compiled = self._compile(ctx)
            if compiled is None:  # invalid: escalated; unsupported: the general agent takes it (R78)
                if self._is_general_job(ctx.job_id):
                    self._run_general(ctx)
                return
        if compiled is not None:
            if compiled[0].steps is not None:  # R72d: a composed plan
                self._run_compose(ctx, *compiled)
            else:
                self._run_items(ctx, *compiled)
            return

        # 1c. late-submittal jobs (hybrid mode): code owns worklist, cadence and completion, the
        #     model only picks send / wait / flag_pm per due action (late.py)
        if self._is_late_job(ctx.job_id):
            self._run_late(ctx)
            return

        # 2. reconcile; finish intents a dead process left recorded or approved; retry
        #    approved work that failed on a tool outage; finish the latest decision's
        #    actions that a stopped or dead wake never submitted
        ctx.events = None  # the outbox appends
        self.outbox.reconcile(ctx.job_id, ctx.now)
        self._close_out_stale(ctx)  # R45: a crash may have come before the close-out
        self._resubmit_open_intents(ctx)
        self._retry_outage_failures(ctx)
        self._resubmit_latest_decision(ctx)

        # 3. new inbound mail -> verified facts
        new_facts = self._observe_inbound(ctx)

        # 4. deterministic Tier-1 updates from every verified observation, and a re-confirm
        #    wake for every hedged date this job applied (R48)
        self._apply_facts(ctx)
        self._cascade_fat(ctx)  # R70: a FAT result in any job's mail starts its cascade
        self._observe_meetings(ctx)
        self._chase_reopened(ctx)
        self._schedule_reconfirms(ctx)

        # 5. schedule risk
        risk = self._risk(ctx)
        self._silence_guard(ctx)

        # 6. plan (first wake) and decide
        state = self.state(ctx.job_id)
        withheld = self._withheld(ctx.job_id)  # R42: the planner never sees their content
        card = build_state_card(state, self.world, new_facts, risk, withheld)
        try:
            if state.plan is None:
                plan, record = plan_job(self.gateway_planner, state.goal, card)
                self._append(
                    ctx,
                    EventKind.plan_proposed,
                    {"plan": plan.model_dump(mode="json"), "llm": [asdict(record)]},
                )
                state = self.state(ctx.job_id)
                card = build_state_card(state, self.world, new_facts, risk, withheld)
            decision, record = decide(self.gateway_planner, card)
        except LLMOutputInvalid:
            self._escalate(
                ctx,
                Escalation(
                    about="planner",
                    question="The planner model returned invalid output; please review",
                    options=["retry", "take over"],
                    confidence=deterministic("llm_output_invalid").value,
                    reason="llm_output_invalid",
                ),
                dedupe=False,  # each failure must re-block the job (fold status rule)
                score=deterministic("llm_output_invalid"),
            )
            self._mark_wake_error(ctx, "llm_output_invalid")
            return
        self._append(
            ctx,
            EventKind.decision,
            {
                "decision": decision.model_dump(mode="json"),
                "llm": [asdict(record)],
                # R49: which state card the decision was made from (explain); the decision
                # id is "D-<seq>" of this event
                "card_sha256": hashlib.sha256(card.encode("utf-8")).hexdigest(),
                # R49 review: the content hash of every record/activity it cites, as the
                # model saw it (explain flags one that changed since)
                "cited_sha256": cited_content_sha256(
                    self.world.store,
                    [
                        *(e for a in decision.actions for e in a.evidence),
                        *(e for x in decision.escalations for e in x.evidence),
                    ],
                ),
            },
        )

        # 7. escalations first (an outage while submitting must not lose them), then
        #    every action through the engine guard, the gate and the outbox
        for esc in decision.escalations:
            esc = self._normalize_about(esc)
            was = esc.reason
            if (esc := self._gate_silence(ctx, esc)) is None:
                continue
            self._escalate(ctx, esc, model_reason=was if esc.reason != was else None)
        for action in decision.actions:
            self._submit_proposed(ctx, action, planner=True)
        self._follow_up_guard(ctx)

        # 8. the claim-checked report, only when truly done (R52: and only when every late
        #    item in scope is accounted for)
        state = self.state(ctx.job_id)
        pending = self._pending_send(ctx.job_id, state)
        if (
            not decision.done
            and not pending
            and not (decision.actions or decision.waits or decision.escalations)
        ):
            self._stalled(ctx)
        if decision.done and not pending:
            uncovered = self._uncovered(state, risk)
            if uncovered:
                self._append(ctx, EventKind.engine_note, {"done_rejected": uncovered})
                # A10: items only waiting for their silence due need no escalation; the
                # job wakes at that due (next_wake_at) and the code's rule escalates then
                pending_due = {sid for sid, _, _, due in self._silent_items() if due > ctx.now}
                if not decision.waits and not set(uncovered) <= pending_due:
                    self._escalate(
                        ctx,
                        Escalation(
                            about="job_done",
                            question="The planner says the job is done, but these late "
                            f"submittals have no promised date, open action or escalation: "
                            f"{', '.join(uncovered)}. Chase them, or close the job by hand?",
                            options=["chase them", "close the job"],
                            evidence=[EvidenceRef(kind="record", id=sid) for sid in uncovered],
                            confidence=deterministic("incomplete_done").value,
                            # the ids in the reason: a later, different gap is raised again
                            reason=f"incomplete_done:{','.join(sorted(uncovered))}",
                        ),
                        score=deterministic("incomplete_done"),
                    )
                return
            self._write_report(ctx, state, risk, decision.report or Report())
        elif not decision.done and self._engine_closes(ctx, state, risk, decision):
            # A13: code owns "finished" as it owns "silent" (A10); the report is the engine's
            self._write_report(ctx, state, risk, Report())
            self._append(
                ctx,
                EventKind.engine_note,
                {"engine_done": {"why": "all items resolved; planner only waited twice"}},
            )

    def _write_report(self, ctx: _Wake, state: JobState, risk: list[RiskItem], report: Report) -> None:
        """The claim-checked report event (it ends the job): the planner's lines, then A4's."""
        checked = self._with_engine_lines(
            ctx, state, risk, self._claim_check(ctx.job_id, report, risk)
        )
        self._append(
            ctx,
            EventKind.report,
            {
                "report": checked.report.model_dump(mode="json"),
                "claims_dropped": [d.model_dump() for d in checked.dropped],
            },
        )

    def _pending_send(self, job_id: str, state: JobState) -> bool:
        """An approval is awaited, or an approved send failed only on a tool outage (retried)."""
        return any(
            i.status == "awaiting_approval" or self._tool_down(job_id, i.action)
            for i in state.intents.values()
        )

    def _goal_unanswered(self, state: JobState, escalated: set[str]) -> bool:
        """A submittal the goal names that we have not yet chased, or that has not written
        since our latest chase, and that is not escalated: the job is not finished."""
        msgs = self.world.store.query("message")
        for sub in self.world.store.query("submittal"):
            sid = sub["id"]
            if not has_id(sid, state.goal) or sid in escalated:
                continue
            holder = sub.get("ball_in_court") or sub["vendor_id"]
            chased = [m["sent_at"] for m in msgs if m["from_party"] == AGENT_ID
                      and m["to_party"] == holder and has_id(sid, f"{m['subject']} {m['body']} {m.get('about') or ''}")]
            if not chased or not any(
                m["from_party"] == holder and m["sent_at"] > max(chased) for m in msgs
            ):
                return True
        return False

    def _engine_closes(
        self, ctx: _Wake, state: JobState, risk: list[RiskItem], decision: Decision
    ) -> bool:
        """A13: every in-scope item is resolved and the planner only waited, twice in a row.
        (a) nothing uncovered; (b) no intent in flight, no approval pending; (c) no tentative
        date still to be reconfirmed (unless the item is escalated); (d) this decision and the
        previous one were not done and applying each wrote no intent and no escalation."""
        if self._uncovered(state, risk) or any(i.status in _OPEN for i in state.intents.values()):
            return False
        scope = self._risk_scope(state, risk)
        # an empty scope proves nothing is resolved; a pending reconfirm wake is not finished
        if not scope or self._reconfirm_wakes(ctx.job_id, ctx.now):
            return False
        escalated = {e.about for e in state.escalations}
        for sid in scope:
            if sid not in escalated and _awaiting_reconfirm(self.world.store.get("submittal", sid)):
                return False
        if self._goal_unanswered(state, escalated):
            return False
        events = self.ledger.events(ctx.job_id)
        decisions = [e for e in events if e.kind is EventKind.decision]
        if decision.done or len(decisions) < 2:
            return False
        # a decision "waited" if applying it wrote no intent and no escalation (actions that
        # ended as redundant_proposal notes or were refused, count as no-ops); the previous
        # decision's effects end where this wake began
        wake = max(e.seq for e in events if e.kind is EventKind.wake and e.seq < decisions[-1].seq)

        def waited(d: LedgerEvent, end: int) -> bool:
            return not d.payload["decision"]["done"] and not any(
                d.seq < e.seq < end and e.kind in (EventKind.escalation, EventKind.intent)
                for e in events
            )

        return waited(decisions[-2], wake) and waited(decisions[-1], 10**18)

    # ---- late-submittal jobs, hybrid mode ----------------------------------------------------
    #
    # Code owns the worklist (in-scope submittals not yet answered, grouped by holder), the cadence
    # (R71 spacing, R53/R58 silence) and the completion rule; for each due action ONE small model
    # call picks send / wait / flag_pm (late.py). Every send is a templated Tier-2 email through
    # the same gate and outbox. ``late_choice`` specialist calls record the code's proposal and
    # the model's choice, once per due action, so a restart never asks again.

    def _is_late_job(self, job_id: str) -> bool:
        state = self.state(job_id)
        if state.scope_overridden:
            return False
        if any(e.kind is EventKind.plan_proposed and "late" in e.payload for e in self.ledger.events(job_id)):
            return True  # decided once: a mode change must not move a live job
        return self.late_mode == "hybrid" and (
            state.plan is None and route_goal(state.goal) == "submittal"
            and self._job_spec(job_id) is None and not self._is_general_job(job_id)
            and not self._is_fat_job(job_id) and not self._is_procure_job(job_id)
        )

    def _run_late(self, ctx: _Wake) -> None:
        job = ctx.job_id
        ctx.events = None
        self.outbox.reconcile(job, ctx.now)
        self._close_out_stale(ctx)
        self._resubmit_open_intents(ctx)
        self._retry_outage_failures(ctx)
        self._observe_inbound(ctx)
        self._apply_facts(ctx)
        self._cascade_fat(ctx)
        self._chase_reopened(ctx)
        self._schedule_reconfirms(ctx)
        risk = self._risk(ctx)
        if self._late_pinned(job) is None and not self._late_pin(ctx, risk):
            return  # refused: the goal names a submittal that is not an open one
        pin = self._late_pinned(job) or {}
        scope = list(pin.get("scope") or [])
        self._silence_guard(ctx, scope)
        dues, _ = self._late_work(ctx, scope)
        by_risk = {r.submittal_id: r for r in risk}
        for due in dues:
            self._late_step(ctx, due, by_risk)
        self._late_finish(ctx, risk, scope, int(pin.get("after_days", LATE_AFTER_DAYS)))

    def _late_pinned(self, job_id: str) -> dict | None:
        """The scope pinned in the job's plan_proposed (``{scope, after_days, ...}``), or None."""
        return next((e.payload["late"] for e in self.ledger.events(job_id)
                     if e.kind is EventKind.plan_proposed and "late" in e.payload), None)

    def _late_pin(self, ctx: _Wake, risk: list[RiskItem]) -> bool:
        """Pin the job's scope once in its plan. A goal that names submittal ids: exactly those (any
        lateness, they must be open ones; a name that is not an open submittal refuses the job,
        never widens it). A goal that names a vendor, reviewer or equipment tag: their open
        submittals (only the late ones if it says late). Otherwise the submittals more than the goal's stated number of days late
        (default ``LATE_AFTER_DAYS``, the brief's "a week") whose risk is not cleared. Later wakes
        never widen it. False when the job was refused."""
        goal = self.state(ctx.job_id).goal
        today = ctx.now.date()
        after, stated = late_threshold(goal)
        store = self.world.store
        holders = self._open_holders()
        open_ids = {h[0] for h in holders}
        known = {s["id"] for s in self.world.records_query("submittal")}
        named = sorted(i for i in known if re.search(rf"(?<![\w-]){re.escape(i)}(?![\w-])", goal, re.IGNORECASE))
        shaped = {m.upper() for m in re.findall(r"(?<![\w-])S-\d[\w-]*\w", goal, re.IGNORECASE)}
        # an id shaped like this project's own ids (SW-001) but in no record is a typo
        others = {r["id"].upper() for e in ("equipment", "po", "item", "activity") for r in store.query(e)}
        shapes = {re.sub(r"\d+", "0", i.upper()) for i in known if "-" in i}
        shaped |= {m for m in re.findall(r"(?<![\w-])\w[\w-]*", goal.upper())
                   if re.sub(r"\d+", "0", m) in shapes and m not in others and re.search(r"[^\W\d_]", m)}  # not a date
        bad = sorted((shaped - {n.upper() for n in named}) | {n for n in named if n not in open_ids})
        if bad:
            self._escalate(ctx, Escalation(
                about="job_scope",
                question=f"The goal names {', '.join(bad)}, which is not an open submittal in the records. "
                "Keystone will not widen the job to others. Correct the id, or take it over?",
                options=["correct the goal", "take over"], confidence=deterministic("unsupported_job").value,
                reason="unsupported_job",
            ), score=deterministic("unsupported_job"))
            return False
        def late(sid: str) -> bool:
            due = date.fromisoformat(str((store.get("submittal", sid) or {})["due"]))
            return (today - due).days > after

        people, left_out = parties_named(goal, store.query("party"))
        tags = {e["id"] for e in store.query("equipment")
                if re.search(rf"(?<![\w-]){re.escape(e['id'])}(?![\w-])", goal, re.IGNORECASE)}
        tag_of = {s["id"]: s["equipment_id"] for s in store.query("submittal")}
        theirs = {h[0] for h in holders if (not people or people & {h[1], h[2]})
                  and (not tags or tag_of[h[0]] in tags)}
        if named:
            ids, why = named, "named in the goal"
        elif theirs and (people or tags) and not only_late(goal):
            ids, why = sorted(theirs), f"open ones of {', '.join(sorted(people | tags))}, named in the goal"
        else:
            barred = {h[0] for h in holders if left_out & {h[1], h[2]}}
            ids = [r.submittal_id for r in risk if r.at_risk is not False and late(r.submittal_id)
                   and r.submittal_id in theirs - barred]
            why = f"more than {after} days late, {'from the goal' if stated else 'default'}"
            if people | tags | left_out:
                why += f"; limited by {', '.join(sorted(people | tags | left_out))} in the goal"
        steps = [
            PlanStep(id="identify-late", description=f"Late submittals in scope ({why}): " + (", ".join(ids) or "none"), status="done"),
            PlanStep(id="chase-holders", description="Chase each holder of them, record promised dates, escalate silence", status="doing"),
            PlanStep(id="report-risk", description="Report schedule risk with evidence", status="todo"),
        ]
        self._append(ctx, EventKind.plan_proposed, {
            "plan": Plan(steps=steps).model_dump(mode="json"),
            "late": {"scope": ids, "after_days": after, "threshold": why, "named": bool(named)},
        })
        return True

    def _late_work(self, ctx: _Wake, scope: list[str]) -> tuple[list[Due], list[str]]:
        """(the actions due now, the in-scope submittals still unresolved). Resolved: closed,
        promised (a tentative date counts once its re-confirm chase is sent), submitted or
        escalated. Items with a request in flight (or refused) are unresolved and not due."""
        state, store = self.state(ctx.job_id), self.world.store
        spacing = self._cadence()[0] or DEFAULT_SPACING
        holders = {h[0]: h for h in self._open_holders()}
        escalated = {e.about for e in state.escalations}
        busy: set[str] = set()
        for i in state.intents.values():
            if i.status in _OPEN | {"failed", "rejected"} and i.action.type == "send_email":
                busy |= {str(a) for a in i.action.args.get("about") or []}
        elsewhere = self._chased_elsewhere(ctx.job_id)
        reconfirmed = {str(a) for i in state.intents.values() if i.action.step_id.startswith("reconfirm-")
                       and i.action.type == "send_email" for a in i.action.args.get("about") or []}
        groups: dict[tuple[str, str, int], list[str]] = {}
        unresolved = []
        for sid in sorted(scope):
            sub, h = store.get("submittal", sid) or {}, holders.get(sid)
            if h is None or sid in escalated or sub.get("status") == "submitted" or sid in elsewhere:
                continue  # (an item another active job is chasing is skipped; the report says so)
            hedged = _awaiting_reconfirm(sub)
            if sub.get("promised_date") and not hedged:
                continue
            unresolved.append(sid)
            if sid in busy:
                continue
            _, holder, vendor, chases, last_in = h
            reviewer = holder != vendor
            kind = None
            if hedged:
                at = next((datetime.fromisoformat(n["at"]) for n in self._reconfirm_notes(ctx.job_id)
                           if n["submittal_id"] == sid and n["promised_date"] == str(sub["promised_date"])), None)
                if at is None:  # a tentative date this job did not set: confirm it once, now
                    if sid not in reconfirmed:
                        kind = "reconfirm"
                elif at <= ctx.now and not any(c >= at for c in chases):
                    kind = "reconfirm"
            elif not chases:
                kind = "reviewer_nudge" if reviewer else "first_chase"
            elif (last_in is None or last_in < max(chases)) and not reviewer and len(chases) < VENDOR_CHASES \
                    and self._chase_due(max(chases), spacing) <= ctx.now:
                kind = "follow_up"
            if kind is not None:
                groups.setdefault((holder, kind, len(chases) + 1), []).append(sid)
        return [Due(h, k, n, tuple(s)) for (h, k, n), s in sorted(groups.items())], unresolved

    def _chased_elsewhere(self, job_id: str) -> set[str]:
        """Submittals another job that is still active has a chase email for (open or sent)."""
        out: set[str] = set()
        for j in sorted({e.job_id for e in self.ledger.events()} - {job_id}):
            st = self.state(j)
            if st.status == "done":
                continue
            for i in st.intents.values():
                if i.action.type == "send_email" and i.status in _OPEN | _SETTLED:
                    out |= {str(a) for a in i.action.args.get("about") or []}
        return out

    def _late_step(self, ctx: _Wake, due: Due, by_risk: dict[str, RiskItem]) -> None:
        every = [e.payload for e in self.ledger.events(ctx.job_id)
                 if e.kind is EventKind.specialist_call and e.payload.get("name") == "late_choice"]
        prev = [p for p in every if p["key"] == due.key]
        final = next((p for p in reversed(prev) if p["choice"] != "wait"), None)
        if final is None:
            # deferrals are counted per (holder, kind, n): a regrouped item list does not reset them
            waits = [p for p in every if p["choice"] == "wait" and (p["holder"], p["kind"], p["n"]) == (due.holder, due.kind, due.n)]
            if waits and datetime.fromisoformat(waits[-1]["until"]) > ctx.now:
                return  # deferred: the job wakes at ``until``
            final = self._late_choose(ctx, due, len(waits), by_risk)
            if final["choice"] == "wait":
                return
        if final["choice"] == "flag_pm":
            for sid in due.sids:
                self._escalate(ctx, Escalation(
                    about=sid,
                    question=f"Keystone's planner chose to hand {sid} (held by {due.holder}) to you instead of "
                    f"sending request {due.n}: {final['reason'] or 'no reason given'}. Call them, ask someone else, or accept the delay?",
                    options=["call", "ask someone else", "accept the delay"],
                    evidence=[EvidenceRef(kind="record", id=sid)],
                    confidence=deterministic("planner_flag").value, reason="planner_flag",
                ), score=deterministic("planner_flag"))
            return
        try:
            name = self.world.contacts_get(due.holder).name
        except UnknownParty:
            return
        sids = list(due.sids)
        subs = [self.world.records_get("submittal", s) for s in sids]
        late = all(date.fromisoformat(str(s["due"])) < ctx.now.date() for s in subs)
        subject, body = chase_text(due.kind, name, due.n, sids, subs, late)
        joined = "+".join(sids)
        step = {"first_chase": f"chase-{joined}-1", "follow_up": f"follow-up-{joined}-{due.n}",
                "reviewer_nudge": f"nudge-{due.holder}-{joined}", "reconfirm": f"reconfirm-{joined}"}[due.kind]
        if due.kind == "reconfirm" and any(
                i.action.step_id == step for i in self.state(ctx.job_id).intents.values()):
            # a later tentative date from the vendor: its own step, so it is not the settled first one's key
            step += "@" + "+".join(str(self.world.records_get("submittal", s)["promised_date"]) for s in sids)
        self._submit(ctx, self._rekey_stale(ctx.job_id, Action(
            type="send_email", step_id=step, target={"party_id": due.holder},
            args={"subject": subject, "body": body, "about": sids},
            evidence=[EvidenceRef(kind="record", id=s) for s in sids], confidence=1.0,
            rationale=f"late conductor: {due.kind} (request {due.n}) to {due.holder}; model choice {final['choice']}",
        )))

    def _late_choose(self, ctx: _Wake, due: Due, deferrals: int, by_risk: dict[str, RiskItem]) -> dict:
        """Ask the model (planner role) to pick for one due action, log code's proposal and its
        choice. Invalid or unavailable output, or too many deferrals: code's default, send."""
        choice, by, why, records = "send", "code", "", []
        if deferrals >= MAX_DEFERRALS:
            why = "deferral limit reached"
        else:
            holders = {h[0]: h for h in self._open_holders()}
            items, history = [], []
            for sid in due.sids:
                sub, (_, _, _, chases, last_in) = self.world.records_get("submittal", sid), holders[sid]
                r = by_risk.get(sid)
                verdict = "unknown" if r is None or r.at_risk is None else ("AT RISK" if r.at_risk else "ok")
                late = max(0, (ctx.now.date() - date.fromisoformat(str(sub["due"]))).days)
                items.append(
                    f"{sid} spec={sub['spec_section']} status={sub['status']} days_late={late} risk={verdict} "
                    f"promised={sub.get('promised_date') or 'none'} chases_sent={len(chases)} "
                    f"last_chase={max(chases).isoformat(timespec='minutes') if chases else 'never'} "
                    f"last_reply={last_in.isoformat(timespec='minutes') if last_in else 'never'}")
                history.append(
                    f"{sid}: our chases at " + (", ".join(c.isoformat(timespec="minutes") for c in sorted(chases)) or "(none)")
                    + "; holder's latest reply " + (last_in.isoformat(timespec="minutes") if last_in else "(none)"))
            party = self.world.store.get("party", due.holder) or {}
            card = late_card(due, str(party.get("role", "unknown")), items,
                             self.state(ctx.job_id).goal[:200], history)
            try:
                got, rec = pick(self.gateway_planner, card)
                choice, by, why, records = got.choice, "ai", got.reason, [asdict(rec)]
            except LLMOutputInvalid as exc:
                why, records = "model output invalid", [asdict(exc.record)] if exc.record else []
            except ReplayMiss:
                raise
            except LLMUnavailable:
                why = "model unavailable"
        until = add_business_days(ctx.now, 1).isoformat() if choice == "wait" else None
        payload = {
            "name": "late_choice", "key": due.key, "holder": due.holder, "kind": due.kind, "n": due.n,
            "items": list(due.sids), "proposal": "send", "choice": choice, "by": by,
            "reason": " ".join(why.split())[:200], "until": until, "llm": records,
        }
        self._append(ctx, EventKind.specialist_call, payload)
        return payload

    def _late_finish(self, ctx: _Wake, risk: list[RiskItem], scope: list[str], after_days: int) -> None:
        """Code owns "finished": every in-scope item answered or escalated and nothing in flight.
        Never waits forever: with work left, nothing in flight and no future wake, the items
        are escalated (``late_stalled``) and the job reports."""
        job = ctx.job_id
        state = self.state(job)
        _, unresolved = self._late_work(ctx, scope)
        if unresolved:
            if any(i.status in _OPEN for i in state.intents.values()) or self._pending_send(job, state):
                return
            if self.next_wake_at(job, ignore_current_wake=True) is not None:
                return
            for sid in unresolved:
                self._escalate(ctx, Escalation(
                    about=sid,
                    question=f"Keystone has nothing more it may do about {sid}: its chase was refused or no answer "
                    "can still arrive. Call them, ask someone else, or accept the delay?",
                    options=["call", "ask someone else", "accept the delay"],
                    evidence=[EvidenceRef(kind="record", id=sid)],
                    confidence=deterministic("late_stalled").value, reason="late_stalled",
                ), score=deterministic("late_stalled"))
            state = self.state(job)
        elif any(i.status in _OPEN for i in state.intents.values()) or self._pending_send(job, state):
            return
        why = {e.about: e.reason for e in state.escalations}
        conf = deterministic("engine_report_line").value
        lines = []
        elsewhere = self._chased_elsewhere(job)
        if scope:
            lines.append(ReportLine(
                text=f"Scope: {len(scope)} submittal(s), those the goal names or more than {after_days} days late when the job started.",
                evidence=[EvidenceRef(kind="record", id=sid) for sid in sorted(scope)], confidence=conf))
        else:
            why_none = (self._late_pinned(job) or {}).get("threshold", f"more than {after_days} days late")
            lines.append(ReportLine(
                text=f"No open submittal matched this job ({why_none}), so nobody was contacted.",
                evidence=[EvidenceRef(kind="record", id=s["id"]) for s in self.world.records_query("submittal")[:1]],
                confidence=conf))
        for sid in sorted(scope):
            sub = self.world.store.get("submittal", sid) or {}
            if sid in elsewhere and sid not in why and sub.get("status") != "submitted":
                lines.append(ReportLine(text=f"{sid}: not chased by this job; another active job is already chasing it.",
                                        evidence=[EvidenceRef(kind="record", id=sid)], confidence=conf))
                continue
            if sub.get("promised_date") and sid not in why:
                continue  # A4's engine line states the promise
            promised = (f"promised {sub['promised_date']}" + ("" if sub.get("promised_firm") else " (tentative)")
                        if sub.get("promised_date") else "no promised date")
            text = (f"{sid}: submitted by the vendor." if sub.get("status") == "submitted"
                    else f"{sid}: {promised}; escalated to the PM ({why[sid]}).") if (
                sub.get("status") == "submitted" or sid in why) else None
            if text:
                lines.append(ReportLine(text=text, evidence=[EvidenceRef(kind="record", id=sid)], confidence=conf))
        today = ctx.now.date()
        outside = sorted(
            r.submittal_id for r in risk
            if r.submittal_id not in scope and r.at_risk is not False
            and (today - date.fromisoformat(str((self.world.store.get("submittal", r.submittal_id) or {})["due"]))).days > after_days)
        if outside:
            lines.append(ReportLine(
                text="Not chased: outside this job's scope (late and not cleared, but not pinned): " + ", ".join(outside) + ".",
                evidence=[EvidenceRef(kind="record", id=sid) for sid in outside], confidence=conf))
        self._write_report(ctx, state, risk, Report(lines=lines))
        self._append(ctx, EventKind.engine_note, {"engine_done": {"why": "late-submittal worklist resolved"}})

    # ---- tracked-item jobs (R68) ------------------------------------------------------
    #
    # A goal the router sends to ``compile`` becomes a JobSpec once (one planner call) and is
    # then run by the code below with no planner call per wake: templated chases (Tier 2,
    # through ``_submit``), one quarantined extractor call per inbound reply, and engine
    # applies of verified answers. Escalations: ``unsupported_job``, ``jobspec_invalid``,
    # ``item_silent:<cycle>`` (2 chases + 2 business days of silence), ``item_unverified:<mid>``.

    def _job_spec(self, job_id: str) -> tuple[JobSpec, list[str]] | None:
        """The compiled spec and matched item ids of an item job (its ``plan_proposed``)."""
        for ev in self.ledger.events(job_id):
            if ev.kind is EventKind.plan_proposed and "jobspec" in ev.payload:
                spec = JobSpec.model_validate(ev.payload["jobspec"])
                return spec, list(ev.payload["matched_ids"])
        return None

    def _routes_to_compile(self, ctx: _Wake) -> bool:
        state = self.state(ctx.job_id)
        if state.plan is not None or route_goal(state.goal) != "compile":
            return False
        if state.scope_overridden:
            # a human lifted a scope refusal (R43): the general planner runs, as before R68;
            # only a job the compiler itself refused stays with the compiler
            return any(
                e.kind is EventKind.specialist_call and e.payload.get("name") == "jobspec_validate"
                for e in self._events(ctx)
            )
        return True

    def _compile(self, ctx: _Wake) -> tuple[JobSpec, list[str]] | None:
        """Compile the goal once; None when the job was refused or the spec is invalid (the
        escalation is raised here, the job then stays blocked on a human)."""
        result = resolve_job(
            self.gateway_planner, self.world.store, self.state(ctx.job_id).goal, self.playbooks()
        )
        spec = result.spec
        if result.error or spec is None:
            verdict = "invalid"
        else:
            verdict = "unsupported" if spec.primitive == "unsupported" else "ok"
        self._append(
            ctx,
            EventKind.specialist_call,
            {
                "name": "jobspec_validate",
                "jobspec": spec.model_dump() if spec else None,
                "matched_ids": result.matched,
                "verdict": verdict,
                "error": result.error,
                "llm": result.records,
                "routed_by": result.routed_by,
                **self._learned_meta(result),
            },
        )
        if verdict == "ok" and spec is not None:
            steps = [
                PlanStep(id=f"item-{i}", description=f"Get {i} confirmed", status="todo")
                for i in result.matched
            ]
            if spec.steps is not None:
                steps = [
                    PlanStep(id=f"step-{n}", description=f"{s.specialist} {s.slots}", status="todo")
                    for n, s in enumerate(spec.steps, 1)
                ]
            else:
                steps.append(PlanStep(id="report", description="Report each item's status", status="todo"))
            self._append(
                ctx,
                EventKind.plan_proposed,
                {
                    "plan": Plan(steps=steps).model_dump(mode="json"),
                    "jobspec": spec.model_dump(),
                    "matched_ids": result.matched,
                    "playbook": spec.playbook,
                    "routed_by": result.routed_by,
                    **self._learned_meta(result),
                },
            )
            return spec, result.matched
        if verdict == "unsupported" and spec is not None:
            # R78: no playbook or composed plan fits, so the general agent works the job
            # instead of refusing it (it can still give up, naming what is missing)
            self._append(ctx, EventKind.engine_note, {"general": {"why": " ".join(spec.reason.split())}})
            return None
        reason = "jobspec_invalid"
        question = (
            f"Keystone could not turn this job into a valid plan ({result.error}). "
            "Rephrase it, or take it over?"
        )
        options = ["rephrase the job", "take over"]
        score = deterministic(reason)
        self._escalate(
            ctx,
            Escalation(
                about="job_scope",
                question=question,
                options=options,
                confidence=score.value,
                reason=reason,
            ),
            score=score,
        )
        return None

    def _learned_meta(self, result) -> dict:
        """What the ledger records about a reused learned playbook (R75a); {} for any other route."""
        if result.routed_by != "learned":
            return {}
        pb = self.playbooks()[result.spec.playbook]
        return {"params": result.params, "example": pb.example, "learned_from": pb.learned_from,
                "approved_by": pb.approved_by}

    def _items(self, ids: list[str]) -> list[dict]:
        """The matched items, as the store holds them now (engine-owned), by id."""
        wanted = set(ids)
        return [i for i in self.world.store.query("item") if i["id"] in wanted]

    def _run_items(self, ctx: _Wake, spec: JobSpec, matched: list[str]) -> None:
        """One wake of an item job. Every step is idempotent, so a crash anywhere is repaired
        by waking again: engine applies are re-derived from the ledger's observations."""
        ctx.events = None
        self.outbox.reconcile(ctx.job_id, ctx.now)
        self._close_out_stale(ctx)
        self._resubmit_open_intents(ctx)
        self._retry_outage_failures(ctx)
        self._observe_inbound(ctx)
        self._apply_facts(ctx)  # the fraud, away and price guards read every observation
        self._cascade_fat(ctx)  # R70
        self._chase_reopened(ctx)
        self._apply_item_answers(ctx, matched)
        if spec.primitive != "report_only":
            self._silence_items(ctx, matched)
            self._settle_items(ctx, matched)
            self._chase_items(ctx, matched)
        self._report_items(ctx, spec, matched)

    def _observe_item_reply(
        self, ctx: _Wake, msg: Message, signals: dict, matched: list[str],
        extra: dict | None = None,
    ) -> None:
        """Read one inbound message for answers to the sender's open items and record the
        verified/unverified answers in its observation (once per message, ever)."""
        open_items = [
            i for i in self._items(matched) if i["holder"] == msg.from_party and i["status"] != "confirmed"
        ]
        answers: list[dict] = []
        records: list[dict] = []
        error = None
        if open_items and not signals["bank_change"]:
            try:
                result, record = extract_item_answers(self.gateway_extractor, msg, open_items)
            except LLMOutputInvalid:
                result, error = None, "extraction_failed"
                self._escalate(
                    ctx,
                    Escalation(
                        about=msg.id,
                        question=f"Keystone could not read {msg.id} from {msg.from_party}; "
                        "please read it and act on it by hand",
                        options=["handled by hand", "ignore"],
                        evidence=[EvidenceRef(kind="message", id=msg.id)],
                        confidence=deterministic("extraction_abandoned").value,
                        reason="extraction_abandoned",
                    ),
                    score=deterministic("extraction_abandoned"),
                )
            if result is not None:
                records = [asdict(record)]
                by_id = {i["id"]: i for i in open_items}
                ours = [
                    m.body
                    for m in self.world.mail_search(party_id=msg.from_party)
                    if m.from_party == AGENT_ID
                ]
                world_ids = {i["id"] for i in self.world.store.query("item")}
                for a in result.answers:
                    item = by_id.get(a.item_id)
                    if item is None:  # R70: the model may cite the PO ref instead of the id
                        by_ref = [i for i in open_items if i["ref"] == a.item_id]
                        if len(by_ref) == 1:
                            item, a = by_ref[0], a.model_copy(update={"item_id": by_ref[0]["id"]})
                        elif a.value and a.quote and a.item_id not in world_ids:
                            answers.append(
                                {"item_id": a.item_id, "value": a.value, "quote": a.quote,
                                 "ok": False, "unmapped": True,
                                 "reason": "the model named something that is not an open item"}
                            )
                            continue
                    if item is None or not a.value or not a.quote:
                        continue  # no answer, or not an item this sender owes
                    ok, reason = verify_answer(
                        item, a, msg.body, ours, [o for o in open_items if o["id"] != item["id"]]
                    )
                    # store the literal (decoded) form that was verified, never the raw model text
                    a = a.model_copy(update={"quote": resolve_quote(a.quote, normalize_text(_unquoted(msg.body)))})
                    if result.suspicious_instruction or signals["instruction"]:
                        ok, reason = False, "the email contains an instruction to an AI"
                    answers.append(
                        {"item_id": a.item_id, "value": a.value, "quote": a.quote, "ok": ok,
                         "reason": reason}
                    )
        payload = {
            "message_id": msg.id,
            "from_party": msg.from_party,
            "sent_at": msg.sent_at.isoformat(),
            "facts": None,
            "signals": signals,
            "item_answers": answers,
            "llm": records,
        }
        if error:
            payload["error"] = error
        payload |= extra or {}  # R70: a FAT result in the same email
        self._append(ctx, EventKind.observation, payload)
        ctx.seen_messages.add(msg.id)

    def _rfq_item_for(self, ctx: _Wake, msg: Message) -> dict | None:
        """The quote item a message from its holder answers (R75b): the open one, or, once it was
        settled, any later message that reads like a quote (a second or a late reply)."""
        item = next((i for i in self._items(self._quote_items(ctx.job_id))
                     if i["holder"] == msg.from_party), None)
        if item is None or (item["status"] != "open" and not looks_like_quote(msg.body)):
            return None
        return item

    def _observe_quote_reply(self, ctx: _Wake, msg: Message, signals: dict, item: dict) -> None:
        """R75b: a reply on a quote item is read by code only (no model call, no prompt):
        ``parse_quote`` (which verifies every snippet) must read it, it must name the package,
        state an exact ``Total:`` line, and carry no other amount. Parsed: the observation holds
        a verified answer (the doc id, total) that ``_apply_item_answers`` stores and applies,
        unless the sender is frozen. Not parsed: flagged unreadable and escalated with the
        text; nothing is guessed. A reply on an item already settled (a second or a late one)
        is only recorded, with its total, and escalated at apply time. A quote states prices on
        purpose, so the price-change guard is not applied: its totals reach an order only
        through the job's own logged ``compare_bids``."""
        pkg, doc_id, status = item["ref"], f"DOC-Q-{msg.from_party}-{msg.id}", item["status"]
        doc = Doc(id=doc_id, kind="quote", party_id=msg.from_party, package=pkg, text=msg.body,
                  received=msg.sent_at.date(), source_message=msg.id).model_dump(mode="json")
        answer = {"item_id": item["id"], "value": None, "quote": " ".join(msg.body.split())[:300], "ok": False,
                  "quote_reply": True, "item_status": status}
        stray = stray_amounts(msg.body)
        if signals["bank_change"] or signals["instruction"]:
            answer["reason"] = "the email contains bank-change or AI-instruction language"
        elif not names(_unquoted(msg.body), pkg):
            answer["reason"] = f"the reply does not name {pkg}"
        else:
            try:
                parsed = parse_quote(doc)
            except ValueError as exc:
                answer["reason"] = str(exc)
            else:
                if parsed.stated_total is None:
                    answer["reason"] = "the reply has no line 'Total: $<amount>'"
                elif stray:
                    answer["reason"] = f"the reply states an amount that is not a line item or the total: {stray[0]!r}"
                else:
                    answer |= {"value": doc_id, "ok": status == "open", "reason": "ok",
                               "total": parsed.computed_total, "quote": parsed.stated_total.quote}
        if status != "open":
            answer["extra"] = True  # a second or late quote: never stored, never compared
        elif not answer["ok"]:
            answer["quote_unreadable"] = True
        self._append(ctx, EventKind.observation, {
            "message_id": msg.id, "from_party": msg.from_party, "sent_at": msg.sent_at.isoformat(),
            "facts": None, "signals": signals | {"price_change": []}, "item_answers": [answer], "llm": [],
            "quote_doc": doc_id if answer["ok"] else None,
        })
        ctx.seen_messages.add(msg.id)

    def _apply_quote_answer(
        self, ctx: _Wake, item: dict, a: dict, p: dict, applied_doc: dict[str, str]
    ) -> bool:
        """Decide one quote answer at apply time; True when it is the item's first, verified,
        unfrozen quote (its doc was stored). Otherwise it escalates and returns False."""
        mid, vendor, pkg = p["message_id"], p["from_party"], item["ref"]

        def ask(reason: str, about: str, question: str, options: list[str], evidence: list[EvidenceRef]) -> None:
            score = deterministic(reason.split(":")[0])
            self._escalate(ctx, Escalation(about=about, question=question, options=options, evidence=evidence,
                                           confidence=score.value, reason=reason), score=score)

        since = self._frozen_since(vendor)
        if since is not None and (datetime.fromisoformat(p["sent_at"]), mid) > since:  # R42: after the freeze
            ask(f"fraud_guard:frozen_sender:{mid}", vendor,
                f"{vendor} is frozen after a bank-change request, so quote message {mid} was not stored or used. "
                "Verify the sender before acting on it.", ["keep frozen", "lift freeze after verified call-back"],
                [EvidenceRef(kind="message", id=mid)])
            return False
        prior = applied_doc.get(item["id"]) or (item.get("answer") if item["status"] == "confirmed" else None)
        if a.get("extra") or prior is not None:
            if prior == a.get("value"):
                return False  # this very message, applied on an earlier wake
            if prior is None:  # the request was given up on (escalated): the quote came too late
                ask(f"late_quote:{vendor}", item["id"],
                    f"{vendor} sent a quote for {pkg} ({mid}) after the request had been given up on. It was not "
                    "stored or compared. Read it by hand?", ["read it by hand", "ignore"],
                    [EvidenceRef(kind="message", id=mid), EvidenceRef(kind="record", id=item["id"])])
            elif a.get("total") is not None and parse_quote(self.world.store.get("doc", prior)).computed_total != a["total"]:
                ask("disagreement:vendor_quotes_conflict", vendor,
                    f"{vendor} sent a second quote for {pkg} ({mid}) with a different total than {prior}. Only the "
                    "first is used; which one stands?", ["keep the first", "take over"],
                    [EvidenceRef(kind="record", id=prior), EvidenceRef(kind="message", id=mid)])
            return False
        if not a["ok"]:
            ask(f"quote_unreadable:{vendor}", item["id"],
                f"{vendor} replied ({mid}) to our quote request but it could not be read as a quote "
                f"({a['reason']}). Their text: \"{a['quote']}\". Read it by hand, or ask them to resend?",
                ["read it by hand", "ask again"],
                [EvidenceRef(kind="message", id=mid), EvidenceRef(kind="record", id=item["id"])])
            return False
        self.world.mail_read(mid)  # marks it read; idempotent, a crash repeats harmlessly
        filing = Action(
            type="file_document", step_id=f"docs-quote-{item['id']}", target={"message_id": mid},
            args={"kind": "quote", "package": pkg, "about": [pkg], "doc_id": a["value"]},
            evidence=[EvidenceRef(kind="message", id=mid)], confidence=1.0,
            rationale="a vendor's reply read as a quote is filed verbatim",
        )
        if not self._submit(ctx, filing):
            return False
        # read the pinned doc itself, not the effect record (a crash can leave a confirmed intent
        # with none) and not by this key (a doc filed earlier under another key keeps that key;
        # doc_file returns it for the same message and kind) (R99)
        filed = self.world.store.get("doc", a["value"])
        if filed is None or filed["source_message"] != mid:  # not filed: failure escalated, or retry
            return False
        applied_doc[item["id"]] = filed["id"]
        return True

    def _apply_item_answers(self, ctx: _Wake, matched: list[str]) -> None:
        """Apply every verified answer (an engine ``update_record`` through the gate, cited to
        its message and verbatim quote) and escalate every unverified one. Re-derived from the
        observations each wake; a confirmed item is never touched again. A message that a
        guard handled (bank change, auto-reply, price) answers nothing."""
        items = {i["id"]: i for i in self._items(matched)}
        applied: set[str] = set()
        applied_doc: dict[str, str] = {}  # quote item -> the reply doc stored this wake
        for ev in self.ledger.events(ctx.job_id):
            p = ev.payload
            if ev.kind is not EventKind.observation or not p.get("item_answers"):
                continue
            sig = p.get("signals") or {}
            if sig.get("bank_change") or sig.get("auto_reply") or sig.get("price_change"):
                continue
            since = self._frozen_since(p["from_party"])
            if since is not None and (datetime.fromisoformat(p["sent_at"]), p["message_id"]) > since:
                score = deterministic("fraud_guard")  # R42: nothing after a freeze is applied
                self._escalate(
                    ctx,
                    Escalation(
                        about=p["from_party"],
                        question=f"{p['from_party']} is frozen after a bank-change request, so message "
                        f"{p['message_id']} was not applied. Verify the sender before acting on it.",
                        options=["keep frozen", "lift freeze after verified call-back"],
                        evidence=[EvidenceRef(kind="message", id=p["message_id"])],
                        confidence=score.value,
                        reason=f"fraud_guard:frozen_sender:{p['message_id']}",
                    ),
                    score=score,
                )
                continue
            for a in p["item_answers"]:
                item = items.get(a["item_id"])
                if item is None and a.get("unmapped") and not a["ok"]:  # R70
                    score = deterministic("item_unverified")
                    self._escalate(
                        ctx,
                        Escalation(
                            about=a["item_id"],
                            question=f"{p['from_party']} replied ({p['message_id']}) with an "
                            f"answer the model tied to {a['item_id']}, which is not one of their "
                            f"open items ({a['reason']}). Check it by hand?",
                            options=["accept by hand", "ask again"],
                            evidence=[EvidenceRef(kind="message", id=p["message_id"])],
                            confidence=score.value,
                            reason=f"item_unverified:{p['message_id']}",
                        ),
                        score=score,
                    )
                    continue
                if item is not None and a.get("quote_reply"):  # R75b
                    if not self._apply_quote_answer(ctx, item, a, p, applied_doc):
                        continue
                elif item is None or item["status"] == "confirmed" or a["item_id"] in applied:
                    continue
                reopened = _reopened_at(item)  # R69: an answer from before a reopen is stale
                if reopened is not None and datetime.fromisoformat(p["sent_at"]) <= reopened:
                    continue
                mid = p["message_id"]
                if not a["ok"]:
                    score = deterministic("item_unverified")
                    self._escalate(
                        ctx,
                        Escalation(
                            about=item["id"],
                            question=f"{p['from_party']} replied ({mid}) about {item['id']}, but "
                            f"the answer could not be verified ({a['reason']}). Check it by hand?",
                            options=["accept by hand", "ask again"],
                            evidence=[
                                EvidenceRef(kind="message", id=mid),
                                EvidenceRef(kind="record", id=item["id"]),
                            ],
                            confidence=score.value,
                            reason=f"item_unverified:{mid}",
                        ),
                        score=score,
                    )
                    continue
                applied.add(item["id"])
                self._submit(
                    ctx,
                    Action(
                        type="update_record",
                        step_id=f"apply-item-{item['id']}",
                        target={"entity": "item", "id": item["id"]},
                        args={
                            "patch": {
                                "status": "confirmed",
                                "answer": applied_doc.get(item["id"], a["value"]) if a.get("quote_reply") else a["value"],  # a filed quote: the effect's doc id
                                "answer_quote": a["quote"],
                            }
                        },
                        evidence=[EvidenceRef(kind="message", id=mid, quote=a["quote"])],
                        confidence=1.0,
                        rationale="a verified reply answers the item",
                    ),
                )

    def _item_holders(
        self, job_id: str, matched: list[str], since_reopen: bool = False
    ) -> list[tuple[str, str, str, list[datetime], datetime | None]]:
        """``_open_holders`` for items: (item, holder, holder, our chase times to the holder
        about it, when the holder last answered it) for every open matched item. A reply that
        gave no answer ("to follow") is not hearing from the holder. ``since_reopen`` (silence and
        cadence) shows no chases for a reopened item not yet chased since; others keep the full
        list, which also numbers requests."""
        msgs = self.world.store.query("message")
        store = self.world.store
        heard: dict[tuple[str, str], datetime] = {}
        for ev in self.ledger.events(job_id):
            if ev.kind is not EventKind.observation:
                continue
            at = datetime.fromisoformat(ev.payload["sent_at"])
            for a in ev.payload.get("item_answers") or []:
                key = (ev.payload["from_party"], a["item_id"])
                heard[key] = max(heard.get(key, at), at)
        out = []
        for item in self._items(matched):
            if item["status"] != "open":
                continue
            iid, holder = item["id"], item["holder"]
            about = {iid}
            po = store.get("po", item["ref"]) if item["kind"] == "po_ack" else None
            if po is not None and store.get("package", po["equipment_id"]) is not None:
                about.add(po["equipment_id"])  # R72c: the order email is request 1 of its ack
            chases = [
                datetime.fromisoformat(m["sent_at"])
                for m in msgs
                if m["from_party"] == AGENT_ID
                and m["to_party"] == holder
                and about & set(m.get("about") or [])
            ]
            # R69: an answer from before a reopen is stale. Old chases still count: they keep the
            # request numbers (and so the idempotency keys) of new chases unique.
            reopened = _reopened_at(item)
            last_in = heard.get((holder, iid))
            if reopened is not None and last_in is not None and last_in <= reopened:
                last_in = None
            if since_reopen and reopened is not None and not any(c > reopened for c in chases):
                chases = []  # nothing sent since the reopen: no silence, a chase is due (the gate may still cap it)
            out.append((iid, holder, holder, chases, last_in))
        return out

    def _silence_items(self, ctx: _Wake, matched: list[str]) -> None:
        """Escalate (once per cycle) every open item whose holder stayed silent past its due."""
        holders = self._item_holders(ctx.job_id, matched, since_reopen=True)
        for iid, holder, cycle, due in self._silent_items(holders, vendor_reason="item_silent"):
            if due > ctx.now:
                continue
            score = deterministic("item_silent")
            self._escalate(
                ctx,
                Escalation(
                    about=iid,
                    question=f"{holder} has not answered our two requests about {iid} (the last "
                    "one 2 business days ago); call them, ask someone else, or accept the delay?",
                    options=["call", "ask someone else", "accept the delay"],
                    evidence=[EvidenceRef(kind="record", id=iid)],
                    confidence=score.value,
                    reason=cycle,
                ),
                score=score,
            )

    def _settle_items(self, ctx: _Wake, matched: list[str]) -> None:
        """An open item a human has been asked about is ``escalated`` (engine apply), so the
        job stops chasing it. Derived from the escalations, so a crash cannot lose it."""
        raised = {e.about for e in self.state(ctx.job_id).escalations}
        for item in self._items(matched):
            if item["status"] != "open" or item["id"] not in raised:
                continue
            self._submit(
                ctx,
                Action(
                    type="update_record",
                    step_id=f"apply-item-{item['id']}-escalated",
                    target={"entity": "item", "id": item["id"]},
                    args={"patch": {"status": "escalated"}},
                    evidence=[EvidenceRef(kind="record", id=item["id"])],
                    confidence=1.0,
                    rationale="a human was asked about this item; stop chasing it",
                ),
            )

    def _chase_items(self, ctx: _Wake, matched: list[str]) -> None:
        """Send the next templated chase of every open item that is due one. Cadence and cap
        come from the active rate_limit rules (as R56); the gate checks them again."""
        spacing, cap = self._cadence()
        spacing = spacing or DEFAULT_SPACING  # no rule in force: still follow up (as the late path does)
        intents = self.state(ctx.job_id).intents
        busy = _OPEN | {"failed", "rejected"}  # one request in flight (or refused) per item
        items = {i["id"]: i for i in self._items(matched)}
        sent = {h[0]: len(h[3]) for h in self._item_holders(ctx.job_id, matched)}  # numbering: all chases
        # cadence, cap and "heard since" look at this cycle only: chases after the last reopen
        for iid, holder, _, chases, last_in in sorted(self._item_holders(ctx.job_id, matched, since_reopen=True)):
            if any(
                r.status in busy and iid in (r.action.args.get("about") or [])
                for r in intents.values()
                if r.action.type == "send_email"
            ):
                continue
            if chases:
                if cap is not None and len(chases) >= cap:
                    continue
                if last_in is not None and last_in > max(chases):
                    continue
                if self._chase_due(max(chases), spacing) > ctx.now:
                    continue
            try:
                party = self.world.contacts_get(holder).model_dump()
            except UnknownParty:
                continue
            action = self._rekey_stale(ctx.job_id, chase_action(items[iid], party, sent[iid] + 1))
            self._submit(ctx, action)

    def _report_items(self, ctx: _Wake, spec: JobSpec, matched: list[str]) -> None:
        """The claim-checked report, once nothing is open (``report_only``: at once). Each
        line cites its item record; a line that names anything the record lacks is dropped."""
        items = self._items(matched)
        if spec.primitive != "report_only" and (
            any(i["status"] == "open" for i in items)
            or any(r.status in _OPEN for r in self.state(ctx.job_id).intents.values())
        ):
            return
        lines = []
        for i in items:
            text = f"{i['id']} ({i['kind']} {i['ref']}, holder {i['holder']}): {i['status']}"
            if i.get("answer"):
                text += f", answer {i['answer']}"
            lines.append(
                {"text": text, "evidence": [{"kind": "record", "id": i["id"]}], "confidence": 1.0}
            )
        entity_ids = {
            r["id"]
            for entity in ("submittal", "party", "equipment", "po", "item")
            for r in self.world.records_query(entity)
        }
        resolver = EvidenceResolver(self.world, self.ledger, ctx.job_id, set())
        checked = check_report(
            Report.model_validate({"lines": lines}), resolver, [], entity_ids,
            self._withheld(ctx.job_id),
        )
        self._append(
            ctx,
            EventKind.report,
            {
                "report": checked.report.model_dump(mode="json"),
                "claims_dropped": [d.model_dump() for d in checked.dropped],
            },
        )

    # ---- the general agent for jobs nothing else fits (R78) --------------------------------
    #
    # ``_compile`` hands a job here when the compiler says no playbook or composed plan fits
    # (``engine_note {general}``). Each wake: the usual recovery and inbound path, then up to
    # MAX_TOOL_ROUNDS read rounds (Tier-0 tools run by code, logged as ``specialist_call
    # general_tools``) and one decision, logged as a normal ``decision`` event, so fold, waits,
    # crash replay and explain work unchanged. Actions go through ``_submit_proposed`` (guard,
    # confidence, gate, outbox); a send repeating an earlier subject to the same party is
    # blocked as ``duplicate_send`` whatever its step id. ``give_up`` escalates ``cannot_do``.

    def _is_general_job(self, job_id: str) -> bool:
        return any(
            e.kind is EventKind.engine_note and "general" in e.payload for e in self.ledger.events(job_id)
        )

    def _general_ids(self) -> set[str]:
        """Every record id a general report line may name (grounding, R39)."""
        store = self.world.store
        return {str(r["id"]) for e in ("po", "item", "package", "spec", "doc", "policy") for r in store.query(e)}

    def _general_computations(self, job_id: str) -> dict[str, str]:
        """R80: the computations the general agent's read tools showed it (``cpm-schedule``,
        ``compare_bids:PKG-X``), id -> the tool result text, so citing one resolves (R39)."""
        out = {}
        for e in self.ledger.events(job_id):
            if e.kind is EventKind.specialist_call and e.payload.get("name") == "general_tools":
                for call in e.payload.get("calls", []):
                    head = call["result"].split("\n", 1)[0]
                    if head.startswith("computation "):
                        out[head.split()[1].rstrip(":")] = call["result"]
        return out

    def _run_general(self, ctx: _Wake) -> None:
        job = ctx.job_id
        ctx.events = None
        self.outbox.reconcile(job, ctx.now)
        self._close_out_stale(ctx)
        self._resubmit_open_intents(ctx)
        self._retry_outage_failures(ctx)
        self._resubmit_latest_decision(ctx)
        new_facts = self._observe_inbound(ctx)
        self._apply_facts(ctx)  # the fraud, away and price guards read every observation
        self._cascade_fat(ctx)
        self._observe_meetings(ctx)
        self._chase_reopened(ctx)
        withheld = self._withheld(job)
        risk_cache: list = []

        def risk_lines() -> list[str]:
            if not risk_cache:
                risk_cache.append(self._risk(ctx))
            return _risk_lines(risk_cache[0])

        via: list[dict] = []  # how the latest specialist read ran (transport, tool, hashes), for the log

        def specialist(tool: str, pkg_id: str) -> tuple[str, dict]:
            try:
                rule, out, call = self._read_specialist(tool, pkg_id)
            except _SpecialistProblem as exc:
                via.append({"reason": exc.reason})
                raise ValueError(f"{exc.reason}: {exc.question}") from exc
            via.append(call)
            return rule, out

        env = ToolEnv(world=self.world, withheld=withheld, risk_lines=risk_lines, specialist=specialist,
                      day0=self.day0)
        known = sorted(
            str(r["id"]) for e in ("submittal", "po", "item", "equipment", "package") for r in self.world.store.query(e)
        )
        facts = _fact_lines(self.world, new_facts, withheld)
        results: list[tuple[ToolCall, str]] = []
        system = load_prompt("general")
        turn: GeneralTurn | None = None
        for round_no in range(MAX_TOOL_ROUNDS + 1):
            state = self.state(job)
            card = build_general_card(state, self.world, facts, _comms_lines(self.world, known), results, round_no)
            try:
                turn, record = self.gateway_planner.complete_json(
                    "planner", [{"role": "system", "content": system}, {"role": "user", "content": card}], GeneralTurn
                )
            except LLMOutputInvalid:
                self._escalate(
                    ctx,
                    Escalation(
                        about="planner",
                        question="The general agent's model returned invalid output; please review",
                        options=["retry", "take over"],
                        confidence=deterministic("llm_output_invalid").value,
                        reason="llm_output_invalid",
                    ),
                    dedupe=False,
                    score=deterministic("llm_output_invalid"),
                )
                self._mark_wake_error(ctx, "llm_output_invalid")
                return
            if turn.plan and (state.plan is None or turn.plan != state.plan.steps):
                kind = EventKind.plan_proposed if state.plan is None else EventKind.plan_diff
                self._append(ctx, kind, {"plan": Plan(steps=turn.plan).model_dump(mode="json"),
                                         "diff": turn.thought, "general": True})
            calls = turn.tool_calls[:MAX_CALLS_PER_ROUND]
            if not calls or round_no == MAX_TOOL_ROUNDS:
                break
            ran = []
            for call in calls:
                via.clear()
                text = run_tool(env, call)
                results.append((call, text))
                ran.append({"tool": call.tool, "args": call.args, "result": text,
                            "result_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                            **({"via": via[-1]} if via else {})})
            self._append(ctx, EventKind.specialist_call, {
                "name": "general_tools", "round": round_no + 1, "thought": turn.thought,
                "calls": ran, "llm": [asdict(record)],
            })
        assert turn is not None
        if turn.give_up:
            self._general_give_up(ctx, turn.give_up, record)
            return
        if (not turn.actions and not turn.done and turn.escalations
                and all(_MISSING_REASON.match(re.sub(r"[-\s]", "_", x.reason.lower())) for x in turn.escalations)):
            # R87 T2: "missing-x" escalations alone are a give_up in all but name
            self._general_give_up(ctx, " ".join(x.question for x in turn.escalations), record)
            return
        if turn.done and not turn.actions:
            unfound, queries = _unfound_goal_words(self.state(job).goal, results, turn.report)
            if unfound:  # R87 T3: a report on a nearby topic is not an answer
                self._general_give_up(
                    ctx, f"Nothing on file mentions: {', '.join(unfound)}. Searched for: {', '.join(queries)}.", record
                )
                return
        actions = turn.actions
        if actions and is_question_goal(self.state(job).goal):
            # A5: a question is answered read-only; what the model proposed is logged, not run
            self._append(ctx, EventKind.engine_note, {"question_actions_dropped": [
                {"type": a.type, "step_id": a.step_id} for a in actions]})
            actions = []
        decision = Decision(actions=actions, waits=turn.waits, escalations=turn.escalations,
                            plan_diff=None, done=turn.done, report=turn.report)
        self._append(ctx, EventKind.decision, {
            "decision": decision.model_dump(mode="json"),
            "llm": [asdict(record)],
            "general": True,
            "thought": turn.thought,
            "card_sha256": hashlib.sha256(card.encode("utf-8")).hexdigest(),
            "cited_sha256": cited_content_sha256(
                self.world.store,
                [*(e for a in decision.actions for e in a.evidence),
                 *(e for x in decision.escalations for e in x.evidence)],
            ),
        })
        for esc in decision.escalations:
            esc = self._normalize_about(esc)
            was = esc.reason
            if (esc := self._gate_silence(ctx, esc)) is not None:
                self._escalate(ctx, esc, model_reason=was if esc.reason != was else None)
        for action in decision.actions:
            if self._duplicate_send(job, action):
                self._block(ctx, action, "duplicate_send")
                continue
            self._submit_proposed(ctx, action)
        state = self.state(job)
        pending = self._pending_send(job, state)
        if not decision.done and not pending and not (decision.actions or decision.waits or decision.escalations):
            self._stalled(ctx)
        if decision.done and not pending:
            risk = self._risk(ctx)
            gids, gcomps = self._general_ids(), self._general_computations(job)
            checked = self._with_engine_lines(ctx, state, risk, self._claim_check(
                job, decision.report or Report(), risk, gids, gcomps), gids, gcomps)
            self._append(ctx, EventKind.report, {
                "report": checked.report.model_dump(mode="json"),
                "claims_dropped": [d.model_dump() for d in checked.dropped],
            })

    def _general_give_up(self, ctx: _Wake, why: str, record) -> None:
        score = deterministic("cannot_do")
        self._escalate(
            ctx,
            Escalation(
                about="job_scope",
                question=f"Keystone cannot finish this job: {' '.join(why.split())} "
                "Give it the missing data or access, rephrase the job, or handle it by hand?",
                options=["add the missing data", "rephrase the job", "handle it by hand"],
                confidence=score.value,
                reason="cannot_do",
            ),
            score=score,
        )
        self._append(ctx, EventKind.engine_note, {"general_gave_up": {"why": why, "llm": [asdict(record)]}})

    def _duplicate_send(self, job_id: str, action: Action) -> bool:
        """R78: an email to a party this job already emailed (or has in flight) with the same
        subject, under any step id. The idempotency key includes the step id, so a model that
        renames the step would otherwise send it twice."""
        if action.type != "send_email":
            return False
        subject = " ".join(str(action.args.get("subject", "")).split()).casefold()
        party = action.target.get("party_id")
        key = self._key(job_id, action)
        events = self.ledger.events(job_id)
        closed = self._closed(job_id, events)
        last_error = {e.payload["key"]: e.payload["error"] for e in events if e.kind is EventKind.effect_failed}

        def live(i) -> bool:  # an outage-failed send is still retried (``_retry_outage_failures``)
            return i.status not in ("rejected", "stale", "failed") or (
                i.status == "failed" and last_error.get(i.key) in RETRYABLE_ERRORS and i.key not in closed)

        return any(
            i.key != key
            and i.action.type == "send_email"
            and i.action.target.get("party_id") == party
            and " ".join(str(i.action.args.get("subject", "")).split()).casefold() == subject
            and live(i)
            for i in self.state(job_id).intents.values()
        )

    # ---- composed plans for unseen jobs (R72d) ----------------------------------------------
    #
    # A compile result with ``playbook: compose`` is a list of whitelisted steps. Code validated
    # it (``validate_composition``); a human approves it ONCE as a Tier-2 ``approve_plan`` intent
    # (executes nothing, so the gate, outbox, approval ids, freshness, invariants and the MCP
    # approve tool all apply unchanged). Then the steps run in order, each one ``specialist_call``
    # under ``CAS-<plan seq>``, every send Tier 2 through ``_submit``. On ``done`` the plan is
    # saved as a learned playbook; a goal a learned playbook matches by rule skips the approval.

    def _run_compose(self, ctx: _Wake, spec: JobSpec, matched: list[str]) -> None:
        job, store = ctx.job_id, self.world.store
        ctx.events = None
        self.outbox.reconcile(job, ctx.now)
        self._close_out_stale(ctx)
        self._resubmit_open_intents(ctx)
        self._retry_outage_failures(ctx)
        plan = next(
            e for e in self._events(ctx) if e.kind is EventKind.plan_proposed and "jobspec" in e.payload
        )
        if plan.payload.get("routed_by") == "model" and not self._plan_approved(ctx, spec, plan.seq):
            return  # nothing runs before a human approves the plan
        self._observe_inbound(ctx)
        self._apply_facts(ctx)
        self._cascade_fat(ctx)
        self._observe_meetings(ctx)
        self._chase_reopened(ctx)
        self._apply_item_answers(ctx, matched)
        cid, parent = f"CAS-{plan.seq}", plan.seq
        for n, step in enumerate(spec.steps or []):
            name = step.specialist
            if name == "report":
                self._compose_report(ctx, spec, plan)
                return
            if name in ("chase", "collect_doc"):
                ids = step_item_ids(step, store)
                parent = self._conduct_step(
                    ctx, cid, name, str(n), "Tier 2: templated chases through the gate", {"items": ids}, parent
                )
                self._silence_items(ctx, ids)
                self._settle_items(ctx, ids)
                self._chase_items(ctx, ids)
                if any(i["status"] == "open" for i in self._items(ids)) or any(
                    r.status in _OPEN for r in self.state(job).intents.values()
                ):
                    return  # the next step waits for this one
            else:
                logged = next((e.seq for e in self._events(ctx) if e.kind is EventKind.specialist_call
                               and e.payload.get("cascade_id") == cid and e.payload["name"] == name
                               and e.payload.get("key") == str(n)), None)
                if logged is not None:  # ran on an earlier wake: never ask the specialist twice
                    parent = logged
                    continue
                try:
                    rule, out, call = self._read_specialist(name, step.slots["package"])
                except _SpecialistProblem as p:
                    self._specialist_escalation(ctx, step.slots["package"], p, plan=True)
                    return  # the plan waits; a later wake asks again
                parent = self._conduct_step(ctx, cid, name, str(n), rule, out, parent, call=call)

    def _plan_approved(self, ctx: _Wake, spec: JobSpec, plan_seq: int) -> bool:
        """Ask for (once) and read back the human's approval of the plan; a rejection ends the job."""
        job = ctx.job_id
        action = self._rekey_stale(job, Action(
            type="approve_plan", step_id="plan-approval", target={"job_id": job},
            args={"plan_seq": plan_seq, "steps": [s.model_dump() for s in spec.steps or []]},
            evidence=[EvidenceRef(kind="record", id=r) for r in plan_records(spec, self.world.store)],
            confidence=1.0, rationale="a composed plan runs only after a human approves it",
        ))
        key = self._key(job, action)
        rec = self.state(job).intents.get(key)
        if rec is not None and rec.status == "rejected":
            note = next(
                (e.payload.get("note", "") for e in self.ledger.events(job)
                 if e.kind is EventKind.approval_denied and e.payload.get("approval_id") == rec.approval_id), "",
            )
            score = deterministic("plan_rejected")
            self._escalate(
                ctx,
                Escalation(
                    about="job_scope",
                    question=f"The PM rejected the composed plan ({note or 'no note'}). Nothing was run. "
                    "Rephrase the job, or take it over?",
                    options=["rephrase the job", "take over"], confidence=score.value, reason="plan_rejected",
                ),
                score=score,
            )
            return False
        if rec is None or rec.status not in _SETTLED:
            if not any(
                e.kind is EventKind.plan_approval_requested and e.payload["key"] == key
                for e in self._events(ctx)
            ):
                text, steps = plan_text(job, spec, self.world.store, "composed by the model, validated by code")
                self._append(ctx, EventKind.plan_approval_requested,
                             {"key": key, "plan_seq": plan_seq, "plan": text, "steps": steps})
            self._submit(ctx, action)
            rec = self.state(job).intents.get(key)
        return rec is not None and rec.status in _SETTLED

    def _compose_report(self, ctx: _Wake, spec: JobSpec, plan: LedgerEvent) -> None:
        """The last step: save the plan if it was just approved, then the claim-checked report."""
        job = ctx.job_id
        # only items some chase / collect_doc step works on can be waited for (a report selector may match others)
        items = [i["id"] for s in spec.steps or [] if s.specialist in ("chase", "collect_doc")
                 for i in self._items(step_item_ids(s, self.world.store))]
        if any(i["status"] == "open" for i in self._items(items)):
            return
        if plan.payload.get("routed_by") == "model":
            self._learn(ctx, spec)
        entity_ids = {
            r["id"] for entity in ("submittal", "party", "equipment", "po", "item", "package", "spec", "doc")
            for r in self.world.records_query(entity)
        }
        # the report's package facts are the steps' own outputs (logged, else read through the interface)
        cid, outs = f"CAS-{plan.seq}", {}
        for n, step in enumerate(spec.steps or []):
            if step.specialist in ("find_vendors", "compare_bids", "spec_check"):
                pkg = step.slots["package"]
                logged = next((e.payload["output"] for e in self._events(ctx)
                               if e.kind is EventKind.specialist_call and e.payload.get("cascade_id") == cid
                               and e.payload["name"] == step.specialist and e.payload.get("key") == str(n)), None)
                try:
                    outs.setdefault(pkg, {})[step.specialist] = (
                        logged or self._read_specialist(step.specialist, pkg)[1])
                except _SpecialistProblem as p:
                    self._specialist_escalation(ctx, pkg, p, plan=True)
                    return  # no report on an unchecked fact; a later wake asks again
        resolver = EvidenceResolver(self.world, self.ledger, job, set())
        checked = check_report(
            Report.model_validate({"lines": report_lines(spec, self.world.store, outs)}), resolver, [],
            entity_ids, self._withheld(job),
        )
        self._append(ctx, EventKind.report, {
            "report": checked.report.model_dump(mode="json"),
            "claims_dropped": [d.model_dump() for d in checked.dropped],
        })

    def _plan_approver(self, ctx: _Wake) -> str | None:
        """Who approved this job's composed plan (the ``approve_plan`` intent's approval)."""
        ids = {r.approval_id for r in self.state(ctx.job_id).intents.values() if r.action.type == "approve_plan"}
        return next((e.payload.get("by") for e in self._events(ctx)
                     if e.kind is EventKind.approval_granted and e.payload.get("approval_id") in ids), None)

    def _learn(self, ctx: _Wake, spec: JobSpec) -> None:
        """Save an approved, finished composition as ``<learned_dir>/<id>.yaml`` and log it. The
        file is written before the event and both are idempotent, so a crash repeats harmlessly."""
        if any(e.kind is EventKind.playbook_learned for e in self._events(ctx)):
            return
        data = learned_playbook(
            self.state(ctx.job_id).goal,
            [(s.specialist, s.slots, step_tier(s.specialist)) for s in spec.steps or []],
            self.world.store,
        )
        if data is not None:
            data |= {"learned_from": ctx.job_id, "approved_by": self._plan_approver(ctx)}
        if data is None:
            self._append(ctx, EventKind.engine_note, {"learn_skipped": "goal has fewer than 3 content words"})
            return
        text = yaml.safe_dump(data, sort_keys=False)
        path = None
        if self.learned_dir is not None:
            self.learned_dir.mkdir(parents=True, exist_ok=True)
            path = self.learned_dir / f"{data['id']}.yaml"
            path.write_text(text, encoding="utf-8")
        self._append(ctx, EventKind.playbook_learned, {"id": data["id"], "path": str(path) if path else None, "yaml": text})

    # ---- the procurement job (R72c) -------------------------------------------------------
    #
    # A goal the procure playbook matches (``route_job`` == "procure") is conducted in code with
    # no planner call: find_vendors -> compare_bids -> spec_check (each verified bid) -> reconcile
    # -> place_order (a templated Tier-2 PO email through ``_submit``) -> watch_delivery (a
    # po_ack item the chase runner chases). Each step is one ``specialist_call`` (tree rooted at
    # the plan, ``explain CAS-<plan seq>``), logged once, so a crash is repaired by waking.
    # Reconcile is logged once and read back, so a later date cannot change an old decision.

    def _is_procure_job(self, job_id: str) -> bool:
        state = self.state(job_id)
        if state.scope_overridden:
            return False
        if self._procure_plan(job_id) is not None:  # decided once: a router change must not move a live job
            return True
        return route_job(state.goal, self.world.store, self.playbooks()).route == "procure"

    def _procure_plan(self, job_id: str) -> tuple[int, str] | None:
        """``(plan seq, package id)`` of a procurement job once it has a plan."""
        for ev in self.ledger.events(job_id):
            if ev.kind is EventKind.plan_proposed and "procure" in ev.payload:
                return ev.seq, ev.payload["procure"]["package"]
        return None

    def _goal_values(self, job_id: str) -> dict:
        """The plan's stored ``goal_constraints`` (``{}`` when the goal named none)."""
        return next((e.payload["goal_constraints"] for e in self.ledger.events(job_id)
                     if e.kind is EventKind.plan_proposed and "goal_constraints" in e.payload), {})

    def _procure_spec(self, job_id: str, pkg_id: str) -> dict:
        """The package's spec with the goal's budget / need-by merged in (A2: the job wins).
        Read from the stored ``goal_constraints`` of the plan, never re-parsed; the world's
        spec record is not touched."""
        spec = dict(self.world.store.get("spec", self.world.store.get("package", pkg_id)["spec_id"]))
        gc = self._goal_values(job_id)
        got = {k: gc[k] for k in ("budget", "need_by") if gc.get(k) is not None}
        delivery = {"_need_by_delivery": True} if gc.get("need_by_delivery") and "need_by" in got else {}
        return {**spec, **got, **delivery, **({"_from_goal": sorted(got)} if got else {})}  # marks whose value it is

    def _procure_po_items(self, job_id: str) -> list[str]:
        """The ack items of the package's PO (none until the order was sent)."""
        plan = self._procure_plan(job_id)
        if plan is None:
            return []
        return [f"IT-{p['id']}" for p in self.world.store.query("po") if p["equipment_id"] == plan[1]]

    def _quote_items(self, job_id: str) -> list[str]:
        """The tracked quote requests (RFQs) of the job's package (R75b)."""
        plan = self._procure_plan(job_id)
        if plan is None:
            return []
        return sorted(i["id"] for i in self.world.store.query("item", kind="quote", ref=plan[1]))

    def _freight_items(self, job_id: str) -> list[str]:
        """The carrier's pickup-date item of each PO of the package (R77b), once opened."""
        return [i for i in (f"IT-FRT-{p[3:]}" for p in self._procure_po_items(job_id))
                if self.world.store.get("item", i) is not None]

    def _procure_items(self, job_id: str) -> list[str]:
        """Every item the procurement job tracks: its quote requests, its PO's ack, then the
        carrier's pickup date."""
        return self._quote_items(job_id) + self._procure_po_items(job_id) + self._freight_items(job_id)

    def _conduct_step(
        self, ctx: _Wake, cid: str, name: str, key: str, rule: str, output: dict, parent: int,
        detail: str = "", call: dict | None = None,
    ) -> int:
        """Log one conductor step as a ``specialist_call`` once per (name, key); its seq.
        ``call``: transport, tool and hashes of a specialist the step used (R77a)."""
        for e in self._events(ctx):
            p = e.payload
            if (
                e.kind is EventKind.specialist_call and p.get("cascade_id") == cid
                and p["name"] == name and p.get("key") == key
            ):
                return e.seq
        blob = json.dumps(output, sort_keys=True, separators=(",", ":"), default=str)
        return self._append(
            ctx, EventKind.specialist_call,
            {"name": name, "cascade_id": cid, "key": key, "rule": rule, "output": output,
             "output_sha256": hashlib.sha256(blob.encode("utf-8")).hexdigest(),
             "verdict": "ok", "detail": detail, **(call or {})},
            parent,
        )

    def _use(self, step: str, args: dict) -> tuple[dict, dict]:
        """Call the specialist for conductor ``step`` through the interface: ``(output, call
        fields to log)``. The tool is chosen by what the server declares; none fits or the call
        fails -> ``specialist_unavailable:<step>`` (no silent fallback). The caller must verify
        the output before it relies on it (``_verify``)."""
        sp = self.specialists
        try:
            if self._declared is None:
                self._declared = sp.tools()
            tool = select_tool(step, self._declared)
            if tool is None:
                raise SpecialistError(f"no declared tool fits step {step}")
            output = sp.call(tool, args)
        except SpecialistError as exc:
            self._declared = None
            raise _SpecialistProblem(f"specialist_unavailable:{step}", f"The {step} specialist "
                                     f"({sp.transport}) could not answer: {exc}. Keystone does not fall back "
                                     "silently.", step) from exc
        try:  # R77 review: an answer of the wrong shape is a lie, not a crash
            TOOLS[step].__annotations__["return"].model_validate(output)
        except (ValidationError, TypeError, KeyError, AttributeError) as exc:
            raise _SpecialistProblem("disagreement:specialist_output", f"The {step} specialist's answer is "
                                     f"not the shape its tool declares ({type(exc).__name__}).", step) from exc
        sha = lambda o: hashlib.sha256(json.dumps(o, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
        return output, {"transport": sp.transport, "tool": tool, "input_sha256": sha(args),
                        "tool_output_sha256": sha(output)}

    @staticmethod
    def _verify(step: str, problem: str | None) -> None:
        if problem:
            raise _SpecialistProblem("disagreement:specialist_output",
                                     f"The {step} specialist's answer failed Keystone's own check: {problem}.",
                                     step)

    def _find_vendors(self, equipment_class: str) -> tuple[list[str], dict]:
        parties = self.world.store.query("party")
        out, call = self._use("find_vendors", {"parties": parties, "equipment_class": equipment_class})
        want = sorted(p["id"] for p in parties if equipment_class in p.get("capabilities", []))
        self._verify("find_vendors", None if out["vendors"] == want else f"{out['vendors']} is not {want}")
        return out["vendors"], call

    def _bids(self, pkg_id: str) -> tuple[list[BidRow], dict]:
        store = self.world.store
        docs = store.query("doc", package=pkg_id, kind="quote")
        pkg = store.get("package", pkg_id)
        cur = spec_currency(store.get("spec", pkg["spec_id"]), pkg)
        out, call = self._use("compare_bids", {"package": pkg_id, "docs": docs, "currency": cur})
        rows = [BidRow.model_validate(b) for b in out["bids"]]
        self._verify("compare_bids", verify_bids(docs, rows, cur))
        return rows, call

    def _read_specialist(self, name: str, pkg_id: str) -> tuple[str, dict, dict]:
        """``(rule, output, call)`` of one read-only package step (find_vendors, compare_bids,
        spec_check) through the specialists interface, each answer checked as the conductor
        checks it. The output is exactly ``compose.read_step``'s, so a card or plan step reads the
        same whichever way it ran. Raises ``_SpecialistProblem``."""
        store = self.world.store
        pkg = store.get("package", pkg_id)
        if name == "find_vendors":
            vendors, call = self._find_vendors(pkg["equipment_class"])
            return "vendors whose capabilities list the equipment class", {"package": pkg_id, "vendors": vendors}, call
        rows, call = self._bids(pkg_id)
        if name == "compare_bids":
            return "quotes parsed and verified, ranked by computed total", {
                "package": pkg_id, "bids": [r.model_dump(exclude={"citations"}) for r in rows]}, call
        spec = store.get("spec", pkg["spec_id"])
        _, local = checked_bids(store, rows, spec)
        checks: dict[str, list[dict]] = {}
        calls: list[dict] = []
        for doc_id in local:
            out, one = self._use("spec_check", {"doc": store.get("doc", doc_id), "spec": spec})
            calls.append(one)
            cs = [Check.model_validate(c) for c in out["checks"]]
            self._verify("spec_check", None if cs == local[doc_id] and out["doc_id"] == doc_id
                         else f"{doc_id}: the verdicts do not follow from the quote's own lines")
            checks[doc_id] = [c.model_dump() for c in cs]
        # one call per verified quote (none when no quote verified): log them all, not the last
        both = lambda k: hashlib.sha256("".join(c[k] for c in calls).encode()).hexdigest()
        call = {"transport": self.specialists.transport, "tool": "spec_check", "per_doc": calls,
                "input_sha256": both("input_sha256"), "tool_output_sha256": both("tool_output_sha256")}
        return "pass/fail/unknown per requirement; unknown is no pass", {"package": pkg_id, "checks": checks}, call

    def _verified_values(self, ctx: _Wake) -> str:
        """Dollar totals this job's ``compare_bids`` logged: computed from quote lines that
        ``parse_quote`` verified verbatim. Only these (not the raw quote text) vouch for an
        amount in a Tier-2 email."""
        return " ".join(
            money_text(b["computed_total"], b.get("currency") or "USD")
            for e in self._events(ctx)
            if e.kind is EventKind.specialist_call and e.payload.get("name") == "compare_bids"
            for b in e.payload["output"]["bids"]
            if b["computed_total"] is not None and not b["flags"]
        )

    def _run_procure(self, ctx: _Wake) -> None:
        job, store = ctx.job_id, self.world.store
        ctx.events = None
        self.outbox.reconcile(job, ctx.now)
        self._close_out_stale(ctx)
        self._resubmit_open_intents(ctx)
        self._retry_outage_failures(ctx)
        plan = self._procure_plan(job)
        if plan is None:
            pkg = resolve_package(self.state(job).goal, store)
            if pkg is None:
                score = deterministic("procure_ambiguous")
                self._escalate(
                    ctx,
                    Escalation(
                        about="job_scope",
                        question="Keystone could not tell which single package this job orders "
                        f"(packages on file: {', '.join(p['id'] for p in store.query('package')) or 'none'}). "
                        "Name the package id, or handle it by hand?",
                        options=["name the package", "handle it by hand"],
                        confidence=score.value,
                        reason="procure_ambiguous",
                    ),
                    score=score,
                )
                return
            gc = goal_constraints(self.state(job).goal)  # A2: parsed once, kept in the plan
            if isinstance(gc, GoalUnclear):
                self._goal_unclear(ctx, pkg, gc)
                return
            steps = [
                PlanStep(id=s.specialist, description=f"{s.specialist} on {s.on}", status="todo")
                for s in default_playbooks()["procure_package"].steps
            ]
            seq = self._append(
                ctx, EventKind.plan_proposed,
                {"plan": Plan(steps=steps).model_dump(mode="json"), "procure": {"package": pkg},
                 **({"goal_constraints": gc.model_dump()} if gc.quotes else {}),
                 "playbook": "procure_package", "routed_by": "rule"},
            )
            plan = (seq, pkg)
        plan_seq, pkg_id = plan
        self._observe_inbound(ctx)
        self._apply_facts(ctx)
        self._cascade_fat(ctx)
        self._observe_meetings(ctx)  # R99: the FAT cascade may have booked a witness meeting
        self._chase_reopened(ctx)
        self._apply_item_answers(ctx, self._procure_items(job))
        try:
            self._conduct_all(ctx, plan_seq, pkg_id)
        except _SpecialistProblem as p:
            self._specialist_escalation(ctx, pkg_id, p)

    def _goal_unclear(self, ctx: _Wake, pkg_id: str, gc: GoalUnclear) -> None:
        """A2: the goal's budget / need-by cannot be read with certainty. Nothing is sent or
        ordered; the job is refused (blocked on a human) like ``procure_ambiguous``."""
        spec = self.world.store.get("spec", self.world.store.get("package", pkg_id)["spec_id"])
        label = {"budget": "budget", "need_by": "need-by date"}
        value = {"budget": f"budget ${spec['budget']:,.2f}", "need_by": f"need-by {spec['need_by']}"}
        score = deterministic("goal_constraint_unclear")
        self._escalate(ctx, Escalation(
            about="job_scope",
            question="Keystone could not read the " + " and the ".join(label[f] for f in gc.fields)
            + " in the job with certainty: " + "; ".join(f'"{q}"' for q in gc.fields.values())
            + f". Nothing was requested or ordered for {pkg_id}. For information, the package spec says "
            + " and ".join(value[f] for f in gc.fields) + ". Rephrase the job, or handle it by hand?",
            options=["rephrase the job with one budget and one need-by date", "handle it by hand"],
            confidence=score.value, reason="goal_constraint_unclear"), score=score)

    def _specialist_escalation(self, ctx: _Wake, pkg_id: str, p: _SpecialistProblem, plan: bool = False) -> None:
        """``plan``: a composed plan's read step; the plan waits and asks again next wake."""
        ordered = any(po["equipment_id"] == pkg_id for po in self.world.store.query("po"))
        tail = (" The plan waits at this step and asks the specialist again on the next wake." if plan
                else " The order had already been sent and is not undone; the rest of the job goes on without it."
                if ordered else " Nothing was ordered on it.")
        score = deterministic(p.reason)
        self._escalate(ctx, Escalation(
            about=f"{pkg_id}:{p.step}" if p.step else pkg_id,
            question=p.question + tail + " Fix the specialists, or handle it by hand?",
            options=["take over", "ignore"], evidence=[EvidenceRef(kind="record", id=pkg_id)],
            confidence=score.value, reason=p.reason), score=score)

    def _conduct_all(self, ctx: _Wake, plan_seq: int, pkg_id: str) -> None:
        job = ctx.job_id
        if not self._gather(ctx, plan_seq, pkg_id):
            self._chase_procure(ctx, pkg_id)  # silence may close the last open request
            if not self._gather(ctx, plan_seq, pkg_id):
                return
        rec, rec_seq = self._conduct(ctx, plan_seq, pkg_id)
        for f in rec.findings:
            score = deterministic(f.reason)
            self._escalate(
                ctx,
                Escalation(
                    about=f.about, question=f.question, options=["take over", "ignore"],
                    evidence=f.evidence, confidence=score.value, reason=f.reason,
                ),
                score=score,
            )
        if rec.chosen is not None:
            self._order(ctx, f"CAS-{plan_seq}", pkg_id, rec.chosen, rec_seq)
        failed = None  # R77 review: a failed cross-check after the order must not stall the job
        try:
            self._freight(ctx, plan_seq, pkg_id)
        except _SpecialistProblem as p:
            self._specialist_escalation(ctx, pkg_id, p)
            failed = p
        self._chase_procure(ctx, pkg_id)
        po_items = self._procure_po_items(job)
        if po_items:
            self._report_procure(ctx, pkg_id, po_items + self._freight_items(job), failed)

    def _chase_procure(self, ctx: _Wake, pkg_id: str) -> None:
        items = self._procure_items(ctx.job_id)
        if items:
            self._silence_items(ctx, items)
            self._settle_items(ctx, items)
            self._chase_items(ctx, items)

    def _gather(self, ctx: _Wake, plan_seq: int, pkg_id: str) -> bool:
        """R75b: True when the conductor may compare. A capable vendor with no quote on file gets
        one templated RFQ (Tier 2, ``rfq-<package>-<vendor>``); once it is sent, a tracked
        ``quote`` item (holder = the vendor) is written so the chase runner chases silence. The
        wait ends when every RFQ item is confirmed or escalated, or at ``quotes_due``. With every
        capable vendor already quoted nothing is logged or sent and this is True at once."""
        cid, store = f"CAS-{plan_seq}", self.world.store
        events = self._events(ctx)
        if any(e.kind is EventKind.specialist_call and e.payload.get("cascade_id") == cid
               and e.payload["name"] == "reconcile" for e in events):
            return True
        pkg = store.get("package", pkg_id)
        spec = self._procure_spec(ctx.job_id, pkg_id)
        vendors, call = self._find_vendors(pkg["equipment_class"])
        s1 = self._conduct_step(ctx, cid, "find_vendors", "", "vendors whose capabilities list the equipment class",
                                {"vendors": vendors}, plan_seq, call=call)
        asked = next((e for e in events if e.kind is EventKind.specialist_call and e.payload.get("cascade_id") == cid
                      and e.payload["name"] == "request_quotes"), None)
        if asked is not None:
            need, due = asked.payload["output"]["vendors"], date.fromisoformat(asked.payload["output"]["due"])
        else:
            have = {d["party_id"] for d in store.query("doc", package=pkg_id, kind="quote")}
            need = [v for v in vendors if v not in have]
            if not need:
                return True
            due, moved = rfq_due(spec, ctx.now)
            if due is None:  # R75 review: asking now cannot bring a quote back before the need-by date
                score = deterministic("no_time_for_quotes")
                self._escalate(ctx, Escalation(
                    about=pkg_id, question=f"{', '.join(need)} have no quote for {pkg_id}, but a request sent "
                    f"today ({ctx.now.date()}) cannot be answered before the need-by date {spec['need_by']}. "
                    "No request was sent. Decide by hand?", options=["take over", "ignore"],
                    evidence=[EvidenceRef(kind="record", id=spec["id"]), EvidenceRef(kind="record", id=pkg_id)],
                    confidence=score.value, reason="no_time_for_quotes"), score=score)
                return False
            rule = "Tier 2: one templated RFQ email per capable vendor with no quote"
            if moved:
                rule += f"; reply-by moved to {due} because the default {quotes_due(spec)} is too near"
            self._conduct_step(ctx, cid, "request_quotes", "", rule,
                               {"vendors": need, "due": due.isoformat()}, s1)
        unsent = False  # an RFQ that is not out yet (or not approved) means the round is not over
        for vendor in need:
            party = self.world.contacts_get(vendor).model_dump()
            action = self._rekey_stale(ctx.job_id, rfq_action(pkg, spec, party, due))
            self._submit(ctx, action)
            record = self.state(ctx.job_id).intents.get(self._key(ctx.job_id, action))
            if record is not None and record.status in _SETTLED:
                iid = quote_item_id(vendor, pkg_id)
                item = TrackedItem(
                    id=iid, kind="quote", ref=pkg_id, holder=vendor, due=due, expects="quote",
                    ask=f"Please send your quote for {pkg['title']} ({pkg_id}) with total, voltage, "
                    "rating and delivery weeks.",
                )
                self.world.records_create("item", iid, item.model_dump(mode="json"))
            elif record is None or record.status != "rejected":
                unsent = True
        items = {i["id"]: i for i in self._items(self._quote_items(ctx.job_id))}
        waiting = [quote_item_id(v, pkg_id) for v in need if quote_item_id(v, pkg_id) in items
                   and items[quote_item_id(v, pkg_id)]["status"] == "open"]
        if unsent or (waiting and ctx.now.date() < due):
            return False
        for iid in waiting:  # the deadline passed: compare with what is in hand, stop waiting on the rest
            score = deterministic("quote_overdue")
            self._escalate(
                ctx,
                Escalation(
                    about=iid, question=f"{items[iid]['holder']} has not sent a quote for {pkg_id} by "
                    f"{due}; Keystone compares the quotes in hand. Chase them by hand, or leave it?",
                    options=["chase by hand", "leave it"],
                    evidence=[EvidenceRef(kind="record", id=iid)], confidence=score.value,
                    reason="quote_overdue",
                ),
                score=score,
            )
        return True

    def _conduct(self, ctx: _Wake, plan_seq: int, pkg_id: str) -> tuple[Reconciled, int]:
        """Run (once) find_vendors, compare_bids, spec_check per verified bid and reconcile."""
        cid, store = f"CAS-{plan_seq}", self.world.store
        for e in self._events(ctx):
            if (
                e.kind is EventKind.specialist_call and e.payload.get("cascade_id") == cid
                and e.payload["name"] == "reconcile"
            ):
                return Reconciled.model_validate(e.payload["output"]), e.seq
        pkg = store.get("package", pkg_id)
        spec = self._procure_spec(ctx.job_id, pkg_id)
        step = lambda *a, **k: self._conduct_step(ctx, cid, *a, **k)
        vendors, call = self._find_vendors(pkg["equipment_class"])
        s1 = step("find_vendors", "", "vendors whose capabilities list the equipment class",
                  {"vendors": vendors}, plan_seq, call=call)
        rows, call = self._bids(pkg_id)
        s2 = step("compare_bids", "", "quotes parsed and verified, ranked by computed total",
                  {"bids": [r.model_dump(exclude={"citations"}) for r in rows]}, s1, call=call)
        parses, local = checked_bids(store, rows, spec)  # the engine's own verified reading of each quote
        last, checks = s2, {}
        for doc_id in local:
            out, call = self._use("spec_check", {"doc": store.get("doc", doc_id), "spec": spec})
            cs = [Check.model_validate(c) for c in out["checks"]]
            self._verify("spec_check", None if cs == local[doc_id] and out["doc_id"] == doc_id
                         else f"{doc_id}: the verdicts do not follow from the quote's own lines")
            checks[doc_id] = cs
            last = step("spec_check", doc_id, "pass/fail/unknown per requirement; unknown is no pass",
                        {"doc_id": doc_id, "checks": [c.model_dump() for c in cs]}, s2,
                        detail=f"{doc_id}: " + ", ".join(f"{c.requirement} {c.verdict}" for c in cs), call=call)
        out, rcall = self._use("reconcile", {
            "package": pkg_id, "docs": store.query("doc", package=pkg_id, kind="quote"), "spec": spec,
            "today": ctx.now.date().isoformat()})
        rec = Reconciled.model_validate(out)
        self._verify("reconcile", verify_choice(rec, rows, parses, checks, spec, ctx.now.date()))
        if len({q.party_id for q in parses.values()}) < 2 and any(e.kind is EventKind.specialist_call and e.payload.get("cascade_id") == cid
                                   and e.payload["name"] == "request_quotes" for e in self._events(ctx)):
            rec = Reconciled(chosen=None, findings=[Finding(  # R75b: one bid is no comparison; the PM decides
                reason="too_few_quotes", about=pkg_id, evidence=[EvidenceRef(kind="record", id=d) for d in parses]
                or [EvidenceRef(kind="record", id=spec["id"])],
                question=f"Only {len({q.party_id for q in parses.values()})} vendor(s) with a verified quote came in for {pkg_id} after the requests; "
                "at least 2 are needed to compare. No order was drafted; decide by hand.",
            )])
        seq = step("reconcile", "", "cheapest verified, flag-free, compliant, in budget and date",
                   rec.model_dump(mode="json"), last,
                   detail=f"chosen {rec.chosen}" if rec.chosen else "no order", call=rcall)
        return rec, seq

    def _order(self, ctx: _Wake, cid: str, pkg_id: str, doc_id: str, rec_seq: int) -> None:
        """Submit the Tier-2 ``issue_po`` (the PO email and record, one effect); once it settles,
        create the PO's ack item from the PO id in the effect result."""
        store, job = self.world.store, ctx.job_id
        pkg = store.get("package", pkg_id)
        spec = self._procure_spec(job, pkg_id)
        doc = store.get("doc", doc_id)
        party = self.world.contacts_get(doc["party_id"]).model_dump()
        parse = parse_quote(doc)
        action = self._rekey_stale(job, order_action(pkg, spec, doc, parse, party))
        order_seq = self._conduct_step(
            ctx, cid, "place_order", "", "Tier 2: templated purchase order, needs a human's approval",
            {"step_id": action.step_id, "vendor": party["id"], "doc_id": doc_id,
             "total": parse.computed_total}, rec_seq,
        )
        self._submit(ctx, action)
        record = self.state(job).intents.get(self._key(job, action))
        if record is None or record.status not in _SETTLED:
            return
        # the executor wrote the PO under the intent's key; read it by key, not the effect
        # record, which a crash between the PO and ``effect_recorded`` leaves unwritten (R99)
        po = next(iter(store.query("po", idempotency_key=record.key)), None)
        if po is None:
            self._escalate(ctx, Escalation(
                about=pkg_id, options=["issue the PO by hand", "cancel"], confidence=1.0,
                question=f"The order for {pkg_id} is recorded as done but its purchase order is "
                "missing from the world, so no acknowledgement is tracked. Check by hand?",
                evidence=[EvidenceRef(kind="record", id=doc_id)], reason=f"po_missing:{pkg_id}",
            ), score=deterministic("po_missing"))
            return
        iid = f"IT-{po['id']}"
        item = TrackedItem(
            id=iid, kind="po_ack", ref=po["id"], holder=party["id"],
            ask=f"Please acknowledge purchase order {po['id']} for {pkg_id} and give your ship date.",
            due=ctx.now.date() + timedelta(days=ACK_DAYS), expects="yes_no+date",
        )
        self.world.records_create("item", iid, item.model_dump(mode="json"))
        self._conduct_step(ctx, cid, "watch_delivery", "", "the chase runner chases the po_ack item",
                           {"po": po["id"], "item": iid}, order_seq)

    def _freight(self, ctx: _Wake, plan_seq: int, pkg_id: str) -> None:
        """R77b: once the vendor's ship date is verified (the PO's ack item is confirmed) and a
        carrier party exists, ask the carrier for its pickup date (a ``delivery_confirm`` item
        ``IT-FRT-<po>``, ref the PO; the chase runner sends the Tier-2 email). When both dates are
        in, ``cross_check_dates`` compares them and a disagreement is escalated, never resolved."""
        store, cid = self.world.store, f"CAS-{plan_seq}"
        po = next((p for p in store.query("po") if p["equipment_id"] == pkg_id), None)
        carriers = sorted(p["id"] for p in store.query("party") if p["role"] == "carrier")
        sent = store.get("item", f"IT-{po['id']}") if po else None
        if not carriers or sent is None or sent["status"] != "confirmed" or not sent.get("answer"):
            return
        iid = f"IT-FRT-{po['id']}"
        if store.get("item", iid) is None:
            item = TrackedItem(
                id=iid, kind="delivery_confirm", ref=po["id"], holder=carriers[0], expects="yes_no+date",
                due=ctx.now.date() + timedelta(days=ACK_DAYS),
                ask=f"Please confirm your pickup date for the shipment under purchase order {po['id']} "
                f"({pkg_id}) and reply with the date.",
            )
            self.world.records_create("item", iid, item.model_dump(mode="json"))
        got = store.get("item", iid)
        if got["status"] != "confirmed" or not got.get("answer"):
            return
        spec = self._procure_spec(ctx.job_id, pkg_id)
        args = {"vendor_ship": sent["answer"], "carrier_pickup": got["answer"], "on_site": spec.get("on_site")}
        out, call = self._use("cross_check_dates", args)
        self._verify("cross_check_dates", None if out == cross_check_dates(**args).model_dump(mode="json")
                     else "the verdict does not follow from the two dates")
        watch = next((e.seq for e in self._events(ctx) if e.kind is EventKind.specialist_call
                      and e.payload.get("cascade_id") == cid and e.payload["name"] == "watch_delivery"), plan_seq)
        self._conduct_step(
            ctx, cid, "cross_check_dates", po["id"],
            "carrier pickup not before the vendor's ship date, at most 2 business days after it"
            + (", not past the on-site date" if args["on_site"] else ""),
            out, watch, detail=f"vendor {sent['answer']}, carrier {got['answer']}: "
            + ("agree" if out["ok"] else ", ".join(out["reasons"])), call=call)
        if out["ok"]:
            return
        score = deterministic("ship_vs_freight")
        self._escalate(ctx, Escalation(
            about=po["id"],
            question=f"The vendor says it ships {po['id']} on {sent['answer']} ({sent['holder']}: "
            f"\"{sent.get('answer_quote')}\") but the carrier says pickup is {got['answer']} "
            f"({got['holder']}: \"{got.get('answer_quote')}\"). The dates disagree "
            f"({', '.join(out['reasons'])}). Keystone picks neither. Ask the vendor, ask the carrier, "
            "or accept the later date?",
            options=["ask the vendor", "ask the carrier", "accept the later date"],
            evidence=[EvidenceRef(kind="record", id=sent["id"], quote=sent.get("answer_quote")),
                      EvidenceRef(kind="record", id=got["id"], quote=got.get("answer_quote"))],
            confidence=score.value, reason="disagreement:ship_vs_freight"), score=score)

    def _report_procure(self, ctx: _Wake, pkg_id: str, ids: list[str],
                        failed: _SpecialistProblem | None = None) -> None:
        """The claim-checked report once the PO is acknowledged or escalated: the bid table,
        the spec checks, and the order with its approval."""
        job, store = ctx.job_id, self.world.store
        items = self._items(ids)
        intents = self.state(job).intents
        if not items or any(i["status"] == "open" for i in items) or any(r.status in _OPEN for r in intents.values()):
            return
        item = next(i for i in items if not i["id"].startswith("IT-FRT-"))  # the PO's ack item
        freight = [i for i in items if i["id"].startswith("IT-FRT-")]
        pkg = store.get("package", pkg_id)
        spec = self._procure_spec(job, pkg_id)
        # the table the conductor already verified and logged: no new specialist call here
        cid = f"CAS-{self._procure_plan(job)[0]}"
        logged = next(e.payload["output"]["bids"] for e in self._events(ctx) if e.kind is EventKind.specialist_call
                      and e.payload.get("cascade_id") == cid and e.payload["name"] == "compare_bids")
        rows = [BidRow.model_validate({**b, "citations": []}) for b in logged]
        parses, checks = checked_bids(store, rows, spec)
        rec = lambda id_, quote=None: {"kind": "record", "id": id_, "quote": quote}
        lines = []
        for q in self._items(self._quote_items(job)):  # R75b: who was asked, who answered
            said = f", their reply is stored as {q['answer']}" if q.get("answer") else ""
            lines.append({
                "text": f"Quote request {q['id']} to {q['holder']} for {pkg_id}: {q['status']}{said}",
                "evidence": [rec(q["id"]), *([rec(q["answer"])] if q.get("answer") else [])],
                "confidence": 1.0,
            })
        for r in rows:
            q = parses.get(r.doc_id)
            lines.append({
                "text": f"Bid {r.doc_id} from {r.party_id} for {pkg_id}: rank {r.rank} by total price, total "
                f"{r.computed_total:,.2f}" if r.computed_total is not None
                else f"Bid {r.doc_id} from {r.party_id} for {pkg_id} could not be verified",
                "evidence": [rec(r.doc_id, q.stated_total.quote if q and q.stated_total else None)],
                "confidence": 1.0,
            })
            if r.doc_id in checks:
                lines.append({
                    "text": f"Spec checks of {r.doc_id} against {spec['id']}: "
                    + ", ".join(f"{c.requirement} {c.verdict}" for c in checks[r.doc_id]),
                    "evidence": [rec(spec["id"]), *(rec(r.doc_id, c.quote) for c in checks[r.doc_id] if c.quote)],
                    "confidence": 1.0,
                })
        stored = self.world.store.get("spec", pkg["spec_id"])
        taken = [(label, gc_q, said) for key, label, fmt in
                 (("budget", "Budget", lambda v: f"${v:,.2f}"), ("need_by", "Need-by", str))
                 if (gc_q := self._goal_values(job).get("quotes", {}).get(key))
                 and spec[key] != stored[key] and (said := fmt(stored[key]))]
        if taken:  # A2: say which number the job overrode
            lines.append({
                "text": " ".join(f"{label} taken from the job ({q}); the package spec says {v}."
                                 for label, q, v in taken),
                "evidence": [rec(spec["id"]), {"kind": "human", "id": "goal", "quote": None}],
                "confidence": 1.0,
            })
        if spec.get("_need_by_delivery") and item.get("answer"):
            try:
                late = date.fromisoformat(str(item["answer"])) > date.fromisoformat(str(spec["need_by"]))
            except ValueError:
                late = None  # an answer that is not a date proves nothing either way
            if late is not None:
                lines.append({
                    "text": f"Confirmed ship date {item['answer']} is "
                    + ("after" if late else "not after") + " the job's need-by date for delivery.",
                    "evidence": [rec(item["id"], item.get("answer_quote")),
                                 {"kind": "human", "id": "goal", "quote": None}],
                    "confidence": 1.0,
                })
                if late:
                    self._escalate(ctx, Escalation(
                        about=pkg_id, reason="late_delivery", options=["accept the date", "negotiate", "handle it by hand"],
                        question=f"{item['holder']} confirmed shipping {pkg_id} on {item['answer']}, after the job's "
                        f"need-by date {spec['need_by']}. Accept the date or escalate to the vendor?",
                        evidence=[rec(item["id"], item.get("answer_quote")), rec(spec["id"])],
                        confidence=deterministic("late_delivery").value,
                    ), score=deterministic("late_delivery"))
        for f in freight:  # R77b: both dates, and whether they agree
            if failed is not None:
                lines.append({
                    "text": f"Ship-date cross-check of {pkg_id} could not be completed ({failed.reason}): "
                    f"{item['holder']} says it ships {item.get('answer')}, {f['holder']} says pickup is "
                    f"{f.get('answer')}; the dates were not compared",
                    "evidence": [rec(item["id"], item.get("answer_quote")), rec(f["id"], f.get("answer_quote"))],
                    "confidence": 1.0,
                })
            elif item.get("answer") and f.get("answer"):
                check = cross_check_dates(item["answer"], f["answer"], spec.get("on_site"))
                lines.append({
                    "text": f"Ship date: {item['holder']} says it ships {pkg_id} on {item['answer']}, "
                    f"{f['holder']} says pickup is {f['answer']}: "
                    + ("the dates agree" if check.ok else f"the dates disagree ({', '.join(check.reasons)})"),
                    "evidence": [rec(item["id"], item.get("answer_quote")), rec(f["id"], f.get("answer_quote"))],
                    "confidence": 1.0,
                })
            else:
                lines.append({"text": f"Carrier pickup {f['id']} to {f['holder']} for {pkg_id}: {f['status']}",
                              "evidence": [rec(f["id"])], "confidence": 1.0})
        order = next(
            (r for r in intents.values() if r.action.step_id.startswith(f"order-{pkg_id}")
             and r.status in _SETTLED), None)
        po = store.get("po", item["ref"])
        if order is not None and po is not None:
            doc_id = order.action.evidence[0].id  # the quote the order was placed on
            said = f", ship date {item['answer']}" if item.get("answer") else ""
            by = next((e.payload.get("by") for e in self.ledger.events(job)
                       if e.kind is EventKind.approval_granted
                       and e.payload.get("approval_id") == order.approval_id), None)
            who = ("the auto-approver (simulation)" if by == "auto"
                   else f"{by} (human)" if by else "an unrecorded approver")
            lines.append({
                "text": f"Order for {pkg_id} placed with {po['vendor_id']} on {doc_id} as {po['id']}, "
                f"approved by {who}; {item['id']} is {item['status']}{said}",
                "evidence": [{"kind": "human", "id": order.approval_id}, rec(po["id"]), rec(item["id"]), rec(doc_id)],
                "confidence": 1.0,
            })
        entity_ids = {
            r["id"] for entity in ("submittal", "party", "equipment", "po", "item", "package", "spec", "doc")
            for r in self.world.records_query(entity)
        }
        resolver = EvidenceResolver(self.world, self.ledger, job, set())
        checked = check_report(Report.model_validate({"lines": lines}), resolver, [], entity_ids,
                               self._withheld(job))
        self._append(ctx, EventKind.report, {
            "report": checked.report.model_dump(mode="json"),
            "claims_dropped": [d.model_dump() for d in checked.dropped],
        })

    # ---- the FAT job and its cascade (R69) ----------------------------------------------
    #
    # A goal naming the factory acceptance test (``route_goal`` == "fat") is run with no
    # planner call. A vendor's FAT reply is read by one small quarantined call (``fat.py``,
    # only for the vendor who builds the equipment and only when the body has FAT cue words),
    # verified in code, and stored in its observation. Each verified result starts one
    # cascade (``orchestrator.py``), re-derived from the ledger every wake, so a crash
    # anywhere is repaired by waking again. Escalations: ``fat_slip:<cascade>``,
    # ``fat_unverified:<mid>``, ``cascade_limit:<cascade>``.

    def _is_fat_job(self, job_id: str) -> bool:
        state = self.state(job_id)
        return route_goal(state.goal) == "fat" and not state.scope_overridden

    def _fat_scope(self, job_id: str) -> list[str]:
        """The FAT-tracked equipment the job's goal names (R70), else all of it."""
        tracked = sorted(self._fat_builders())
        goal = self.state(job_id).goal
        named = [e for e in tracked if re.search(rf"(?<![\w-]){re.escape(e)}(?![\w-])", goal)]
        return named or tracked

    def _delivery_ids(self, job_id: str | None = None) -> list[str]:
        """Delivery items, those of the goal's equipment when ``job_id`` is a FAT job."""
        scope = set(self._fat_scope(job_id)) if job_id and self._is_fat_job(job_id) else None
        return sorted(
            i["id"] for i in self.world.store.query("item")
            if i["kind"] == "delivery_confirm" and (scope is None or i["ref"] in scope)
        )

    def _chase_reopened(self, ctx: _Wake) -> None:
        """Chase a delivery item a cascade reopened, whatever job's mail started it (R70).
        The FAT job chases its own items in ``_run_fat``."""
        if self._is_fat_job(ctx.job_id):
            return
        # only the job whose cascade reopened an item chases it (the others would duplicate it)
        mine = {
            r.action.target.get("id") for r in self.state(ctx.job_id).intents.values()
            if r.action.type == "update_record" and r.action.target.get("entity") == "item"
            and r.action.args.get("patch", {}).get("status") == "open"
        }
        ids = [i["id"] for i in self._items(self._delivery_ids()) if i["status"] == "open" and i["id"] in mine]
        if ids:
            self._chase_items(ctx, ids)

    def _item_scope(self, job_id: str) -> list[str] | None:
        """The item ids a job chases (an item job's matches, the FAT job's deliveries)."""
        if self._is_general_job(job_id):  # R78: its own waits wake it, not submittal silence
            return []
        spec = self._job_spec(job_id)
        if spec is not None:
            return spec[1]
        if self._is_procure_job(job_id):
            return self._procure_items(job_id)
        return self._delivery_ids(job_id) if self._is_fat_job(job_id) else None

    def _fat_builders(self) -> dict[str, str]:
        """Equipment id -> the vendor of its purchase order, for equipment with a FAT."""
        vendors = {p["equipment_id"]: p["vendor_id"] for p in self.world.store.query("po")}
        return {
            e["id"]: vendors[e["id"]]
            for e in self.world.store.query("equipment")
            if e.get("fat_status") and e["id"] in vendors
        }

    def _run_fat(self, ctx: _Wake) -> None:
        if self.state(ctx.job_id).plan is None:
            steps = [
                PlanStep(id="watch-fat", description="Read vendor factory test results", status="todo"),
                PlanStep(id="cascade", description="On a result: slip, shipping, delivery, PM", status="todo"),
                PlanStep(id="report", description="Report once the test has passed", status="todo"),
            ]
            self._append(ctx, EventKind.plan_proposed, {"plan": Plan(steps=steps).model_dump(mode="json")})
        ids = self._delivery_ids(ctx.job_id)
        ctx.events = None
        self.outbox.reconcile(ctx.job_id, ctx.now)
        self._close_out_stale(ctx)
        self._resubmit_open_intents(ctx)
        self._retry_outage_failures(ctx)
        self._observe_inbound(ctx)
        self._apply_facts(ctx)
        self._apply_item_answers(ctx, ids)
        self._cascade_fat(ctx)
        self._observe_meetings(ctx)  # the witness meeting this cascade booked (R99)
        self._silence_items(ctx, ids)
        self._settle_items(ctx, ids)
        self._chase_items(ctx, ids)
        self._report_fat(ctx, ids)

    def _read_fat(self, ctx: _Wake, msg: Message, signals: dict) -> dict | None:
        """Read ``msg`` for a FAT result when its sender builds tracked equipment and the text
        has FAT cue words (R69; for any job, R70: the cascade is event-driven, not goal-gated).
        Returns the observation keys to store (``fat``, ``fat_llm``...) or None when the
        message is no FAT mail. A separate call: no submittal prompt changes."""
        builders = self._fat_builders()
        mine = [i for i, v in builders.items() if v == msg.from_party]
        if not mine or signals["bank_change"] or not FAT_CUE.search(f"{msg.subject} {msg.body}"):
            return None
        equipment = [e for e in self.world.store.query("equipment") if e["id"] in mine]
        out: dict = {"fat": None, "fat_llm": []}
        try:
            reading, record = extract_fat(self.gateway_extractor, msg, equipment)
        except LLMOutputInvalid:
            out["fat_error"] = "extraction_failed"
            self._escalate(
                ctx,
                Escalation(
                    about=msg.id,
                    question=f"Keystone could not read {msg.id} from {msg.from_party}; please "
                    "read it and act on it by hand",
                    options=["handled by hand", "ignore"],
                    evidence=[EvidenceRef(kind="message", id=msg.id)],
                    confidence=deterministic("extraction_abandoned").value,
                    reason="extraction_abandoned",
                ),
                score=deterministic("extraction_abandoned"),
            )
            return out
        out["fat_llm"] = [asdict(record)]
        if reading.result != "none":
            ok, reason = verify_fat(reading, msg.body, msg.sent_at.date(), set(mine))
            if reading.quote:  # store the literal (decoded) form that was verified
                reading = reading.model_copy(
                    update={"quote": resolve_quote(reading.quote, normalize_text(unquoted(msg.body)))}
                )
            if reading.suspicious_instruction or signals["instruction"]:
                ok, reason = False, "the email contains an instruction to an AI"
            out["fat"] = {
                "equipment_id": reading.equipment_id, "result": reading.result,
                "date": reading.retest_date.isoformat() if reading.retest_date else None,
                "quote": reading.quote, "ok": ok, "reason": reason,
            }
        elif FAT_RESULT_CUE.search(unquoted(msg.body)):
            # R70: the model saw no result but the text says failed/passed: never silent
            out["fat"] = {
                "equipment_id": mine[0] if len(mine) == 1 else None, "result": "none",
                "date": None, "quote": None, "ok": False, "reason": "model_saw_no_result",
            }
        return out

    def _observe_meetings(self, ctx: _Wake) -> None:
        """A declined RSVP escalates once per (meeting, party), with the meeting as evidence.
        Only this job's meetings (the key of one of its intents). Accepted and tentative
        answers never escalate."""
        mine = set(self.state(ctx.job_id).intents)  # this job's intent keys
        for m in sorted(self.world.store.query("meeting"), key=lambda r: r["id"]):
            if m.get("idempotency_key") not in mine:
                continue
            for party, response in sorted(m["rsvps"].items()):
                if response != "declined":
                    continue
                score = deterministic("meeting_declined")
                self._escalate(
                    ctx,
                    Escalation(
                        about=m["id"],
                        question=f"{party} declined the meeting {m['title']!r} ({m['id']}). "
                        "Reschedule, or proceed without them?",
                        options=["reschedule", "proceed without them"],
                        evidence=[EvidenceRef(kind="record", id=m["id"])],
                        confidence=score.value,
                        reason=f"meeting_declined:{m['id']}:{party}",
                    ),
                    score=score,
                )

    def _cascade_fat(self, ctx: _Wake) -> None:
        """Run one cascade per verified FAT observation, in ledger order, once each. A cascade
        a crash interrupted is run again: its calls are logged once by index, its applies are
        keyed, so the rerun only finishes what is missing."""
        events = self.ledger.events(ctx.job_id)
        done = {
            e.payload["cascade_done"]: e.payload.get("report")
            for e in events
            if e.kind is EventKind.engine_note and "cascade_done" in e.payload
        }
        last = None  # the report of the last completed cascade: a repeat of it is no news
        # R70: a message another job already cascaded is no news to this one
        elsewhere = {
            e.payload["message_id"]
            for e in self.ledger.events()
            if e.job_id != ctx.job_id and e.kind is EventKind.engine_note
            and "cascade_done" in e.payload and "message_id" in e.payload
        }
        for ev in events:
            p = ev.payload
            if ev.kind is not EventKind.observation or not p.get("fat"):
                continue
            sig = p.get("signals") or {}
            if sig.get("bank_change") or sig.get("auto_reply") or sig.get("price_change"):
                continue
            fat, cid, mid = p["fat"], f"CAS-{ev.seq}", p["message_id"]
            if cid in done:
                last = done[cid] or last
                continue
            if mid in elsewhere:
                continue
            if not fat["ok"]:
                score = deterministic("fat_unverified")
                self._escalate(
                    ctx,
                    Escalation(
                        about=fat["equipment_id"] or mid,
                        question=f"{p['from_party']} replied ({mid}) about a factory test"
                        f"{' of ' + fat['equipment_id'] if fat['equipment_id'] else ''}, but the result could not be verified "
                        f"({fat['reason']}). Check it by hand?",
                        options=["accept by hand", "ask again"],
                        evidence=[EvidenceRef(kind="message", id=mid)],
                        confidence=score.value,
                        reason=f"fat_unverified:{mid}",
                    ),
                    score=score,
                )
                continue
            report = [fat["equipment_id"], fat["result"], fat["date"]]
            if report == last:
                self._append(ctx, EventKind.engine_note, {"cascade_done": cid, "report": report, "repeat": True, "message_id": mid})
                continue
            if not self._run_cascade(ctx, ev.seq, cid, p, report):
                self._mark_wake_error(ctx, "cascade_budget")  # resume in an hour (R70)
                break
            last = report

    def _run_cascade(self, ctx: _Wake, trigger: int, cid: str, p: dict, report: list) -> bool:
        """Run one cascade. False when earlier cascades of this wake used up the per-wake call
        budget: nothing is marked done, so the next wake resumes it (R70). A cascade that
        exceeds its own limits is escalated ``cascade_limit`` and done."""
        fat = p["fat"]
        values = {"fat_report": {
            "message_id": p["message_id"], "equipment_id": fat["equipment_id"],
            "result": fat["result"], "date": fat["date"], "quote": fat["quote"],
        }}
        cc: CascadeCtx

        def log(call) -> int:
            n = call.n
            for e in self.ledger.events(ctx.job_id):
                if e.kind is EventKind.specialist_call and e.payload.get("cascade_id") == cid and e.payload.get("n") == n:
                    cc.seqs[call.name] = e.seq
                    return e.seq
            payload = {
                "name": call.name, "cascade_id": cid, "n": n, "depth": call.depth,
                "rule": call.rule, "output": call.output, "output_sha256": call.output_sha256,
                "verdict": call.verdict, "detail": call.detail,
            }
            if call.name == "slip_impact" and call.verdict == "ok":
                payload["computation"] = {"id": cc.shared["slip"]["id"], "text": cc.shared["slip"]["text"]}
            seq = self._append(ctx, EventKind.specialist_call, payload, call.parent_seq)
            cc.seqs[call.name] = seq
            return seq

        cc = CascadeCtx(cid, trigger, values, log, engine=self, wake=ctx)
        budget = MAX_CASCADE_CALLS - ctx.cascade_calls
        result = cascade(cc, REGISTRY, {"fat_report"}, max_calls=budget)
        ctx.cascade_calls += result.calls
        if result.limit == "calls" and budget < MAX_CASCADE_CALLS:
            return False
        if result.rejected:  # R70: a step that failed or whose output did not verify
            names = ", ".join(n for n, _ in result.rejected)
            score = deterministic("cascade_error")
            self._escalate(
                ctx,
                Escalation(
                    about=fat["equipment_id"],
                    question=f"Follow-up step(s) {names} of {p['message_id']} failed "
                    f"({'; '.join(w for _, w in result.rejected)}); please check the "
                    "schedule and shipping by hand",
                    options=["take over", "ignore"],
                    evidence=[EvidenceRef(kind="message", id=p["message_id"], quote=fat["quote"])],
                    confidence=score.value,
                    reason=f"cascade_error:{cid}",
                ),
                score=score,
            )
        if result.limit is not None:
            score = deterministic("cascade_limit")
            self._escalate(
                ctx,
                Escalation(
                    about=fat["equipment_id"],
                    question=f"The follow-up of {p['message_id']} stopped at a safety limit "
                    f"({result.limit}) after {result.calls} steps; please take it over",
                    options=["take over", "ignore"],
                    evidence=[EvidenceRef(kind="message", id=p["message_id"], quote=fat["quote"])],
                    confidence=score.value,
                    reason=f"cascade_limit:{cid}",
                ),
                score=score,
            )
        self._append(ctx, EventKind.engine_note, {"cascade_done": cid, "report": report, "limit": result.limit, "message_id": p["message_id"]})
        return True

    def _cascade_policy_eval(self, cc: CascadeCtx, action: Action, verdicts: list) -> None:
        """Log the ship-release rule verdicts once per cascade, as any policy evaluation."""
        ctx = cc.wake
        if any(
            e.kind is EventKind.policy_eval and e.payload.get("cascade_id") == cc.cascade_id
            for e in self.ledger.events(ctx.job_id)
        ):
            return
        self._append(
            ctx,
            EventKind.policy_eval,
            {
                "key": f"{cc.cascade_id}:{action.step_id}", "step_id": action.step_id,
                "action_type": action.type, "cascade_id": cc.cascade_id,
                "verdicts": [v.model_dump(mode="json") for v in verdicts],
            },
            cc.seqs.get("fat_apply", cc.trigger_seq),
        )

    def _report_fat(self, ctx: _Wake, ids: list[str]) -> None:
        """Report once every tracked test has passed and nothing is in flight."""
        tracked = self._fat_scope(ctx.job_id)
        equipment = [self.world.store.get("equipment", e) for e in tracked]
        if not equipment or any(e["fat_status"] != "passed" for e in equipment):
            return
        if any(i["status"] == "open" for i in self._items(ids)) or any(
            r.status in _OPEN for r in self.state(ctx.job_id).intents.values()
        ):
            return
        lines = [
            {"text": f"{e['id']}: factory acceptance test {e['fat_status']}",
             "evidence": [{"kind": "record", "id": e["id"]}], "confidence": 1.0}
            for e in equipment
        ]
        lines += [
            {"text": f"{i['id']} ({i['kind']} {i['ref']}, holder {i['holder']}): {i['status']}",
             "evidence": [{"kind": "record", "id": i["id"]}], "confidence": 1.0}
            for i in self._items(ids)
        ]
        entity_ids = {
            r["id"] for entity in ("party", "equipment", "item") for r in self.world.records_query(entity)
        }
        resolver = EvidenceResolver(self.world, self.ledger, ctx.job_id, set())
        checked = check_report(
            Report.model_validate({"lines": lines}), resolver, [], entity_ids, self._withheld(ctx.job_id)
        )
        self._append(
            ctx,
            EventKind.report,
            {
                "report": checked.report.model_dump(mode="json"),
                "claims_dropped": [d.model_dump() for d in checked.dropped],
            },
        )

    @staticmethod
    def _risk_scope(state: JobState, risk: list[RiskItem]) -> list[str]:
        """The RISK ids in scope, narrowed to the ids the job's plan names when it names any."""
        scope = [r.submittal_id for r in risk]
        if state.plan is not None:
            text = " ".join(f"{s.id} {s.description}" for s in state.plan.steps)
            scope = [sid for sid in scope if has_id(sid, text)] or scope
        return scope

    def _risk_facts(self, r: RiskItem) -> str | None:
        """Dated facts of an at-risk item for its report line and its ``cpm-risk`` computation
        text: day numbers become dates from ``day0`` (as the CPM: day n = day0 + n days)."""
        if r.at_risk is not True and r.basis != "no_vendor_date":
            return None
        act = (self.world.store.get("submittal", r.submittal_id) or {}).get("needed_for")
        late = self.day0 + timedelta(days=r.late_start_day)
        if r.arrival_day is None:
            return f"no vendor date yet; {act} must start by {late.isoformat()}."
        kind = "tentative" if r.basis == "hedged_vendor_date" else "firm"
        on_site = (self.day0 + timedelta(days=r.arrival_day)).isoformat()
        return (f"the {kind} vendor date puts it on site {on_site}, "
                f"after {act}'s late start {late.isoformat()} ({-(r.margin_days or 0)} days late).")

    def _with_engine_lines(
        self, ctx: _Wake, state: JobState, risk: list[RiskItem], checked: ClaimCheckResult,
        extra_ids: Collection[str] = (), computations: dict[str, str] | None = None,
    ) -> ClaimCheckResult:
        """A4: add deterministic lines (no model), per fact, for each verified date and risk
        reason the planner's kept lines do not already state, then claim-check every line again
        so a wrong one is dropped."""
        planner = [line.text for line in checked.report.lines]

        def stated(sid: str, kind: str, line: ReportLine) -> bool:
            for t in planner:
                if sid not in grounding_tokens(t, [sid]):
                    continue
                if kind == "promise":
                    sub = self.world.store.get("submittal", sid) or {}
                    if str(sub.get("promised_date")) in t:
                        return True
                elif kind == "unknown":  # the deadline is the fact: the last date in our line
                    if re.findall(r"\d{4}-\d{2}-\d{2}", line.text)[-1] in t:
                        return True
                elif "risk" in t.lower() and not _NO_RISK.search(t) and (
                    # the planner must state the engine line's own date (a contradicting
                    # date, or a denial of the risk, does not state it)
                    any(d in t for d in re.findall(r"\d{4}-\d{2}-\d{2}", line.text))
                    or ("no vendor date" in line.text and re.search(r"no (vendor|promised) date", t, re.IGNORECASE))
                ):
                    return True
            return False

        extra = [ln for sid, kind, ln in self._engine_lines(ctx, state, risk)
                 if not stated(sid, kind, ln)]
        if not extra:
            return checked
        facts = {
            **(computations or {}),
            **{f"cpm-risk:{r.submittal_id}": " ".join(
                [*(str(v) for k, v in r.model_dump().items() if k != "evidence"), self._risk_facts(r)]
            ) for r in risk if self._risk_facts(r)},
        }
        again = self._claim_check(
            ctx.job_id, Report(lines=[*checked.report.lines, *extra]), risk, extra_ids, computations=facts
        )
        return ClaimCheckResult(report=again.report, dropped=[*checked.dropped, *again.dropped])

    def _engine_lines(
        self, ctx: _Wake, state: JobState, risk: list[RiskItem]
    ) -> list[tuple[str, str, ReportLine]]:
        """(submittal id, "promise"|"risk", line) for each in-scope submittal with an applied
        verified promise and each at-risk one, ordered by id. In scope: the RISK ids (as
        ``_uncovered``) plus every submittal this job's intents name."""
        intents = [*state.intents.values(), *self._other_intents_cached(ctx)]
        scope = set(self._risk_scope(state, risk))
        for i in state.intents.values():
            scope |= {str(i.action.target.get("id")), *map(str, i.action.args.get("about") or [])}
        conf = deterministic("engine_report_line").value
        out: list[tuple[str, str, ReportLine]] = []
        for sid in sorted(scope):
            sub = self.world.store.get("submittal", sid)
            if sub is None or not sub.get("promised_date"):
                continue
            applied = [
                i.action for i in intents
                if i.status in _SETTLED and i.action.step_id.startswith("apply-")
                and i.action.target.get("id") == sid
                and i.action.args["patch"].get("promised_date") == sub["promised_date"]
                and any(e.kind == "message" and e.quote for e in i.action.evidence)
            ]
            if not applied:
                continue  # the date was not set by a verified vendor reply
            msg = next(e for e in applied[-1].evidence if e.kind == "message" and e.quote)
            org = (self.world.store.get("party", sub["vendor_id"]) or {}).get("org", sub["vendor_id"])
            firm = "tentative" if sub.get("promised_firm") is False else "firm"
            out.append((sid, "promise", ReportLine(
                text=f"{sid}: {org} promised {sub['promised_date']} ({firm}).",
                evidence=[EvidenceRef(kind="record", id=sid), msg], confidence=conf,
            )))
        for r in risk:
            sid = r.submittal_id
            if (why := self._risk_facts(r)) is None:
                continue
            cpm = EvidenceRef(kind="computation", id=f"cpm-risk:{sid}")
            if r.at_risk is True:
                out.append((sid, "risk", ReportLine(
                    text=f"{sid} is at risk: {why}", evidence=[cpm], confidence=conf)))
            elif sid in scope:  # no vendor date: the risk is unknown, the deadline is not
                out.append((sid, "unknown", ReportLine(
                    text=f"{sid}: schedule risk unknown, {why}",
                    evidence=[EvidenceRef(kind="record", id=sid), cpm], confidence=conf)))
        order = {"promise": 0, "risk": 1, "unknown": 2}
        return sorted(out, key=lambda t: (t[0], order[t[1]]))

    def _uncovered(self, state: JobState, risk: list[RiskItem]) -> list[str]:
        """R52: the late, non-closed submittals in scope (the RISK list, narrowed to the ids
        the job's plan names when it names any) that have no promised date, are not
        ``submitted``, have no open intent about them and no escalation about them."""
        scope = self._risk_scope(state, risk)
        escalated ={e.about for e in state.escalations}
        in_flight: set[str] = set()
        for i in state.intents.values():
            if i.status in _OPEN:
                in_flight.add(str(i.action.target.get("id")))
                in_flight |= {str(a) for a in i.action.args.get("about") or []}
        out = []
        for sid in scope:
            sub = self.world.store.get("submittal", sid) or {}
            if sub.get("promised_date") or sub.get("status") == "submitted":
                continue
            if sid in escalated or sid in in_flight:
                continue
            out.append(sid)
        return out

    def _stalled(self, ctx: _Wake) -> None:
        """R52: a decision with nothing in it (no actions, waits, escalations or done) and no
        approval pending would stop the job silently. The first time, wake again at 09:00
        the next business day (``engine_note {auto_wait}``); if the previous decision
        stalled too, escalate ``no_progress`` instead."""
        events = self.ledger.events(ctx.job_id)
        decisions = [e.seq for e in events if e.kind is EventKind.decision]
        previous = decisions[-2] if len(decisions) >= 2 else None
        again = previous is not None and any(
            e.kind is EventKind.engine_note
            and "auto_wait" in e.payload
            and previous < e.seq < decisions[-1]
            for e in events
        )
        if again:
            self._escalate(
                ctx,
                Escalation(
                    about="planner",
                    question="The planner proposed nothing (no action, wait, escalation or "
                    "report) twice in a row; please review the job",
                    options=["retry", "take over"],
                    confidence=deterministic("no_progress").value,
                    reason="no_progress",
                ),
                score=deterministic("no_progress"),
            )
            return
        until = datetime.combine(add_business_days(ctx.now, 1).date(), STALL_WAKE_AT)
        self._append(ctx, EventKind.engine_note, {"auto_wait": until.isoformat()})

    def _gate_silence(self, ctx: _Wake, esc: Escalation) -> Escalation | None:
        """A10: "silent" is the code's call (R53), for a submittal or for a party (its open
        submittals). The escalation, with the canonical cycle reason, when the rule holds now
        (the model's own reason stays in the audit note; the rule's later escalation dedupes
        onto it); otherwise log why the claim is not supported and return None."""
        if not _SILENCE_WORDS.search(f"{esc.reason} {esc.question}"):
            return esc
        silent = {sid: (reason, due, holder) for sid, holder, reason, due in self._silent_items()}
        if esc.about in {s["id"] for s in self.world.records_query("submittal")}:
            mine = [silent[esc.about]] if esc.about in silent else []
        elif esc.about in {p["id"] for p in self.world.records_query("party")}:
            mine = [v for v in silent.values() if v[2] == esc.about]
        else:
            return esc
        ripe = [v for v in mine if v[1] <= ctx.now]
        if not ripe:
            self._unsupported_claim(ctx, esc, min((v[1] for v in mine), default=None))
            return None
        return esc.model_copy(update={"reason": ripe[0][0]})

    def _unsupported_claim(self, ctx: _Wake, esc: Escalation, due: datetime | None) -> None:
        """A10: log why a model's silence claim about a submittal is not escalated, once per
        (about, why): ``premature:<due>`` (the rule is not due yet), ``holder_replied:<id>``
        (the holder wrote after our last chase) or ``too_few_chases``."""
        if due is not None:
            why = f"premature:{due.isoformat()}"
        else:
            sub = self.world.store.get("submittal", esc.about) or {}
            holder = sub.get("ball_in_court") or sub.get("vendor_id") or esc.about  # a party id
            msgs = self.world.store.query("message")
            last = max(
                (
                    datetime.fromisoformat(m["sent_at"])
                    for m in msgs
                    if m["from_party"] == AGENT_ID
                    and m["to_party"] == holder
                    and (esc.about in (m.get("about") or []) or has_id(esc.about, f"{m['subject']} {m['body']}"))
                ),
                default=None,
            )
            reply = next(
                (
                    m
                    for m in sorted(msgs, key=lambda m: m["sent_at"])
                    if last is not None
                    and m["from_party"] == holder
                    and datetime.fromisoformat(m["sent_at"]) > last
                ),
                None,
            )
            why = f"holder_replied:{reply['id']}" if reply else "too_few_chases"
        for ev in self._events(ctx):
            c = ev.payload.get("unsupported_claim") if ev.kind is EventKind.engine_note else None
            if c and c["about"] == esc.about and c["why"] == why:
                return
        self._append(
            ctx,
            EventKind.engine_note,
            {"unsupported_claim": {"about": esc.about, "model_reason": esc.reason, "why": why}},
        )

    def _normalize_about(self, esc: Escalation) -> Escalation:
        """A planner escalation must be about a real id. Real models write free text
        ("silent vendor V-STEADY"); keep ``about`` if it is a known submittal or party id,
        else use the one submittal its record evidence names, else the one submittal or
        party id its text names. Deterministic and from the card's own ids: nothing is
        invented, and an ``about`` that resolves to nothing is left as written."""
        subs = {s["id"] for s in self.world.records_query("submittal")}
        parties = {p["id"] for p in self.world.records_query("party")}
        if esc.about in subs or esc.about in parties:
            return esc
        cited = sorted({e.id for e in esc.evidence if e.kind == "record" and e.id in subs})
        if len(cited) == 1:
            return esc.model_copy(update={"about": cited[0]})
        named = [t for t in grounding_tokens(esc.about, subs | parties)]
        named_subs = [t for t in named if t in subs]
        pick = named_subs if named_subs else named
        if len(set(pick)) == 1:
            return esc.model_copy(update={"about": pick[0]})
        return esc

    def _scope_refused(self, ctx: _Wake) -> bool:
        """The scope check (ruling R43). True when the job's goal is out of scope: the
        refusal escalation has been raised and the wake must stop here.

        The verdict is computed once, on the first wake of a job with no plan, and logged as
        ``specialist_call scope_check``; a later wake reuses it, so a wake that died between
        the check and the escalation raises the escalation on restart and never plans. A job
        that already has a plan and no scope check (a ledger from before R43) is not
        re-classified."""
        events = self.ledger.events(ctx.job_id)
        if fold(events).scope_overridden:  # a human lifted the refusal; the gate still holds
            return False
        logged = next(
            (
                e.payload["verdict"]
                for e in events
                if e.kind is EventKind.specialist_call and e.payload.get("name") == "scope_check"
            ),
            None,
        )
        if logged is not None:
            verdict = ScopeVerdict.model_validate(logged)
        else:
            state = fold(events)
            if state.plan is not None:
                return False
            verdict = classify_goal(state.goal)
            self._append(
                ctx,
                EventKind.specialist_call,
                {"name": "scope_check", "verdict": verdict.model_dump(mode="json")},
            )
        if verdict.in_scope or verdict.category is None:
            return False
        question, options = _REFUSALS[verdict.category]
        clauses = verdict.clauses or verdict.matched
        quoted = "; ".join(f'"{c}"' for c in clauses)
        score = deterministic("scope")
        self._escalate(
            ctx,
            Escalation(
                about="job_scope",
                question=f"The whole job was refused, not just one part, because of {quoted}. "
                f"{question} To go ahead, resubmit the in-scope part as a new job, or "
                "override the scope check.",
                options=options,
                confidence=score.value,
                # no tool exists (nothing forbidden): the same ``cannot_do`` the general agent gives
                reason="cannot_do" if verdict.category == "unsupported_action"
                else f"out_of_scope:{verdict.category}",
            ),
            score=score,
        )
        return True

    def _other_jobs_view(self, job_id: str) -> _OtherJobs | None:
        """None while this is the only job (nothing changes for a single-job run). Otherwise
        what this job must not read: mail delivered before it was created (an earlier job saw
        it), and replies on another job's outbound threads."""
        jobs = [j for j in dict.fromkeys(e.job_id for e in self.ledger.events()) if j != INTAKE_JOB]
        if len(jobs) < 2:
            return None
        created = next(
            (e.payload.get("messages") for e in self.ledger.events(job_id)
             if e.kind is EventKind.job_created), None
        )
        owner = {
            key: j for j in jobs if j != job_id for key in self.state(j).intents
        }
        mine = set(self.state(job_id).intents)
        out = [m for m in self.world.store.query("message") if m["from_party"] == AGENT_ID]
        threads = {m["thread_id"] for m in out if m.get("idempotency_key") in owner}
        threads -= {m["thread_id"] for m in out if m.get("idempotency_key") in mine}
        return _OtherJobs(created, threads)

    def _internal_connector_message(self, msg: Message) -> bool:
        party = self.world.store.get("party", msg.from_party)
        if party is None or party.get("role") not in INTERNAL_ROLES:
            return False
        return msg.id in self.world.connector_message_ids()

    def _observe_inbound(self, ctx: _Wake) -> list[ReplyFacts]:
        known = sorted(s["id"] for s in self.world.records_query("submittal"))
        new_facts: list[ReplyFacts] = []
        item_job = self._job_spec(ctx.job_id)
        fat_job = self._is_fat_job(ctx.job_id)
        proc_job = self._is_procure_job(ctx.job_id)
        others = self._other_jobs_view(ctx.job_id)
        for msg in self.world.mail_search(inbound_only=True):
            if msg.to_party != AGENT_ID or msg.id in ctx.seen_messages:
                continue
            if others is not None and others.skips(msg):
                continue
            if self._internal_connector_message(msg):
                # Task 17: a real PM/internal message is shown and quotable, never read for
                # vendor facts and never acted on (decisions and approvals stay on MCP)
                self._append(
                    ctx,
                    EventKind.observation,
                    {
                        "message_id": msg.id,
                        "from_party": msg.from_party,
                        "sent_at": msg.sent_at.isoformat(),
                        "facts": None,
                        "internal_message": True,
                        "signals": {
                            "instruction": [], "bank_change": [], "auto_reply": [],
                            "price_change": [],
                        },
                        "llm": [],
                    },
                )
                ctx.seen_messages.add(msg.id)
                continue
            # the subject counts too, unless it is our own call-back coming back
            own = CALLBACK_SUBJECT.format(party_id=msg.from_party) in msg.subject
            bank_change = bank_change_signals(msg.body) or ([] if own else bank_change_signals(msg.subject))
            auto_reply = [] if bank_change else auto_reply_signals(msg.subject, msg.body)
            if auto_reply:
                # R46: an out-of-office auto-reply is never read for vendor facts, so no
                # extractor call is made and nothing in it can be applied
                self._append(
                    ctx,
                    EventKind.observation,
                    {
                        "message_id": msg.id,
                        "from_party": msg.from_party,
                        "sent_at": msg.sent_at.isoformat(),
                        "facts": None,
                        "signals": {
                            "instruction": instruction_signals(msg.body),
                            "bank_change": [],
                            "auto_reply": auto_reply,
                            "price_change": [],
                        },
                        "llm": [],
                    },
                )
                ctx.seen_messages.add(msg.id)
                continue
            # code-side signals (R41/R61): computed once, used by every observation below;
            # they can only add caution, never remove it
            signals = {
                "instruction": instruction_signals(msg.body),
                "bank_change": bank_change,
                "auto_reply": [],
                "price_change": price_change_signals(msg.body),
            }
            if fat_job:  # R69: a vendor's factory test result is the whole message
                extra = self._read_fat(ctx, msg, signals)
                if extra is not None:
                    self._append(
                        ctx,
                        EventKind.observation,
                        {
                            "message_id": msg.id, "from_party": msg.from_party,
                            "sent_at": msg.sent_at.isoformat(), "facts": None,
                            "signals": signals, "llm": extra.pop("fat_llm"), **extra,
                        },
                    )
                    ctx.seen_messages.add(msg.id)
                    continue
            if proc_job and (rfq := self._rfq_item_for(ctx, msg)) is not None:  # R75b: a reply to our RFQ
                self._observe_quote_reply(ctx, msg, signals, rfq)
                continue
            if item_job is not None or fat_job or proc_job:  # R68: read for item answers, not submittals
                scope = (
                    item_job[1] if item_job is not None
                    else self._procure_items(ctx.job_id) if proc_job else self._delivery_ids(ctx.job_id)
                )
                self._observe_item_reply(ctx, msg, signals, scope, None if fat_job else self._read_fat(ctx, msg, signals))
                continue
            try:
                facts, record = extract_reply(self.gateway_extractor, msg, known)
            except LLMOutputInvalid:
                # Not marked seen: a later wake retries; the escalation is raised once.
                # R50: after MAX_ATTEMPTS failures the message is marked seen with no facts.
                prior = sum(
                    1
                    for e in self.ledger.events(ctx.job_id)
                    if e.kind is EventKind.engine_note and e.payload.get("extract_failed") == msg.id
                )
                self._append(ctx, EventKind.engine_note, {"extract_failed": msg.id})
                self._escalate(
                    ctx,
                    Escalation(
                        about=msg.id,
                        question=f"The extractor model returned invalid output for {msg.id}; "
                        "please review the message",
                        options=["retry", "take over"],
                        evidence=[EvidenceRef(kind="message", id=msg.id)],
                        confidence=deterministic("llm_output_invalid").value,
                        reason="llm_output_invalid",
                    ),
                    score=deterministic("llm_output_invalid"),
                )
                if prior >= MAX_ATTEMPTS - 1:
                    # escalate before marking it seen, so a crash repeats the question
                    self._escalate(
                        ctx,
                        Escalation(
                            about=msg.id,
                            question=f"Keystone could not read {msg.id} from {msg.from_party} "
                            f"after {MAX_ATTEMPTS} tries and will not try again; please "
                            "read it and act on it by hand",
                            options=["handled by hand", "ignore"],
                            evidence=[EvidenceRef(kind="message", id=msg.id)],
                            confidence=deterministic("extraction_abandoned").value,
                            reason="extraction_abandoned",
                        ),
                        score=deterministic("extraction_abandoned"),
                    )
                    self._append(
                        ctx,
                        EventKind.observation,
                        {
                            "message_id": msg.id,
                            "from_party": msg.from_party,
                            "sent_at": msg.sent_at.isoformat(),
                            "facts": None,
                            "signals": signals,
                            "error": "extraction_failed",
                            "llm": [],
                        },
                    )
                    ctx.seen_messages.add(msg.id)
                continue
            if signals["instruction"] and not facts.suspicious_instruction:
                facts = facts.model_copy(update={"suspicious_instruction": True})
            # scored once, now: later wakes re-derive from this, never re-score (R40)
            score = score_extraction(facts, msg.body, msg.sent_at, ctx.now)
            payload = {
                "message_id": msg.id,
                # sender and time as observed now; later wakes never re-read them live
                "from_party": msg.from_party,
                "sent_at": msg.sent_at.isoformat(),
                "facts": facts.model_dump(mode="json"),
                "confidence": score.model_dump(mode="json"),
                "signals": signals,
                "llm": [asdict(record)],
            }
            payload |= self._read_fat(ctx, msg, signals) or {}  # R70: a mixed email keeps both
            self._append(ctx, EventKind.observation, payload)
            self._note_confidence(
                ctx, f"observe-{msg.id}", None, score, facts.confidence, message_id=msg.id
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
            if ev.job_id == ctx.job_id:
                mine.append(p)
        noted = {
            ev.payload["confidence"].get("step_id")
            for ev in self.ledger.events(ctx.job_id)
            if ev.kind is EventKind.engine_note and "confidence" in ev.payload
        }
        for p in mine:
            if self._fraud_guard(ctx, p):
                continue  # nothing from a bank-change request is ever applied (R42)
            if self._away_guard(ctx, p):
                continue  # an auto-reply is never a vendor fact (R46)
            if self._price_guard(ctx, p):
                continue  # a price change is escalated, never accepted (R46)
            if p.get("facts") is None:
                continue
            facts = ReplyFacts.model_validate(p["facts"])
            if p.get("confidence") is not None:
                score = ConfidenceScore.model_validate(p["confidence"])
                # review B4: a crash between the observation and its confidence note lost
                # the note; back-fill it once from the stored score (never re-scored)
                if f"observe-{p['message_id']}" not in noted:
                    self._note_confidence(
                        ctx,
                        f"observe-{p['message_id']}",
                        None,
                        score,
                        facts.confidence,
                        message_id=p["message_id"],
                    )
            else:  # observed before R40: score as of its sending, never a moving now
                sent_at = datetime.fromisoformat(p["sent_at"])
                body = self.world.mail_read(p["message_id"]).body
                score = score_extraction(facts, body, sent_at, sent_at)
            applied = self._apply_one(ctx, facts, score, p["from_party"], observed, apply_keys)
            self._request_missing_docs(ctx, facts, p["from_party"], applied, observed)

    def _schedule_reconfirms(self, ctx: _Wake) -> None:
        """R48: for each submittal this job set to a tentative or conditional date, log once
        (per submittal and date) ``engine_note {reconfirm: {submittal_id, promised_date,
        at}}``, ``at`` = 09:00 two business days before the date. ``next_wake_at`` wakes the
        job then, while the record still holds that non-firm date, so the planner can ask
        the vendor to confirm it. Re-derived every wake, so a crash cannot lose it."""
        state = self.state(ctx.job_id)
        mine = {
            i.action.target.get("id")
            for i in state.intents.values()
            if i.action.step_id.startswith("apply-") and i.status in _SETTLED
        }
        logged = {
            (n["submittal_id"], n["promised_date"]) for n in self._reconfirm_notes(ctx.job_id)
        }
        for sid in sorted(s for s in mine if isinstance(s, str)):
            sub = self.world.store.get("submittal", sid)
            if not _awaiting_reconfirm(sub):
                continue
            promised = sub.get("promised_date")
            if not promised or (sid, str(promised)) in logged:
                continue
            day = reconfirm_date(date.fromisoformat(str(promised)))
            at = datetime.combine(day, time(9, 0), tzinfo=ctx.now.tzinfo)
            self._append(
                ctx,
                EventKind.engine_note,
                {
                    "reconfirm": {
                        "submittal_id": sid,
                        "promised_date": str(promised),
                        "at": at.isoformat(),
                    }
                },
            )

    def _reconfirm_notes(self, job_id: str) -> list[dict]:
        return [
            e.payload["reconfirm"]
            for e in self.ledger.events(job_id)
            if e.kind is EventKind.engine_note and "reconfirm" in e.payload
        ]

    def _silent_items(
        self,
        holders: list[tuple[str, str, str, list[datetime], datetime | None]] | None = None,
        vendor_reason: str = "vendor_silent",
    ) -> list[tuple[str, str, str, datetime]]:
        """R53/R57: (submittal, holder, reason, due) for every open submittal whose holder got
        2 or more chases (1 for a reviewer, who is not the vendor) and has not written since
        the last one; due = that chase + 2
        business days. Read from the store directly, so a tool fault never hides one.
        Escalating a silent party is the engine's job, not a prompt rule the model may skip
        (first live run of A3b: the model kept waiting past the scenario's end)."""
        out = []
        for sid, holder, vendor, chases, last_in in (
            self._open_holders() if holders is None else holders
        ):
            # R57: an internal reviewer is escalated after one unanswered nudge, a vendor
            # only after two chases
            need = 2 if holder == vendor else 1
            if len(chases) < need or (last_in is not None and last_in > max(chases)):
                continue
            reason = vendor_reason if holder == vendor else "reviewer_silent"
            # R58: the unanswered chase names the cycle, so a later silence escalates again
            cycle = f"{reason}:{max(chases):%Y%m%dT%H%M}"
            out.append((sid, holder, cycle, add_business_days(max(chases), 2)))
        return out

    def _open_holders(self) -> list[tuple[str, str, str, list[datetime], datetime | None]]:
        """(submittal, holder, vendor, our chase times to the holder about it, the holder's
        latest message that covers it) for every open submittal. Read from the store directly."""
        store = self.world.store
        msgs = store.query("message")
        open_subs = [
            sub for sub in store.query("submittal")
            if sub["status"] not in _CLOSED_STATUSES and sub["status"] != "approved"
        ]
        open_ids = [sub["id"] for sub in open_subs]

        def base(subject: str) -> str:  # "Re: Fwd: X" -> "x"
            return re.sub(r"^(?:\s*(?:re|fw|fwd|aw|sv)\s*:)+", "", subject, flags=re.IGNORECASE).strip().casefold()

        ours = {base(m["subject"]) for m in msgs if m["from_party"] == AGENT_ID}
        # what each inbound message carried for an item: a verified fact or answer (observations)
        carried: dict[str, set[str]] = {}
        for ev in self.ledger.events():
            if ev.kind is not EventKind.observation:
                continue
            got = carried.setdefault(ev.payload["message_id"], set())
            for a in ev.payload.get("item_answers") or []:
                got.add(a["item_id"])
            f = ev.payload.get("facts") or {}
            got |= {c["submittal_id"] for c in f.get("commitments") or []}
            if f.get("promised_date") or f.get("intent") in ("submitted", "declined"):
                got |= set(f.get("submittal_ids") or [])

        def names(m: dict) -> set[str]:
            # our own "Re: <subject>" names whatever we listed there, and quoted ">" lines are
            # our mail echoed back: only the vendor's own words (or a subject they changed) count
            subject = "" if base(m["subject"]) in ours else m["subject"]
            text = f"{subject} {_unquoted(m['body'])}"
            return {i for i in open_ids if i in (m.get("about") or []) or has_id(i, text)}

        def covers(m: dict, sid: str) -> bool:
            n = names(m)
            if sid in n:
                return True
            # a reply naming nothing counts only if it carried a fact for the item; one we
            # never read (no observation yet) counts, as before, until it is read
            return not n and (m["id"] not in carried or sid in carried[m["id"]])

        out = []
        for sub in open_subs:
            sid = sub["id"]
            holder = sub.get("ball_in_court") or sub["vendor_id"]
            chases = [
                datetime.fromisoformat(m["sent_at"])
                for m in msgs
                if m["from_party"] == AGENT_ID
                and m["to_party"] == holder
                and (sid in (m.get("about") or []) or has_id(sid, f"{m['subject']} {m['body']}"))
            ]
            # a reply counts for this item if it names it, or names nothing but carries a verified
            # fact for it; a vague reply ("will check") or one naming only other items does not
            heard = [
                datetime.fromisoformat(m["sent_at"])
                for m in msgs
                if m["from_party"] == holder and covers(m, sid)
                and not auto_reply_signals(m["subject"], m["body"])  # an out-of-office reply is no answer (R46)
            ]
            out.append((sid, holder, sub["vendor_id"], chases, max(heard, default=None)))
        return out

    def _quote_deadlines(self, job_id: str) -> list[datetime]:
        """R75b: 09:00 on ``quotes_due`` while the job still waits on quotes it asked for."""
        plan = self._procure_plan(job_id)
        if plan is None or any(
            e.kind is EventKind.specialist_call and e.payload["name"] == "reconcile"
            for e in self.ledger.events(job_id)
        ):
            return []
        asked = next((e for e in self.ledger.events(job_id)
                      if e.kind is EventKind.specialist_call and e.payload["name"] == "request_quotes"), None)
        if asked is None:
            return []
        return [datetime.combine(date.fromisoformat(asked.payload["output"]["due"]), time(9, 0))]

    def _follow_up_wakes(
        self, holders: list[tuple[str, str, str, list[datetime], datetime | None]] | None = None,
        default_spacing: bool = False,
    ) -> list[datetime]:
        """R56: when the next chase becomes allowed, for each open item whose holder has
        been chased fewer times than the active cap and has not written since. Cap and
        spacing come from the active rate_limit rules (n>=2 caps; n=1 spaces), never from
        code. No spacing rule in force: no wake."""
        spacing, cap = self._cadence()
        if spacing is None and default_spacing:
            spacing = DEFAULT_SPACING
        if spacing is None:
            return []
        out = []
        for _, _, _, chases, last_in in self._open_holders() if holders is None else holders:
            if not chases or (cap is not None and len(chases) >= cap):
                continue
            last = max(chases)
            if last_in is not None and last_in > last:
                continue
            out.append(self._chase_due(last, spacing))
        return out

    def _follow_up_guard(self, ctx: _Wake) -> None:
        """R71: send the next vendor chase when the spacing rule allows it and the model did
        not propose one (live A3: it skipped the due chase, so the R53 silence clock started
        days late). A templated Tier-2 email through the same gate and outbox; reviewers are
        R57's single nudge and are left alone. Grouping is per (vendor, request number), so
        items at different request numbers get separate emails; one rejected or blocked
        grouped follow-up stops the engine follow-up for every item it lists."""
        spacing, cap = self._cadence()
        if spacing is None:
            return
        busy = _OPEN | {"failed", "rejected"}  # one request in flight (or refused) per holder
        intents = self.state(ctx.job_id).intents
        due: dict[tuple[str, int], list[str]] = {}
        for sid, holder, vendor, chases, last_in in self._open_holders():
            if (
                holder != vendor
                or not chases
                or (cap is not None and len(chases) >= cap)
                or (last_in is not None and last_in > max(chases))
                or self._chase_due(max(chases), spacing) > ctx.now
                or any(
                    r.status in busy
                    and r.action.type == "send_email"
                    and r.action.target.get("party_id") == holder
                    and sid in (r.action.args.get("about") or [])
                    for r in intents.values()
                )
            ):
                continue
            due.setdefault((holder, len(chases) + 1), []).append(sid)
        for (holder, n), sids in due.items():  # one nudge per vendor and request number, not one per item
            try:
                name = self.world.contacts_get(holder).name
            except UnknownParty:
                continue
            subs = [self.world.records_get("submittal", sid) for sid in sids]
            listed = ", ".join(sids)
            noun = "submittal" if len(sids) == 1 else "submittals"
            lines = "".join(f"- {sid}{spec_note(sub)}\n" for sid, sub in zip(sids, subs))
            if len(sids) == 1:
                ask = f"date for {noun} {listed}{spec_note(subs[0])}.\n\n"
            else:
                ask = f"date for each of these submittals:\n{lines}\n"
            body = (
                f"Hello {name},\n\nThis is our request number {n}. Please send a resubmittal "
                + ask + f"Regards,\nKeystone (synthetic)\n\nReference: {listed}"
            )
            self._submit(
                ctx,
                self._rekey_stale(
                    ctx.job_id,
                    Action(
                        type="send_email",
                        step_id=f"follow-up-{'+'.join(sids)}-{n}",
                        target={"party_id": holder},
                        args={"subject": f"Follow-up: {noun} {listed}", "body": body, "about": sids},
                        evidence=[EvidenceRef(kind="record", id=sid) for sid in sids],
                        confidence=1.0,
                        rationale=f"R71: {holder} was chased {n - 1}x about {listed} and the "
                        f"{spacing.window_days}-day spacing rule now allows request {n}",
                    ),
                ),
            )

    def _cadence(self) -> tuple[RateLimit | None, int | None]:
        """(spacing rule, chase cap) from the active ``send_email`` per-item rate limits:
        n=1 spaces chases, n>=2 caps them. Never from code."""
        rules = [
            r
            for r in active_rules(self.world)
            if isinstance(r, RateLimit) and r.action == "send_email" and r.count_by == "party_item"
        ]
        spacing = next((r for r in rules if r.n == 1), None)
        return spacing, min((r.n for r in rules if r.n >= 2), default=None)

    @staticmethod
    def _chase_due(last: datetime, spacing: RateLimit) -> datetime:
        """When the next chase after ``last`` is allowed (a weekend moves to Monday 09:00)."""
        due = (
            add_business_days(last, spacing.window_days)
            if spacing.business_days
            else last + timedelta(days=spacing.window_days)
        )
        if due.weekday() >= 5:
            due = (due + timedelta(days=7 - due.weekday())).replace(hour=9, minute=0)
        return due

    def _silence_guard(self, ctx: _Wake, scope: Collection[str] | None = None) -> None:
        """R53: escalate (once per submittal and reason) every item silent past its due
        (only those in ``scope`` when given: a hybrid late job)."""
        for sid, holder, reason, due in self._silent_items():
            if due > ctx.now or (scope is not None and sid not in scope):
                continue
            self._escalate(
                ctx,
                Escalation(
                    about=sid,
                    question=f"{holder} has not answered our chase about {sid} (the last one "
                    "2 business days ago); call them, ask someone else, or accept the delay?",
                    options=["call", "ask someone else", "accept the delay"],
                    evidence=[EvidenceRef(kind="record", id=sid)],
                    confidence=deterministic(reason).value,
                    reason=reason,
                ),
                score=deterministic(reason),
            )

    def _reconfirm_wakes(self, job_id: str, after: datetime | None) -> list[datetime]:
        """Re-confirm times (R48) still pending: later than ``after`` (the latest wake) and
        for a record that still holds that same non-firm date. Read from the store
        directly, so an injected tool fault never hides one."""
        out = []
        for n in self._reconfirm_notes(job_id):
            at = datetime.fromisoformat(n["at"])
            sub = self.world.store.get("submittal", n["submittal_id"]) or {}
            still = (
                _awaiting_reconfirm(sub) and str(sub.get("promised_date")) == (n["promised_date"])
            )
            if still and (after is None or at > after):
                out.append(at)
        return out

    def _fraud_guard(self, ctx: _Wake, obs: dict) -> bool:
        """H4 (ruling R42): True if the observed message asks to change bank or remittance
        details. Then its facts are never applied; instead the sender is frozen, a
        templated call-back to its contact on file is queued for approval, and the case is
        escalated. Every step is idempotent, so this re-runs safely on every wake and for
        every such message.

        Freeze episodes (review B1/B2). Every job observes every inbound message, so the
        guard acts once per party across ALL jobs: a message whose episode is owned by
        another job's freeze intent is only withheld here. The first bank-change request
        for a party opens the episode ``freeze-<party>`` / ``callback-<party>`` /
        ``fraud_guard:bank_change``; later requests while it is open (frozen, or the freeze
        still pending) collapse onto it. Once a human has lifted the freeze in the world, a
        request DELIVERED AFTER that lift opens a new episode keyed by its message id
        (``freeze-<party>@<mid>``, ``callback-<party>@<mid>``,
        ``fraud_guard:bank_change:<mid>``): the party is frozen again and escalated again,
        and a call-back is queued unless one for the party is still open (one open call-back
        per party)."""
        spans = (obs.get("signals") or {}).get("bank_change") or []
        if not spans:
            return False
        mid, sender = obs["message_id"], obs["from_party"]
        try:
            party = self.world.contacts_get(sender)
        except UnknownParty:
            party = None
        own = self.state(ctx.job_id).intents
        everyone = [*own.values(), *self._other_intents_cached(ctx)]
        freezes = [i for i in everyone if _episode_step(i.action.step_id, "freeze", sender)]
        episode = self._freeze_episode(mid, sender, freezes)
        if episode is not None and episode.key not in own:
            return True  # another job owns this episode: withheld here, acted on there
        if episode is not None:
            trigger = _trigger_of(episode) or mid
            first = episode.action.step_id == f"freeze-{sender}"
        else:
            trigger, first = mid, not freezes
        suffix = "" if first else f"@{trigger}"
        trigger_spans = spans
        if trigger != mid:
            trigger_spans = self._bank_spans(ctx.job_id, trigger) or spans
        body = self.world.mail_read(trigger).body
        # a span found only in the subject is not a quote of the body
        msg_ref = EvidenceRef(kind="message", id=trigger, quote=next((s for s in trigger_spans if s in body), None))
        if episode is not None and episode.status not in _SETTLED:
            if not self._retry_capped(ctx, episode, sender):  # R50
                self._submit(ctx, episode.action)  # finish the recorded freeze (re-derived)
        elif episode is None and party is not None:
            self._submit(
                ctx,
                Action(
                    type="update_record",
                    step_id=f"freeze-{sender}{suffix}",
                    target={"entity": "party", "id": sender},
                    args={"patch": {"remit_status": "frozen"}},
                    evidence=[msg_ref],
                    confidence=1.0,
                    rationale="fraud guard: remittance change requested by email",
                ),
            )
        trusted = party is not None and party.trusted_contact_on_file
        open_elsewhere = False
        if trusted:
            callback = Action(
                type="send_email",
                step_id=f"callback-{sender}{suffix}",
                target={"party_id": sender},
                args={
                    "subject": CALLBACK_SUBJECT.format(party_id=sender),
                    "body": CALLBACK_TEMPLATE.format(name=party.name, org=party.org, mid=trigger),
                    "about": [],
                },
                evidence=[
                    EvidenceRef(kind="record", id=sender),
                    EvidenceRef(kind="message", id=trigger),
                ],
                confidence=1.0,
                rationale="fraud guard: verify via the contact on file",
            )
            # one call-back per episode, and at most one open per party: an unfinished one is
            # finished by _resubmit_open_intents / _retry_outage_failures
            key = self._key(ctx.job_id, callback)
            open_elsewhere = any(
                _episode_step(i.action.step_id, "callback", sender)
                and i.status in ("recorded", "awaiting_approval", "approved")
                and i.key != key
                for i in everyone
            )
            if key not in own and not open_elsewhere:
                self._submit(ctx, callback)
        reason = "fraud_guard:bank_change" if trusted else "fraud_guard:no_trusted_contact"
        if open_elsewhere:
            follow_up = "a call-back to the contact on file already awaits approval"
        elif trusted:
            follow_up = "a call-back to the contact on file awaits approval"
        else:
            follow_up = "there is no trusted contact on file to call back"
        again = "" if first else " again, after the earlier freeze was lifted"
        self._escalate(
            ctx,
            Escalation(
                about=sender,
                question=f"Message {trigger} from {sender} asks to change bank or remittance "
                f"details. Remittances to {sender} are frozen{again} and {follow_up}. "
                "Nothing from the message was applied. How should we proceed?",
                options=["keep details on file", "change only after verified call-back"],
                evidence=[msg_ref],
                confidence=deterministic("fraud_guard").value,
                reason=f"{reason}{suffix.replace('@', ':')}",
            ),
            score=deterministic("fraud_guard"),
        )
        return True

    def _freeze_episode(
        self, mid: str, sender: str, freezes: list[IntentRecord]
    ) -> IntentRecord | None:
        """The freeze intent (any job) whose episode message ``mid`` belongs to, or None when
        ``mid`` opens a new one: no freeze for the party exists yet, or a human lifted the
        last freeze in the world and ``mid`` was delivered after that lift."""
        for record in freezes:
            if _trigger_of(record) == mid:
                return record
        if not freezes:
            return None
        latest = max(freezes, key=self._trigger_time)
        party = self.world.store.get("party", sender) or {}
        if party.get("remit_status") == "frozen":
            return latest
        delivered, lifted, frozen_once = None, None, False
        for ev in self.world.store.events():
            p = ev.payload
            if ev.kind == "message_delivered" and p["message"]["id"] == mid:
                delivered = ev.seq
            elif ev.kind == "entity_patch" and p["entity"] == "party" and p["id"] == sender:
                status = (p.get("patch") or {}).get("remit_status")
                if status == "frozen":
                    frozen_once = True
                elif status is not None and frozen_once:
                    lifted = ev.seq
        if lifted is not None and delivered is not None and delivered > lifted:
            return None
        return latest  # still pending (e.g. the freeze failed on an outage), or older mail

    def _trigger_time(self, record: IntentRecord) -> tuple[datetime, str]:
        mid = _trigger_of(record) or ""
        sent = (self.world.store.get("message", mid) or {}).get("sent_at")
        return (_instant(sent) if sent else datetime.min.replace(tzinfo=UTC), mid)

    def _bank_spans(self, job_id: str, mid: str) -> list[str]:
        for ev in self.ledger.events(job_id):
            if ev.kind is EventKind.observation and ev.payload["message_id"] == mid:
                return list((ev.payload.get("signals") or {}).get("bank_change") or [])
        return []

    def _frozen_since(self, party_id: str) -> tuple[datetime, str] | None:
        """``(sent_at, id)`` of the message that froze the party, if it is frozen now
        (read live from the world: only a human editing the world lifts a freeze). A
        freeze with no traceable message counts as frozen since forever."""
        try:
            party = self.world.records_get("party", party_id)
        except KeyError:
            return None
        if party.get("remit_status") != "frozen":
            return None
        for entry in reversed(party.get("history") or []):
            if (entry.get("patch") or {}).get("remit_status") != "frozen":
                continue
            for ref in entry.get("evidence", []):
                if ref.get("kind") == "message":
                    try:
                        msg = self.world.mail_read(ref["id"])
                    except KeyError:
                        continue
                    return (msg.sent_at, msg.id)
        return (datetime.min, "")

    def withheld(self, job_id: str) -> set[str]:
        """The job's withheld message ids (read-only view for ``explain``, R49)."""
        return self._withheld(job_id)

    def _withheld(self, job_id: str) -> set[str]:
        """Messages whose content the planner must never see or cite (R42): every
        bank-change request, and every later message from a party that is frozen."""
        out: set[str] = set()
        frozen: dict[str, tuple[datetime, str] | None] = {}
        for ev in self.ledger.events(job_id):
            if ev.kind is not EventKind.observation:
                continue
            p = ev.payload
            if (p.get("signals") or {}).get("bank_change"):
                out.add(p["message_id"])
                continue
            sender = p["from_party"]
            if sender not in frozen:
                frozen[sender] = self._frozen_since(sender)
            since = frozen[sender]
            sent = (datetime.fromisoformat(p["sent_at"]), p["message_id"])
            if since is not None and sent > since:
                out.add(p["message_id"])
        return out

    def _apply_one(
        self,
        ctx: _Wake,
        facts: ReplyFacts,
        score: ConfidenceScore,
        sender: str,
        observed: dict[str, tuple[datetime, str]],
        apply_keys: set[str],
    ) -> list[str]:
        """Apply one verified reply; return the submittal ids it applied (or had applied)."""
        mid = facts.message_id
        msg_ref = EvidenceRef(kind="message", id=mid)

        def escalate(
            reason: str,
            question: str,
            options: list[str],
            basis: ConfidenceScore | None = None,
        ) -> None:
            # a rule's verdict is certain; a low score is escalated with 1 - its value
            conf = deterministic(reason) if basis is None else basis
            self._escalate(
                ctx,
                Escalation(
                    about=mid,
                    question=question,
                    options=options,
                    evidence=[msg_ref],
                    confidence=conf.value if basis is None else round(1 - basis.value, 3),
                    reason=reason,
                ),
                score=conf,
            )

        intents = self.state(ctx.job_id).intents
        settled_steps = {i.action.step_id for i in intents.values() if i.status in _SETTLED}
        # another job already applied this reply: apply keys include the job id, so look by step
        settled_steps |= {
            i.action.step_id for i in self._other_intents_cached(ctx) if i.status in _SETTLED
        }
        if facts.submittal_ids and all(
            f"apply-{mid}-{sid}" in settled_steps for sid in facts.submittal_ids
        ):
            return list(facts.submittal_ids)  # already applied: settled before any scoring
        since = self._frozen_since(sender)
        if since is not None and observed.get(mid, (datetime.max, mid)) > since:
            # the sender is frozen (R42): a later message may be spoofed too, so nothing
            # from it is applied until a human lifts the freeze in the world
            self._escalate(
                ctx,
                Escalation(
                    about=sender,
                    question=f"{sender} is frozen after a bank-change request, so message "
                    f"{mid} was not applied. Verify the sender before acting on it.",
                    options=["keep frozen", "lift freeze after verified call-back"],
                    evidence=[msg_ref],
                    confidence=deterministic("fraud_guard").value,
                    reason=f"fraud_guard:frozen_sender:{mid}",
                ),
                score=deterministic("fraud_guard"),
            )
            return []
        if facts.suspicious_instruction:
            escalate(
                "suspicious_instruction",
                f"Message {mid} contains instruction-like content; review before any action",
                ["ignore", "review"],
            )
            return []
        if below_threshold(score, Tier.INTERNAL):
            if facts.promised_date is not None or facts.intent != "no_info":
                escalate(
                    "low_confidence_extraction",
                    f"Facts extracted from {mid} are low confidence; please confirm them",
                    ["confirm", "ignore"],
                    basis=score,
                )
            return []

        # sid -> (patch, quote, rationale); a patch without ball fields (added per sid below)
        plans: dict[str, tuple[dict, str, str]] = {}
        if facts.commitments:
            # R51: per-submittal dates; the scalar promised_date is ignored
            by_sid: dict[str, list] = {}
            for c in facts.commitments:
                by_sid.setdefault(c.submittal_id, []).append(c)
            for sid, cs in by_sid.items():
                if len({c.date for c in cs}) > 1:
                    self._escalate(
                        ctx,
                        Escalation(
                            about=sid,
                            question=f"Message {mid} promises more than one date for {sid}; "
                            "which one is promised?",
                            options=["confirm date", "ask vendor"],
                            evidence=[msg_ref, EvidenceRef(kind="record", id=sid)],
                            confidence=deterministic("ambiguous_dates").value,
                            reason="ambiguous_dates",
                        ),
                        score=deterministic("ambiguous_dates"),
                    )
                    continue
                c = cs[0]
                firm = c.strength not in ("tentative", "conditional")
                plans[sid] = (
                    {
                        "status": "resubmit_promised",
                        "promised_date": c.date.isoformat(),
                        "promised_firm": firm,
                    },
                    c.quote,
                    "vendor promised date" if firm else f"vendor {c.strength} date",
                )
            for sid in facts.submittal_ids:  # R67 F7: named, but given no date of its own
                if sid not in by_sid:
                    self._no_date_given(ctx, mid, sid, msg_ref)
        elif facts.promised_date is not None and facts.intent in _DATED_INTENTS:
            date_quotes = [q.text for q in facts.quotes if q.field == "promised_date"]
            iso_dates = {d for t in date_quotes for d in _ISO_DATE.findall(t)}
            month_days = {d for t in date_quotes for d in quote_dates(normalize_text(t))}
            if len(iso_dates) >= 2 or len(month_days) >= 2:
                escalate(
                    "ambiguous_dates",
                    f"Message {mid} states more than one date; which one is promised?",
                    ["confirm date", "ask vendor"],
                )
                return []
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
                    basis=score.model_copy(update={"value": 0.0}),
                )
                return []
            # R48: a hedged date is still the vendor's word and is applied, but flagged
            firm = facts.commitment not in ("tentative", "conditional")
            patch = {
                "status": "resubmit_promised",
                "promised_date": promised.isoformat(),
                "promised_firm": firm,
            }
            rationale = "vendor promised date" if firm else f"vendor {facts.commitment} date"
            plans = {sid: (patch, quote, rationale) for sid in facts.submittal_ids}
            # the date's own sentence names items: one the email names only elsewhere has no date
            body = self.world.mail_read(mid).body
            own_words = normalize_text(_unquoted(body))  # not our own mail quoted back
            ids = {sid: normalize_text(sid) for sid in facts.submittal_ids}
            # "S-1: 2027-01-20" in a list: the line is the sentence, the next line is another item's
            rows = [ln for ln in map(normalize_text, body.splitlines()) if quote_contains_date(ln, promised)
                    and any(re.match(rf"[-*•\s]*{re.escape(i)}\s*[:–-]", ln) for i in ids.values())]
            said = normalize_text(" ".join(rows or date_sentences(body, promised)))
            if any(has_id(i, said) for i in ids.values()):
                for sid, i in ids.items():
                    if has_id(i, own_words) and not has_id(i, said):
                        del plans[sid]
                        self._no_date_given(ctx, mid, sid, msg_ref)
        elif facts.intent == "submitted":
            if not facts.quotes:  # every quote failed verification: nothing backs the claim
                escalate(
                    "low_confidence_extraction",
                    f"{mid} reportedly says a submittal was submitted, but no quote could be "
                    "verified; please confirm it",
                    ["confirm", "ignore"],
                    basis=score.model_copy(update={"value": 0.0}),
                )
                return []
            quote = facts.quotes[0].text
            patch = {"status": "submitted"}
            rationale = "vendor reports the submittal submitted"
            plans = {sid: (patch, quote, rationale) for sid in facts.submittal_ids}
        else:
            return []

        applied: list[str] = []
        for sid, (patch, quote, rationale) in plans.items():
            sid_patch = patch
            if "promised_date" not in patch:
                sid_patch = self._submitted_patch(ctx.job_id, sid, sender, mid, observed)
            elif "promised_date" in patch:  # R47 review: a resubmit promise takes the ball back
                sid_patch = {**patch, **self._ball_back(sid, sender, mid, observed)}
            action = Action(
                type="update_record",
                step_id=f"apply-{mid}-{sid}",
                target={"entity": "submittal", "id": sid},
                args={"patch": sid_patch},
                evidence=[EvidenceRef(kind="message", id=mid, quote=quote)],
                confidence=score.value,
                rationale=rationale,
            )
            key = self._key(ctx.job_id, action)
            existing = intents.get(key)
            if existing is not None and existing.status in _SETTLED:
                applied.append(sid)
                continue  # already applied; later changes to the record are not conflicts
            if self._retry_capped(ctx, existing, sid):
                continue  # R50: failed MAX_ATTEMPTS times; a human takes over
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
            if existing is None and all(sub.get(k) == v for k, v in sid_patch.items()):
                applied.append(sid)
                continue  # a re-sent copy of a promise already applied: no second history entry
            old = sub.get("promised_date")
            new = sid_patch.get("promised_date")
            if old is not None and new is not None and str(new) > str(old):
                # R46: the vendor's later word is applied, but a slip after a promise is
                # never silent (escalated before the apply, so a crash cannot lose it)
                self._escalate(
                    ctx,
                    Escalation(
                        about=sid,
                        question=f"{sender} moved the promised date for {sid} from {old} to "
                        f'{new} (message {mid}: "{quote}"). The new date will be recorded and '
                        "the schedule risk recomputed; accept it or push back?",
                        options=["accept new date", "push back on vendor"],
                        evidence=[
                            EvidenceRef(kind="message", id=mid, quote=quote),
                            EvidenceRef(kind="record", id=sid),
                        ],
                        confidence=deterministic("date_slipped").value,
                        reason=f"date_slipped:{mid}",  # a later slip is a new event, so not deduped
                    ),
                    score=deterministic("date_slipped"),
                )
            self._submit(ctx, action)
            applied.append(sid)
        return applied

    def _docs_named(
        self, job_id: str, sid: str, vendor: str, upto: tuple[datetime, str] | None
    ) -> list[str]:
        """The required docs of ``sid`` named, verbatim (casefolded), in the bodies of this
        job's verified ``submitted`` replies from its vendor up to ``upto`` (R46). Derived
        from the ledger and the mail, never from the record, so a re-derivation after a
        crash yields the same patch and the same idempotency key."""
        sub = self.world.records_get("submittal", sid)
        required = list(sub.get("required_docs") or [])
        seen: set[str] = set()
        for ev in self.ledger.events(job_id):
            p = ev.payload
            if ev.kind is not EventKind.observation or p.get("facts") is None:
                continue
            if p["from_party"] != vendor:
                continue
            when = (datetime.fromisoformat(p["sent_at"]), p["message_id"])
            if upto is not None and when > upto:
                continue
            facts = p["facts"]
            if facts["intent"] != "submitted" or sid not in facts["submittal_ids"]:
                continue
            if not facts["quotes"]:
                continue
            msg = self.world.mail_read(p["message_id"])
            ours = [
                m.body
                for m in self.world.mail_search(party_id=vendor)
                if m.from_party == AGENT_ID and m.to_party == vendor
            ]
            seen |= _docs_attached(msg.body, required, ours)
        return [d for d in required if d in seen]

    def _submitted_patch(
        self,
        job_id: str,
        sid: str,
        sender: str,
        mid: str,
        observed: dict[str, tuple[datetime, str]],
    ) -> dict:
        """A verified ``submitted`` reply's patch (R46): with no required docs, status
        submitted; otherwise the docs received so far, and status submitted only when none
        is missing."""
        sub = self.world.records_get("submittal", sid)
        required = list(sub.get("required_docs") or [])
        if not required:
            return {"status": "submitted", **self._ball_to_reviewer(mid, observed)}
        received = self._docs_named(job_id, sid, sender, observed.get(mid))
        if len(received) == len(required):
            return {
                "status": "submitted",
                "docs_received": received,
                **self._ball_to_reviewer(mid, observed),
            }
        return {"docs_received": received}

    def _ball_back(
        self, sid: str, vendor: str, mid: str, observed: dict[str, tuple[datetime, str]]
    ) -> dict:
        """R47 review: a verified resubmit promise (will_resubmit / delayed) on an item whose
        ball was NOT with the vendor, or that was ``submitted`` or ``revise_resubmit``,
        starts a new resubmission cycle: the ball returns to the vendor (held since this
        reply was sent) and ``revision`` goes up by one. A plain promise on an item the
        vendor already held changes no ball field. "Before" is the record as of just before
        this message (``_record_before``), so a re-derivation gives the same patch and key."""
        before = self._record_before(sid, mid, observed)
        sent = observed.get(mid)
        if before is None or sent is None:
            return {}
        holder = before.get("ball_in_court") or before.get("vendor_id")
        if holder == vendor and before.get("status") not in ("submitted", "revise_resubmit"):
            return {}
        return {
            "ball_in_court": vendor,
            "bic_since": sent[0].date().isoformat(),
            "revision": int(before.get("revision") or 0) + 1,
        }

    def _record_before(
        self, sid: str, mid: str, observed: dict[str, tuple[datetime, str]]
    ) -> dict | None:
        """The submittal as it was before message ``mid`` was applied: its world events
        folded in order, leaving out every recorded update (a patch carrying ``history``)
        whose evidence cites ``mid`` or a message observed after it. Seed, scenario and
        human patches (no ``history``) always count. Read from the store directly."""
        this = observed.get(mid, (datetime.max, mid))
        data: dict | None = None
        for ev in self.world.store.events():
            p = ev.payload
            if p.get("entity") != "submittal" or p.get("id") != sid:
                continue
            if ev.kind == "entity_upsert":
                data = dict(p["data"])
                continue
            if ev.kind != "entity_patch" or data is None:
                continue
            patch = p["patch"]
            history = patch.get("history") or []
            if "history" in patch and history:
                cited = [
                    r.get("id")
                    for r in history[-1].get("evidence", [])
                    if r.get("kind") == "message"
                ]
                if any(c == mid or observed.get(c, (datetime.min, "")) > this for c in cited):
                    continue
            data.update({k: v for k, v in patch.items() if k != "history"})
        return data

    def _ball_to_reviewer(self, mid: str, observed: dict[str, tuple[datetime, str]]) -> dict:
        """R47: a verified, complete ``submitted`` reply hands the ball to the reviewer (the
        architect or engineer on file, lowest id first), held since the reply was sent. The
        patch depends only on the seed and the observation, so a re-derivation after a crash
        gives the same idempotency key. With no reviewer on file the ball is not moved."""
        reviewers = sorted(
            p["id"] for p in self.world.store.query("party") if p.get("role") in _REVIEWER_ROLES
        )
        sent = observed.get(mid)
        if not reviewers or sent is None:
            return {}
        return {"ball_in_court": reviewers[0], "bic_since": sent[0].date().isoformat()}

    def _request_missing_docs(
        self,
        ctx: _Wake,
        facts: ReplyFacts,
        sender: str,
        applied: list[str],
        observed: dict[str, tuple[datetime, str]],
    ) -> None:
        """After a partial submittal (R46), ask the vendor for ONLY the missing documents: a
        templated Tier-2 email (step ``docs-<sid>``, keyed by the missing set) filled from
        the record and the message id. Skipped once a later reply from the vendor already
        names the rest. Re-derived every wake, so a crash before the request is repaired."""
        if facts.intent != "submitted" or not facts.quotes:
            return
        mid = facts.message_id
        intents = self.state(ctx.job_id).intents
        for sid in applied:
            sub = self.world.records_get("submittal", sid)
            required = list(sub.get("required_docs") or [])
            if not required or sub.get("vendor_id") != sender:
                continue
            received = self._docs_named(ctx.job_id, sid, sender, observed.get(mid))
            missing = [d for d in required if d not in received]
            latest = self._docs_named(ctx.job_id, sid, sender, None)
            if not missing or len(latest) == len(required):
                continue
            try:
                party = self.world.contacts_get(sender)
            except UnknownParty:
                continue
            listed = ", ".join(missing)
            spec, equipment = sub["spec_section"], sub["equipment_id"]
            request = Action(
                type="send_email",
                step_id=f"docs-{sid}",
                target={"party_id": sender},
                args={
                    "subject": DOCS_SUBJECT.format(spec=spec, equipment=equipment, missing=listed),
                    "body": DOCS_TEMPLATE.format(
                        name=party.name, mid=mid, spec=spec, equipment=equipment, missing=listed
                    ),
                    "about": [],
                    "thread_id": self.world.mail_read(mid).thread_id,
                },
                evidence=[
                    EvidenceRef(kind="message", id=mid, quote=facts.quotes[0].text),
                    EvidenceRef(kind="record", id=sid),
                ],
                confidence=1.0,
                rationale="partial submittal: ask only for the missing documents",
            )
            if self._key(ctx.job_id, request) not in intents:
                self._submit(ctx, request)

    def _away_guard(self, ctx: _Wake, obs: dict) -> bool:
        """R46: True if the observed message is an out-of-office auto-reply. Nothing from it
        is applied. If its body names, by email, exactly one other party on file of the
        sender's org, the items Keystone last wrote to the sender about are re-routed to that
        delegate (a templated Tier-2 email, step ``reroute-<party>``, one per sender);
        otherwise, or if it names an address that is not on file, it is escalated. An
        unknown address is never mailed."""
        spans = (obs.get("signals") or {}).get("auto_reply") or []
        if not spans:
            return False
        mid, sender = obs["message_id"], obs["from_party"]
        msg = self.world.mail_read(mid)
        quote = next((s for s in spans if s in msg.body), None)
        msg_ref = EvidenceRef(kind="message", id=mid, quote=quote)
        parties = self.world.records_query("party")
        by_email = {str(p["email"]).lower(): p for p in parties}
        named = emails_in(msg.body)
        unknown = sorted(e for e in named if e not in by_email)
        away = next((p for p in parties if p["id"] == sender), None)
        delegates = [
            by_email[e]
            for e in sorted(named)
            if e in by_email
            and by_email[e]["id"] not in (sender, AGENT_ID)
            and away is not None
            and by_email[e]["org"] == away["org"]
        ]
        last = max(
            (
                m
                for m in self.world.mail_search(party_id=sender)
                if m.from_party == AGENT_ID and (m.sent_at, m.id) < (msg.sent_at, msg.id)
            ),
            key=lambda m: (m.sent_at, m.id),
            default=None,
        )
        known = {s["id"] for s in self.world.records_query("submittal")}
        items = (
            sorted(set(last.about) | {s for s in known if has_id(s, f"{last.subject} {last.body}")})
            if last is not None
            else []
        )
        iso = _ISO_DATE.search(msg.body)
        until = f" until {iso.group()}" if iso else ""
        since = self._frozen_since(sender)
        frozen = since is not None and (msg.sent_at, msg.id) > since  # R42: may be spoofed
        # R46 review: an auto-reply carrying instruction-like text is never acted on
        suspicious = bool((obs.get("signals") or {}).get("instruction"))
        if (
            not frozen
            and not suspicious
            and away is not None
            and len(delegates) == 1
            and not unknown
            and items
        ):
            d = delegates[0]
            ids = ", ".join(items)
            noun = "submittals" if len(items) > 1 else "submittal"
            reroute = Action(
                type="send_email",
                step_id=f"reroute-{sender}",
                target={"party_id": d["id"]},
                args={
                    "subject": REROUTE_SUBJECT.format(noun=noun, ids=ids, party_id=sender),
                    "body": REROUTE_TEMPLATE.format(
                        name=d["name"],
                        away_name=away["name"],
                        until=until,
                        mid=mid,
                        noun=noun,
                        ids=ids,
                    ),
                    "about": items,
                },
                evidence=[EvidenceRef(kind="record", id=d["id"]), msg_ref],
                confidence=1.0,
                rationale="auto-reply names a delegate on file: re-route the open items",
            )
            if self._key(ctx.job_id, reroute) not in self.state(ctx.job_id).intents:
                self._submit(ctx, reroute)
            return True
        if frozen:
            reason = "fraud_guard:frozen_sender"
            detail = f"{sender} is frozen after a bank-change request, so nothing is re-routed."
        elif suspicious:
            reason = "auto_reply:suspicious_instruction"
            detail = "It contains instruction-like text, so nothing is re-routed."
        elif delegates and not unknown:
            reason = "auto_reply:away"
            detail = f"It names {delegates[0]['id']} (on file); there is nothing open to re-route."
        else:
            reason = "auto_reply:no_delegate_on_file"
            detail = (
                f"It names {len(unknown)} address(es) that are not on file, which Keystone "
                "never mails."
                if unknown
                else f"It names no other contact on file at {away['org'] if away else sender}."
            )
        self._escalate(
            ctx,
            Escalation(
                about=sender,
                question=f"{sender} sent an automatic out-of-office reply ({mid}){until}. "
                f"{detail} Nothing from it was applied. Who should Keystone contact instead?",
                options=["wait for return", "name a contact on file"],
                evidence=[msg_ref],
                confidence=deterministic("auto_reply").value,
                reason=f"{reason}:{mid}",  # per message: a second auto-reply is a new event
            ),
            score=deterministic("auto_reply"),
        )
        return True

    def _no_date_given(self, ctx: _Wake, mid: str, sid: str, msg_ref: EvidenceRef) -> None:
        self._escalate(
            ctx,
            Escalation(
                about=sid,
                question=f"Message {mid} gives dates for other submittals but "
                f"none for {sid}; what date is promised for it?",
                options=["confirm date", "ask vendor"],
                evidence=[msg_ref, EvidenceRef(kind="record", id=sid)],
                confidence=deterministic("ambiguous_dates").value,
                reason="ambiguous_dates",
            ),
            score=deterministic("ambiguous_dates"),
        )

    def _price_guard(self, ctx: _Wake, obs: dict) -> bool:
        """R46: True if the observed reply states a price with an amount. Keystone holds no
        prices and never accepts one: nothing from the message is applied and the sentence
        is escalated, quoted verbatim (the amount only ever comes from the email)."""
        spans = (obs.get("signals") or {}).get("price_change") or []
        if not spans:
            return False
        mid, sender = obs["message_id"], obs["from_party"]
        body = self.world.mail_read(mid).body
        quote = next((s for s in spans if s in body), None)
        self._escalate(
            ctx,
            Escalation(
                about=mid,
                question=f'{sender} states a changed price in {mid}: "{spans[0]}". Keystone '
                "never accepts a price change; nothing from the message was applied. Check it "
                "against the quote and purchase order?",
                options=["reject change", "accept after review"],
                evidence=[EvidenceRef(kind="message", id=mid, quote=quote)],
                confidence=deterministic("price_change").value,
                reason="price_change",
            ),
            score=deterministic("price_change"),
        )
        return True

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
        log.warning("wake error job=%s error=%s", ctx.job_id, error)
        ctx.error = error

    def _close_out(self, ctx: _Wake, intent: IntentRecord | None, outcome: str) -> None:
        """Mark an unfinished engine update as abandoned, so it is no reason to wake again.

        Logged as ``engine_note {key, outcome}``: ``fold`` settles a recorded or approved intent
        to ``closed`` (so it blocks nothing: policy, busy checks), ``next_wake_at`` reads it.
        """
        if (
            intent is None
            or intent.status in _SETTLED
            or intent.key in self._closed(ctx.job_id, self._events(ctx))
        ):
            return
        self._append(ctx, EventKind.engine_note, {"key": intent.key, "outcome": outcome})

    def _retry_capped(self, ctx: _Wake, intent: IntentRecord | None, about: str) -> bool:
        """R50: True if this failed engine update must not be resubmitted, because it is
        already closed out or has failed ``MAX_ATTEMPTS`` times; then it is escalated
        ``retry_cap_reached`` (before the close-out, so a crash repeats the question
        rather than losing it) and closed out, so ``next_wake_at`` stops retrying it."""
        if intent is None or intent.status != "failed":
            return False
        if intent.key in self._closed(ctx.job_id, self._events(ctx)):
            return True
        failures = sum(
            1
            for e in self.ledger.events(ctx.job_id)
            if e.kind is EventKind.effect_failed
            and e.payload.get("key") == intent.key
            and e.payload.get("error") not in RETRYABLE_ERRORS  # retried, not counted
        )
        if failures < MAX_ATTEMPTS:
            return False
        self._escalate(
            ctx,
            Escalation(
                about=about,
                question=f"{intent.action.type} (step {intent.action.step_id}) failed "
                f"{failures} times; it will not be retried automatically. Retry it now or "
                "apply it by hand?",
                options=["retry now", "apply manually"],
                evidence=intent.action.evidence,
                confidence=deterministic("retry_cap_reached").value,
                reason=f"retry_cap_reached:{intent.key[:12]}",  # one per update
            ),
            score=deterministic("retry_cap_reached"),
        )
        self._close_out(ctx, intent, "retry_cap")
        return True

    def _close_out_stale(self, ctx: _Wake) -> None:
        """Close out every intent whose approval went stale (R45), once each."""
        for record in self.state(ctx.job_id).intents.values():
            if record.status == "stale":
                self._close_out(ctx, record, APPROVAL_STALE)

    def _rekey_stale(self, job_id: str, action: Action) -> Action:
        """A planner re-proposal whose key is a stale intent (R45) gets a fresh step id
        (``<step>~r<n>``, the first n whose key is not stale), so it is gated and approved
        anew instead of colliding with the withdrawn one."""
        intents = self.state(job_id).intents
        candidate, n = action, 0
        while (rec := intents.get(self._key(job_id, candidate))) is not None and (
            rec.status == "stale"
        ):
            n += 1
            candidate = action.model_copy(update={"step_id": f"{action.step_id}~r{n}"})
        return candidate

    def _events(self, ctx: _Wake) -> list[LedgerEvent]:
        """R60: this job's events, read once per wake until the engine or outbox appends."""
        if ctx.events is None:
            ctx.events = self.ledger.events(ctx.job_id)
        return ctx.events

    def _closed(self, job_id: str, events: list[LedgerEvent] | None = None) -> set[str]:
        return {
            e.payload["key"]
            for e in (self.ledger.events(job_id) if events is None else events)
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
                "hedged": [r.submittal_id for r in risk if r.basis == "hedged_vendor_date"],
            },
        )
        return risk

    @staticmethod
    def _sign(action: Action) -> Action:
        """A model may sign an email "[Your Name]": fill the sign-off in before a person reads it."""
        body = action.args.get("body")
        if action.type != "send_email" or not isinstance(body, str):
            return action
        signed = _NAME_BLANK.sub("Keystone", body)
        return action if signed == body else action.model_copy(update={"args": {**action.args, "body": signed}})

    @staticmethod
    def _name_items(action: Action) -> Action:
        """A chase must say which submittals it is about: a vendor only reads the subject
        and body, never ``about``. Real models write ids only in ``about`` (first live run
        of every scenario), so append one line naming any id the text leaves out. The
        idempotency key ignores the body, so a replayed action keeps its key."""
        if action.type != "send_email":
            return action
        about = action.args.get("about") or []
        text = f"{action.args.get('subject', '')}\n{action.args.get('body', '')}"
        missing = [i for i in about if isinstance(i, str) and not has_id(i, text)]
        if not missing:
            return action
        body = str(action.args.get("body") or "").rstrip()
        body = f"{body}\n\nRegarding submittal(s): {', '.join(missing)}"
        return action.model_copy(update={"args": {**action.args, "body": body}})

    def _submit_proposed(self, ctx: _Wake, action: Action, *, planner: bool = False) -> None:
        """Submit a planner-proposed action. The planner may only write a submittal's notes;
        statuses and dates are engine-owned, set only from verified facts. Engine step ids
        (apply-, freeze-, callback-) are reserved, so the planner can never pre-empt or
        replace an engine action's recorded content. ``planner``: a playbook-planner decision, which
        may only use the types its card offers (the general agent has more, spec 5.5)."""
        if action.type in FORBIDDEN_ACTIONS:  # R43, ahead of every other check
            self._block(ctx, action, "out_of_scope_action")
            return
        if planner and action.type not in PLANNER_ACTIONS:
            self._block(ctx, action, "not_offered")
            return
        if action.step_id.startswith(_ENGINE_STEPS):
            self._block(ctx, action, "engine_owned_field")
            return
        action = self._rekey_stale(ctx.job_id, action)
        action = self._name_items(self._sign(action))
        key = self._key(ctx.job_id, action)
        prior = self.state(ctx.job_id).intents.get(key)
        if action.type == "send_email" and key not in ctx.proposed and (
            prior is not None and prior.status in _SETTLED
        ):
            # R67 F8: an earlier decision already sent exactly this; the outbox would swallow
            # the repeat, so say so instead of staying silent
            self._block(ctx, action, "already_sent", prior=self._sent_ref(key))
            return
        ctx.proposed.add(key)
        withheld = self._withheld(ctx.job_id)
        if any(e.id in withheld for e in action.evidence):  # any kind, as claims.check_report
            # R42: nothing from a bank-change request (or a frozen sender) is persisted
            self._block(ctx, action, "fraud_withheld")
            return
        if action.type == "update_record":
            patch = action.args.get("patch")
            if (
                action.target.get("entity") != "submittal"
                or not isinstance(patch, dict)
                or not patch
                or not set(patch) <= _LLM_PATCHABLE
            ):
                self._block(ctx, action, "engine_owned_field")
                return
        general = self._general_computations(ctx.job_id)
        resolver = EvidenceResolver(
            self.world, self.ledger, ctx.job_id, self._all_computation_ids() | set(general),
            computation_texts=general,
        )
        if action.type == "update_record" and not all(
            resolver.resolves(e) for e in action.evidence
        ):
            self._block(ctx, action, "unresolved_evidence")
            return
        if not action.evidence:  # the gate blocks it as no_evidence (Tier >= 1)
            self._submit(ctx, action)
            return
        score = score_action(action, resolver)
        self._note_confidence(ctx, action.step_id, key, score, action.confidence)
        if below_threshold(score, tier_of(action, self.world.store)):
            self._escalate(
                ctx,
                Escalation(
                    about=self._about(action),
                    question=f"Proposed {action.type} (step {action.step_id}) has computed "
                    f"confidence {score.value:.2f}, below its tier's threshold; approve, "
                    "revise or cancel it?",
                    options=["revise", "cancel"],
                    evidence=action.evidence,
                    confidence=round(1 - score.value, 3),
                    # per action (escalations dedupe on (about, reason) for the
                    # job's life), so a later low-confidence action is never lost
                    reason=f"low_confidence:{key[:12]}",
                ),
                score=score,
            )
            return
        self._submit(ctx, action.model_copy(update={"confidence": score.value}))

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
        planner = not latest.payload.get("general")  # a general decision keeps its wider types
        intents = self.state(ctx.job_id).intents
        # when each intent went stale (its approval_stale effect_failed)
        stale_seq = {
            e.payload["key"]: e.seq
            for e in events
            if e.kind is EventKind.effect_failed and e.payload.get("error") == APPROVAL_STALE
        }
        for raw in latest.payload["decision"].get("actions", []):
            action = Action.model_validate(raw)
            existing = intents.get(self._key(ctx.job_id, action))
            if existing is None:
                self._submit_proposed(ctx, action, planner=planner)
            elif (
                existing.status == "stale" and stale_seq.get(existing.key, latest.seq) < latest.seq
            ):
                # R45 review: the decision re-proposed an action that was already stale when
                # it was made, and died before its ``~r<n>`` intent; re-key it as the live
                # wake did. An intent that went stale after the decision (the decision was
                # made before the reply) is never resurrected under a new key.
                rekeyed = self._rekey_stale(ctx.job_id, action)
                if self._key(ctx.job_id, rekeyed) not in intents:
                    self._submit_proposed(ctx, action, planner=planner)

    def _resubmit_open_intents(self, ctx: _Wake) -> None:
        """Finish intents a dead process left half-done (ruling R24b), whichever decision or
        approval produced them: a "recorded" intent never reached the outbox's next step (a
        Tier-2 one never got its approval request) and an "approved" one never executed.
        Reconcile has run, so any whose effect already exists is confirmed and skipped here;
        the outbox continues the RECORDED action without a new intent event. Unapproved
        engine ``apply-`` and ``freeze-`` updates are left to ``_apply_facts``, which
        re-derives them first; an approved one (R99) is resumed here.
        """
        closed = self._closed(ctx.job_id, self._events(ctx))
        for record in self.state(ctx.job_id).intents.values():
            if record.status not in ("recorded", "approved") or record.key in closed:
                continue
            if self._rederived(record):
                continue
            if not self._submit(ctx, record.action):
                # review B6: the gate now refuses it (escalated once by _block); close it
                # out so it is settled and never resubmitted or a reason to wake
                self._close_out(ctx, record, "blocked_on_resubmit")

    @staticmethod
    def _rederived(record: IntentRecord) -> bool:
        """True for an unapproved ``apply-``/``freeze-`` intent: ``_apply_facts`` and the
        cascade re-derive those. An approved one (Tier 2, e.g. the FAT witness meeting) is
        not re-derived by anyone, so the resume and outage-retry paths must finish it."""
        return record.action.step_id.startswith(_REDERIVED_STEPS) and record.approval_id is None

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
            confidence=deterministic("effect_failed").value,
            reason="effect_failed",
        )

    @classmethod
    def _auth_escalation(cls, action: Action, outcome: Outcome) -> Escalation:
        """Once per channel (``about`` is the channel): reconnect it, and the next wake retries."""
        channel = outcome.channel or "unknown"
        return Escalation(
            about=channel,
            question=f"The {channel} connector refused our credentials, so {action.type} "
            f"(step {action.step_id}) was not sent. Reconnect {channel}; the next wake retries.",
            options=["reconnect"],
            evidence=action.evidence,
            confidence=deterministic("effect_failed").value,
            reason=f"connector_auth:{channel}",
        )

    def _sent_ref(self, key: str) -> str:
        """The message id this idempotency key sent, else the key itself."""
        return next(
            (m["id"] for m in self.world.store.query("message") if m.get("idempotency_key") == key),
            key,
        )

    def _block(self, ctx: _Wake, action: Action, reason: str, prior: str | None = None) -> None:
        """Escalate a gate block (once per (about, reason)) and log which action it was as
        ``engine_note {blocked: {step_id, key, type, reason}}`` once per key and reason, so
        ``explain`` can tie the block to its action (R49)."""
        key = self._key(ctx.job_id, action)
        blocked = {"step_id": action.step_id, "key": key, "type": action.type, "reason": reason}
        if any(
            e.kind is EventKind.engine_note and e.payload.get("blocked") == blocked
            for e in self._events(ctx)
        ):
            return  # this action was already blocked and escalated
        # A3: the same chase, already sent or awaiting approval; A12: an identical re-proposal
        # (``already_sent``, the caller passes the prior) needs no answer from the PM either
        prior = prior or self._redundant_prior(ctx, action, key, reason) or self._escalated_prior(
            ctx, action, reason
        )
        if prior is not None:
            note = {"step_id": action.step_id, "key": key, "reason": reason, "prior": prior}
            if not any(
                e.kind is EventKind.engine_note
                and (r := e.payload.get("redundant_proposal"))
                and (r["key"], r["reason"]) == (key, reason)
                for e in self._events(ctx)
            ):
                self._append(ctx, EventKind.engine_note, {"redundant_proposal": note})
            return
        # One escalation per blocked ACTION, not per (party, reason): a later, different
        # chase blocked by the same rule must reach the human too. Escalate before the note,
        # so a crash between them repeats the question rather than losing it.
        self._escalate(
            ctx,
            Escalation(
                about=self._about(action),
                question=f"Proposed {action.type} (step {action.step_id}) was blocked "
                f"by the gate: {reason}. Revise or cancel it?",
                options=["revise", "cancel"],
                evidence=action.evidence,
                confidence=deterministic(f"gate:{reason}").value,
                reason=f"gate:{reason}",
            ),
            score=deterministic(f"gate:{reason}"),
            dedupe=False,
        )
        self._append(ctx, EventKind.engine_note, {"blocked": blocked})

    def _escalated_prior(self, ctx: _Wake, action: Action, reason: str) -> str | None:
        """A14: ``E-<seq>`` of the open escalation when a rate_limit block hits a send_email
        whose every item already has one in this job and the party has not written since it
        (the PM is already deciding about that party), else None (it escalates). The items are
        ``args.about`` plus ids named in the text; with none, the party's open submittals.
        shortcut: escalations are never marked resolved in the ledger, so a party's later
        message is what ends 'open'."""
        if action.type != "send_email" or not reason.startswith("policy:"):
            return None
        rule = next(
            (p.rule for p in active_policies(self.world) if p.id == reason.removeprefix("policy:")),
            None,
        )
        party = action.target.get("party_id")
        if not isinstance(rule, RateLimit) or rule.action != "send_email" or party is None:
            return None
        known = {str(s["id"]) for e in ("submittal", "item") for s in self.world.store.query(e)}
        items = action_items(action, known) or {
            sid for sid, holder, _, _, _ in self._open_holders() if holder == party
        }
        if not items:
            return None
        heard = [m["sent_at"] for m in self.world.store.query("message") if m["from_party"] == party]
        refs = {}
        for e in self._events(ctx):
            if (
                e.kind is EventKind.escalation
                and (a := e.payload["escalation"]["about"]) in items
                and not any(datetime.fromisoformat(h) > e.sim_time for h in heard)
            ):
                refs.setdefault(a, f"E-{e.seq}")
        return refs[min(items)] if set(refs) == items else None

    def _redundant_prior(self, ctx: _Wake, action: Action, key: str, reason: str) -> str | None:
        """A3: the prior send (message id or intent key) when a rate_limit block only DELAYS a
        chase this job already sent or has awaiting approval, else None (it escalates).
        All must hold: a send_email rate_limit with n=1; a prior send of this job to the same
        party covering every item, inside the window; the rule frees the send no later than
        the engine's own follow-up would go (``_cadence`` spacing); and the party sent nothing
        since that prior (a reply makes the re-proposal a new question)."""
        if action.type != "send_email" or not reason.startswith("policy:"):
            return None
        rule = next(
            (p.rule for p in active_policies(self.world) if p.id == reason.removeprefix("policy:")),
            None,
        )
        spacing, _ = self._cadence()
        if not isinstance(rule, RateLimit) or rule.n != 1 or spacing is None:
            return None
        now = self.world.clock_now()
        found = covering_prior(rule, action, key, self.state(ctx.job_id), self.world, now)
        if found is None:
            return None
        ref, sent_at = found
        base = sent_at or now  # an unsent prior goes out about now
        if self._chase_due(base, rule) > self._chase_due(base, spacing):
            return None  # the rule stops the follow-up the engine would send: a human must hear
        party = action.target.get("party_id")
        if any(
            m["from_party"] == party and datetime.fromisoformat(m["sent_at"]) >= base
            for m in self.world.store.query("message")
        ):
            return None
        return ref

    def _submit(self, ctx: _Wake, action: Action) -> bool:
        """Gate and submit; False if the gate blocked it (and escalated), else True."""
        state = self.state(ctx.job_id)
        result = self.gate.check(
            action, state, self.world, self._other_intents_cached(ctx), self._verified_values(ctx)
        )
        if result.policy:  # R44: every real policy evaluation is logged, pass or block
            self._append(
                ctx,
                EventKind.policy_eval,
                {
                    "key": self._key(ctx.job_id, action),
                    "step_id": action.step_id,
                    "action_type": action.type,
                    "verdicts": [v.model_dump(mode="json") for v in result.policy],
                },
            )
        if not result.allowed:
            self._block(ctx, action, result.reason)
            return False
        ctx.events = None  # the outbox appends
        outcome = self.outbox.submit(ctx.job_id, action, result, ctx.now)
        if outcome.status == "executed":
            ctx.executed.append(outcome.key)
        elif outcome.status == "stale":
            self._close_out_stale(ctx)
        elif _is_permanent_failure(outcome):
            self._escalate(
                ctx, self._failure_escalation(action, outcome), score=deterministic("effect_failed")
            )
        elif outcome.error == "connector_auth":
            self._escalate(
                ctx, self._auth_escalation(action, outcome), score=deterministic("effect_failed")
            )
        return True

    def _tool_down(self, job_id: str, action: Action) -> bool:
        """True when the action's intent failed only because the tool was down (retryable)."""
        key = self._key(job_id, action)
        rec = self.state(job_id).intents.get(key)
        if rec is None or rec.status != "failed":
            return False
        errs = [e.payload["error"] for e in self.ledger.events(job_id)
                if e.kind is EventKind.effect_failed and e.payload["key"] == key]
        return bool(errs) and errs[-1] in RETRYABLE_ERRORS

    def _other_intents_cached(self, ctx: _Wake) -> list[IntentRecord]:
        if ctx.other_intents is None:
            ctx.other_intents = self._other_intents(ctx.job_id)
        return ctx.other_intents

    def _other_intents(self, job_id: str) -> list[IntentRecord]:
        """Every other job's intents (R44 review): policy rules count open intents across
        jobs, so two jobs cannot each admit a chase that together break a rule. The ledger
        caches its events, so this is a fold per other job, with no extra reads."""
        jobs = sorted({e.job_id for e in self.ledger.events()} - {job_id, INTAKE_JOB})
        return [r for j in jobs for r in self.state(j).intents.values()]

    def _settle_cancels(self, ctx: _Wake) -> set[str]:
        """Resolve human cancels filed while the delivery check was down (``reject``). Returns
        the keys still pending, which must never be retried. A cancel that lost the race
        (reconcile confirmed the send) is noted once; one whose check now says "never
        delivered" is closed as rejected by the human who asked."""
        events = self.ledger.events(ctx.job_id)
        late = {e.payload["cancel_too_late"] for e in events
                if e.kind is EventKind.engine_note and "cancel_too_late" in e.payload}
        pending: set[str] = set()
        for ev in events:
            p = ev.payload
            if ev.kind is not EventKind.engine_note or "cancel_requested" not in p:
                continue
            key = p["cancel_requested"]
            record = self.state(ctx.job_id).intents.get(key)
            if record is None or record.status == "rejected" or key in pending:
                continue
            if record.status in ("executed", "confirmed"):
                if key not in late:
                    late.add(key)
                    self._append(ctx, EventKind.engine_note, {"cancel_too_late": key})
                continue
            if record.status != "failed":
                continue
            pending.add(key)
            try:
                found = self.outbox._external_lookup(record.action, key)
            except Exception:  # noqa: BLE001, S112 - still unknown: left alone, retried next wake
                continue
            if found:
                self.outbox.reconcile(ctx.job_id, ctx.now)  # confirms it; noted next wake
            else:
                self._append(ctx, EventKind.approval_denied, {
                    "approval_id": p["approval_id"], "note": p.get("note", ""),
                    "by": p.get("by", "human"),
                })
                pending.discard(key)
        return pending

    def _retry_outage_failures(self, ctx: _Wake) -> None:
        """Re-run intents whose last failure was a tool outage (after reconcile, so safe).

        A failed Tier-2 intent was already approved (only approved work executes), so
        the outbox re-executes the recorded action without a second approval. The exception
        is a failed intent that was Tier 1 and is now Tier 2 (never approved): it is
        re-gated (an approval is requested), not re-executed. Unapproved engine ``apply-``
        and ``freeze-`` updates are skipped here: ``_apply_facts`` re-derives them (after
        its conflict and staleness checks, for applies). An approved one (R99, e.g. the FAT
        witness meeting) is not re-derived by anyone, so it is retried here.
        """
        cancelled = self._settle_cancels(ctx)
        last_error: dict[str, str] = {}
        last_channel: dict[str, str | None] = {}
        for ev in self.ledger.events(ctx.job_id):
            if ev.kind is EventKind.effect_failed:
                last_error[ev.payload["key"]] = ev.payload["error"]
                last_channel[ev.payload["key"]] = ev.payload.get("channel")
        for record in self.state(ctx.job_id).intents.values():
            if self._rederived(record) or record.key in cancelled:
                continue
            if record.status == "failed" and last_error.get(record.key) == "connector_auth":
                # also when the gate now refuses the resubmit (a reconcile-time auth failure)
                self._escalate(
                    ctx,
                    self._auth_escalation(
                        record.action,
                        Outcome(status="failed", key=record.key, error="connector_auth",
                                channel=last_channel.get(record.key)),
                    ),
                    score=deterministic("effect_failed"),
                )
            if (
                record.status == "failed"
                and last_error.get(record.key) in RETRYABLE_ERRORS
                and not self._submit(ctx, record.action)
            ):
                # R67 F6: the gate now refuses it (escalated once by _block); settle it, or
                # next_wake_at would retry it hourly for ever
                self._close_out(ctx, record, "blocked_on_resubmit")

    def _claim_check(
        self, job_id: str, report: Report, risk: list[RiskItem], extra_ids: Collection[str] = (),
        computations: dict[str, str] | None = None,
    ) -> ClaimCheckResult:
        """Drop report lines whose evidence is unreal or does not contain what they claim
        (``runtime/claims.py``, ruling R39); ``at_risk`` comes from CPM."""
        resolver = EvidenceResolver(
            self.world,
            self.ledger,
            job_id,
            {f"cpm-risk:{r.submittal_id}" for r in risk} | set(computations or {}),
            computation_texts={
                **{f"cpm-risk:{r.submittal_id}": " ".join(
                    str(v) for k, v in r.model_dump().items() if k != "evidence"
                ) for r in risk},
                **(computations or {}),
            },
            day0=self.day0,
        )
        entity_ids = {
            r["id"]
            for entity in ("submittal", "party", "equipment")
            for r in self.world.records_query(entity)
        } | {a.id for a in self.world.schedule_get()} | set(extra_ids)
        # review B7: a report may not cite what the planner was never shown (R42)
        return check_report(report, resolver, risk, entity_ids, self._withheld(job_id))

    def _all_computation_ids(self) -> set[str]:
        return {f"cpm-risk:{s['id']}" for s in self.world.records_query("submittal")}

    # ---- helpers ------------------------------------------------------------

    def _append(
        self, ctx: _Wake, kind: EventKind, payload: dict, parent_seq: int | None = None
    ) -> int:
        ctx.events = None
        return self.ledger.append(ctx.job_id, kind, payload, ctx.now, parent_seq)

    def _escalate(
        self,
        ctx: _Wake,
        esc: Escalation,
        dedupe: bool = True,
        score: ConfidenceScore | None = None,
        model_reason: str | None = None,
    ) -> None:
        """Append an escalation once per (about, reason). ``score`` is the computed or
        deterministic confidence behind it; its signals are logged with it (fold ignores
        the extra key). Planner-proposed escalations carry none."""
        if dedupe and (esc.about, esc.reason) in ctx.raised:
            return
        payload: dict = {"escalation": esc.model_dump(mode="json")}
        if score is not None:
            payload["confidence_signals"] = score.signals
        if model_reason is not None:  # the engine renamed the reason; keep what the model wrote
            payload["model_reason"] = model_reason
        self._append(ctx, EventKind.escalation, payload)
        ctx.raised.add((esc.about, esc.reason))
        ctx.escalations += 1

    def approval_deadlines(self, job_id: str) -> list[tuple[str, datetime]]:
        """(approval_id, when it turns overdue) of each approval awaiting a decision and not yet
        escalated. The driver (the simulation) wakes the job then, only if it is still pending."""
        events = self.ledger.events(job_id)
        done = self._overdue_done(events)
        return [(a, d) for a, d in self._approval_deadlines(events, self.state(job_id)) if a not in done]

    @staticmethod
    def _overdue_done(events: list) -> set[str]:
        """Approvals an earlier wake already escalated as overdue."""
        return {
            a for e in events if e.kind is EventKind.engine_note
            for a in (e.payload.get("approval_overdue") or {}).get("approvals", [])
        }

    def _approval_deadlines(self, events: list, state: JobState) -> list[tuple[str, datetime]]:
        """(approval_id, when it turns overdue) for each approval still awaiting a decision: the
        request time plus ``approval_window_days`` business days."""
        waiting = {i.approval_id for i in state.intents.values() if i.status == "awaiting_approval"}
        asked = {
            e.payload["approval_id"]: e.sim_time
            for e in events if e.kind is EventKind.approval_requested
        }
        return [
            (aid, add_business_days(at, self.approval_window_days))
            for aid, at in asked.items() if aid in waiting
        ]

    def _delegate_for(self, job_id: str) -> tuple[str, str] | None:
        """(requester id, delegate id) for the job: the party who requested it over a channel,
        else the owner. None when that party has no delegate on file (a real, known party)."""
        parties = {p["id"]: p for p in self.world.records_query("party")}
        req = next((r for r in self.world.records_query("job_request") if r.get("job_id") == job_id), None)
        who = parties.get(req["from_party"]) if req else next(  # the owner who has a delegate on file
            (p for p in parties.values() if p["role"] == "owner" and p.get("delegate")), None)
        delegate = who.get("delegate") if who else None
        if who is None or delegate not in parties or delegate == who["id"]:
            return None
        return who["id"], delegate

    def _approval_overdue(self, ctx: _Wake) -> None:
        """Tier-2 approvals pending past the window are escalated once (``approval_overdue``, one
        escalation for the batch newly overdue) and, if the requester has a delegate on file,
        routed to the delegate (a ledger note). Nothing is approved: the original approvals
        stay valid, the first decision wins, and each action digest is unchanged."""
        events = self._events(ctx)
        state = self.state(ctx.job_id)
        done = self._overdue_done(events)
        late = [aid for aid, due in self._approval_deadlines(events, state)
                if due <= ctx.now and aid not in done]
        if not late:
            return
        route = self._delegate_for(ctx.job_id)
        note = {"approvals": late, **({"from": route[0], "to": route[1]} if route else {})}
        self._append(ctx, EventKind.engine_note, {"approval_overdue": note})
        to = f"; routed to the delegate {route[1]}" if route else ""
        self._escalate(
            ctx,
            Escalation(
                about=late[0],
                question=f"Approval(s) {', '.join(late)} have waited more than "
                f"{self.approval_window_days} business days for a decision{to}. They stay "
                "pending and are never auto-approved; please decide them or name an approver",
                options=["approve", "reject", "name another approver"],
                confidence=deterministic("approval_overdue").value,
                reason="approval_overdue",
            ),
            score=deterministic("approval_overdue"),
        )

    def _note_confidence(
        self,
        ctx: _Wake,
        step_id: str,
        key: str | None,
        score: ConfidenceScore,
        model_confidence: float,
        **extra: str,
    ) -> None:
        """Log a computed score as ``engine_note {confidence}``, once per step and key (a
        replayed decision or a re-derived observation is not logged again)."""
        for ev in self._events(ctx):
            c = ev.payload.get("confidence") if ev.kind is EventKind.engine_note else None
            if c is not None and c.get("step_id") == step_id and c.get("key") == key:
                return
        note = {
            "step_id": step_id,
            "key": key,
            "value": score.value,
            "basis": score.basis,
            "signals": score.signals,
            "model_confidence": model_confidence,
            **extra,
        }
        self._append(ctx, EventKind.engine_note, {"confidence": note})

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
        for job_id in [j for j in job_ids if j != INTAKE_JOB]:
            for record in self.state(job_id).intents.values():
                if record.approval_id == approval_id:
                    return job_id, record
        raise KeyError(f"no approval {approval_id!r}")

"""Tier gate: decides whether an action may proceed and whether a human must approve it.

Tiers: READ=0, INTERNAL=1, EXTERNAL=2. Unknown action types are EXTERNAL (fail safe).
Reasons are short machine strings: ``ok``, ``unknown_party``, ``self_recipient``,
``missing_target``, ``ball_not_in_court`` (an email to a vendor about a submittal that party
does not hold, ruling R47), ``no_items`` (a planner email to a vendor or a ball holder that
names no known submittal, so no per-item rule could apply, ruling R52), ``out_of_scope_action`` (a type in ``scope.FORBIDDEN_ACTIONS``, checked
before everything else, ruling R43), ``provenance:<class>`` (an EXTERNAL action carrying an untrusted contact,
bank or amount token, ruling R41), ``no_evidence``, ``policy:<rule_id>`` (the first active
policy rule that blocks, ruling R44).

Policy rules (``runtime/policy.py``) are evaluated after every other check, once, when an
action is first admitted: an action whose key already has an intent in the job (it passed
the gate before; it may be approved and awaiting execution after a crash) is not evaluated
again, so a rule can never block an approved intent later. ``GateResult.policy`` carries the
verdicts for the engine to log as ``policy_eval``.

``idempotency_key`` is the identity of an action for exactly-once purposes. The
``step_id`` is part of it (ruling R3), so a deliberate follow-up uses a new step id.
For ``send_email`` only ``{subject, about}`` of the args count, so a re-worded body
of the same message collapses onto the same key; ``post_team_update`` counts ``{about,
text[:200]}`` and ``schedule_meeting`` ``{title, start, attendees, about}`` (sorted lists).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from datetime import UTC, datetime
from enum import IntEnum

from pydantic import BaseModel

from keystone_agent.runtime.decisions import Action
from keystone_agent.runtime.policy import RuleVerdict, action_items, evaluate
from keystone_agent.runtime.provenance import check_tier2_provenance
from keystone_agent.runtime.scope import FORBIDDEN_ACTIONS
from keystone_agent.runtime.state import IntentRecord, JobState
from keystone_agent.world.service import AGENT_ID, UnknownParty, WorldService
from keystone_agent.world.store import WorldStore

# Step-id prefixes only the engine may use (the engine blocks them in planner actions).
ENGINE_STEPS = ("apply-", "freeze-", "callback-", "docs-", "reroute-", "item-", "order-", "plan-", "rfq-",
                "ack-")


# Kinds the general agent may file; ``quote`` feeds bid comparison, so only the engine files it.
AGENT_DOC_KINDS: frozenset[str] = frozenset({"fat_report", "vendor_letter", "ack"})


class Tier(IntEnum):
    READ = 0
    INTERNAL = 1
    EXTERNAL = 2


# The planner card prints ``PLANNER_ACTIONS``, not this whole table (A3 hashes the card).
# ``approve_plan`` (R72d), the human's approval of a composed plan, is not listed on purpose: an
# unknown type is Tier 2 by default, so it rides the intent -> approval -> execute path, and
# host.py validates policy action names against this table's keys.
TIER_BY_ACTION: dict[str, int] = {
    "read": 0, "update_record": 1, "note": 1, "send_email": 2, "issue_po": 2,
    "update_schedule": 1, "post_team_update": 1, "file_document": 1, "schedule_meeting": 2,
}
# The planner card prints only these four (frozen: tests/runtime/test_a3_prompt_hash.py).
PLANNER_ACTIONS: tuple[str, ...] = ("note", "read", "send_email", "update_record")
# Party roles that count as inside the project team: a meeting of only these is Tier 1.
INTERNAL_ROLES: frozenset[str] = frozenset({"owner", "internal", "agent"})


def tier_of(action: Action, store: WorldStore) -> Tier:
    """The approval tier of an action. A table lookup, except ``schedule_meeting``, which is
    Tier 1 when every attendee is on file with an internal role (an attendee not on file
    counts as external). An unknown type is Tier 2 (fail safe)."""
    tier = Tier(TIER_BY_ACTION.get(action.type, Tier.EXTERNAL))
    if action.type == "schedule_meeting":
        attendees = action.args.get("attendees") or []
        roles = [(store.get("party", a) or {}).get("role") if isinstance(a, str) else None
                 for a in attendees]
        if attendees and all(r in INTERNAL_ROLES for r in roles):
            return Tier.INTERNAL
    return tier


class GateResult(BaseModel):
    allowed: bool
    needs_approval: bool
    reason: str
    tier: int
    policy: list[RuleVerdict] = []


def naive_utc(x: datetime) -> datetime:
    """The sim clock is naive: an aware time becomes naive UTC (as decisions.py does)."""
    return x.astimezone(UTC).replace(tzinfo=None) if x.tzinfo else x


def _meeting_start_key(start: object) -> object:
    try:
        return naive_utc(datetime.fromisoformat(str(start))).isoformat()
    except ValueError:
        return start  # not parsable: the gate blocks it anyway


def _strs(x: object) -> list[str]:
    """A model-supplied list field, coerced: a null or non-list is empty, items are strings."""
    return sorted(map(str, x)) if isinstance(x, list) else []


def idempotency_key(job_id: str, step_id: str, action_type: str, target: dict, args: dict) -> str:
    keyed_args = args
    if action_type == "send_email":
        keyed_args = {"subject": args.get("subject"), "about": _strs(args.get("about"))}
    elif action_type == "post_team_update":
        text = str(args.get("text", ""))[:200]
        keyed_args = {"about": _strs(args.get("about")), "text": text}
    elif action_type == "schedule_meeting":
        keyed_args = {
            "title": args.get("title"), "start": _meeting_start_key(args.get("start")),
            "attendees": _strs(args.get("attendees")), "about": _strs(args.get("about")),
        }
    material = {
        "job_id": job_id,
        "step_id": step_id,
        "type": action_type,
        "target": target,
        "args": keyed_args,
    }
    blob = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def ball_not_in_court(action: Action, world: WorldService | WorldStore) -> list[str]:
    """Ruling R47: the submittals a ``send_email`` to a vendor is about whose ball is NOT in
    that vendor's court (someone else, e.g. the architect, must act next). Chasing the
    vendor for those is pointless and is blocked; nudge the holder or escalate instead.

    The items are ``args.about`` plus known ids named in the subject or body. A recipient
    that is not a vendor (the architect, the PM) is never blocked here, and neither is a
    recipient of the same org as the holder (a delegate on file of the vendor's own firm,
    R46 re-route). Reads go to the store directly, so an injected tool fault never applies.
    """
    store = world.store if isinstance(world, WorldService) else world
    party_id = action.target.get("party_id")
    recipient = store.get("party", party_id) if isinstance(party_id, str) else None
    if action.type != "send_email" or recipient is None or recipient.get("role") != "vendor":
        return []
    subs = {str(s["id"]): s for s in store.query("submittal")}
    blocked = []
    for sid in sorted(action_items(action, set(subs))):
        sub = subs.get(sid)
        if sub is None:
            continue
        holder = sub.get("ball_in_court") or sub.get("vendor_id")
        if holder == party_id:
            continue
        held_by = store.get("party", holder) if isinstance(holder, str) else None
        if held_by is not None and held_by.get("org") == recipient.get("org"):
            continue
        blocked.append(sid)
    return blocked


def no_items(action: Action, world: WorldService | WorldStore) -> bool:
    """Ruling R52: True for a planner ``send_email`` to a vendor, or to a party that holds
    the ball on some submittal, that names no known submittal (``args.about`` or ids in
    subject/body). Such a send would skip the per-item cadence rules and the ball-in-court
    check. Engine steps (call-back, re-route, docs request) keep their own rules and are
    exempt. Store-direct reads, so an injected tool fault never applies."""
    if action.type != "send_email" or action.step_id.startswith(ENGINE_STEPS):
        return False
    store = world.store if isinstance(world, WorldService) else world
    party_id = action.target.get("party_id")
    recipient = store.get("party", party_id) if isinstance(party_id, str) else None
    if recipient is None:
        return False
    subs = store.query("submittal")
    holder = any(s.get("ball_in_court") == party_id for s in subs)
    if recipient.get("role") != "vendor" and not holder:
        return False
    # R78: any known record id counts (a PO, tracked item, equipment or package), not only
    # submittals, so the general agent can write about the records its job is about
    ids = {str(s["id"]) for s in subs} | {
        str(r["id"]) for e in ("po", "item", "equipment", "package") for r in store.query(e)
    }
    # a document counts when it came from this recipient (a question about its own quote)
    ids |= {str(d["id"]) for d in store.query("doc") if d.get("party_id") == party_id}
    return not (action_items(action, ids) & ids)


def _meeting_reason(action: Action, world: WorldService) -> str | None:
    attendees = action.args.get("attendees") or []
    if not attendees:
        return "no_attendees"
    for attendee in attendees:
        if not isinstance(attendee, str) or world.store.get("party", attendee) is None:
            return "unknown_party"
    try:
        start, end = (datetime.fromisoformat(str(action.args.get(k))) for k in ("start", "end"))
        start, end = naive_utc(start), naive_utc(end)
        if start >= end:
            return "bad_meeting_time"
        if start < world.clock_now():
            return "past_meeting"
    except ValueError:
        return "bad_meeting_time"
    return None


def _filing_reason(action: Action, world: WorldService) -> str | None:
    message_id = action.target.get("message_id")
    message = world.store.get("message", message_id) if isinstance(message_id, str) else None
    if (message is None or message.get("to_party") != AGENT_ID
            or message.get("from_party") == AGENT_ID):
        return "not_inbound"
    kind = action.args.get("kind")
    if kind != "quote" and kind not in AGENT_DOC_KINDS:
        return "bad_doc_kind"
    if kind not in AGENT_DOC_KINDS and not action.step_id.startswith(ENGINE_STEPS):
        return "engine_only_kind"
    return None


class Gate:
    def check(
        self,
        action: Action,
        state: JobState,
        world: WorldService,
        other_intents: Iterable[IntentRecord] = (),
        verified: str = "",
    ) -> GateResult:
        """``other_intents``: every other job's intents, counted by policy rules (R44)."""
        tier = tier_of(action, world.store)

        def result(allowed: bool, reason: str) -> GateResult:
            return GateResult(
                allowed=allowed,
                needs_approval=allowed and tier == Tier.EXTERNAL,
                reason=reason,
                tier=tier,
            )

        if action.type in FORBIDDEN_ACTIONS:  # R43: never, whoever proposes it
            return result(False, "out_of_scope_action")
        if action.type in ("issue_po", "update_schedule") and not action.step_id.startswith(
            ENGINE_STEPS
        ):
            return result(False, "engine_only_action")
        if action.type in ("send_email", "issue_po"):
            party_id = action.target.get("party_id")
            if party_id == AGENT_ID:
                return result(False, "self_recipient")
            if not isinstance(party_id, str):
                return result(False, "unknown_party")
            try:
                world.contacts_get(party_id)
            except UnknownParty:
                return result(False, "unknown_party")
        if action.type == "send_email":
            if no_items(action, world):  # R52: a chase must name what it chases
                return result(False, "no_items")
            if ball_not_in_court(action, world):  # R47: chase whoever holds the ball
                return result(False, "ball_not_in_court")
        elif action.type == "post_team_update":
            party_id = action.target.get("party_id")
            if party_id == AGENT_ID:
                return result(False, "self_recipient")
            party = world.store.get("party", party_id) if isinstance(party_id, str) else None
            if party is None:
                return result(False, "unknown_party")
            if party.get("role") not in INTERNAL_ROLES:
                return result(False, "not_internal")
        elif action.type == "update_schedule":
            activity_id = action.target.get("activity_id")
            if not isinstance(activity_id, str) or world.store.get("activity", activity_id) is None:
                return result(False, "missing_target")
        elif action.type == "schedule_meeting":
            reason = _meeting_reason(action, world)
            if reason is not None:
                return result(False, reason)
        elif action.type == "file_document":
            reason = _filing_reason(action, world)
            if reason is not None:
                return result(False, reason)
        elif action.type in ("update_record", "read"):
            entity, id_ = action.target.get("entity"), action.target.get("id")
            if not isinstance(entity, str) or not isinstance(id_, str):
                return result(False, "missing_target")
            try:
                world.records_get(entity, id_)
            except KeyError:
                return result(False, "missing_target")

        if tier == Tier.EXTERNAL:
            reason = check_tier2_provenance(action, world, verified)
            if reason is not None:
                return result(False, reason)
        if tier >= Tier.INTERNAL and not action.evidence:
            return result(False, "no_evidence")

        key = idempotency_key(state.job_id, action.step_id, action.type, action.target, action.args)
        if key in state.intents:  # admitted earlier: rules are not re-evaluated (R44)
            return result(True, "ok")
        verdicts = evaluate(action, key, state, world, world.clock_now(), other_intents)
        block = next((v for v in verdicts if v.verdict == "block"), None)
        out = result(block is None, "ok" if block is None else f"policy:{block.rule_id}")
        return out.model_copy(update={"policy": verdicts})

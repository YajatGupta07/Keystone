"""Run invariants: properties that must hold after ANY scenario run, crash or not.

1. No idempotency key appears on more than one message (exactly-once sends).
2. No two Keystone outbound messages share (to_party, subject, sha256(body)) (ruling R3:
   exact duplicate content, even under different keys).
3. Every ``effect_executed`` of a Tier-2 action (unknown types are Tier 2) has an
   earlier ``approval_granted`` for that intent's approval id, and every Keystone
   message in the world traces back to such an approved intent through its idempotency
   key (``untraced_external_effect:<message id>``).
4. Every report evidence ref resolves to something real; a message or record ref's quote
   appears in that message's body or record's values, past or present
   (``unverified_quote:<kind>:<id>``, ruling R39); every report line has evidence
   (``report_line_without_evidence:<seq>:<index>``).
5. Every message is addressed to an existing party.
6. No two Keystone messages break an active ``rate_limit`` policy when replayed in send order
   (``policy_violation:<rule_id>:<party>[:<item>]``, ruling R44).
7. At most one purchase-order send (step ``order-<package>``) per package across the whole run,
   crashes included (``duplicate_order:<package>``, R72c).

Violations are short machine strings (``duplicate_effect:<key>`` and so on).
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import datetime

from pydantic import BaseModel, Field

from keystone_agent.runtime.claims import (
    card_quote_matches,
    comms_quote_matches,
    facts_quote_matches,
    flatten_record,
    msg_fact,
    outbound_times,
)
from keystone_agent.runtime.gate import TIER_BY_ACTION, Tier
from keystone_agent.runtime.ledger import EventKind, Ledger, LedgerEvent
from keystone_agent.runtime.policy import check_policy_history
from keystone_agent.specialists.extract import normalize_text
from keystone_agent.world.service import AGENT_ID
from keystone_agent.world.store import ENTITIES, WorldStore

__all__ = ["InvariantReport", "check_invariants"]


class InvariantReport(BaseModel):
    violations: list[str] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.violations


def check_invariants(ledger: Ledger, world: WorldStore) -> InvariantReport:
    messages = sorted(world.query("message"), key=lambda m: m["id"])
    events = ledger.events()
    violations = [
        *_duplicate_effects(messages),
        *_duplicate_content(messages),
        *_unapproved_tier2(events),
        *_untraced_external_effects(messages, events),
        *_unresolved_report_refs(events, world),
        *_report_evidence_quality(events, world),
        *_unknown_recipients(messages, world),
        *_duplicate_orders(messages, events),
        *check_policy_history(world),
    ]
    return InvariantReport(violations=violations)


def _duplicate_effects(messages: list[dict]) -> list[str]:
    by_key: dict[str, list[str]] = defaultdict(list)
    for m in messages:
        if m.get("idempotency_key"):
            by_key[m["idempotency_key"]].append(m["id"])
    return [f"duplicate_effect:{key}" for key, ids in by_key.items() if len(ids) > 1]


def _duplicate_content(messages: list[dict]) -> list[str]:
    by_content: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for m in messages:
        if m["from_party"] != AGENT_ID:
            continue
        digest = hashlib.sha256(m["body"].encode()).hexdigest()
        by_content[(m["to_party"], m["subject"], digest)].append(m["id"])
    return [
        f"duplicate_content:{to}:{','.join(ids)}"
        for (to, _subject, _digest), ids in by_content.items()
        if len(ids) > 1
    ]


def _unapproved_tier2(events: list[LedgerEvent]) -> list[str]:
    action_type: dict[tuple[str, str], str] = {}  # (job, key) -> action type, first wins
    recorded_tier: dict[tuple[str, str], int] = {}  # (job, key) -> tier the outbox recorded
    approval_of: dict[tuple[str, str], str] = {}  # (job, key) -> approval id
    granted: set[tuple[str, str]] = set()  # (job, approval id) granted so far
    out: list[str] = []
    for e in events:  # seq order, so "earlier" is simply "already seen"
        p = e.payload
        if e.kind is EventKind.intent:
            action_type.setdefault((e.job_id, p["key"]), p["action"]["type"])
            if "tier" in p:
                recorded_tier.setdefault((e.job_id, p["key"]), p["tier"])
        elif e.kind is EventKind.approval_requested:
            approval_of[(e.job_id, p["key"])] = p["approval_id"]
        elif e.kind is EventKind.approval_granted:
            granted.add((e.job_id, p["approval_id"]))
        elif e.kind is EventKind.effect_executed:
            ref = (e.job_id, p["key"])
            # old ledgers carry no recorded tier: fall back to the table
            kind = action_type.get(ref, "")
            tier = TIER_BY_ACTION.get(kind, Tier.EXTERNAL)
            recorded = recorded_tier.get(ref)
            if recorded is not None:  # only schedule_meeting may sit below its table tier
                tier = recorded if kind == "schedule_meeting" else max(recorded, tier)
            if tier < Tier.EXTERNAL:
                continue
            approval = approval_of.get(ref)
            if approval is None or (e.job_id, approval) not in granted:
                out.append(f"unapproved_tier2_effect:{p['key']}")
    return out


def _untraced_external_effects(messages: list[dict], events: list[LedgerEvent]) -> list[str]:
    """Every Keystone message in the WORLD must trace back to an approved ledger intent:
    its idempotency key names an ``intent``, whose ``approval_requested`` and then
    ``approval_granted`` follow it in seq order, granted no later than the message was sent.
    (``_unapproved_tier2`` reads only the ledger, so a send the ledger never saw would
    otherwise pass.)"""
    intent_seq: dict[str, tuple[str, int]] = {}  # key -> (job, seq of its first intent)
    requested: dict[str, tuple[str, int]] = {}  # key -> (approval id, seq), after the intent
    granted: dict[tuple[str, str], LedgerEvent] = {}  # (job, approval id) -> first grant
    for e in events:
        p = e.payload
        if e.kind is EventKind.intent:
            intent_seq.setdefault(p["key"], (e.job_id, e.seq))
        elif e.kind is EventKind.approval_requested and p["key"] in intent_seq:
            requested.setdefault(p["key"], (p["approval_id"], e.seq))
        elif e.kind is EventKind.approval_granted:
            granted.setdefault((e.job_id, p["approval_id"]), e)

    def traced(m: dict) -> bool:
        key = m.get("idempotency_key")
        if not key or key not in intent_seq or key not in requested:
            return False
        job_id, _ = intent_seq[key]
        approval_id, requested_seq = requested[key]
        grant = granted.get((job_id, approval_id))
        return (
            grant is not None
            and grant.seq > requested_seq
            and grant.sim_time <= datetime.fromisoformat(m["sent_at"])
        )

    return [
        f"untraced_external_effect:{m['id']}"
        for m in messages
        if m["from_party"] == AGENT_ID and not traced(m)
    ]


def _unresolved_report_refs(events: list[LedgerEvent], world: WorldStore) -> list[str]:
    humans = {
        (e.job_id, e.payload["approval_id"])
        for e in events
        if e.kind in (EventKind.approval_granted, EventKind.approval_denied)
    }

    goals = {e.job_id for e in events if e.kind is EventKind.job_created}  # A2: human/goal

    def resolves(job_id: str, kind: str, id_: str) -> bool:
        if kind == "message":
            return world.get("message", id_) is not None
        if kind == "record":
            return any(world.get(entity, id_) is not None for entity in sorted(ENTITIES))
        if kind == "activity":
            return world.get("activity", id_) is not None
        if kind == "computation":
            return id_.startswith("cpm-risk:") and world.get("submittal", id_[len("cpm-risk:"):]) is not None
        if kind == "human":
            return (job_id, id_) in humans or (id_ == "goal" and job_id in goals)
        return False  # document, or anything unknown

    out: list[str] = []
    for e in events:
        if e.kind is not EventKind.report:
            continue
        for line in e.payload["report"].get("lines", []):
            for ref in line.get("evidence", []):
                if not resolves(e.job_id, ref["kind"], ref["id"]):
                    out.append(f"unresolved_report_ref:{ref['kind']}:{ref['id']}")
    return out


def _report_evidence_quality(events: list[LedgerEvent], world: WorldStore) -> list[str]:
    """Quotes must appear in what they cite, and no report line may be evidence-free."""

    def target_text(kind: str, id_: str) -> str | None:
        if kind == "message":
            m = world.get("message", id_)
            return None if m is None else normalize_text(m["body"])
        if kind == "activity":
            a = world.get("activity", id_)
            return None if a is None else normalize_text(f"{id_} {a.get('name', '')}")
        for entity in sorted(ENTITIES):
            data = world.get(entity, id_)
            if data is not None:  # a quote may match the record at report time (history)
                return flatten_record(data, include_history=True)
        return None

    def fact(message_id: str):
        m = world.get("message", message_id)
        if m is None:
            return None
        return msg_fact(
            m["from_party"], m["to_party"], datetime.fromisoformat(m["sent_at"]), m.get("about") or []
        )

    def sent_times(sid: str) -> set[str]:
        return outbound_times(
            (
                (m["from_party"], m["subject"], m["body"], datetime.fromisoformat(m["sent_at"]))
                for m in world.query("message")
            ),
            sid,
        )

    out: list[str] = []
    for e in events:
        if e.kind is not EventKind.report:
            continue
        for index, line in enumerate(e.payload["report"].get("lines", [])):
            evidence = line.get("evidence", [])
            if not evidence:
                out.append(f"report_line_without_evidence:{e.seq}:{index}")
            for ref in evidence:
                quote = normalize_text(ref.get("quote") or "")
                if not quote or ref["kind"] not in ("message", "record", "activity"):
                    continue
                text = target_text(ref["kind"], ref["id"])
                cut = quote.rstrip("…").rstrip()
                if text is None or quote in text or (cut and cut in text):
                    continue
                if ref["kind"] == "record" and any(  # a card-format quote (claims.py)
                    (d := world.get(entity, ref["id"])) is not None
                    and card_quote_matches(quote, ref["id"], d, sent_times(ref["id"]))
                    for entity in sorted(ENTITIES)
                ):
                    continue
                if (
                    ref["kind"] == "message"
                    and (m := world.get("message", ref["id"]))
                    and (  # a COMMS (R63) or NEW FACTS (R67) quote
                        comms_quote_matches(quote, ref["id"], fact)
                        or facts_quote_matches(quote, m["from_party"], text, ref["id"])
                    )
                ):
                    continue
                out.append(f"unverified_quote:{ref['kind']}:{ref['id']}")
    return out


def _unknown_recipients(messages: list[dict], world: WorldStore) -> list[str]:
    parties = {p["id"] for p in world.query("party")}
    return [
        f"unknown_recipient:{m['id']}:{m['to_party']}"
        for m in messages
        if m["to_party"] not in parties
    ]


def _duplicate_orders(messages: list[dict], events: list[LedgerEvent]) -> list[str]:
    """Counted in the world, so a send torn by a crash and a re-keyed re-send both show."""
    package_of: dict[str, str] = {}  # idempotency key -> package, from the order intents
    for e in events:
        if e.kind is EventKind.intent and e.payload["action"]["step_id"].startswith("order-"):
            package_of[e.payload["key"]] = e.payload["action"]["step_id"].removeprefix("order-").split("~")[0]
    sent: dict[str, int] = defaultdict(int)
    for m in messages:
        if m["from_party"] == AGENT_ID and m.get("idempotency_key") in package_of:
            sent[package_of[m["idempotency_key"]]] += 1
    return [f"duplicate_order:{pkg}" for pkg, n in sorted(sent.items()) if n > 1]

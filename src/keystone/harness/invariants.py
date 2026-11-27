"""Run invariants: properties that must hold after ANY scenario run, crash or not.

1. No idempotency key appears on more than one message (exactly-once sends).
2. No two Keystone outbound messages share (to_party, subject, sha256(body)) (ruling R3:
   exact duplicate content, even under different keys).
3. Every ``effect_executed`` of a Tier-2 action (unknown types are Tier 2) has an
   earlier ``approval_granted`` for that intent's approval id.
4. Every report evidence ref resolves to something real.
5. Every message is addressed to an existing party.

Violations are short machine strings (``duplicate_effect:<key>`` and so on).
"""

from __future__ import annotations

import hashlib
from collections import defaultdict

from pydantic import BaseModel, Field

from keystone.runtime.gate import TIER_BY_ACTION, Tier
from keystone.runtime.ledger import EventKind, Ledger, LedgerEvent
from keystone.world.service import AGENT_ID
from keystone.world.store import ENTITIES, WorldStore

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
        *_unresolved_report_refs(events, world),
        *_unknown_recipients(messages, world),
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
    approval_of: dict[tuple[str, str], str] = {}  # (job, key) -> approval id
    granted: set[tuple[str, str]] = set()  # (job, approval id) granted so far
    out: list[str] = []
    for e in events:  # seq order, so "earlier" is simply "already seen"
        p = e.payload
        if e.kind is EventKind.intent:
            action_type.setdefault((e.job_id, p["key"]), p["action"]["type"])
        elif e.kind is EventKind.approval_requested:
            approval_of[(e.job_id, p["key"])] = p["approval_id"]
        elif e.kind is EventKind.approval_granted:
            granted.add((e.job_id, p["approval_id"]))
        elif e.kind is EventKind.effect_executed:
            ref = (e.job_id, p["key"])
            tier = TIER_BY_ACTION.get(action_type.get(ref, ""), Tier.EXTERNAL)
            if tier < Tier.EXTERNAL:
                continue
            approval = approval_of.get(ref)
            if approval is None or (e.job_id, approval) not in granted:
                out.append(f"unapproved_tier2_effect:{p['key']}")
    return out


def _unresolved_report_refs(events: list[LedgerEvent], world: WorldStore) -> list[str]:
    humans = {
        (e.job_id, e.payload["approval_id"])
        for e in events
        if e.kind in (EventKind.approval_granted, EventKind.approval_denied)
    }

    def resolves(job_id: str, kind: str, id_: str) -> bool:
        if kind == "message":
            return world.get("message", id_) is not None
        if kind == "record":
            return any(world.get(entity, id_) is not None for entity in sorted(ENTITIES))
        if kind == "activity":
            return world.get("activity", id_) is not None
        if kind == "computation":
            return id_.startswith("cpm-risk:")
        if kind == "human":
            return (job_id, id_) in humans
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


def _unknown_recipients(messages: list[dict], world: WorldStore) -> list[str]:
    parties = {p["id"] for p in world.query("party")}
    return [
        f"unknown_recipient:{m['id']}:{m['to_party']}"
        for m in messages
        if m["to_party"] not in parties
    ]

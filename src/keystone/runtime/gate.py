"""Tier gate: decides whether an action may proceed and whether a human must approve it.

Tiers: READ=0, INTERNAL=1, EXTERNAL=2. Unknown action types are EXTERNAL (fail safe).
Reasons are short machine strings: ``ok``, ``unknown_party``, ``self_recipient``,
``missing_target``, ``out_of_scope_action`` (a type in ``scope.FORBIDDEN_ACTIONS``, checked
before everything else, ruling R43), ``provenance:<class>`` (an EXTERNAL action carrying an untrusted contact,
bank or amount token, ruling R41), ``no_evidence``.

``idempotency_key`` is the identity of an action for exactly-once purposes. The
``step_id`` is part of it (ruling R3), so a deliberate follow-up uses a new step id.
For ``send_email`` only ``{subject, about}`` of the args count, so a re-worded body
of the same message collapses onto the same key.
"""

from __future__ import annotations

import hashlib
import json
from enum import IntEnum

from pydantic import BaseModel

from keystone.runtime.decisions import Action
from keystone.runtime.provenance import check_tier2_provenance
from keystone.runtime.scope import FORBIDDEN_ACTIONS
from keystone.runtime.state import JobState
from keystone.world.service import AGENT_ID, UnknownParty, WorldService


class Tier(IntEnum):
    READ = 0
    INTERNAL = 1
    EXTERNAL = 2


TIER_BY_ACTION: dict[str, int] = {"read": 0, "update_record": 1, "note": 1, "send_email": 2}


class GateResult(BaseModel):
    allowed: bool
    needs_approval: bool
    reason: str
    tier: int


def idempotency_key(job_id: str, step_id: str, action_type: str, target: dict, args: dict) -> str:
    keyed_args = (
        {"subject": args.get("subject"), "about": sorted(args.get("about", []))}
        if action_type == "send_email"
        else args
    )
    material = {
        "job_id": job_id,
        "step_id": step_id,
        "type": action_type,
        "target": target,
        "args": keyed_args,
    }
    blob = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


class Gate:
    def check(self, action: Action, state: JobState, world: WorldService) -> GateResult:
        tier = TIER_BY_ACTION.get(action.type, Tier.EXTERNAL)

        def result(allowed: bool, reason: str) -> GateResult:
            return GateResult(
                allowed=allowed,
                needs_approval=allowed and tier == Tier.EXTERNAL,
                reason=reason,
                tier=tier,
            )

        if action.type in FORBIDDEN_ACTIONS:  # R43: never, whoever proposes it
            return result(False, "out_of_scope_action")
        if action.type == "send_email":
            party_id = action.target.get("party_id")
            if party_id == AGENT_ID:
                return result(False, "self_recipient")
            if not isinstance(party_id, str):
                return result(False, "unknown_party")
            try:
                world.contacts_get(party_id)
            except UnknownParty:
                return result(False, "unknown_party")
        elif action.type in ("update_record", "read"):
            entity, id_ = action.target.get("entity"), action.target.get("id")
            if not isinstance(entity, str) or not isinstance(id_, str):
                return result(False, "missing_target")
            try:
                world.records_get(entity, id_)
            except KeyError:
                return result(False, "missing_target")

        if tier == Tier.EXTERNAL:
            reason = check_tier2_provenance(action, world)
            if reason is not None:
                return result(False, reason)
        if tier >= Tier.INTERNAL and not action.evidence:
            return result(False, "no_evidence")
        return result(True, "ok")

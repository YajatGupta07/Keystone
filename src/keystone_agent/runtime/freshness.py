"""Approval freshness guard (ruling R45): an approval is bound to the world it was asked about.

When a Tier-2 intent is recorded, the outbox stores ``fresh = snapshot(action, store)``:

- ``digest``: sha256 of the canonical JSON of the recorded action (every field, body
  included), shown by ``list_approvals`` and optionally checked by ``approve(id, digest)``.
- ``versions``: a flat map of what the approval depends on:

  * ``record:<id>`` -> a content hash of every submittal, party or equipment record the
    action names (its ``record`` evidence plus the submittal ids in ``args.about``), or
    None when no such record exists;
  * ``inbound:<party>`` -> the id of the latest message from the action's target party
    (``target.party_id``), or None when the party never wrote.

Before an approved Tier-2 action runs, ``stale_reasons`` re-reads them. The rule for "changed
in a way that matters" is deliberately simple and deterministic:

1. A newer message from the target party (the latest inbound id differs) always matters,
   whatever it is about: the vendor said something after the chase was proposed, so the
   chase is re-planned rather than sent. This is conservative on purpose.
2. A record matters when any field other than ``notes`` and ``history`` changed. Those two
   are free text and the audit trail: the planner's own notes updates (often in the same
   decision as the chase) and any other churn there never void an approval, while an engine
   apply of a verified vendor fact (status, promised_date) or a freeze (remit_status) does.
   Records the action does not name are never looked at, so another submittal's change is
   irrelevant.
3. A digest mismatch (the recorded action no longer matches its snapshot) matters.

Engine-templated steps in ``EXEMPT_STEPS`` (the R42 fraud call-back) are never voided: the
call-back is the remedy for the vendor's own email, every later message from a frozen sender
is withheld anyway, and the engine queues one call-back per party and never re-proposes it.

Reads go to the world store directly (like policy reads, R44), not through the faultable
service tools, so the check itself cannot fail on an injected outage.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from keystone_agent.runtime.claims import RECORD_ENTITIES
from keystone_agent.runtime.decisions import Action
from keystone_agent.runtime.state import APPROVAL_STALE
from keystone_agent.world.store import WorldStore

__all__ = [
    "APPROVAL_STALE",
    "EXEMPT_STEPS",
    "action_digest",
    "snapshot",
    "stale_reasons",
]

EXEMPT_STEPS = ("callback-",)
_IGNORED_FIELDS = frozenset({"notes", "history"})
# every versioned record entity; messages are immutable and tracked by ``inbound:`` instead
_RECORD_ENTITIES = tuple(e for e in RECORD_ENTITIES if e != "message")


def _canonical(value: object) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )


def _sha(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def action_digest(action: Action) -> str:
    """sha256 of the canonical JSON of the whole action (as recorded in the intent)."""
    return _sha(action.model_dump(mode="json"))


def _record_ids(action: Action) -> list[str]:
    ids = {e.id for e in action.evidence if e.kind == "record"}
    about = action.args.get("about")
    if isinstance(about, list):
        ids |= {a for a in about if isinstance(a, str)}
    return sorted(ids)


def _record_version(store: WorldStore, id_: str) -> str | None:
    for entity in _RECORD_ENTITIES:
        data = store.get(entity, id_)
        if data is not None:
            return _sha({k: v for k, v in data.items() if k not in _IGNORED_FIELDS})
    return None


def _latest_inbound(store: WorldStore, party_id: str) -> str | None:
    msgs = [m for m in store.query("message") if m.get("from_party") == party_id]
    if not msgs:
        return None
    # by time, not text: an ISO string with an offset does not sort chronologically
    return max(msgs, key=lambda m: (_instant(m["sent_at"]), m["id"]))["id"]


def _instant(value: object) -> datetime:
    """A message time as a comparable instant (naive times are taken as UTC)."""
    at = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


def _versions(action: Action, store: WorldStore) -> dict[str, str | None]:
    versions: dict[str, str | None] = {
        f"record:{rid}": _record_version(store, rid) for rid in _record_ids(action)
    }
    party = action.target.get("party_id")
    if isinstance(party, str):
        versions[f"inbound:{party}"] = _latest_inbound(store, party)
    return versions


def snapshot(action: Action, store: WorldStore) -> dict:
    """``{digest, versions}`` for an action about to wait for approval."""
    return {"digest": action_digest(action), "versions": _versions(action, store)}


def stale_reasons(fresh: dict, action: Action, store: WorldStore) -> list[str]:
    """Why the world no longer matches the snapshot the approval was asked about (empty
    when it still does, or when the step is exempt)."""
    if action.step_id.startswith(EXEMPT_STEPS):
        return []
    reasons: list[str] = []
    if fresh.get("digest") != action_digest(action):
        reasons.append("digest_mismatch")
    then = fresh.get("versions") or {}
    now = _versions(action, store)
    for name in sorted(set(then) | set(now)):
        if then.get(name) == now.get(name):
            continue
        kind, _, ident = name.partition(":")
        if kind == "inbound":
            reasons.append(f"new_inbound:{ident}:{now.get(name)}")
        else:
            reasons.append(f"record_changed:{ident}")
    return reasons

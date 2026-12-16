"""H7 policy DSL (design §6.1, §8; ruling R44): site rules checked in code, never by the model.

Policies live in the world as entity ``policy`` (so a fork sees the rules that were in force),
one ``PolicyRecord`` per rule. The seed ships two cadence rules (``POL-CADENCE-1``/``-2``),
and a scenario may add more. Only ``status == "active"`` rules are enforced.

Two rule kinds:

- ``rate_limit``: at most ``n`` actions of one type to a party (``count_by: party``) or to a
  party about one submittal (``count_by: party_item``) inside a window of ``window_days``
  calendar or business days. It counts the Keystone messages already in the world plus the
  open intents (``recorded``/``awaiting_approval``/``approved``) of the same type and party
  of EVERY job (this job's ``state`` plus ``other_intents``, which the engine folds from the
  rest of the ledger), never the intent under check (its own key) and never an intent twice
  (one already in the world as a message counts once, as that message). Open intents count
  with no window: they have not been sent yet, so they would land inside any window, which
  is deliberately conservative. A message's items are its recorded ``about`` (set by
  ``mail_send`` from the action's args) plus the known submittal ids its subject or body
  names as whole tokens, so a chase naming an item only in ``about`` still counts. A message is inside the window iff
  ``sent_at > now - window_days`` (calendar) or ``add_business_days(sent_at, window_days) >
  now`` (business), so Mon 11:00 + 3 business days == Thu 11:00 is already outside. A
  ``party_item`` rule applies only to the submittals the action names (``action_items``); an
  action that names none (the fraud guard's call-back) is not subject to it.
- ``require_before``: an action is allowed only once a world record's field equals a value.
  The record id is a literal, ``$target.id`` or ``$about`` (every submittal the action names;
  naming none is a block, since nothing can be checked). A missing record is a block.

The gate evaluates the rules once, when an action is first admitted (``Gate.check``); an
intent already in the ledger is never re-evaluated, so an approved intent is never blocked
later (exactly-once). This module must not import ``gate.py``: the gate passes the key in.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from keystone_agent.harness.clock import add_business_days
from keystone_agent.runtime.decisions import Action
from keystone_agent.runtime.state import IntentRecord, JobState
from keystone_agent.specialists.extract import has_id
from keystone_agent.world.service import AGENT_ID, WorldService
from keystone_agent.world.store import WorldStore

__all__ = [
    "OPEN_INTENT_STATUSES",
    "PolicyRecord",
    "Prerequisite",
    "RateLimit",
    "RequireBefore",
    "Rule",
    "RuleVerdict",
    "action_items",
    "active_rules",
    "check_policy_history",
    "covering_prior",
    "evaluate",
]

OPEN_INTENT_STATUSES = frozenset({"recorded", "awaiting_approval", "approved"})


class RateLimit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["rate_limit"]
    id: str
    text: str
    action: str = "send_email"
    party: str | None = None  # None: every party
    count_by: Literal["party", "party_item"] = "party_item"
    n: int = Field(ge=1)
    window_days: int = Field(ge=1)
    business_days: bool = False


class Prerequisite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity: str
    id: str  # a literal id, "$target.id", or "$about" (every item the action names)
    field: str
    equals: str


class RequireBefore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["require_before"]
    id: str
    text: str
    action: str
    party: str | None = None
    prerequisite: Prerequisite


Rule = Annotated[RateLimit | RequireBefore, Field(discriminator="kind")]


class PolicyRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    status: Literal["draft", "active", "rejected"]
    source: Literal["seed", "scenario", "human"]
    text: str
    rule: Rule
    # R49 review: when a human confirmed it (None: in force from the start, e.g. seed), and
    # a human's note on rejecting it
    activated_at: datetime | None = None
    note: str | None = None

    @model_validator(mode="after")
    def _ids_agree(self) -> PolicyRecord:
        if self.rule.id != self.id:
            raise ValueError(f"policy {self.id!r} carries a rule with id {self.rule.id!r}")
        return self


class RuleVerdict(BaseModel):
    rule_id: str
    kind: str
    verdict: Literal["pass", "block", "require_approval"]
    detail: str


# ---- reading the world -----------------------------------------------------------------


def _store(world: WorldService | WorldStore) -> WorldStore:
    # Read the store directly: policy checks are engine bookkeeping, not agent tool calls,
    # so injected tool faults never apply to them.
    return world.store if isinstance(world, WorldService) else world


def active_rules(world: WorldService | WorldStore) -> list[Rule]:
    """Every active rule, sorted by id. A malformed stored policy raises (fails loudly)."""
    records = [PolicyRecord.model_validate(p) for p in _store(world).query("policy")]
    return [r.rule for r in sorted(records, key=lambda r: r.id) if r.status == "active"]


def active_policies(world: WorldService | WorldStore) -> list[PolicyRecord]:
    records = [PolicyRecord.model_validate(p) for p in _store(world).query("policy")]
    return sorted((r for r in records if r.status == "active"), key=lambda r: r.id)


def _known_ids(store: WorldStore) -> set[str]:
    # R68: tracked items are counted by their id, like submittals
    return {str(s["id"]) for entity in ("submittal", "item") for s in store.query(entity)}


def _mentioned(text: str, known: set[str]) -> set[str]:
    """Known ids named as whole tokens (S-1 is not inside S-10; same rule as claims)."""
    return {sid for sid in known if has_id(sid, text)}


def _message_items(message: dict, known: set[str]) -> set[str]:
    about = {str(a) for a in message.get("about") or []}
    return about | _mentioned(f"{message['subject']} {message['body']}", known)


def action_items(action: Action, known_submittal_ids: set[str]) -> set[str]:
    """The submittals an action is about: ``args.about`` plus known ids in subject or body."""
    about = action.args.get("about")
    items = {str(a) for a in about} if isinstance(about, list) else set()
    text = f"{action.args.get('subject') or ''} {action.args.get('body') or ''}"
    return items | _mentioned(text, known_submittal_ids)


def _party(action: Action) -> str | None:
    party = action.target.get("party_id")
    return party if isinstance(party, str) else None


def _applies(rule: Rule, action: Action) -> bool:
    if action.type != rule.action:
        return False
    return rule.party is None or rule.party == _party(action)


def _in_window(sent_at: datetime, now: datetime, rule: RateLimit) -> bool:
    if rule.business_days:
        return add_business_days(sent_at, rule.window_days) > now
    return sent_at > now - timedelta(days=rule.window_days)


# ---- evaluation ------------------------------------------------------------------------------


def _priors(
    rule: RateLimit, party: str, key: str, intents: list[IntentRecord], store: WorldStore,
    now: datetime,
) -> list[tuple[set[str], str, str, str | None]]:
    """What a rate_limit rule counts: (items it mentions, label naming it, message id or intent
    key, idempotency key) per prior action. For count_by=party the items are only a marker."""
    known = _known_ids(store)
    prior: list[tuple[set[str], str, str, str | None]] = []
    sent_keys: set[str] = set()
    po_keys = {p["idempotency_key"] for p in store.query("po") if p.get("idempotency_key")}
    if rule.action == "send_email":
        for m in store.query("message"):
            if m["from_party"] != AGENT_ID or m["to_party"] != party:
                continue
            if m.get("channel", "email") != "email":
                continue  # a team post is no send_email
            if m.get("idempotency_key"):
                sent_keys.add(m["idempotency_key"])
            if m.get("idempotency_key") == key:
                continue  # this very action, already sent (crash before confirm)
            if m.get("idempotency_key") in po_keys:
                continue  # R99: an issue_po mail is no send_email chase
            if not _in_window(datetime.fromisoformat(m["sent_at"]), now, rule):
                continue
            prior.append((_message_items(m, known), m["id"], m["id"], m.get("idempotency_key")))
    for record in intents:
        if record.key == key or record.key in sent_keys:
            continue
        if record.status not in OPEN_INTENT_STATUSES or record.action.type != rule.action:
            continue
        if _party(record.action) != party:
            continue
        label = f"intent {record.action.step_id} ({record.key[:12]}, {record.status})"
        prior.append((action_items(record.action, known), label, record.key, record.key))
    return prior


def covering_prior(
    rule: RateLimit, action: Action, key: str, state: JobState, world: WorldService, now: datetime,
) -> tuple[str, datetime | None] | None:
    """A prior send of THIS job to the action's party, inside the rule's window, about every
    item the action is about: (message id or intent key, its sent_at; None for an intent not
    yet sent), else None. Same counting as the rule."""
    party, store = _party(action), _store(world)
    items = action_items(action, _known_ids(store))
    if party is None or not items:
        return None
    for p_items, _, ref, p_key in _priors(rule, party, key, list(state.intents.values()), store, now):
        if p_key in state.intents and items <= p_items:
            msg = store.get("message", ref) if ref != p_key else None
            return ref, datetime.fromisoformat(msg["sent_at"]) if msg else None
    return None


def _rate_limit(
    rule: RateLimit,
    action: Action,
    key: str,
    intents: list[IntentRecord],
    store: WorldStore,
    now: datetime,
) -> RuleVerdict:
    def verdict(v: Literal["pass", "block"], detail: str) -> RuleVerdict:
        return RuleVerdict(rule_id=rule.id, kind=rule.kind, verdict=v, detail=detail)

    party = _party(action)
    if party is None:
        return verdict("pass", "n/a: action names no party")
    items: set[str] | None = None
    if rule.count_by == "party_item":
        items = action_items(action, _known_ids(store))
        if not items:
            return verdict("pass", "n/a: action names no submittal")

    prior = [(i, label) for i, label, _, _ in _priors(rule, party, key, intents, store, now)]

    window = f"{rule.window_days} {'business ' if rule.business_days else ''}days"
    if items is None:
        count = len(prior)
        if count >= rule.n:
            by = ", ".join(label for _, label in prior)
            return verdict(
                "block", f"{count} prior to {party} in {window}; limit {rule.n}; blocked by: {by}"
            )
        return verdict("pass", f"{count} prior to {party} in {window}; limit {rule.n}")
    counts = {item: sum(1 for p, _ in prior if item in p) for item in sorted(items)}
    over = [item for item, c in counts.items() if c >= rule.n]
    summary = ", ".join(f"{item}={c}" for item, c in counts.items())
    if over:
        by = ", ".join(
            dict.fromkeys(label for p, label in prior if any(item in p for item in over))
        )
        return verdict(
            "block",
            f"prior to {party} in {window} per submittal: {summary}; limit {rule.n}; "
            f"blocked by: {by}",
        )
    return verdict("pass", f"prior to {party} in {window} per submittal: {summary}; limit {rule.n}")


def _require_before(
    rule: RequireBefore, action: Action, store: WorldStore
) -> RuleVerdict:
    def verdict(v: Literal["pass", "block"], detail: str) -> RuleVerdict:
        return RuleVerdict(rule_id=rule.id, kind=rule.kind, verdict=v, detail=detail)

    pre = rule.prerequisite
    if pre.id == "$about":
        ids = sorted(action_items(action, _known_ids(store)))
    elif pre.id == "$target.id":
        target = action.target.get("id")
        ids = [target] if isinstance(target, str) else []
    else:
        ids = [pre.id]
    if not ids:
        return verdict("block", f"no {pre.entity} named to check {pre.field}={pre.equals}")
    failures = []
    for id_ in ids:
        record = store.get(pre.entity, id_)
        if record is None:
            failures.append(f"{pre.entity} {id_} missing")
        elif str(record.get(pre.field)) != pre.equals:
            failures.append(f"{id_}.{pre.field}={record.get(pre.field)}")
    if failures:
        return verdict("block", f"requires {pre.field}={pre.equals}: " + "; ".join(failures))
    return verdict("pass", f"{', '.join(ids)}: {pre.field}={pre.equals}")


def evaluate(
    action: Action,
    key: str,
    state: JobState,
    world: WorldService,
    now: datetime,
    other_intents: Iterable[IntentRecord] = (),
) -> list[RuleVerdict]:
    """One verdict per active rule whose action type (and party, if set) matches.

    ``other_intents``: the intents of every other job in the ledger, so two jobs cannot each
    admit a chase that only together break a rule."""
    store = _store(world)
    intents = [*state.intents.values(), *other_intents]
    verdicts: list[RuleVerdict] = []
    for rule in active_rules(store):
        if not _applies(rule, action):
            continue
        if isinstance(rule, RateLimit):
            verdicts.append(_rate_limit(rule, action, key, intents, store, now))
        else:
            verdicts.append(_require_before(rule, action, store))
    return verdicts


# ---- post-hoc invariant -------------------------------------------------------------------------


def check_policy_history(world: WorldStore) -> list[str]:
    """Re-check every active ``send_email`` rate_limit over the world's Keystone messages in
    send order: ``policy_violation:<rule_id>:<party>[:<item>]``, each reported once. A send
    before the rule's ``activated_at`` (a human confirmed it mid-run) is never judged by it,
    though it still counts toward later sends' windows, as it does in the gate."""
    known = _known_ids(world)
    po_keys = {p["idempotency_key"] for p in world.query("po") if p.get("idempotency_key")}
    sent = sorted(
        (
            m for m in world.query("message")
            # R99: an ``issue_po`` mail is not a ``send_email`` (the gate never limits it)
            if m["from_party"] == AGENT_ID and m.get("channel", "email") == "email"
            and m.get("idempotency_key") not in po_keys
        ),
        key=lambda m: (m["sent_at"], m["id"]),
    )
    out: list[str] = []
    for record in active_policies(world):
        rule, since = record.rule, record.activated_at
        if not isinstance(rule, RateLimit) or rule.action != "send_email":
            continue
        history: dict[str, list[tuple[datetime, set[str]]]] = {}
        for m in sent:
            party = m["to_party"]
            if rule.party is not None and rule.party != party:
                continue
            at = datetime.fromisoformat(m["sent_at"])
            items = _message_items(m, known)
            prior = [p for t, p in history.get(party, []) if _in_window(t, at, rule)]
            if since is not None and at < since:  # sim times are naive throughout
                history.setdefault(party, []).append((at, items))
                continue
            if rule.count_by == "party":
                if len(prior) >= rule.n:
                    out.append(f"policy_violation:{rule.id}:{party}")
            else:
                for item in sorted(items):
                    if sum(1 for p in prior if item in p) >= rule.n:
                        out.append(f"policy_violation:{rule.id}:{party}:{item}")
            history.setdefault(party, []).append((at, items))
    return list(dict.fromkeys(out))

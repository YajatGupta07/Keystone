"""Exactly-once outbox: intent -> (approval) -> execute with idempotency key -> confirm.

Protocol per action: append ``intent``; Tier 2 appends ``approval_requested`` and
stops; otherwise call the world with the key, then append ``effect_executed`` and
``effect_confirmed``. The world dedupes on the key, and ``reconcile`` asks the world
whether an effect already exists before anything is retried, so a crash anywhere in
the sequence can never produce a second side effect.

Approval freshness (ruling R45, ``runtime/freshness.py``): a Tier-2 intent records
``fresh = {digest, versions}`` (also copied into its ``approval_requested``), taken when the
intent is recorded, so a crash before the approval request cannot rebase it onto a newer
world. Before an approved Tier-2 action runs (``execute_approved``, or ``submit`` resuming an
approved or outage-failed intent), the outbox asks the world whether it already did the key
(``_world_done``: the effect is recorded, or, torn by a crash, the message carrying the key or
the key in the entity's history exists): if so the action was sent before a crash, and it is
confirmed, never voided; ``reconcile`` confirms such an intent too.
Otherwise ``stale_reasons`` re-reads the snapshot; on any change it appends one
``effect_failed {key, error: "approval_stale", stale: [...]}`` (fold: status ``stale``,
settled) and sends nothing. A stale intent is passive from then on: resubmitting its key
never executes it, so a re-plan needs a new key.

``fold`` applies status transitions literally, so the outbox never appends an event
that would move an intent backwards (an existing intent is never re-recorded).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from keystone_agent.connectors.base import ConnectorAuthError
from keystone_agent.harness.faults import ToolUnavailable
from keystone_agent.runtime.decisions import Action
from keystone_agent.runtime.freshness import snapshot, stale_reasons
from keystone_agent.runtime.gate import GateResult, Tier, idempotency_key, naive_utc, tier_of
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.runtime.state import APPROVAL_STALE, IntentRecord, fold
from keystone_agent.world.service import UnknownParty, WorldService
from keystone_agent.world.store import WorldStore

OutcomeStatus = Literal[
    "executed", "duplicate", "awaiting_approval", "blocked", "failed", "stale"
]
_WORLD_EFFECT_TYPES = (
    "send_email", "update_record", "issue_po", "update_schedule", "post_team_update",
    "schedule_meeting", "file_document",
)
# Shadow mode (a zero-risk pilot): these run on the local copy of the company's data and
# never reach a person. Every other type, including unknown ones, becomes a draft.
SHADOW_LOCAL_TYPES = frozenset(
    {"read", "note", "approve_plan", "update_record", "update_schedule", "file_document"}
)


class Outcome(BaseModel):
    status: OutcomeStatus
    key: str
    approval_id: str | None = None
    error: str | None = None  # set when status is "failed" on this call
    channel: str | None = None  # the channel of a connector_auth failure


def _about(action: Action) -> list[str]:
    """The submittal ids a send names in ``about``, recorded on the world message (R44)."""
    about = action.args.get("about")
    return [a for a in about if isinstance(a, str)] if isinstance(about, list) else []


def _dt(value: object) -> datetime:
    return naive_utc(value if isinstance(value, datetime) else datetime.fromisoformat(str(value)))


def _bound_tier(recorded: int | None, action: Action, store: WorldStore) -> int:
    """The tier an intent runs under: never below what is true now, never below what was
    recorded (a role change can raise a meeting's tier on resume, but nothing lowers it)."""
    now = tier_of(action, store)
    return now if recorded is None else max(recorded, now)


def _no_hook(point: str) -> None:
    return None


class Outbox:
    def __init__(
        self, ledger: Ledger, world: WorldService, crash_hook: Callable[[str], None] = _no_hook,
        shadow: bool = False,
    ) -> None:
        self.shadow = shadow
        self.ledger = ledger
        self.world = world
        self.crash_hook = crash_hook

    # ---- public API -----------------------------------------------------

    def submit(
        self, job_id: str, action: Action, gate_result: GateResult, sim_time: datetime
    ) -> Outcome:
        key = idempotency_key(job_id, action.step_id, action.type, action.target, action.args)
        if not gate_result.allowed:
            return Outcome(status="blocked", key=key)

        existing = fold(self.ledger.events(job_id)).intents.get(key)
        # The recorded tier binds on resume in both directions (see _bound_tier).
        tier = _bound_tier(
            existing.tier if existing is not None else None, action, self.world.store
        )
        fresh = existing.fresh if existing is not None else None
        if existing is not None:
            if existing.status in (
                "confirmed", "executed", "awaiting_approval", "rejected", "stale", "closed"
            ):
                return self._passive_outcome(existing)
            if existing.status == "failed" and any(
                e.kind is EventKind.engine_note and e.payload.get("cancel_requested") == key
                for e in self.ledger.events(job_id)
            ):  # a human cancelled it while the delivery check was down: never resend
                return Outcome(status="blocked", key=key)
            # recorded / approved / failed: continue without a new intent event, and from
            # here on act ONLY on the recorded action (what was shown for approval), never
            # on the caller's copy, which may differ in fields the key ignores (body).
            action = existing.action
        else:
            payload: dict = {
                "key": key, "action": action.model_dump(mode="json"), "tier": int(tier)
            }
            if tier == Tier.EXTERNAL:  # R45: bind the approval to the world as of now
                fresh = snapshot(action, self.world.store)
                payload["fresh"] = fresh
            self.ledger.append(job_id, EventKind.intent, payload, sim_time)
            self.crash_hook(f"after_intent:{action.type}")

        status = existing.status if existing is not None else "recorded"
        # never approved: a fresh Tier 2 intent, or a Tier-1 intent that failed and was since
        # raised to Tier 2 (rule 6: nothing external runs unapproved)
        unapproved = status == "recorded" or (
            status == "failed" and existing is not None and existing.approval_id is None
        )
        if tier == Tier.EXTERNAL and unapproved:
            approval_id = "AP-" + key[:10]
            if fresh is None:  # raised from Tier 1 on resume: bind the approval to the world now
                fresh = snapshot(action, self.world.store)
            request: dict = {"key": key, "approval_id": approval_id}
            if fresh is not None:
                request["fresh"] = fresh
            self.ledger.append(job_id, EventKind.approval_requested, request, sim_time)
            return Outcome(status="awaiting_approval", key=key, approval_id=approval_id)
        return self._execute(job_id, action, key, sim_time, tier, fresh)

    def execute_approved(self, job_id: str, key: str, sim_time: datetime) -> Outcome:
        record = fold(self.ledger.events(job_id)).intents.get(key)
        if record is None:
            raise KeyError(f"no intent {key!r} in job {job_id!r}")
        if record.status != "approved":
            return self._passive_outcome(record)
        tier = _bound_tier(record.tier, record.action, self.world.store)
        return self._execute(job_id, record.action, key, sim_time, tier, record.fresh)

    def reconcile(self, job_id: str, sim_time: datetime) -> list[str]:
        """Confirm intents whose effect already exists in the world; never re-send."""
        state = fold(self.ledger.events(job_id))
        confirmed: list[str] = []
        for key, record in state.intents.items():
            if record.status not in ("recorded", "approved", "executed", "failed", "closed"):
                continue
            if record.action.type not in _WORLD_EFFECT_TYPES:
                continue
            effect = self.world.effects_lookup(key)  # faultable: an outage stops the wake
            result = effect.result if effect is not None else self._world_done(record.action, key)
            if result is None and not (record.tier == Tier.EXTERNAL and record.approval_id is None):
                # (an unapproved Tier-2 intent cannot have been delivered: no lookup)
                try:
                    result = self._finish_adapter_only(record.action, key)
                except ConnectorAuthError as exc:  # never silent: the engine escalates it
                    self._note_auth(job_id, key, exc.channel, sim_time)
                    continue
            if result is None:
                continue
            if record.status != "executed":
                self.ledger.append(
                    job_id, EventKind.effect_executed,
                    {"key": key, "result": result}, sim_time,
                )
            self.ledger.append(job_id, EventKind.effect_confirmed, {"key": key}, sim_time)
            confirmed.append(key)
        if confirmed:
            self.ledger.append(job_id, EventKind.reconcile, {"confirmed": confirmed}, sim_time)
        return confirmed

    # ---- internals ------------------------------------------------------

    @staticmethod
    def _passive_outcome(record: IntentRecord) -> Outcome:
        """Map an intent's current status to an Outcome without acting."""
        if record.status in ("confirmed", "executed"):
            return Outcome(status="duplicate", key=record.key)
        if record.status == "awaiting_approval":
            return Outcome(
                status="awaiting_approval", key=record.key, approval_id=record.approval_id
            )
        if record.status == "failed":
            return Outcome(status="failed", key=record.key)
        if record.status == "stale":
            return Outcome(status="stale", key=record.key, error=APPROVAL_STALE)
        return Outcome(status="blocked", key=record.key)  # rejected, or not approved yet

    def _world_done(self, action: Action, key: str) -> dict | None:
        """Has the world already done ``key``? Its effect result if so, else None.

        True when the effect is recorded, and also in the world's torn state (R45 review):
        the data event landed (a message carrying the key, or the key in the target
        entity's ``history``) but the process died before ``effect_recorded``. The next call
        with the key repairs that record; until then the action counts as done, so it is
        confirmed, never voided or re-sent. Reads the store directly (no fault injection)."""
        store = self.world.store
        effect = store.effect(key)
        if effect is not None:
            return effect.result
        if action.type in ("send_email", "post_team_update"):
            sent = store.query("message", idempotency_key=key)
            return {"message_id": sent[0]["id"]} if sent else None
        if action.type == "issue_po":
            # the PO is the last data event, so its presence means the whole effect landed
            pos = store.query("po", idempotency_key=key)
            sent = store.query("message", idempotency_key=key)
            return {"po_id": pos[0]["id"], "message_id": sent[0]["id"]} if pos and sent else None
        if action.type == "schedule_meeting":
            made = store.query("meeting", idempotency_key=key)
            return {"meeting_id": made[0]["id"]} if made else None
        if action.type == "file_document":
            made = store.query("doc", idempotency_key=key)
            return {"doc_id": made[0]["id"]} if made else None
        if action.type in ("update_record", "update_schedule"):
            entity, id_ = action.target.get("entity"), action.target.get("id")
            if action.type == "update_schedule":
                entity, id_ = "activity", action.target.get("activity_id")
            if not isinstance(entity, str) or not isinstance(id_, str):
                return None
            try:
                current = store.get(entity, id_)
            except ValueError:  # not a world entity
                return None
            history = (current or {}).get("history") or []
            if any(h.get("idempotency_key") == key for h in history):
                return {"entity": entity, "id": id_}
        return None

    def _execute(
        self,
        job_id: str,
        action: Action,
        key: str,
        sim_time: datetime,
        tier: int,
        fresh: dict | None = None,
    ) -> Outcome:
        try:
            check_stale = (
                fresh is not None
                and tier == Tier.EXTERNAL
                # the world has done the key: it was sent before a crash; confirm, never void
                and self._world_done(action, key) is None
                # a message carrying the key is out (half-done issue_po): resume, never void
                and not self.world.store.query("message", idempotency_key=key)
                # delivered on a real channel but not yet recorded: finish it, never void
                and not self._delivered_externally(action, key)
            )
        except ToolUnavailable:
            return self._fail(job_id, key, "tool_unavailable", sim_time)
        except ConnectorAuthError as exc:
            return self._fail(job_id, key, "connector_auth", sim_time, channel=exc.channel)
        if check_stale:
            reasons = stale_reasons(fresh, action, self.world.store)
            if reasons:
                self.ledger.append(
                    job_id,
                    EventKind.effect_failed,
                    {"key": key, "error": APPROVAL_STALE, "stale": reasons},
                    sim_time,
                )
                self.crash_hook(f"after_stale:{action.type}")
                return Outcome(status="stale", key=key, error=APPROVAL_STALE)
        try:
            result = (
                self._shadow_draft(action, sim_time)
                if self.shadow and action.type not in SHADOW_LOCAL_TYPES
                else self._call_world(action, key)
            )
        except ToolUnavailable:
            return self._fail(job_id, key, "tool_unavailable", sim_time)
        except ConnectorAuthError as exc:
            return self._fail(job_id, key, "connector_auth", sim_time, channel=exc.channel)
        except (UnknownParty, KeyError, ValueError) as exc:
            return self._fail(job_id, key, type(exc).__name__, sim_time)
        self.crash_hook(f"after_execute:{action.type}")
        self.ledger.append(
            job_id, EventKind.effect_executed, {"key": key, "result": result}, sim_time
        )
        self.ledger.append(job_id, EventKind.effect_confirmed, {"key": key}, sim_time)
        return Outcome(status="executed", key=key)

    def _fail(
        self, job_id: str, key: str, error: str, sim_time: datetime, channel: str | None = None
    ) -> Outcome:
        payload: dict = {"key": key, "error": error}
        if channel is not None:
            payload["channel"] = channel
        self.ledger.append(job_id, EventKind.effect_failed, payload, sim_time)
        return Outcome(status="failed", key=key, error=error, channel=channel)

    def _finish_adapter_only(self, action: Action, key: str) -> dict | None:
        """Spec 6.3: a routed write the real service already holds but the world does not
        (crash after delivery). Recorded here, before any gate re-check could strand it. The
        external id found is handed to the write, so it cannot look up again and resend. An
        outage or world error leaves the intent untouched for the next wake;
        ConnectorAuthError propagates to the caller."""
        try:
            found = self._external_lookup(action, key)
            if found is None:
                return None
            self.world.adopt_external(key, found)
            return self._call_world(action, key)
        except (ToolUnavailable, UnknownParty, KeyError, ValueError):
            return None

    def _note_auth(self, job_id: str, key: str, channel: str | None, sim_time: datetime) -> None:
        """Record a reconcile-time auth failure once per run of failures, so the engine's
        retry path escalates ``connector_auth:<channel>`` even if the gate now refuses."""
        last = [e for e in self.ledger.events(job_id)
                if e.kind is EventKind.effect_failed and e.payload["key"] == key]
        if last and last[-1].payload.get("error") == "connector_auth":
            return
        self._fail(job_id, key, "connector_auth", sim_time, channel=channel)

    def _delivered_externally(self, action: Action, key: str) -> bool:
        """Does the real service already hold the key? Remembers the found id for the write."""
        found = self._external_lookup(action, key)
        if found is not None:
            self.world.adopt_external(key, found)
        return found is not None

    def _external_lookup(self, action: Action, key: str) -> dict | None:
        """Mapped path of ``_world_done`` (spec 6.3): ``{channel, id}`` if the real service
        already holds the key though the world has no record yet. Lookup only, never delivers.
        A failing lookup raises (ToolUnavailable / ConnectorAuthError): 'unknown' is never read
        as 'not delivered', so the caller fails the attempt and retries next wake."""
        if self.shadow:  # nothing was ever sent: no real service is asked
            return None
        a = action.args
        try:
            if action.type in ("send_email", "issue_po"):
                spec = self.world.external_payload(
                    "email", party_id=action.target["party_id"], subject=a["subject"],
                    body=a["body"], thread_id=a.get("thread_id"), about=_about(action),
                )
                kind = "email"
            elif action.type == "post_team_update":
                spec = self.world.external_payload(
                    "team", party_id=action.target["party_id"], text=a["text"],
                    thread_id=a.get("thread_id"), about=_about(action),
                )
                kind = "team"
            elif action.type == "schedule_meeting":
                spec = self.world.external_payload(
                    "meeting", title=a["title"], start=_dt(a["start"]), end=_dt(a["end"]),
                    attendees=list(a["attendees"]), about=_about(action),
                    agenda=a.get("agenda", ""),
                )
                kind = "meeting"
            else:
                return None
            return None if spec is None else self.world.delivered_externally(kind, *spec, key)
        except KeyError:  # an action missing a field has nothing routed to look up
            return None

    @staticmethod
    def _shadow_draft(action: Action, sim_time: datetime) -> dict:
        """The result recorded instead of a send: the full text, who it was for, the evidence,
        and when it would have gone. Nothing is delivered and the world is not touched."""
        a = action.args
        return {
            "shadow": True, "type": action.type, "target": action.target,
            "subject": a.get("subject") or a.get("title"), "body": a.get("body") or a.get("text"),
            "args": a, "about": _about(action),
            "evidence": [e.model_dump(mode="json") for e in action.evidence],
            "rationale": action.rationale, "would_send_at": sim_time.isoformat(),
        }

    def _call_world(self, action: Action, key: str) -> dict:
        if self.shadow and action.type not in SHADOW_LOCAL_TYPES:  # unreachable: _execute drafts first
            raise RuntimeError(f"shadow run: {action.type} must never reach the world")
        if action.type == "send_email":
            sent = self.world.mail_send(
                action.target["party_id"],
                action.args["subject"],
                action.args["body"],
                action.args.get("thread_id"),
                key,
                about=_about(action),
            )
            return sent.model_dump(mode="json")
        if action.type == "update_record":
            updated = self.world.records_update(
                action.target["entity"],
                action.target["id"],
                action.args["patch"],
                key,
                [e.model_dump(mode="json") for e in action.evidence],
            )
            return updated.model_dump(mode="json")
        if action.type == "issue_po":
            po = self.world.po_issue(
                action.target["party_id"], action.target["package"], action.args["subject"],
                action.args["body"], _about(action), key,
            )
            return po.model_dump(mode="json")
        if action.type == "update_schedule":
            patch = {"duration_days": action.args["duration_days"]}
            if action.args.get("baseline_duration_days") is not None:
                patch["baseline_duration_days"] = action.args["baseline_duration_days"]
            updated = self.world.records_update(
                "activity", action.target["activity_id"], patch, key,
                [e.model_dump(mode="json") for e in action.evidence],
            )
            return updated.model_dump(mode="json")
        if action.type == "post_team_update":
            posted = self.world.team_post(
                action.target["party_id"], action.args["text"], _about(action),
                action.args.get("thread_id"), key,
            )
            return posted.model_dump(mode="json")
        if action.type == "schedule_meeting":
            a = action.args
            meeting = self.world.meeting_create(
                a["title"], _dt(a["start"]), _dt(a["end"]), list(a["attendees"]),
                _about(action), a.get("agenda", ""), key,
            )
            return meeting.model_dump(mode="json")
        if action.type == "file_document":
            filed = self.world.doc_file(
                action.target["message_id"], action.args["kind"], action.args.get("package"),
                key, doc_id=action.args.get("doc_id"),
            )
            return filed.model_dump(mode="json")
        if action.type == "read":
            return {"data": self.world.records_get(action.target["entity"], action.target["id"])}
        if action.type in ("note", "approve_plan"):
            return {}  # nothing in the world: a note, or a human's approval of a composed plan
        # An unknown type (Tier 2 by default) has no executor: never log it as done.
        raise ValueError(f"no executor for action type {action.type!r}")

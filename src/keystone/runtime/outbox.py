"""Exactly-once outbox: intent -> (approval) -> execute with idempotency key -> confirm.

Protocol per action: append ``intent``; Tier 2 appends ``approval_requested`` and
stops; otherwise call the world with the key, then append ``effect_executed`` and
``effect_confirmed``. The world dedupes on the key, and ``reconcile`` asks the world
whether an effect already exists before anything is retried, so a crash anywhere in
the sequence can never produce a second side effect.

``fold`` applies status transitions literally, so the outbox never appends an event
that would move an intent backwards (an existing intent is never re-recorded).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from keystone.harness.faults import ToolUnavailable
from keystone.runtime.decisions import Action
from keystone.runtime.gate import TIER_BY_ACTION, GateResult, Tier, idempotency_key
from keystone.runtime.ledger import EventKind, Ledger
from keystone.runtime.state import IntentRecord, fold
from keystone.world.service import UnknownParty, WorldService

OutcomeStatus = Literal["executed", "duplicate", "awaiting_approval", "blocked", "failed"]
_WORLD_EFFECT_TYPES = ("send_email", "update_record")


class Outcome(BaseModel):
    status: OutcomeStatus
    key: str
    approval_id: str | None = None
    error: str | None = None  # set when status is "failed" on this call


def _about(action: Action) -> list[str]:
    """The submittal ids a send names in ``about``, recorded on the world message (R44)."""
    about = action.args.get("about")
    return [a for a in about if isinstance(a, str)] if isinstance(about, list) else []


def _no_hook(point: str) -> None:
    return None


class Outbox:
    def __init__(
        self, ledger: Ledger, world: WorldService, crash_hook: Callable[[str], None] = _no_hook
    ) -> None:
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
        if existing is not None:
            if existing.status in ("confirmed", "executed", "awaiting_approval", "rejected"):
                return self._passive_outcome(existing)
            # recorded / approved / failed: continue without a new intent event, and from
            # here on act ONLY on the recorded action (what was shown for approval), never
            # on the caller's copy, which may differ in fields the key ignores (body).
            action = existing.action
        else:
            self.ledger.append(
                job_id, EventKind.intent, {"key": key, "action": action.model_dump(mode="json")},
                sim_time,
            )
            self.crash_hook(f"after_intent:{action.type}")

        status = existing.status if existing is not None else "recorded"
        tier = TIER_BY_ACTION.get(action.type, Tier.EXTERNAL)
        if tier == Tier.EXTERNAL and status in ("recorded",):
            approval_id = "AP-" + key[:10]
            self.ledger.append(
                job_id, EventKind.approval_requested,
                {"key": key, "approval_id": approval_id}, sim_time,
            )
            return Outcome(status="awaiting_approval", key=key, approval_id=approval_id)
        return self._execute(job_id, action, key, sim_time)

    def execute_approved(self, job_id: str, key: str, sim_time: datetime) -> Outcome:
        record = fold(self.ledger.events(job_id)).intents.get(key)
        if record is None:
            raise KeyError(f"no intent {key!r} in job {job_id!r}")
        if record.status != "approved":
            return self._passive_outcome(record)
        return self._execute(job_id, record.action, key, sim_time)

    def reconcile(self, job_id: str, sim_time: datetime) -> list[str]:
        """Confirm intents whose effect already exists in the world; never re-send."""
        state = fold(self.ledger.events(job_id))
        confirmed: list[str] = []
        for key, record in state.intents.items():
            if record.status not in ("recorded", "approved", "executed", "failed"):
                continue
            if record.action.type not in _WORLD_EFFECT_TYPES:
                continue
            effect = self.world.effects_lookup(key)
            if effect is None:
                continue
            if record.status != "executed":
                self.ledger.append(
                    job_id, EventKind.effect_executed,
                    {"key": key, "result": effect.result}, sim_time,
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
        return Outcome(status="blocked", key=record.key)  # rejected, or not approved yet

    def _execute(self, job_id: str, action: Action, key: str, sim_time: datetime) -> Outcome:
        try:
            result = self._call_world(action, key)
        except ToolUnavailable:
            return self._fail(job_id, key, "tool_unavailable", sim_time)
        except (UnknownParty, KeyError, ValueError) as exc:
            return self._fail(job_id, key, type(exc).__name__, sim_time)
        self.crash_hook(f"after_execute:{action.type}")
        self.ledger.append(
            job_id, EventKind.effect_executed, {"key": key, "result": result}, sim_time
        )
        self.ledger.append(job_id, EventKind.effect_confirmed, {"key": key}, sim_time)
        return Outcome(status="executed", key=key)

    def _fail(self, job_id: str, key: str, error: str, sim_time: datetime) -> Outcome:
        self.ledger.append(
            job_id, EventKind.effect_failed, {"key": key, "error": error}, sim_time
        )
        return Outcome(status="failed", key=key, error=error)

    def _call_world(self, action: Action, key: str) -> dict:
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
        if action.type == "read":
            return {"data": self.world.records_get(action.target["entity"], action.target["id"])}
        if action.type == "note":
            return {}  # internal only, nothing in the world
        # An unknown type (Tier 2 by default) has no executor: never log it as done.
        raise ValueError(f"no executor for action type {action.type!r}")

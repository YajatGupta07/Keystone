"""The agent's only door into the simulated project: mail, records, schedule.

Every public method first consults the fault injector. Side-effecting tools
(``mail_send``, ``records_update``) are idempotent on ``idempotency_key``.

Two store events are not atomic together, so each write appends its *data*
event first and the ``effect_recorded`` event second. A crash between them is
repaired on the next call with the same key: the data is found (a message with
that key, or the key inside the entity's ``history``), the missing effect is
recorded, and the call reports ``duplicate=True`` without acting again.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from datetime import datetime

from pydantic import BaseModel

from keystone_agent.harness.clock import VirtualClock
from keystone_agent.harness.faults import FaultInjector
from keystone_agent.world.models import Activity, EffectRecord, Message, Party
from keystone_agent.world.store import WorldStore

AGENT_ID = "KEYSTONE"
_PROTECTED_FIELDS = frozenset({"id", "history", "bank_ref"})  # bank_ref: ruling R42


class UnknownParty(Exception):
    """The party id does not exist in the world."""


class SendResult(BaseModel):
    message_id: str
    duplicate: bool


class UpdateResult(BaseModel):
    applied: bool
    duplicate: bool


class WorldService:
    def __init__(
        self,
        store: WorldStore,
        clock: VirtualClock,
        faults: FaultInjector | None = None,
        on_outbound: Callable[[Message], None] | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self._faults = faults
        self._on_outbound = on_outbound

    @property
    def store(self) -> WorldStore:
        return self._store

    def unfaulted(self) -> "WorldService":
        """The same world with no fault injection: scripted outages are for Keystone's own
        tool calls, never consumed by an observer."""
        view = copy.copy(self)
        view._faults = None
        return view

    def _fault(self, tool: str) -> None:
        if self._faults is not None:
            self._faults.before_tool(tool, self._clock.now())

    def next_message_id(self) -> str:
        """Next deterministic message id on this branch (also used for inbound NPC mail)."""
        return f"M-{len(self._store.query('message')) + 1:04d}"

    # ---- mail ---------------------------------------------------------

    def mail_send(
        self,
        to_party: str,
        subject: str,
        body: str,
        thread_id: str | None,
        idempotency_key: str,
        about: list[str] | None = None,
    ) -> SendResult:
        self._fault("mail_send")
        effect = self._store.effect(idempotency_key)
        if effect is not None:
            return SendResult(message_id=effect.result["message_id"], duplicate=True)
        existing = self._store.query("message", idempotency_key=idempotency_key)
        if existing:  # crashed after message_delivered, before effect_recorded
            message_id = existing[0]["id"]
            self._record_effect(idempotency_key, "mail_send", {"message_id": message_id})
            return SendResult(message_id=message_id, duplicate=True)
        if self._store.get("party", to_party) is None:
            raise UnknownParty(to_party)

        now = self._clock.now()
        message_id = self.next_message_id()
        message = Message(
            id=message_id,
            channel="email",
            thread_id=thread_id if thread_id is not None else f"T-{message_id}",
            from_party=AGENT_ID,
            to_party=to_party,
            sent_at=now,
            subject=subject,
            body=body,
            idempotency_key=idempotency_key,
            about=list(about or []),
        )
        self._store.append("message_delivered", {"message": message.model_dump(mode="json")}, now)
        self._record_effect(idempotency_key, "mail_send", {"message_id": message_id})
        if self._on_outbound is not None:
            self._on_outbound(message)
        return SendResult(message_id=message_id, duplicate=False)

    def mail_search(
        self,
        party_id: str | None = None,
        thread_id: str | None = None,
        since: datetime | None = None,
        inbound_only: bool = False,
    ) -> list[Message]:
        self._fault("mail_search")
        messages = [Message.model_validate(m) for m in self._store.query("message")]
        if party_id is not None:
            messages = [m for m in messages if party_id in (m.from_party, m.to_party)]
        if thread_id is not None:
            messages = [m for m in messages if m.thread_id == thread_id]
        if since is not None:
            messages = [m for m in messages if m.sent_at >= since]
        if inbound_only:
            messages = [m for m in messages if m.from_party != AGENT_ID]
        return sorted(messages, key=lambda m: (m.sent_at, m.id))

    def mail_read(self, message_id: str) -> Message:
        self._fault("mail_read")
        data = self._store.get("message", message_id)
        if data is None:
            raise KeyError(f"message {message_id!r} does not exist")
        return Message.model_validate(data)

    # ---- records ------------------------------------------------------

    def records_get(self, entity: str, id: str) -> dict:
        self._fault("records_get")
        data = self._store.get(entity, id)
        if data is None:
            raise KeyError(f"{entity} {id!r} does not exist")
        return data

    def records_query(self, entity: str, **filters: object) -> list[dict]:
        self._fault("records_query")
        return self._store.query(entity, **filters)

    def records_update(
        self, entity: str, id: str, patch: dict, idempotency_key: str, evidence: list[dict]
    ) -> UpdateResult:
        self._fault("records_update")
        if self._store.effect(idempotency_key) is not None:
            return UpdateResult(applied=False, duplicate=True)
        current = self._store.get(entity, id)
        if current is None:
            raise KeyError(f"{entity} {id!r} does not exist")
        forbidden = _PROTECTED_FIELDS & patch.keys()
        if forbidden:
            raise ValueError(f"cannot patch protected field(s): {sorted(forbidden)}")

        history = current.get("history", [])
        if any(h.get("idempotency_key") == idempotency_key for h in history):
            # crashed after entity_patch, before effect_recorded
            self._record_effect(idempotency_key, "records_update", {"entity": entity, "id": id})
            return UpdateResult(applied=False, duplicate=True)

        now = self._clock.now()
        entry = {
            "at": now.isoformat(),
            "patch": patch,
            "evidence": evidence,
            "idempotency_key": idempotency_key,
        }
        self._store.append(
            "entity_patch",
            {"entity": entity, "id": id, "patch": {**patch, "history": [*history, entry]}},
            now,
        )
        self._record_effect(idempotency_key, "records_update", {"entity": entity, "id": id})
        return UpdateResult(applied=True, duplicate=False)

    def records_create(self, entity: str, id: str, data: dict) -> bool:
        """Engine-owned insert of a new record (R72c: a PO and its tracked item). Idempotent:
        False when the id already exists."""
        self._fault("records_update")
        if self._store.get(entity, id) is not None:
            return False
        self._store.append("entity_upsert", {"entity": entity, "id": id, "data": data},
                           self._clock.now(), cause="engine")
        return True

    # ---- schedule, contacts, effects, clock -----------------------------

    def schedule_get(self) -> list[Activity]:
        self._fault("schedule_get")
        return [Activity.model_validate(a) for a in self._store.query("activity")]

    def contacts_get(self, party_id: str) -> Party:
        self._fault("contacts_get")
        data = self._store.get("party", party_id)
        if data is None:
            raise UnknownParty(party_id)
        return Party.model_validate(data)

    def effects_lookup(self, key: str) -> EffectRecord | None:
        self._fault("effects_lookup")
        return self._store.effect(key)

    def clock_now(self) -> datetime:
        self._fault("clock_now")
        return self._clock.now()

    # ---- internals ----------------------------------------------------

    def _record_effect(self, key: str, kind: str, result: dict) -> None:
        self._store.append(
            "effect_recorded", {"key": key, "kind": kind, "result": result}, self._clock.now()
        )

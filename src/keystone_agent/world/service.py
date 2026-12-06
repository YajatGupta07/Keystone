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
import re
from collections.abc import Callable
from datetime import datetime

from pydantic import BaseModel

from keystone_agent.connectors.router import ADAPTER_KIND, ChannelRouter
from keystone_agent.harness.clock import VirtualClock
from keystone_agent.harness.faults import FaultInjector
from keystone_agent.world.models import (
    Activity,
    Doc,
    EffectRecord,
    Meeting,
    Message,
    Party,
    Po,
)
from keystone_agent.world.store import WorldStore

AGENT_ID = "KEYSTONE"
_PROTECTED_FIELDS = frozenset({"id", "history", "bank_ref"})  # bank_ref: ruling R42


class UnknownParty(Exception):
    """The party id does not exist in the world."""


class SendResult(BaseModel):
    message_id: str
    duplicate: bool


class PoResult(BaseModel):
    po_id: str
    message_id: str
    duplicate: bool


class MeetingResult(BaseModel):
    meeting_id: str
    duplicate: bool


class DocResult(BaseModel):
    doc_id: str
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
        on_meeting: Callable[[dict], None] | None = None,
        router: ChannelRouter | None = None,
        crash_hook: Callable[[str], None] | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self._faults = faults
        self._on_outbound = on_outbound
        self._on_meeting = on_meeting
        self._router = router
        self._crash_hook = crash_hook
        self._known: dict[str, dict] = {}

    @property
    def store(self) -> WorldStore:
        return self._store

    def unfaulted(self) -> WorldService:
        """The same world with no fault injection: scripted outages are for Keystone's own
        tool calls, never consumed by an observer."""
        view = copy.copy(self)
        view._faults = None
        view._router = None  # an observer's or a what-if write never reaches a real channel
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
        external = None
        if self._route("email", [to_party]) is not None:
            external = self._deliver_external(
                "email", "gmail", [to_party],
                self._email_payload(to_party, subject, body, thread_id, about),
                idempotency_key, "send_email",
            )
        message = self._deliver(
            "email", to_party, subject, body, thread_id, idempotency_key, about, external
        )
        if external is not None:
            self._crash("after_data", "send_email")
        message_id = message.id
        self._record_effect(idempotency_key, "mail_send", {"message_id": message_id})
        if self._on_outbound is not None and external is None:  # no sim reply for real parties
            self._on_outbound(message)
        return SendResult(message_id=message_id, duplicate=False)

    def _deliver(
        self,
        channel: str,
        to_party: str,
        subject: str,
        body: str,
        thread_id: str | None,
        key: str,
        about: list[str] | None,
        external: dict | None = None,
    ) -> Message:
        """Append the ``message_delivered`` data event (no effect record, no outbound hook).
        ``external`` (a real delivery already made) rides on the event, not the message."""
        if self._store.get("party", to_party) is None:
            raise UnknownParty(to_party)
        now = self._clock.now()
        message_id = self.next_message_id()
        message = Message(
            id=message_id,
            channel=channel,  # type: ignore[arg-type]
            thread_id=thread_id if thread_id is not None else f"T-{message_id}",
            from_party=AGENT_ID,
            to_party=to_party,
            sent_at=now,
            subject=subject,
            body=body,
            idempotency_key=key,
            about=list(about or []),
        )
        payload: dict = {"message": message.model_dump(mode="json")}
        if external is not None:
            payload["external"] = external
        self._store.append("message_delivered", payload, now)
        return message

    def team_post(
        self,
        party_id: str,
        text: str,
        about: list[str],
        thread_id: str | None,
        idempotency_key: str,
    ) -> SendResult:
        self._fault("team_post")
        effect = self._store.effect(idempotency_key)
        if effect is not None:
            return SendResult(message_id=effect.result["message_id"], duplicate=True)
        existing = self._store.query("message", idempotency_key=idempotency_key)
        if existing:  # crashed after message_delivered, before effect_recorded
            self._record_effect(idempotency_key, "team_post", {"message_id": existing[0]["id"]})
            return SendResult(message_id=existing[0]["id"], duplicate=True)
        external, channel = None, self._route("team", [party_id])
        if channel is not None:
            external = self._deliver_external(
                "team", channel, [party_id],
                self._team_payload(party_id, channel, text, thread_id, about),
                idempotency_key, "post_team_update",
            )
        message = self._deliver(
            "team", party_id, "Team update", text, thread_id, idempotency_key, about, external
        )
        if external is not None:
            self._crash("after_data", "post_team_update")
        self._record_effect(idempotency_key, "team_post", {"message_id": message.id})
        if self._on_outbound is not None and external is None:
            self._on_outbound(message)
        return SendResult(message_id=message.id, duplicate=False)

    def po_issue(
        self,
        party_id: str,
        package: str,
        subject: str,
        body: str,
        about: list[str],
        idempotency_key: str,
    ) -> PoResult:
        """The PO email to the vendor and the PO record, as one idempotent effect. Two data
        events (message, then PO) precede ``effect_recorded``; a crash after either is resumed
        by the next call with the key."""
        self._fault("po_issue")
        effect = self._store.effect(idempotency_key)
        if effect is not None:
            return PoResult(**effect.result, duplicate=True)
        message = next(iter(self._store.query("message", idempotency_key=idempotency_key)), None)
        po = next(iter(self._store.query("po", idempotency_key=idempotency_key)), None)
        had_po, sent, message_external = po is not None, None, False
        if message is None:
            external = None
            if self._route("email", [party_id]) is not None:
                external = self._deliver_external(
                    "email", "gmail", [party_id],
                    self._email_payload(party_id, subject, body, None, about),
                    idempotency_key, "issue_po",
                )
            sent = self._deliver(
                "email", party_id, subject, body, None, idempotency_key, about, external
            )
            message = sent.model_dump(mode="json")
            message_external = external is not None
            if external is not None:
                self._crash("after_data", "issue_po")
        if po is None:
            nums = (re.fullmatch(r"PO-(\d+)", p["id"]) for p in self._store.query("po"))
            n = max((int(m[1]) for m in nums if m), default=0) + 1
            po = Po(
                id=f"PO-{n}", vendor_id=party_id, equipment_id=package,
                issued=self._clock.now().date(),
                idempotency_key=idempotency_key,
            ).model_dump(mode="json")
            self._store.append(
                "entity_upsert", {"entity": "po", "id": po["id"], "data": po}, self._clock.now(),
                cause="engine",
            )
        result = {"po_id": po["id"], "message_id": message["id"]}
        self._record_effect(idempotency_key, "po_issue", result)
        if sent is not None and self._on_outbound is not None and not message_external:
            self._on_outbound(sent)
        return PoResult(**result, duplicate=had_po)

    def meeting_create(
        self,
        title: str,
        start: datetime,
        end: datetime,
        attendees: list[str],
        about: list[str],
        agenda: str,
        idempotency_key: str,
    ) -> MeetingResult:
        self._fault("meeting_create")
        effect = self._store.effect(idempotency_key)
        if effect is not None:
            return MeetingResult(meeting_id=effect.result["meeting_id"], duplicate=True)
        existing = self._store.query("meeting", idempotency_key=idempotency_key)
        if existing:  # crashed after the meeting landed, before effect_recorded
            self._record_effect(idempotency_key, "meeting_create", {"meeting_id": existing[0]["id"]})
            if self._on_meeting is not None and not existing[0].get("external_id"):
                # the crash may have come before the callback (never for a real meeting)
                self._on_meeting(existing[0])
            return MeetingResult(meeting_id=existing[0]["id"], duplicate=True)
        external = None
        if self._route("meeting", list(attendees)) is not None:
            external = self._deliver_external(
                "meeting", "calendar", [a for a in attendees if self._store.get("party", a)],
                self._meeting_payload(title, start, end, attendees, about, agenda),
                idempotency_key, "schedule_meeting",
            )
        n = len(self._store.query("meeting")) + 1
        while self._store.get("meeting", f"MTG-{n:04d}") is not None:
            n += 1
        meeting_id = f"MTG-{n:04d}"
        meeting = Meeting(
            id=meeting_id,
            title=title, start=start, end=end, attendees=list(attendees), about=list(about),
            agenda=agenda, rsvps={a: "needsAction" for a in attendees},
            idempotency_key=idempotency_key,
            external_id=external["id"] if external else None,
        )
        upsert: dict = {"entity": "meeting", "id": meeting.id, "data": meeting.model_dump(mode="json")}
        if external is not None:
            upsert["external"] = external
        self._store.append("entity_upsert", upsert, self._clock.now(), cause="engine")
        if external is not None:
            self._crash("after_data", "schedule_meeting")
        self._record_effect(idempotency_key, "meeting_create", {"meeting_id": meeting.id})
        if self._on_meeting is not None and external is None:
            self._on_meeting(meeting.model_dump(mode="json"))
        return MeetingResult(meeting_id=meeting.id, duplicate=False)

    def doc_file(
        self,
        message_id: str,
        kind: str,
        package: str | None,
        idempotency_key: str,
        doc_id: str | None = None,
    ) -> DocResult:
        """File a received message as a ``doc``: the text is the message body verbatim, never
        model text. ``doc_id`` pins the id (the engine keeps quote ids stable)."""
        self._fault("doc_file")
        effect = self._store.effect(idempotency_key)
        if effect is not None:
            return DocResult(doc_id=effect.result["doc_id"], duplicate=True)
        existing = self._store.query("doc", idempotency_key=idempotency_key)
        if existing:  # crashed after the doc landed, before effect_recorded
            self._record_effect(idempotency_key, "doc_file", {"doc_id": existing[0]["id"]})
            return DocResult(doc_id=existing[0]["id"], duplicate=True)
        msg = self._store.get("message", message_id)
        if msg is None:
            raise KeyError(f"message {message_id!r} does not exist")
        held = self._store.get("doc", doc_id) if doc_id is not None else None
        if held is not None:
            if held["source_message"] == message_id and held["kind"] == kind:
                # the same filing under a new key: idempotent, never a second doc
                self._record_effect(idempotency_key, "doc_file", {"doc_id": doc_id})
                return DocResult(doc_id=doc_id, duplicate=True)
            raise ValueError(f"doc {doc_id!r} already exists with a different key")
        same = [d for d in self._store.query("doc", source_message=message_id)
                if d["kind"] == kind]
        if same:  # another filing path (cascade or general agent) already filed this message
            self._record_effect(idempotency_key, "doc_file", {"doc_id": same[0]["id"]})
            return DocResult(doc_id=same[0]["id"], duplicate=True)
        if doc_id is None:
            n = len(self._store.query("doc")) + 1
            while self._store.get("doc", f"DOC-{n:04d}") is not None:
                n += 1
            doc_id = f"DOC-{n:04d}"
        doc = Doc(
            id=doc_id, kind=kind, party_id=msg["from_party"], package=package, text=msg["body"],  # type: ignore[arg-type]
            received=datetime.fromisoformat(msg["sent_at"]).date(), source_message=message_id,
            idempotency_key=idempotency_key,
        )
        self._store.append(
            "entity_upsert",
            {"entity": "doc", "id": doc_id, "data": doc.model_dump(mode="json")},
            self._clock.now(), cause="engine",
        )
        self._record_effect(idempotency_key, "doc_file", {"doc_id": doc_id})
        return DocResult(doc_id=doc_id, duplicate=False)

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
        self, entity: str, id: str, patch: dict, idempotency_key: str, evidence: list[dict],
        cause: str | None = None,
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
            cause=cause,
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

    # ---- real channels (spec 6.3: deliver first, then record) ------------------

    def _crash(self, point: str, action_type: str) -> None:
        if self._crash_hook is not None:
            self._crash_hook(f"{point}:{action_type}")

    def _route(self, kind: str, party_ids: list[str]) -> str | None:
        return None if self._router is None else self._router.route(kind, party_ids)  # type: ignore[arg-type]

    def _reply_to(self, channel: str, thread_id: str | None, to_party: str) -> dict:
        """Threading fields for a reply in a world thread whose newest inbound message came in
        over ``channel`` from ``to_party`` (the poller records ``external {thread, message_id}``).
        A Gmail message id of another party is never threaded onto a reply to this one."""
        if thread_id is None:
            return {}
        ref: dict = {}
        for e in self._store.events():
            if e.kind == "message_delivered" and e.cause == "connector":
                x = e.payload.get("external") or {}
                m = e.payload["message"]
                # Gmail only: a Message-ID is one person's mail; a Slack thread is shared
                if (m["thread_id"] == thread_id and x.get("channel") == channel
                        and (channel != "gmail" or m["from_party"] == to_party)):
                    ref = x
        if channel == "gmail" and ref.get("thread") and ref.get("message_id"):
            return {"gmail_thread_id": ref["thread"], "gmail_reply_to": ref["message_id"]}
        if channel == "slack" and ref.get("thread"):
            return {"slack_thread_ts": ref["thread"]}
        return {}

    def connector_message_ids(self) -> set[str]:
        """Ids of the world messages the poller wrote from a real channel."""
        return {
            e.payload["message"]["id"] for e in self._store.events()
            if e.kind == "message_delivered" and e.cause == "connector"
        }

    def _email_payload(self, to_party: str, subject: str, body: str, thread_id, about) -> dict:
        m = self._router.config.parties[to_party]
        return {"to": m.email, "party_id": to_party, "subject": subject, "body": body,
                "thread_id": thread_id, "about": list(about or []),
                **self._reply_to("gmail", thread_id, to_party)}

    def _team_payload(self, party_id: str, channel: str, text: str, thread_id, about) -> dict:
        m = self._router.config.parties[party_id]
        who = {"slack_user": m.slack_user} if channel == "slack" else {"to": m.email}
        return {**who, "party_id": party_id, "text": text, "subject": "Team update",
                "body": text, "thread_id": thread_id, "about": list(about or []),
                **self._reply_to(channel, thread_id, party_id)}

    def _meeting_payload(self, title, start, end, attendees, about, agenda) -> dict:
        parties = self._router.config.parties
        mapped = [{"party_id": a, "email": parties[a].email}
                  for a in attendees if a in parties and parties[a].email]
        return {"title": title, "start": start.isoformat(), "end": end.isoformat(),
                "attendees": mapped, "unmapped": [a for a in attendees if a not in
                                                  {m["party_id"] for m in mapped}],
                "about": list(about), "agenda": agenda}

    def _deliver_external(
        self, kind: str, channel: str, party_ids: list[str], payload: dict, key: str,
        action_type: str,
    ) -> dict:
        """Step 3: nothing is written to the world before this returns. An unknown party is
        refused first so nothing leaves for a party the world does not have."""
        for p in party_ids:
            if self._store.get("party", p) is None:
                raise UnknownParty(p)
        known = self._known.pop(key, None)
        if known is not None:
            self._crash("after_deliver", action_type)
            return known
        ext_id = self._router.deliver_once(ADAPTER_KIND[channel], channel, payload, key)
        self._crash("after_deliver", action_type)
        return {"channel": channel, "id": ext_id}

    def delivered_externally(
        self, kind: str, party_ids: list[str], payload: dict, key: str
    ) -> dict | None:
        """``{channel, id}`` if the real service already has ``key``, else None (also None when
        the write is not mapped). Lookup only."""
        channel = self._route(kind, party_ids)
        if channel is None:
            return None
        found = self._router.lookup_once(ADAPTER_KIND[channel], channel, payload, key)
        return None if found is None else {"channel": channel, "id": found}

    def adopt_external(self, key: str, external: dict) -> None:
        """The next write with ``key`` records this already-found delivery: no second lookup
        (an eventually consistent API could miss it and resend)."""
        self._known[key] = external

    def external_payload(self, kind: str, **a) -> tuple[list[str], dict] | None:
        """(party ids, adapter payload) for a mapped ``kind`` write, else None (outbox helper)."""
        if self._router is None:
            return None
        if kind == "email":
            ids = [a["party_id"]]
            if self._route("email", ids) is None:
                return None
            return ids, self._email_payload(
                a["party_id"], a["subject"], a["body"], a.get("thread_id"), a["about"]
            )
        if kind == "team":
            ids = [a["party_id"]]
            ch = self._route("team", ids)
            if ch is None:
                return None
            return ids, self._team_payload(a["party_id"], ch, a["text"], a.get("thread_id"), a["about"])
        ids = list(a["attendees"])
        if self._route("meeting", ids) is None:
            return None
        return ids, self._meeting_payload(a["title"], a["start"], a["end"], ids, a["about"], a["agenda"])

    # ---- internals ----------------------------------------------------

    def _record_effect(self, key: str, kind: str, result: dict) -> None:
        self._store.append(
            "effect_recorded", {"key": key, "kind": kind, "result": result}, self._clock.now()
        )

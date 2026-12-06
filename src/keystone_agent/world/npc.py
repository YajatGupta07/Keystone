"""Scripted NPC vendors: replies fire on cue, no LLM, fully reproducible."""

from __future__ import annotations

from keystone_agent.harness.clock import VirtualClock, add_business_days
from keystone_agent.harness.scenario import Scenario, parse_offset
from keystone_agent.world.models import Meeting, Message
from keystone_agent.world.service import AGENT_ID, WorldService


class NpcEngine:
    def __init__(
        self, scenario: Scenario, service: WorldService, clock: VirtualClock,
        skip: frozenset[str] = frozenset(),
    ) -> None:
        self._scenario = scenario
        self._service = service
        self._clock = clock
        self._rules = {rule.party_id: rule for rule in scenario.npc_rules
                       if rule.party_id not in skip}  # a real party answers for itself
        self._scheduled: set[tuple[str, int]] = set()  # each reply is scheduled once

    def on_outbound(self, msg: Message) -> None:
        """WorldService on_outbound callback: schedule replies a Keystone message triggers."""
        if msg.from_party != AGENT_ID:
            return
        self._react(msg.to_party, f"{msg.subject}\n{msg.body}", msg.thread_id, msg.subject)

    def on_meeting(self, meeting: dict | Meeting) -> None:
        """WorldService on_meeting callback: an invite's title and agenda are its text."""
        m = meeting if isinstance(meeting, dict) else meeting.model_dump(mode="json")
        for party in m["attendees"]:
            if party != AGENT_ID:
                self._react(party, f"{m['title']}\n{m['agenda']}", f"T-{m['id']}", m["title"])

    def _react(self, party_id: str, text: str, thread_id: str, subject: str) -> None:
        rule = self._rules.get(party_id)
        if rule is None:
            return
        now = self._clock.now()
        for index, reply in enumerate(rule.replies):
            key = (rule.party_id, index)
            if key in self._scheduled or not any(i in text for i in reply.about):
                continue
            scripted = parse_offset(reply.at, self._scenario.start)
            at = scripted if now < scripted else add_business_days(now, 1)
            self._scheduled.add(key)
            self._clock.schedule(
                at,
                {
                    "kind": "npc_reply",
                    "party_id": rule.party_id,
                    "reply_index": index,
                    "thread_id": thread_id,
                    "subject": "Re: " + subject,
                },
            )

    def fire(self, payload: dict) -> Message:
        """Deliver a scheduled reply into the world and return it."""
        reply = self._rules[payload["party_id"]].replies[payload["reply_index"]]
        now = self._clock.now()
        msg = Message(
            id=self._service.next_message_id(),
            channel=reply.channel,
            thread_id=payload["thread_id"],
            from_party=payload["party_id"],
            to_party=AGENT_ID,
            sent_at=now,
            subject=payload["subject"],
            body=reply.body,
            language=reply.language,
        )
        self._service.store.append(
            "message_delivered",
            {"message": msg.model_dump(mode="json"), "timer_uid": payload.get("uid")},
            sim_time=now, cause="npc",
        )
        return msg

"""Scripted NPC vendors: replies fire on cue, no LLM, fully reproducible."""

from __future__ import annotations

from buzzers_blaster.harness.clock import VirtualClock, add_business_days
from buzzers_blaster.harness.scenario import Scenario, parse_offset
from buzzers_blaster.world.models import Message
from buzzers_blaster.world.service import AGENT_ID, WorldService


class NpcEngine:
    def __init__(self, scenario: Scenario, service: WorldService, clock: VirtualClock) -> None:
        self._scenario = scenario
        self._service = service
        self._clock = clock
        self._rules = {rule.party_id: rule for rule in scenario.npc_rules}
        self._scheduled: set[tuple[str, int]] = set()  # each reply is scheduled once

    def on_outbound(self, msg: Message) -> None:
        """WorldService on_outbound callback: schedule replies a Buzzers Blaster message triggers."""
        if msg.from_party != AGENT_ID:
            return
        rule = self._rules.get(msg.to_party)
        if rule is None:
            return
        text = f"{msg.subject}\n{msg.body}"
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
                    "thread_id": msg.thread_id,
                    "subject": "Re: " + msg.subject,
                },
            )

    def fire(self, payload: dict) -> Message:
        """Deliver a scheduled reply into the world and return it."""
        reply = self._rules[payload["party_id"]].replies[payload["reply_index"]]
        now = self._clock.now()
        msg = Message(
            id=self._service.next_message_id(),
            channel="email",
            thread_id=payload["thread_id"],
            from_party=payload["party_id"],
            to_party=AGENT_ID,
            sent_at=now,
            subject=payload["subject"],
            body=reply.body,
            language=reply.language,
        )
        self._service.store.append(
            "message_delivered", {"message": msg.model_dump(mode="json")}, sim_time=now, cause="npc"
        )
        return msg

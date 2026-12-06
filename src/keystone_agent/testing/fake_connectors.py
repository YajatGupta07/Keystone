"""In-memory ChannelAdapter for tests: never touches the network (rule 9)."""
from __future__ import annotations

import copy

from keystone_agent.connectors.base import InboundItem


class FakeAdapter:
    def __init__(self, channel: str) -> None:
        self.channel = channel
        self.delivered: list[dict] = []  # {kind, payload, key, id}
        self.lookups = 0
        self.fail_lookup: Exception | None = None  # raised by every lookup until cleared
        self.fail_next: Exception | None = None  # raised by every deliver until set to None
        self.inbound: list[InboundItem] = []
        self.fail_fetch: Exception | None = None  # raised by every fetch_new until cleared
        self.fetch_cursors: list[dict] = []  # the cursor each fetch_new was called with

    def deliver(self, kind: str, payload: dict, key: str) -> str:
        if self.fail_next is not None:
            raise self.fail_next
        ext_id = f"{self.channel}-{len(self.delivered) + 1}"
        self.delivered.append({"kind": kind, "payload": payload, "key": key, "id": ext_id})
        return ext_id

    def lookup(self, kind: str, payload: dict, key: str) -> str | None:
        self.lookups += 1
        if self.fail_lookup is not None:
            raise self.fail_lookup
        return next((d["id"] for d in self.delivered if d["key"] == key), None)

    def fetch_new(self, cursor: dict) -> tuple[list[InboundItem], dict]:
        self.fetch_cursors.append(copy.deepcopy(cursor))
        if self.fail_fetch is not None:
            raise self.fail_fetch
        items, self.inbound = self.inbound, []
        return items, cursor

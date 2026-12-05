"""Which channel (if any) carries a write, and deliver-once on that channel."""
from __future__ import annotations

from typing import Literal

from keystone_agent.connectors.base import ChannelAdapter, ConnectorAuthError, external_key
from keystone_agent.connectors.config import ConnectorConfig

NO_ROUTER = None  # no config: WorldService behaves exactly as before
ADAPTER_KIND = {"gmail": "email", "slack": "team", "calendar": "meeting"}


class ChannelRouter:
    def __init__(
        self, config: ConnectorConfig, adapters: dict[str, ChannelAdapter], run_id: str
    ) -> None:
        self.config = config
        self.adapters = adapters
        self.run_id = run_id

    def route(self, kind: Literal["email", "team", "meeting"], party_ids: list[str]) -> str | None:
        maps = [self.config.parties.get(p) for p in party_ids]
        channel = None
        if kind == "email" and maps and all(m and m.email for m in maps):
            channel = "gmail"
        elif kind == "team" and maps and maps[0]:
            channel = "slack" if maps[0].slack_user else "gmail" if maps[0].email else None
        elif kind == "meeting" and any(m and m.email for m in maps):
            channel = "calendar"
        return channel if channel in self.config.enabled else None

    def deliver_once(self, kind: str, channel: str, payload: dict, key: str) -> str:
        """Look the external key up first; deliver only if absent. Raises ToolUnavailable or
        ConnectorAuthError before the caller writes anything to the world."""
        adapter, ext = self.adapters[channel], external_key(self.run_id, key)
        try:
            found = adapter.lookup(kind, payload, ext)
            return found if found is not None else adapter.deliver(kind, payload, ext)
        except ConnectorAuthError as e:
            e.channel = e.channel or channel
            raise

    def lookup_once(self, kind: str, channel: str, payload: dict, key: str) -> str | None:
        """Has ``key`` already been delivered on ``channel``? (no side effect)"""
        try:
            return self.adapters[channel].lookup(kind, payload, external_key(self.run_id, key))
        except ConnectorAuthError as e:
            e.channel = e.channel or channel
            raise

"""Shadow mode's second guard: a router that can read but never deliver."""
from __future__ import annotations

from keystone_agent.connectors.router import ChannelRouter


class ShadowViolation(RuntimeError):
    """Something tried to send on a real channel during a shadow run (a bug: the outbox
    turns every external action into a draft before it gets here)."""


class ShadowRouter(ChannelRouter):
    """Wraps a real router: routing and reads (the poller uses ``adapters`` to fetch inbound
    mail) work as before; ``deliver_once`` raises and ``lookup_once`` finds nothing."""

    def __init__(self, inner: ChannelRouter) -> None:
        super().__init__(inner.config, inner.adapters, inner.run_id)

    def deliver_once(self, kind: str, channel: str, payload: dict, key: str) -> str:
        raise ShadowViolation(f"shadow run: refused to deliver {kind} on {channel}")

    def lookup_once(self, kind: str, channel: str, payload: dict, key: str) -> str | None:
        return None  # nothing was ever sent, so there is nothing to find

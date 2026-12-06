"""The adapter contract every real channel implements, and the per-run external key."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Literal, Protocol


class ConnectorAuthError(Exception):
    """The service refused our credentials (HTTP 401/403). Retriable once re-authorised."""

    def __init__(self, message: str = "", channel: str | None = None) -> None:
        super().__init__(message)
        self.channel = channel


@dataclass(frozen=True)
class InboundItem:
    channel: Literal["gmail", "slack", "calendar"]
    external_id: str
    kind: Literal["message", "rsvp"]
    sender: str
    thread_ref: str | None
    subject: str
    body: str
    meeting_external_id: str | None = None
    response: str | None = None
    message_id: str | None = None  # Gmail Message-ID header, for In-Reply-To on our reply


class ChannelAdapter(Protocol):
    channel: str  # "gmail" | "calendar" | "slack"

    def deliver(self, kind: str, payload: dict, key: str) -> str:
        """Send it; returns the external id. ``key`` is the per-run external key."""
        ...

    def lookup(self, kind: str, payload: dict, key: str) -> str | None:
        """The external id if ``key`` was already delivered (e.g. before a crash), else None."""
        ...

    def fetch_new(self, cursor: dict) -> tuple[list[InboundItem], dict]: ...


def external_key(run_id: str, key: str) -> str:
    """The key sent to the real service: a second run of a scenario never collides."""
    return hashlib.sha256(f"{run_id}:{key}".encode()).hexdigest()

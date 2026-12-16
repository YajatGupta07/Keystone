"""Connector config: which channels are on and which sender maps to which party.

Lives outside the repo (`~/.config/keystone/connectors.toml`). Fails closed: unknown keys,
unknown channels and ambiguous identities raise ValueError instead of being ignored.
"""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from email.utils import parseaddr
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from keystone_agent.config import state_path

DEFAULT_DIR = state_path("config", Path.home() / ".config" / "keystone")  # read at import
FILE_NAME = "connectors.toml"
CHANNELS = ("gmail", "calendar", "slack")
_TOP_KEYS = {
    "enabled", "keystone_email", "calendar_id", "slack_team_channel",
    "slack_jobs_channel", "slack_approvers", "parties", "webhooks",
}
WEBHOOK_EVENTS = (
    "approval_needed", "approval_decided", "date_recorded", "escalation",
    "report_ready", "job_finished", "refusal",
)
_WEBHOOK_KEYS = {"url", "events"}  # the secret is a file (auth.py), never a key here
_SLACK_ID = re.compile(r"[UW][A-Z0-9]{8,}")
_LOCAL_HOSTS = {"localhost", "127.0.0.1"}
_PARTY_KEYS = {"email", "slack_user"}


@dataclass(frozen=True)
class PartyMap:
    email: str | None = None
    slack_user: str | None = None


@dataclass(frozen=True)
class WebhookConfig:
    url: str
    events: tuple[str, ...] = WEBHOOK_EVENTS


def _webhooks(raw: object) -> WebhookConfig:
    if not isinstance(raw, dict):
        raise ValueError("'webhooks' must be a table")  # noqa: TRY004
    if bad := sorted(set(raw) - _WEBHOOK_KEYS):
        raise ValueError(f"unknown key {bad[0]!r} in webhooks (the secret is a file, not a setting)")
    url = raw.get("url")
    if not isinstance(url, str):
        raise ValueError("webhooks 'url' must be a string")  # noqa: TRY004
    parts = urlsplit(url)
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in _LOCAL_HOSTS):
        raise ValueError("webhooks 'url' must be https (http only for localhost or 127.0.0.1)")
    events = raw.get("events", list(WEBHOOK_EVENTS))
    if not isinstance(events, list) or not all(isinstance(e, str) for e in events):
        raise ValueError("webhooks 'events' must be a list of names")
    if bad := [e for e in events if e not in WEBHOOK_EVENTS]:
        raise ValueError(f"unknown webhooks event {bad[0]!r}")
    return WebhookConfig(url, tuple(events))


@dataclass(frozen=True)
class ConnectorConfig:
    enabled: set[Literal["gmail", "calendar", "slack"]]
    keystone_email: str | None = None
    calendar_id: str = "primary"
    slack_team_channel: str | None = None
    slack_jobs_channel: str | None = None
    slack_approvers: tuple[str, ...] = ()
    webhooks: WebhookConfig | None = None
    parties: dict[str, PartyMap] = field(default_factory=dict)

    def party_for_email(self, addr: str) -> str | None:
        """Match the bare address only (case-insensitive); display names never count."""
        if not addr.isascii():  # str.lower() folds lookalikes such as U+212A to "k"
            return None
        want = parseaddr(addr, strict=True)[1].lower()
        if not want:
            return None
        return next((p for p, m in self.parties.items() if m.email and m.email.lower() == want), None)

    def party_for_slack(self, user: str) -> str | None:
        if not user.isascii():
            return None
        want = user.lower()
        return next(
            (p for p, m in self.parties.items() if m.slack_user and m.slack_user.lower() == want),
            None,
        )


def load_config(path: Path | None = None) -> ConnectorConfig | None:
    path = path or DEFAULT_DIR / FILE_NAME
    if not path.is_file():
        return None
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"{path.name}: invalid TOML: {e}") from e
    if bad := sorted(set(raw) - _TOP_KEYS):
        raise ValueError(f"unknown key {bad[0]!r} in {path.name}")
    enabled = raw.get("enabled", [])
    if not isinstance(enabled, list) or not all(isinstance(c, str) for c in enabled):
        raise ValueError("'enabled' must be a list of channel names")
    if bad := [c for c in enabled if c not in CHANNELS]:
        raise ValueError(f"unknown channel {bad[0]!r} in 'enabled'")
    for key in ("keystone_email", "calendar_id", "slack_team_channel", "slack_jobs_channel"):
        if key in raw and not isinstance(raw[key], str):
            raise ValueError(f"{key!r} must be a string")
    approvers = raw.get("slack_approvers", [])
    if not isinstance(approvers, list) or not all(
        isinstance(a, str) and _SLACK_ID.fullmatch(a) for a in approvers
    ):
        raise ValueError("'slack_approvers' must be a list of Slack user ids (U...)")
    parties_raw = raw.get("parties", {})
    if not isinstance(parties_raw, dict):
        raise ValueError("'parties' must be a table")  # noqa: TRY004
    parties: dict[str, PartyMap] = {}
    seen: dict[str, str] = {}
    for pid, body in parties_raw.items():
        if not isinstance(body, dict):
            raise ValueError(f"party {pid!r} must be a table")  # noqa: TRY004
        if bad := sorted(set(body) - _PARTY_KEYS):
            raise ValueError(f"unknown key {bad[0]!r} in party {pid!r}")
        for key, val in body.items():
            if not isinstance(val, str):
                raise ValueError(f"{key!r} of party {pid!r} must be a string")  # noqa: TRY004
            if not val or not val.isascii():
                raise ValueError(f"{key!r} of party {pid!r} must be non-empty ASCII")
            if key == "email" and parseaddr(val, strict=True)[1] != val:
                raise ValueError(f"'email' of party {pid!r} must be a bare address")
            ident = val.lower()
            if seen.setdefault(f"{key}:{ident}", pid) != pid:
                raise ValueError(f"{val!r} maps to both {seen[f'{key}:{ident}']!r} and {pid!r}")
        parties[pid] = PartyMap(**body)
    if raw.get("slack_team_channel") and raw.get("slack_team_channel") == raw.get("slack_jobs_channel"):
        raise ValueError("slack_jobs_channel must differ from slack_team_channel")
    return ConnectorConfig(
        enabled=set(enabled),
        keystone_email=raw.get("keystone_email"),
        calendar_id=raw.get("calendar_id", "primary"),
        slack_team_channel=raw.get("slack_team_channel"),
        slack_jobs_channel=raw.get("slack_jobs_channel"),
        slack_approvers=tuple(approvers),
        webhooks=_webhooks(raw["webhooks"]) if "webhooks" in raw else None,
        parties=parties,
    )

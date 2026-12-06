"""Real-channel connectors (Gmail, Calendar, Slack). Off unless a config file exists."""
from __future__ import annotations

from keystone_agent.connectors.config import ConnectorConfig
from keystone_agent.connectors.router import ChannelRouter


def build_router(config: ConnectorConfig, run_id: str) -> ChannelRouter:
    return ChannelRouter(config, build_adapters(config), run_id)


def build_adapters(config: ConnectorConfig) -> dict:
    """Real adapters for the ``enabled`` channels only. Token callables are lazy: a missing or
    expired credential raises ConnectorAuthError when first used (an escalation), never at load."""
    from keystone_agent.connectors import auth
    from keystone_agent.connectors.base import ConnectorAuthError
    from keystone_agent.connectors.calendar import CalendarAdapter
    from keystone_agent.connectors.gmail import GmailAdapter
    from keystone_agent.connectors.slack import SlackAdapter

    def slack_token() -> str:
        if not (token := auth.slack_token()):
            raise ConnectorAuthError("no Slack token: run `keystone connect slack`", "slack")
        return token

    def need(value: str | None, name: str) -> str:
        if not value:
            raise ValueError(f"connectors.toml needs {name!r} for this channel")
        return value

    adapters: dict = {}
    if "gmail" in config.enabled:
        adapters["gmail"] = GmailAdapter(
            lambda: auth.google_access_token(channel="gmail"),
            need(config.keystone_email, "keystone_email"),
        )
    if "calendar" in config.enabled:
        adapters["calendar"] = CalendarAdapter(
            lambda: auth.google_access_token(channel="calendar"), config.calendar_id
        )
    if "slack" in config.enabled:
        adapters["slack"] = SlackAdapter(
            slack_token, need(config.slack_team_channel, "slack_team_channel"),
            config.slack_jobs_channel,
        )
    return adapters

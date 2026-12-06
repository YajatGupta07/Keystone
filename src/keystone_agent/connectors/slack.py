"""Slack Web API over plain httpx: post a team message, find it by key, read replies."""
from __future__ import annotations

import re
from collections.abc import Callable
from decimal import Decimal, InvalidOperation

import httpx

from keystone_agent.connectors._http import call
from keystone_agent.connectors.base import ConnectorAuthError, InboundItem
from keystone_agent.harness.faults import ToolUnavailable

API = "https://slack.com/api"
_KEY = re.compile(r"[0-9a-f]{64}")
_USER = re.compile(r"[UW][A-Z0-9]{8,}")
_TS = re.compile(r"\d+\.\d+")
_PAGES = 5
# Credential or setup problems a human must fix; everything else is transient.
_AUTH_ERRORS = {
    "invalid_auth", "not_authed", "token_revoked", "account_inactive",
    "not_in_channel", "channel_not_found", "missing_scope",
}


def _escape(text: str) -> str:
    """Slack control characters: stops model text from forming <!channel> or <@U..> mentions."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _ts(value: object) -> Decimal | None:
    if not isinstance(value, str) or not _TS.fullmatch(value):
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


class SlackAdapter:
    channel = "slack"

    def __init__(
        self, token: Callable[[], str], team_channel: str, jobs_channel: str | None,
        client: httpx.Client | None = None,
    ) -> None:
        self._token = token
        self._team = team_channel
        self._jobs = jobs_channel
        self._client = client or httpx.Client(timeout=20.0)

    def _call(self, method: str, name: str, **kw) -> dict:
        """One Web API call. Slack answers 200 with ok:false for most errors."""
        _, data = call(self._client, self._token, "slack", method, f"{API}/{name}", **kw)
        if data.get("ok") is not True:
            err = data.get("error")
            if err in _AUTH_ERRORS:
                raise ConnectorAuthError(f"slack {err}", channel="slack")
            raise ToolUnavailable(f"slack: {err if isinstance(err, str) else 'not ok'}")
        return data

    def _pages(self, name: str, params: dict) -> list[dict]:
        """Messages across up to _PAGES pages of a GET list method."""
        out, cursor = [], ""
        for _ in range(_PAGES):
            data = self._call("GET", name, params={**params, **({"cursor": cursor} if cursor else {})})
            msgs = data.get("messages")
            if not isinstance(msgs, list):
                raise ToolUnavailable("slack: unexpected response")
            out += [m for m in msgs if isinstance(m, dict)]
            meta = data.get("response_metadata")
            cursor = meta.get("next_cursor") if isinstance(meta, dict) else ""
            if not cursor:
                break
            if not isinstance(cursor, str):
                raise ToolUnavailable("slack: unexpected response")
        return out

    def _check(self, key: str) -> None:
        if not _KEY.fullmatch(key):
            raise ValueError("external key must be 64 lowercase hex chars")

    def deliver(self, kind: str, payload: dict, key: str) -> str:
        self._check(key)
        user = payload.get("slack_user")
        if not isinstance(user, str) or not _USER.fullmatch(user):
            raise ConnectorAuthError("slack: bad slack_user mapping", channel="slack")
        body = {
            "channel": self._team,
            "text": f"<@{user}> {_escape(str(payload['text']))}",
            "metadata": {"event_type": "keystone_action", "event_payload": {"key": key}},
        }
        if payload.get("slack_thread_ts"):
            body["thread_ts"] = payload["slack_thread_ts"]
        ts = self._call("POST", "chat.postMessage", json=body).get("ts")
        if not isinstance(ts, str) or not ts:
            raise ToolUnavailable("slack: post returned no ts")  # lookup finds it later
        return ts

    def lookup(self, kind: str, payload: dict, key: str) -> str | None:
        self._check(key)
        params = {"channel": self._team, "include_all_metadata": "true", "limit": 200}
        for m in self._pages("conversations.history", params):
            meta = m.get("metadata")
            ev = meta.get("event_payload") if isinstance(meta, dict) else None
            if isinstance(ev, dict) and ev.get("key") == key and isinstance(m.get("ts"), str):
                return m["ts"]
        return None

    def fetch_new(self, cursor: dict) -> tuple[list[InboundItem], dict]:
        marks = dict(cursor.get("ts", {}))
        skipped = cursor.get("skipped_malformed", 0)
        items: list[InboundItem] = []
        threads = [t for t in cursor.get("threads", []) if isinstance(t, str)]
        for ch in [c for c in (self._team, self._jobs) if c]:
            old = marks.get(ch)
            seeding = _ts(old) is None
            params = {"channel": ch, "limit": 200, "oldest": "0" if seeding else old}
            msgs = self._pages("conversations.history", params)
            if ch == self._team and not seeding:  # replies are not in history
                for t in threads:
                    rp = {"channel": ch, "ts": t, "oldest": old, "limit": 200}
                    msgs += [m for m in self._pages("conversations.replies", rp)
                             if m.get("ts") != t]
            top = Decimal(0) if seeding else _ts(old)
            for m in msgs:
                ts = _ts(m.get("ts"))
                if ts is None:
                    skipped += 1
                    continue
                top = max(top, ts)
                if seeding or m.get("bot_id") or m.get("subtype"):
                    continue
                user = m.get("user")
                text = m.get("text", "")
                if not isinstance(user, str) or not user or not isinstance(text, str):
                    continue
                items.append(InboundItem(
                    channel="slack", external_id=f"{ch}:{m['ts']}", kind="message",
                    sender=user, thread_ref=m.get("thread_ts") or m["ts"], subject="", body=text,
                ))
            marks[ch] = str(old) if not seeding and top == _ts(old) else f"{top:.6f}"
        return items, {**cursor, "ts": marks, "skipped_malformed": skipped}

"""Slack Web API over plain httpx: post a team message, find it by key, read replies."""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from decimal import Decimal, InvalidOperation

import httpx

from keystone_agent.connectors._http import TIMEOUT, call
from keystone_agent.connectors.base import ConnectorAuthError, InboundItem
from keystone_agent.harness.faults import ToolUnavailable

API = "https://slack.com/api"
_KEY = re.compile(r"[0-9a-f]{64}")
_USER = re.compile(r"[UW][A-Z0-9]{8,}")
_TS = re.compile(r"\d+\.\d+")
_PAGES = 5
# A user message is kept unless it has a subtype outside these (joins, edits, bot_message...).
_REAL_SUBTYPES = {"thread_broadcast", "file_share", "me_message"}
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
        self._client = client or httpx.Client(timeout=TIMEOUT)

    def _call(self, method: str, name: str, **kw) -> dict:
        """One Web API call. Slack answers 200 with ok:false for most errors."""
        _, data = call(self._client, self._token, "slack", method, f"{API}/{name}", **kw)
        if data.get("ok") is not True:
            err = data.get("error")
            if err in _AUTH_ERRORS:
                raise ConnectorAuthError(f"slack {err}", channel="slack")
            raise ToolUnavailable(f"slack: {err if isinstance(err, str) else 'not ok'}")
        return data

    def _pages(self, name: str, params: dict, cap: int = _PAGES) -> tuple[list[dict], bool]:
        """Messages across up to ``cap`` pages of a GET list method, and whether pages remain."""
        out, cursor = [], ""
        for _ in range(cap):
            data = self._call("GET", name, params={**params, **({"cursor": cursor} if cursor else {})})
            msgs = data.get("messages")
            if not isinstance(msgs, list):
                raise ToolUnavailable("slack: unexpected response")
            out += [m for m in msgs if isinstance(m, dict)]
            meta = data.get("response_metadata")
            cursor = meta.get("next_cursor") if isinstance(meta, dict) else ""
            if not cursor:
                return out, False
            if not isinstance(cursor, str):
                raise ToolUnavailable("slack: unexpected response")
        return out, True

    @property
    def jobs_channel(self) -> str | None:
        return self._jobs

    def bot_user(self) -> str:
        """Our own Slack user id (auth.test), so our own reactions are never counted."""
        uid = self._call("GET", "auth.test").get("user_id")
        if not isinstance(uid, str) or not uid:
            raise ToolUnavailable("slack: auth.test returned no user_id")
        return uid

    def post(self, channel: str, text: str, key: str, thread_ts: str | None = None) -> str:
        """A plain post (no mention), tagged with ``key`` so ``find`` can recover it after a crash.
        ``text`` must already be escaped."""
        self._check(key)
        body = {"channel": channel, "text": text, "link_names": False,
                "metadata": {"event_type": "keystone_action", "event_payload": {"key": key}}}
        if thread_ts:
            body["thread_ts"] = thread_ts
        ts = self._call("POST", "chat.postMessage", json=body).get("ts")
        if not isinstance(ts, str) or not ts:
            raise ToolUnavailable("slack: post returned no ts")
        return ts

    def find(self, channel: str, key: str) -> str | None:
        """ts of a message OUR BOT posted in ``channel`` with this key, else None. A message
        without ``bot_id``, or from another bot's user, is never ours, whatever its metadata says."""
        self._check(key)
        me = self.bot_user()
        params = {"channel": channel, "include_all_metadata": "true", "limit": 200}
        for m in self._pages("conversations.history", params)[0]:
            meta = m.get("metadata")
            ev = meta.get("event_payload") if isinstance(meta, dict) else None
            if m.get("bot_id") and m.get("user") == me and isinstance(ev, dict) and ev.get("key") == key and isinstance(m.get("ts"), str):
                return m["ts"]
        return None

    def reactions(self, channel: str, ts: str) -> dict[str, list[str]]:
        """``{emoji name: [user ids]}`` on one message (reactions.get)."""
        data = self._call("GET", "reactions.get", params={"channel": channel, "timestamp": ts, "full": "true"})
        msg = data.get("message")
        out: dict[str, list[str]] = {}
        for r in (msg.get("reactions") if isinstance(msg, dict) else None) or []:
            if isinstance(r, dict) and isinstance(r.get("name"), str):
                out[r["name"]] = [u for u in r.get("users", []) if isinstance(u, str)]
        return out

    def _check(self, key: str) -> None:
        if not _KEY.fullmatch(key):
            raise ValueError("external key must be 64 lowercase hex chars")

    @staticmethod
    def _thread(payload: dict) -> str | None:
        t = payload.get("slack_thread_ts")
        return t if isinstance(t, str) and _TS.fullmatch(t) else None

    def deliver(self, kind: str, payload: dict, key: str) -> str:
        self._check(key)
        user = payload.get("slack_user")
        if not isinstance(user, str) or not _USER.fullmatch(user):
            raise ConnectorAuthError("slack: bad slack_user mapping", channel="slack")
        text = payload.get("text")
        if not isinstance(text, str):
            raise ToolUnavailable("slack: payload has no text")
        body = {
            "channel": self._team, "link_names": False,
            "text": f"<@{user}> {_escape(text)}",
            "metadata": {"event_type": "keystone_action", "event_payload": {"key": key}},
        }
        thread = self._thread(payload)
        if thread:  # an invalid thread ts is ignored: the post goes top-level
            body["thread_ts"] = thread
        ts = self._call("POST", "chat.postMessage", json=body).get("ts")
        if not isinstance(ts, str) or not ts:
            raise ToolUnavailable("slack: post returned no ts")  # lookup finds it later
        return ts

    def lookup(self, kind: str, payload: dict, key: str) -> str | None:
        self._check(key)
        params = {"channel": self._team, "include_all_metadata": "true", "limit": 200}
        scans = [("conversations.history", params)]
        if thread := self._thread(payload):  # a threaded post is not in channel history
            scans.append(("conversations.replies", {**params, "ts": thread}))
        for name, p in scans:
            for m in self._pages(name, p)[0]:
                meta = m.get("metadata")
                ev = meta.get("event_payload") if isinstance(meta, dict) else None
                if isinstance(ev, dict) and ev.get("key") == key and isinstance(m.get("ts"), str):
                    return m["ts"]
        return None

    def fetch_new(self, cursor: dict) -> tuple[list[InboundItem], dict]:
        marks = dict(cursor.get("ts", {}))
        skipped = cursor.get("skipped_malformed", 0)
        truncated = cursor.get("truncated", 0)
        latest = f"{time.time():.6f}"  # one upper bound for history and replies: no race
        items: list[InboundItem] = []
        seen: set[tuple[str, str]] = set()  # a broadcast reply is in history and in replies
        threads = [t for t in cursor.get("threads", []) if isinstance(t, str)]
        for ch in [c for c in (self._team, self._jobs) if c]:
            old = marks.get(ch)
            seeding = _ts(old) is None
            params = {"channel": ch, "latest": latest}
            if seeding:  # first sight of a channel: record the newest message, emit nothing
                msgs, _ = self._pages(
                    "conversations.history", {**params, "limit": 1}, cap=1)
            else:
                # shortcut: history is newest-first, so on a cap hit the mark jumps to the newest
                # ts and the older unread messages are skipped and counted in cursor["truncated"];
                # walk with latest= if a real workspace can exceed ~1000 messages between polls.
                msgs, cut = self._pages(
                    "conversations.history", {**params, "oldest": old, "limit": 200})
                truncated += cut
                if ch == self._team:  # replies are not in history
                    for t in threads:
                        more, cut = self._pages("conversations.replies", {
                            **params, "ts": t, "oldest": old, "limit": 200})
                        truncated += cut
                        msgs += [m for m in more if m.get("ts") != t]
            top = Decimal(0) if seeding else _ts(old)
            for m in msgs:
                ts = _ts(m.get("ts"))
                if ts is None:
                    skipped += 1
                    continue
                top = max(top, ts)
                if seeding or (ch, m["ts"]) in seen:
                    continue
                seen.add((ch, m["ts"]))
                if m.get("bot_id") or m.get("subtype", "thread_broadcast") not in _REAL_SUBTYPES:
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
        out = {**cursor, "ts": marks, "skipped_malformed": skipped}
        if truncated:
            out["truncated"] = truncated
        return items, out

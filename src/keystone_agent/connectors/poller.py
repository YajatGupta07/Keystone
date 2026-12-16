"""Inbound poller: real Gmail, Calendar and Slack traffic becomes Keystone world events.

Everything the poller needs to survive a restart lives in the world log: dedupe
(``sim_event external_seen``), cursors (``poll_cursor``, last one wins) and the last
``poll_error`` per channel. Each poll rebuilds that state from the log first, so a new
``Poller`` after a restart behaves like the old one. A sender becomes a party only through
``ConnectorConfig.party_for_email`` / ``party_for_slack``; everyone else is recorded as
``inbound_unmapped`` (hashed) and dropped.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from keystone_agent.connectors.base import InboundItem
from keystone_agent.connectors.config import ConnectorConfig
from keystone_agent.connectors.router import ChannelRouter
from keystone_agent.harness.clock import VirtualClock
from keystone_agent.logs import log
from keystone_agent.runtime.gate import INTERNAL_ROLES
from keystone_agent.world.models import JobRequest, Message
from keystone_agent.world.service import AGENT_ID
from keystone_agent.world.store import WorldStore

GOAL_CAP = 2000
# shortcut: only the newest 25 Slack threads are re-read for replies each poll (the rest are
# counted in cursor["threads_dropped"]); raise it (or prune by age) if a real workspace keeps
# more threads alive at once.
MAX_THREADS = 25
_KIND = {"gmail": "email", "slack": "team"}  # the world Message.channel of each adapter
_REQUEST_CHANNEL = {"gmail": "email", "slack": "slack"}
_ORDER = ("gmail", "calendar", "slack")


@dataclass
class PollResult:
    messages: int = 0
    rsvps: int = 0
    job_requests: list[str] = field(default_factory=list)
    unmapped: int = 0


@dataclass
class _Seen:
    """What the world log already says about this run's inbound traffic."""

    seen: set[tuple[str, str]] = field(default_factory=set)
    cursors: dict[str, dict] = field(default_factory=dict)
    errors: dict[str, str | None] = field(default_factory=dict)
    threads: dict[tuple[str, str], str] = field(default_factory=dict)  # (channel, ref) -> world thread
    slack_threads: list[str] = field(default_factory=list)  # thread ts, oldest first


class Poller:
    def __init__(
        self, router: ChannelRouter, store: WorldStore, clock: VirtualClock, config: ConnectorConfig
    ) -> None:
        self._router, self._store, self._clock, self._config = router, store, clock, config

    # ---- state from the log ------------------------------------------------------------

    def _scan(self) -> _Seen:
        s = _Seen()
        for e in self._store.events():
            p = e.payload
            if e.kind == "sim_event":
                kind = p.get("type")
                if kind == "external_seen":
                    s.seen.add((p["channel"], p["id"]))
                elif kind == "poll_cursor":
                    s.cursors[p["channel"]] = p["cursor"]
                elif kind == "poll_error":
                    s.errors[p["channel"]] = p["error"]
                continue
            x = p.get("external")
            if not isinstance(x, dict) or "channel" not in x:
                continue
            inbound = e.cause == "connector"
            if inbound:
                s.seen.add((x["channel"], x["id"]))
                chan, _, ts = x["id"].partition(":")
                if x["channel"] == "slack" and chan == self._config.slack_team_channel and x.get("thread") == ts:
                    s.slack_threads.append(ts)  # a top-level team post: its replies matter
            if e.kind != "message_delivered":
                continue
            world = p["message"]["thread_id"]
            if inbound and x.get("thread"):
                s.threads[(x["channel"], x["thread"])] = world
            elif not inbound:  # our own post: replies carry its id as threadId / thread_ts
                s.threads[(x["channel"], x["id"])] = world
                if x["channel"] == "slack":
                    s.slack_threads.append(x["id"])
        return s

    def _note(self, **payload: object) -> None:
        self._store.append("sim_event", payload, self._clock.now(), cause="connector")

    def _party_role(self, party: str) -> str | None:
        rec = self._store.get("party", party)
        return rec.get("role") if rec else None

    # ---- the poll ------------------------------------------------------------------------

    def poll(self) -> PollResult:
        result, st = PollResult(), self._scan()
        for ch in _ORDER:
            adapter = self._router.adapters.get(ch)
            if adapter is None or ch not in self._config.enabled:
                continue
            cursor = self._cursor_for(ch, st)
            if ch == "gmail" and "gmail" not in st.cursors:
                st.cursors["gmail"] = dict(cursor)  # the seed survives a failing first fetch
                self._note(type="poll_cursor", channel="gmail", cursor=cursor)
            try:
                items, new = adapter.fetch_new(cursor)
                new = dict(new)
            except Exception as e:  # noqa: BLE001 - one channel's outage never stops the others
                err = f"{type(e).__name__}: {e}"[:200]
                if st.errors.get(ch) != err:
                    log.warning("poll error channel=%s: %s", ch, err)
                    st.errors[ch] = err
                    self._note(type="poll_error", channel=ch, error=err)
                continue
            if st.errors.get(ch) is not None:
                st.errors[ch] = None
                self._note(type="poll_error", channel=ch, error=None)
            for item in items:
                if (item.channel, item.external_id) in st.seen:
                    continue
                self._handle(item, st, result, new)
                st.seen.add((item.channel, item.external_id))
                self._note(type="external_seen", channel=item.channel, id=item.external_id)
            if ch == "slack" and isinstance(new.get("threads"), list):
                dropped = max(0, len(new["threads"]) - MAX_THREADS + new.get("threads_dropped", 0))
                new["threads"] = new["threads"][-MAX_THREADS:]
                new["threads_dropped"] = dropped
            if new != st.cursors.get(ch):
                st.cursors[ch] = new
                self._note(type="poll_cursor", channel=ch, cursor=new)
        return result

    def _cursor_for(self, ch: str, st: _Seen) -> dict:
        cursor = dict(st.cursors.get(ch) or {})
        if ch == "gmail":
            cursor.setdefault("after", int(time.time()))  # never an empty cursor: Gmail refuses it
        elif ch == "calendar":
            cursor["meetings"] = self._tracked_meetings(cursor)
        elif ch == "slack":
            # rebuilt from the log in time order, never merged with the carried list
            cursor["threads"] = st.slack_threads[-MAX_THREADS:]
            cursor["threads_dropped"] = max(0, len(st.slack_threads) - MAX_THREADS)
        return cursor

    def _tracked_meetings(self, cursor: dict) -> list[str]:
        """Meetings we created that are still worth asking Google about: every new external id
        joins ``meetings`` (and ``known``, so a meeting Google dropped is not re-added); a
        cancelled meeting, or one that ended more than a day ago in real time, leaves it."""
        known = list(cursor.get("known", []))
        tracked = list(cursor.get("meetings", []))
        world = {m["external_id"]: m for m in self._store.query("meeting") if m.get("external_id")}
        for eid in world:
            if eid not in known:
                known.append(eid)
                tracked.append(eid)
        cursor["known"] = known
        real_now = datetime.now(UTC).replace(tzinfo=None)

        def live(eid: str) -> bool:
            m = world.get(eid)
            if m is None:
                return True
            end = datetime.fromisoformat(m["end"])
            end = end.astimezone(UTC).replace(tzinfo=None) if end.tzinfo else end
            return m.get("status") != "cancelled" and end + timedelta(days=1) >= real_now

        return [eid for eid in tracked if live(eid)]

    # ---- one item ------------------------------------------------------------------------

    def _handle(self, item: InboundItem, st: _Seen, result: PollResult, cursor: dict) -> None:
        if item.kind == "rsvp":
            return self._rsvp(item, result)
        cfg = self._config
        party = cfg.party_for_email(item.sender) if item.channel == "gmail" else cfg.party_for_slack(item.sender)
        if party is None:
            digest = hashlib.sha256(item.sender.lower().encode()).hexdigest()
            self._note(type="inbound_unmapped", channel=item.channel, sender_sha256=digest,
                       at=self._clock.now().isoformat())
            result.unmapped += 1
            return
        internal = self._party_role(party) in INTERNAL_ROLES
        slack_channel, _, ts = item.external_id.partition(":")
        if item.channel == "slack" and slack_channel == cfg.slack_jobs_channel:
            goal = self._goal(item)
            if goal is not None and internal:
                self._request(item, party, goal, result)
            return  # the jobs channel only carries requests
        if internal and item.channel == "gmail" and (goal := self._goal(item)) is not None:
            return self._request(item, party, goal, result)
        thread = st.threads.get((item.channel, item.thread_ref or "")) or f"T-{item.external_id}"
        if item.thread_ref:
            st.threads[(item.channel, item.thread_ref)] = thread
        now = self._clock.now()
        msg = Message(
            id=f"M-{len(self._store.query('message')) + 1:04d}", channel=_KIND[item.channel],  # type: ignore[arg-type]
            thread_id=thread, from_party=party, to_party=AGENT_ID, sent_at=now,
            subject=item.subject or "Team message", body=item.body,
        )
        external = {"channel": item.channel, "id": item.external_id, "thread": item.thread_ref,
                    "message_id": item.message_id}
        self._store.append(
            "message_delivered", {"message": msg.model_dump(mode="json"), "external": external},
            now, cause="connector",
        )
        result.messages += 1
        if item.channel == "slack" and item.thread_ref == ts and isinstance(cursor.get("threads"), list):
            cursor["threads"] = [*cursor["threads"], ts]  # replies to this post are read next poll

    @staticmethod
    def _goal(item: InboundItem) -> str | None:
        """The goal ('' if empty) when the item is shaped like a job request: Slack
        ``keystone: <goal>``, or an email whose subject starts ``Job:`` (the subject only: the
        body is never read as a goal). None when it is not a request."""
        if item.channel == "slack":
            text = item.body.strip()
            if text[:9].lower() != "keystone:":
                return None
            return text[9:].strip()[:GOAL_CAP]
        subject = item.subject.strip()
        return subject[4:].strip()[:GOAL_CAP] if subject[:4].lower() == "job:" else None

    def _request(self, item: InboundItem, party: str, goal: str, result: PollResult) -> None:
        now = self._clock.now()
        rid = f"JR-{len(self._store.query('job_request')) + 1:04d}"
        req = JobRequest(
            id=rid, goal=goal, from_party=party, channel=_REQUEST_CHANNEL[item.channel],  # type: ignore[arg-type]
            status="queued" if goal else "refused", reason=None if goal else "empty goal",
            received_at=now,
        )
        self._store.append(
            "entity_upsert",
            {"entity": "job_request", "id": rid, "data": req.model_dump(mode="json"),
             "external": {"channel": item.channel, "id": item.external_id}},
            now, cause="connector",
        )
        result.job_requests.append(rid)

    def _rsvp(self, item: InboundItem, result: PollResult) -> None:
        party = self._config.party_for_email(item.sender)
        meeting = next(iter(self._store.query("meeting", external_id=item.meeting_external_id)), None)
        if party is None or meeting is None or party not in meeting["attendees"]:
            result.unmapped += 1  # nobody we invited: never added to the meeting
            return
        if meeting["rsvps"].get(party) == item.response:
            return
        self._store.append(
            "entity_patch",
            {"entity": "meeting", "id": meeting["id"],
             "patch": {"rsvps": {**meeting["rsvps"], party: item.response}},
             "external": {"channel": "calendar", "id": item.external_id}},
            self._clock.now(), cause="connector",
        )
        result.rsvps += 1

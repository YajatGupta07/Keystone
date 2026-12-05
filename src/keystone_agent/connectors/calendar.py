"""Google Calendar over plain httpx: create an invite, find it by key, read RSVP changes."""
from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from urllib.parse import quote

import httpx

from keystone_agent.connectors._http import call
from keystone_agent.connectors.base import InboundItem

API = "https://www.googleapis.com/calendar/v3/calendars"
_KEY = re.compile(r"[0-9a-f]{64}")  # sha256 hex: lowercase, so a valid Calendar event id


def _when(iso: str) -> dict:
    """Payload times are naive UTC (an offset, if present, is converted)."""
    t = datetime.fromisoformat(iso)
    t = t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)
    return {"dateTime": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "timeZone": "UTC"}


class CalendarAdapter:
    channel = "calendar"

    def __init__(
        self, token: Callable[[], str], calendar_id: str = "primary",
        client: httpx.Client | None = None,
    ) -> None:
        self._token = token
        self._events = f"{API}/{quote(calendar_id, safe='')}/events"
        self._client = client or httpx.Client(timeout=20.0)

    def _call(self, method: str, url: str, expect: tuple[int, ...] = (), **kw) -> tuple[int, dict]:
        return call(self._client, self._token, "calendar", method, url, expect, **kw)

    def _check(self, key: str) -> None:
        if not _KEY.fullmatch(key):
            raise ValueError("external key must be 64 lowercase hex chars")

    def deliver(self, kind: str, payload: dict, key: str) -> str:
        self._check(key)
        body = {
            "id": key,
            "summary": payload["title"],
            "description": f"{payload.get('agenda') or ''}\n\nKeystone ref: {key[:20]}",
            "start": _when(payload["start"]),
            "end": _when(payload["end"]),
            "attendees": [{"email": a["email"]} for a in payload.get("attendees", [])],
        }
        # 409: an event with this id exists, so an earlier attempt already created it.
        self._call("POST", self._events, expect=(409,), params={"sendUpdates": "all"}, json=body)
        return key

    def lookup(self, kind: str, payload: dict, key: str) -> str | None:
        self._check(key)
        # Any status counts, even "cancelled": the event was delivered.
        status, _ = self._call("GET", f"{self._events}/{key}", expect=(404, 410))
        return None if status in (404, 410) else key

    def fetch_new(self, cursor: dict) -> tuple[list[InboundItem], dict]:
        meetings = list(cursor.get("meetings", []))
        seen = {m: dict(s) for m, s in cursor.get("seen", {}).items()}
        items, kept = [], []
        for mid in meetings:
            self._check(mid)
            status, ev = self._call("GET", f"{self._events}/{mid}", expect=(404, 410))
            if status in (404, 410):  # deleted: stop tracking it
                seen.pop(mid, None)
                continue
            kept.append(mid)
            try:
                rows = [(a["email"].strip().lower(), a.get("responseStatus", "needsAction"))
                        for a in ev.get("attendees", [])
                        if not (a.get("self") or a.get("organizer"))]
                if not all(isinstance(e, str) and e and isinstance(r, str) for e, r in rows):
                    raise ValueError("bad attendee")
            except (KeyError, TypeError, AttributeError, ValueError):
                continue  # one malformed event is skipped, not fatal
            prev = seen.setdefault(mid, {})
            for email, resp in rows:
                if prev.get(email) == resp:
                    continue
                first = email not in prev
                prev[email] = resp
                if first and resp == "needsAction":
                    continue  # the initial state is not a reply
                items.append(InboundItem(
                    channel="calendar", external_id=f"{mid}:{email}:{resp}", kind="rsvp",
                    sender=email, thread_ref=None, subject=str(ev.get("summary", "")), body="",
                    meeting_external_id=mid, response=resp,
                ))
        return items, {**cursor, "meetings": kept, "seen": seen}

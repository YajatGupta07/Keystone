"""Google Calendar over plain httpx: create an invite, find it by key, read RSVP changes."""
from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from urllib.parse import quote

import httpx

from keystone_agent.connectors._http import TIMEOUT, call
from keystone_agent.connectors.base import InboundItem
from keystone_agent.harness.faults import ToolUnavailable

API = "https://www.googleapis.com/calendar/v3/calendars"
_KEY = re.compile(r"[0-9a-f]{64}")  # sha256 hex: lowercase, so a valid Calendar event id


def _when(iso: str) -> dict:
    """Payload times are naive UTC (an offset, if present, is converted)."""
    t = datetime.fromisoformat(iso)
    t = t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)
    return {"dateTime": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "timeZone": "UTC"}


def _reason(data: dict) -> object:
    try:
        return data["error"]["errors"][0]["reason"]
    except (KeyError, IndexError, TypeError):
        return None


_RESPONSES = {"needsAction", "declined", "tentative", "accepted"}


class CalendarAdapter:
    channel = "calendar"

    def __init__(
        self, token: Callable[[], str], calendar_id: str = "primary",
        client: httpx.Client | None = None,
    ) -> None:
        self._token = token
        self._events = f"{API}/{quote(calendar_id, safe='')}/events"
        self._client = client or httpx.Client(timeout=TIMEOUT)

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
            "guestsCanInviteOthers": False,  # invitees cannot add people or edit the event
            "guestsCanModify": False,
        }
        status, data = self._call(
            "POST", self._events, expect=(409,), params={"sendUpdates": "all"}, json=body)
        if status == 409:  # only a duplicate id means an earlier attempt created it
            if _reason(data) != "duplicate":
                raise ToolUnavailable("calendar: HTTP 409")
        elif data.get("id") != key:
            raise ToolUnavailable("calendar: insert returned another id")  # lookup finds it later
        return key

    def lookup(self, kind: str, payload: dict, key: str) -> str | None:
        self._check(key)
        # Any status counts, even "cancelled": the event was delivered.
        status, _ = self._call("GET", f"{self._events}/{key}", expect=(404, 410))
        return None if status in (404, 410) else key

    def fetch_new(self, cursor: dict) -> tuple[list[InboundItem], dict]:
        seen = {m: dict(s) for m, s in cursor.get("seen", {}).items()}
        skipped = cursor.get("skipped_malformed", 0)
        items, kept = [], []
        for mid in cursor.get("meetings", []):
            if not isinstance(mid, str) or not _KEY.fullmatch(mid):
                skipped += 1
                continue
            status, ev = self._call("GET", f"{self._events}/{mid}", expect=(404, 410))
            if status in (404, 410):  # deleted: stop tracking it
                seen.pop(mid, None)
                continue
            kept.append(mid)
            atts = ev.get("attendees", [])
            if not isinstance(atts, list):
                skipped += 1
                continue
            prev = seen.setdefault(mid, {})
            for a in atts:  # one bad row is skipped and counted, the rest still count
                if not isinstance(a, dict):
                    skipped += 1
                    continue
                if a.get("self") or a.get("organizer"):
                    continue
                email, resp = a.get("email"), a.get("responseStatus", "needsAction")
                if not isinstance(email, str) or not email.strip() or resp not in _RESPONSES:
                    skipped += 1
                    continue
                email = email.strip().lower()
                if prev.get(email) == resp:
                    continue
                first = email not in prev
                prev[email] = resp
                if first and resp == "needsAction":
                    continue  # the initial state is not a reply
                # `updated` keeps a flip back (declined, accepted, declined) from reusing an id
                items.append(InboundItem(
                    channel="calendar",
                    external_id=f"{mid}:{email}:{resp}:{ev.get('updated', '')}", kind="rsvp",
                    sender=email, thread_ref=None, subject=str(ev.get("summary", "")), body="",
                    meeting_external_id=mid, response=resp,
                ))
        return items, {**cursor, "meetings": kept, "seen": seen, "skipped_malformed": skipped}

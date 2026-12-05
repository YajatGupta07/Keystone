import json

import httpx
import pytest

from keystone_agent.connectors.base import ConnectorAuthError
from keystone_agent.connectors.calendar import CalendarAdapter
from keystone_agent.harness.faults import ToolUnavailable

EXT = "ab12" * 16
PAYLOAD = {
    "title": "Switchgear review", "start": "2026-12-08T10:00:00", "end": "2026-12-08T10:30:00",
    "attendees": [{"party_id": "vendor", "email": "vendor@example.test"}],
    "unmapped": ["ghost"], "about": ["po1"], "agenda": "Slip and recovery",
}


def adapter(handler, token=lambda: "tok", **kw):
    return CalendarAdapter(token, client=httpx.Client(transport=httpx.MockTransport(handler)), **kw)


def test_calendar_insert_uses_key_as_id():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"id": EXT})

    assert adapter(h).deliver("meeting", PAYLOAD, EXT) == EXT
    req = seen[0]
    assert req.method == "POST" and req.url.path == "/calendar/v3/calendars/primary/events"
    assert req.url.params["sendUpdates"] == "all"
    assert req.headers["authorization"] == "Bearer tok"
    assert json.loads(req.content) == {
        "id": EXT, "summary": "Switchgear review",
        "description": f"Slip and recovery\n\nKeystone ref: {EXT[:20]}",
        "start": {"dateTime": "2026-12-08T10:00:00Z", "timeZone": "UTC"},
        "end": {"dateTime": "2026-12-08T10:30:00Z", "timeZone": "UTC"},
        "attendees": [{"email": "vendor@example.test"}],
    }


def test_calendar_offset_times_converted_to_utc():
    seen = []
    p = {**PAYLOAD, "start": "2026-12-08T15:30:00+05:30"}
    adapter(lambda r: (seen.append(r), httpx.Response(200, json={}))[1]).deliver("meeting", p, EXT)
    assert json.loads(seen[0].content)["start"]["dateTime"] == "2026-12-08T10:00:00Z"


def test_calendar_id_is_quoted():
    seen = []
    a = adapter(lambda r: (seen.append(r), httpx.Response(200, json={}))[1], calendar_id="a@b/c")
    a.lookup("meeting", PAYLOAD, EXT)
    assert "/calendars/a%40b%2Fc/events/" in str(seen[0].url)


def test_calendar_409_counts_as_delivered():
    assert adapter(lambda r: httpx.Response(409, json={"error": {}})).deliver(
        "meeting", PAYLOAD, EXT) == EXT


@pytest.mark.parametrize("key", ["XY", "AB12" * 16, "ab12", "g" * 64])
def test_calendar_rejects_bad_key(key):
    a = adapter(lambda r: httpx.Response(200, json={}))
    with pytest.raises(ValueError):
        a.deliver("meeting", PAYLOAD, key)
    with pytest.raises(ValueError):
        a.lookup("meeting", PAYLOAD, key)


def test_calendar_lookup_found_even_if_cancelled():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"id": EXT, "status": "cancelled"})

    assert adapter(h).lookup("meeting", PAYLOAD, EXT) == EXT
    assert seen[0].method == "GET" and seen[0].url.path.endswith(f"/events/{EXT}")


@pytest.mark.parametrize("code", [404, 410])
def test_calendar_lookup_404_none(code):
    assert adapter(lambda r: httpx.Response(code)).lookup("meeting", PAYLOAD, EXT) is None


def event(*atts, summary="Switchgear review"):
    return {"id": EXT, "summary": summary, "attendees": list(atts)}


def att(email, status, **kw):
    return {"email": email, "responseStatus": status, **kw}


def test_calendar_rsvp_change_emitted_once():
    state = {"ev": event(att("Vendor@Example.test", "needsAction"))}
    a = adapter(lambda r: httpx.Response(200, json=state["ev"]))
    cur = {"meetings": [EXT]}
    items, cur = a.fetch_new(cur)
    assert items == [] and cur["seen"][EXT] == {"vendor@example.test": "needsAction"}
    state["ev"] = event(att("Vendor@Example.test", "accepted"))
    items, cur = a.fetch_new(cur)
    assert [(i.kind, i.channel, i.sender, i.meeting_external_id, i.response) for i in items] == [
        ("rsvp", "calendar", "vendor@example.test", EXT, "accepted")]
    items, cur = a.fetch_new(cur)
    assert items == []
    state["ev"] = event(att("vendor@example.test", "declined"))
    items, _ = a.fetch_new(cur)
    assert [i.response for i in items] == ["declined"]


def test_calendar_cursor_not_mutated_and_skips_self():
    ev = event(att("keystone@example.test", "accepted", self=True),
               att("v@example.test", "accepted"))
    a = adapter(lambda r: httpx.Response(200, json=ev))
    cur = {"meetings": [EXT], "seen": {EXT: {}}}
    items, new = a.fetch_new(cur)
    assert [i.sender for i in items] == ["v@example.test"]
    assert cur == {"meetings": [EXT], "seen": {EXT: {}}} and new is not cur


def test_calendar_deleted_meeting_dropped_and_others_continue():
    other = "cd34" * 16

    def h(req):
        if req.url.path.endswith(EXT):
            return httpx.Response(410)
        return httpx.Response(200, json=event(att("v@example.test", "accepted")))

    items, cur = adapter(h).fetch_new({"meetings": [EXT, other], "seen": {EXT: {"x": "y"}}})
    assert cur["meetings"] == [other] and EXT not in cur["seen"] and len(items) == 1


def test_calendar_malformed_event_skipped():
    other = "cd34" * 16

    def h(req):
        if req.url.path.endswith(EXT):
            return httpx.Response(200, json={"attendees": [{"nope": 1}]})
        return httpx.Response(200, json=event(att("v@example.test", "tentative")))

    items, cur = adapter(h).fetch_new({"meetings": [EXT, other]})
    assert [i.response for i in items] == ["tentative"] and cur["meetings"] == [EXT, other]


@pytest.mark.parametrize("code", [401, 403])
def test_calendar_auth_errors(code):
    for op in (lambda a: a.deliver("meeting", PAYLOAD, EXT), lambda a: a.lookup("meeting", PAYLOAD, EXT),
               lambda a: a.fetch_new({"meetings": [EXT]})):
        with pytest.raises(ConnectorAuthError) as e:
            op(adapter(lambda r: httpx.Response(code)))
        assert e.value.channel == "calendar"


def _boom(req):
    raise httpx.ConnectError("down")


@pytest.mark.parametrize("handler", [
    lambda r: httpx.Response(429), lambda r: httpx.Response(503), lambda r: httpx.Response(400),
    lambda r: httpx.Response(200, content=b"<html>"), lambda r: httpx.Response(200, json=[1]),
    _boom,
])
def test_calendar_outages_are_tool_unavailable(handler):
    a = adapter(handler)
    with pytest.raises(ToolUnavailable):
        a.deliver("meeting", PAYLOAD, EXT)
    with pytest.raises(ToolUnavailable):
        a.lookup("meeting", PAYLOAD, EXT)
    with pytest.raises(ToolUnavailable):
        a.fetch_new({"meetings": [EXT]})


def test_calendar_token_fetched_per_request():
    n = iter(range(10))
    seen = []
    a = adapter(lambda r: (seen.append(r.headers["authorization"]), httpx.Response(200, json={}))[1],
                token=lambda: f"t{next(n)}")
    a.lookup("meeting", PAYLOAD, EXT)
    a.lookup("meeting", PAYLOAD, EXT)
    assert seen == ["Bearer t0", "Bearer t1"]

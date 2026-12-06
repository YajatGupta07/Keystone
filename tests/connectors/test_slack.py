import json

import httpx
import pytest

from keystone_agent.connectors.base import ConnectorAuthError
from keystone_agent.connectors.slack import SlackAdapter
from keystone_agent.harness.faults import ToolUnavailable

EXT = "ab12" * 16
PAYLOAD = {"slack_user": "U0AAAAAAA1", "text": "PO 7 slipped", "thread_id": None}


def adapter(handler, jobs="CJOBS", **kw):
    return SlackAdapter(
        lambda: "tok", "CTEAM", jobs, client=httpx.Client(transport=httpx.MockTransport(handler)),
        **kw)


def test_slack_post_has_metadata_key():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"ok": True, "ts": "1.000100"})

    assert adapter(h).deliver("team", {**PAYLOAD, "slack_thread_ts": "1.0"}, EXT) == "1.000100"
    req = seen[0]
    assert req.url.path == "/api/chat.postMessage"
    assert req.headers["authorization"] == "Bearer tok"
    assert json.loads(req.content) == {
        "channel": "CTEAM", "text": "<@U0AAAAAAA1> PO 7 slipped", "thread_ts": "1.0",
        "link_names": False,
        "metadata": {"event_type": "keystone_action", "event_payload": {"key": EXT}},
    }


def test_slack_text_is_escaped_only_leading_mention_raw():
    seen = []

    def h(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"ok": True, "ts": "1.1"})

    adapter(h).deliver("team", {**PAYLOAD, "text": "<!channel> & <@U999>"}, EXT)
    assert seen[0]["text"] == "<@U0AAAAAAA1> &lt;!channel&gt; &amp; &lt;@U999&gt;"


@pytest.mark.parametrize("user", [None, "bob", "U1", "<!channel>"])
def test_slack_bad_user_is_auth_error(user):
    with pytest.raises(ConnectorAuthError):
        adapter(lambda r: httpx.Response(200, json={"ok": True})).deliver(
            "team", {**PAYLOAD, "slack_user": user}, EXT)


@pytest.mark.parametrize("err", [
    "invalid_auth", "not_authed", "token_revoked", "account_inactive",
    "not_in_channel", "channel_not_found", "missing_scope"])
def test_slack_ok_false_invalid_auth_is_auth_error(err):
    with pytest.raises(ConnectorAuthError) as e:
        adapter(lambda r: httpx.Response(200, json={"ok": False, "error": err})).deliver(
            "team", PAYLOAD, EXT)
    assert e.value.channel == "slack"


@pytest.mark.parametrize("resp", [
    httpx.Response(200, json={"ok": False, "error": "ratelimited"}),
    httpx.Response(200, json={"ok": False, "error": "msg_too_long"}),
    httpx.Response(200, json={"ok": False}),
    httpx.Response(200, json={"ok": True}),  # no ts
    httpx.Response(200, json=[1]),
    httpx.Response(200, content=b"nope"),
    httpx.Response(429), httpx.Response(500), httpx.Response(404),
])
def test_slack_transient_is_tool_unavailable(resp):
    with pytest.raises(ToolUnavailable):
        adapter(lambda r: resp).deliver("team", PAYLOAD, EXT)


def test_slack_http_401_is_auth_error_and_network_error_unavailable():
    with pytest.raises(ConnectorAuthError):
        adapter(lambda r: httpx.Response(401)).lookup("team", PAYLOAD, EXT)

    def boom(req):
        raise httpx.ConnectError("down")

    with pytest.raises(ToolUnavailable):
        adapter(boom).lookup("team", PAYLOAD, EXT)


def test_slack_bad_key_is_value_error():
    with pytest.raises(ValueError):
        adapter(lambda r: httpx.Response(200)).lookup("team", PAYLOAD, "nothex")


def msg(ts, **kw):
    return {"ts": ts, "user": "U0BBBBBBB2", "text": f"t{ts}", **kw}


def test_slack_lookup_matches_metadata_across_pages():
    pages = {
        "": {"ok": True, "messages": [msg("1.0")], "response_metadata": {"next_cursor": "c2"}},
        "c2": {"ok": True, "messages": [
            msg("2.0", metadata={"event_payload": {"key": EXT + "x"}}),
            msg("3.0", metadata={"event_payload": {"key": EXT}})]},
    }
    seen = []

    def h(req):
        seen.append(req.url.params)
        return httpx.Response(200, json=pages[req.url.params.get("cursor", "")])

    assert adapter(h).lookup("team", PAYLOAD, EXT) == "3.0"
    assert seen[0]["channel"] == "CTEAM" and seen[0]["limit"] == "200"
    assert seen[0]["include_all_metadata"] == "true"


def test_slack_lookup_none_and_page_cap():
    n = []

    def h(req):
        n.append(1)
        return httpx.Response(200, json={
            "ok": True, "messages": [], "response_metadata": {"next_cursor": "more"}})

    assert adapter(h).lookup("team", PAYLOAD, EXT) is None
    assert len(n) == 5


def history(by_channel):
    def h(req):
        p = req.url.params
        if req.url.path.endswith("conversations.replies"):
            return httpx.Response(200, json={"ok": True, "messages": by_channel["replies"]})
        return httpx.Response(200, json={"ok": True, "messages": by_channel[p["channel"]]})
    return h


def test_slack_fetch_skips_bot_and_advances_ts():
    h = history({
        "CTEAM": [msg("5.000001"), msg("6.0", bot_id="B1"), msg("7.0", subtype="channel_join"),
                  {"ts": "8.0", "text": "no user"}, msg("4.5", thread_ts="4.0")],
        "CJOBS": [msg("9.5")],
    })
    items, cur = adapter(h).fetch_new({"ts": {"CTEAM": "1.0", "CJOBS": "9.0"}})
    assert [(i.external_id, i.sender, i.thread_ref, i.body) for i in items] == [
        ("CTEAM:5.000001", "U0BBBBBBB2", "5.000001", "t5.000001"),
        ("CTEAM:4.5", "U0BBBBBBB2", "4.0", "t4.5"),
        ("CJOBS:9.5", "U0BBBBBBB2", "9.5", "t9.5"),
    ]
    assert cur["ts"] == {"CTEAM": "8.000000", "CJOBS": "9.500000"}


def test_slack_fetch_cursor_never_backwards_and_pure():
    orig = {"ts": {"CTEAM": "10.0", "CJOBS": "10.0"}}
    items, cur = adapter(history({"CTEAM": [], "CJOBS": []})).fetch_new(orig)
    assert items == [] and cur["ts"] == {"CTEAM": "10.0", "CJOBS": "10.0"}
    assert orig == {"ts": {"CTEAM": "10.0", "CJOBS": "10.0"}}


def test_slack_fetch_includes_thread_replies():
    h = history({"CTEAM": [], "replies": [msg("3.0", thread_ts="3.0"),
                                          msg("6.0", thread_ts="3.0")]})
    items, cur = adapter(h, jobs=None).fetch_new({"ts": {"CTEAM": "5.0"}, "threads": ["3.0"]})
    assert [(i.external_id, i.thread_ref) for i in items] == [("CTEAM:6.0", "3.0")]
    assert cur["ts"] == {"CTEAM": "6.000000"} and cur["threads"] == ["3.0"]


def test_slack_fetch_missing_ts_seeds_without_emitting():
    h = history({"CTEAM": [msg("3.0"), msg("2.0")], "CJOBS": []})
    items, cur = adapter(h).fetch_new({})
    assert items == [] and cur["ts"] == {"CTEAM": "3.000000", "CJOBS": "0.000000"}


def test_slack_fetch_jobs_none_not_polled_and_oldest_sent():
    seen = []

    def h(req):
        seen.append(req.url.params)
        return httpx.Response(200, json={"ok": True, "messages": []})

    adapter(h, jobs=None).fetch_new({"ts": {"CTEAM": "5.5"}})
    assert [p["channel"] for p in seen] == ["CTEAM"] and seen[0]["oldest"] == "5.5"


def test_slack_fetch_bad_shape_and_bad_ts():
    with pytest.raises(ToolUnavailable):
        adapter(lambda r: httpx.Response(200, json={"ok": True, "messages": None})).fetch_new(
            {"ts": {"CTEAM": "1.0", "CJOBS": "1.0"}})
    h = history({"CTEAM": [msg("zzz"), msg("2.0")], "CJOBS": []})
    items, cur = adapter(h).fetch_new({"ts": {"CTEAM": "1.0", "CJOBS": "1.0"}})
    assert len(items) == 1 and cur["skipped_malformed"] == 1


def test_slack_lookup_scans_thread_replies_when_threaded():
    seen = []

    def h(req):
        seen.append((req.url.path, dict(req.url.params)))
        if req.url.path.endswith("conversations.replies"):
            return httpx.Response(200, json={"ok": True, "messages": [
                msg("3.5", metadata={"event_payload": {"key": EXT}})]})
        return httpx.Response(200, json={"ok": True, "messages": []})

    pl = {**PAYLOAD, "slack_thread_ts": "3.0"}
    assert adapter(h).lookup("team", pl, EXT) == "3.5"
    r = next(p for path, p in seen if path.endswith("replies"))
    assert r["ts"] == "3.0" and r["channel"] == "CTEAM" and r["include_all_metadata"] == "true"
    # invalid thread ts: no replies call
    seen.clear()
    assert adapter(h).lookup("team", {**PAYLOAD, "slack_thread_ts": "bad"}, EXT) is None
    assert all(not path.endswith("replies") for path, _ in seen)


def test_slack_bad_thread_ts_posts_top_level_and_no_link_names():
    seen = []

    def h(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"ok": True, "ts": "1.1"})

    adapter(h).deliver("team", {**PAYLOAD, "slack_thread_ts": "x/y"}, EXT)
    assert "thread_ts" not in seen[0] and seen[0]["link_names"] is False


def test_slack_missing_text_is_tool_unavailable():
    with pytest.raises(ToolUnavailable):
        adapter(lambda r: httpx.Response(200, json={"ok": True, "ts": "1"})).deliver(
            "team", {"slack_user": "U0AAAAAAA1"}, EXT)


def test_slack_thread_broadcast_once_and_join_skipped():
    msgs = [msg("6.0", thread_ts="3.0", subtype="thread_broadcast"),
            msg("7.0", subtype="channel_join"), msg("8.0", subtype="file_share"),
            msg("9.0", thread_ts="3.0", bot_id="B1")]
    h = history({"CTEAM": msgs[:1], "replies": msgs})
    items, _ = adapter(h, jobs=None).fetch_new({"ts": {"CTEAM": "5.0"}, "threads": ["3.0"]})
    assert [i.external_id for i in items] == ["CTEAM:6.0", "CTEAM:8.0"]


def test_slack_truncation_counted_visibly():
    def h(req):
        return httpx.Response(200, json={
            "ok": True, "messages": [msg("2.0")], "response_metadata": {"next_cursor": "more"}})

    _, cur = adapter(h, jobs=None).fetch_new({"ts": {"CTEAM": "1.0"}, "truncated": 2})
    assert cur["truncated"] == 3
    _, cur = adapter(lambda r: httpx.Response(200, json={"ok": True, "messages": []}),
                     jobs=None).fetch_new({"ts": {"CTEAM": "1.0"}})
    assert cur.get("truncated", 0) == 0


def test_slack_latest_oldest_replies_and_seed_limit():
    seen = []

    def h(req):
        seen.append((req.url.path, dict(req.url.params)))
        return httpx.Response(200, json={"ok": True, "messages": []})

    adapter(h, jobs=None).fetch_new({"ts": {"CTEAM": "5.0"}, "threads": ["3.0"]})
    hist, rep = seen[0][1], seen[1][1]
    assert hist["latest"] == rep["latest"] and rep["ts"] == "3.0" and rep["oldest"] == "5.0"
    seen.clear()
    adapter(h, jobs=None).fetch_new({"threads": ["3.0"]})  # seeding: one message, no replies
    assert len(seen) == 1 and seen[0][1]["limit"] == "1"

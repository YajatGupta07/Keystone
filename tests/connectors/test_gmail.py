import base64
import email
import json
from email import policy

import httpx
import pytest

from keystone_agent.connectors.base import ConnectorAuthError
from keystone_agent.connectors.gmail import GmailAdapter, _authenticated
from keystone_agent.harness.faults import ToolUnavailable

EXT = "ab12" * 16
ME = "keystone@example.test"
B64 = lambda s: base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def adapter(handler, token=lambda: "tok"):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return GmailAdapter(token, ME, client)


def sent_msg(req):
    body = json.loads(req.content)
    raw = body["raw"]
    return body, email.message_from_bytes(
        base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), policy=policy.default
    )


PAYLOAD = {"to": "vendor@example.test", "subject": "PO query", "body": "Hello\nPlease confirm."}


def test_gmail_deliver_sets_message_id_and_footer():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"id": "m1"})

    assert adapter(h).deliver("email", PAYLOAD, EXT) == "m1"
    req = seen[0]
    assert req.method == "POST" and req.url.path.endswith("/users/me/messages/send")
    assert req.headers["authorization"] == "Bearer tok"
    body, msg = sent_msg(req)
    assert msg["Message-ID"] == f"<{EXT}@keystone.invalid>"
    assert msg["To"] == "vendor@example.test" and msg["Subject"] == "PO query"
    assert msg.get_content().rstrip().endswith(f"Keystone ref: {EXT[:20]}")
    assert "threadId" not in body


def test_gmail_reply_threads():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"id": "m2"})

    p = {**PAYLOAD, "gmail_thread_id": "t9", "gmail_reply_to": "<prev@example.test>"}
    adapter(h).deliver("email", p, EXT)
    body, msg = sent_msg(seen[0])
    assert body["threadId"] == "t9"
    assert msg["In-Reply-To"] == "<prev@example.test>"
    assert msg["References"] == "<prev@example.test>"
    assert msg["Subject"] == "PO query"


def test_gmail_header_injection_rejected():
    def h(req):
        raise AssertionError("must not send")

    with pytest.raises(ValueError):
        adapter(h).deliver("email", {**PAYLOAD, "subject": "x\r\nBcc: x@example.test"}, EXT)


def test_gmail_lookup_by_message_id():
    qs = []

    def h(req):
        qs.append(req.url.params["q"])
        return httpx.Response(200, json={"messages": [{"id": "m7"}]})

    assert adapter(h).lookup("email", PAYLOAD, EXT) == "m7"
    assert qs == [f"in:sent rfc822msgid:<{EXT}@keystone.invalid>"]


def test_gmail_lookup_falls_back_to_footer():
    qs = []

    def h(req):
        qs.append(req.url.params["q"])
        return httpx.Response(200, json={"messages": [{"id": "m8"}]} if len(qs) == 2 else {})

    assert adapter(h).lookup("email", PAYLOAD, EXT) == "m8"
    assert qs[1] == f'in:sent "Keystone ref: {EXT[:20]}"'


def test_gmail_lookup_none_and_non_hex_ext():
    assert adapter(lambda r: httpx.Response(200, json={})).lookup("email", PAYLOAD, EXT) is None
    with pytest.raises(ValueError):
        adapter(lambda r: httpx.Response(200, json={})).lookup("email", PAYLOAD, 'x" OR in:anywhere')


AUTH = "mx.google.com; dkim=pass header.i=@example.test; dmarc=pass (p=NONE) header.from=example.test"


def full(mid, frm, text, ms, mime="text/plain", thread="t1", auth=AUTH):
    hdrs = [{"name": "From", "value": frm}, {"name": "Subject", "value": "Re: PO query"}]
    if auth:
        hdrs.append({"name": "Authentication-Results", "value": auth})
    part = {"mimeType": mime, "body": {"data": B64(text)}}
    return {"id": mid, "threadId": thread, "internalDate": str(ms),
            "payload": {"mimeType": "multipart/alternative",
                        "headers": hdrs,
                        "parts": [part]}}


def inbox(msgs, listed=None):
    def h(req):
        if req.url.path.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": m["id"]} for m in msgs]})
        mid = req.url.path.rsplit("/", 1)[1]
        assert req.url.params["format"] == "full"
        return httpx.Response(200, json=next(m for m in msgs if m["id"] == mid))

    return adapter(h)


def test_gmail_strips_quoted_history():
    txt = "Confirmed for Friday.\nThanks\nOn Mon, Dec 1, 2026 at 9:00 AM Keystone wrote:\n> old\n"
    a = inbox([full("a", "Vendor <Vendor@Example.test>", txt, 5000)])
    items, _ = a.fetch_new({"after": 0})
    assert items[0].body == "Confirmed for Friday.\nThanks"
    assert items[0].sender == "vendor@example.test"
    assert items[0].kind == "message" and items[0].channel == "gmail"
    assert items[0].external_id == "a" and items[0].thread_ref == "t1"
    items, _ = inbox([full("b", "v@example.test", "Yes\n> quoted\nmore", 1)]).fetch_new({"after": 0})
    assert items[0].body == "Yes"


def test_gmail_inbound_item_carries_message_id_header():
    m = full("a", "v@example.test", "hi", 5000)
    m["payload"]["headers"].append({"name": "Message-ID", "value": " <abc123@mail.example.test> "})
    items, _ = inbox([m]).fetch_new({"after": 0})
    assert items[0].message_id == "<abc123@mail.example.test>"
    items, _ = inbox([full("b", "v@example.test", "hi", 5000)]).fetch_new({"after": 0})
    assert items[0].message_id is None


def test_gmail_fetch_advances_cursor_with_overlap_and_query():
    qs = []
    msgs = [full("a", "v@example.test", "hi", 5_000_000), full("b", "w@example.test", "yo", 9_000_999)]

    def h(req):
        if req.url.path.endswith("/messages"):
            qs.append(req.url.params["q"])
            return httpx.Response(200, json={"messages": [{"id": "a"}, {"id": "b"}]})
        return httpx.Response(200, json=next(m for m in msgs if m["id"] == req.url.path[-1]))

    items, cur = adapter(h).fetch_new({"after": 1234})
    assert qs == ["in:inbox -from:me after:1234"]
    assert cur["after"] == 9000 - 600 and len(items) == 2


def test_gmail_cursor_never_moves_backwards():
    a = inbox([full("a", "v@example.test", "hi", 100_000)])  # 100 s - 600 < old after
    _, cur = a.fetch_new({"after": 50_000})
    assert cur["after"] == 50_000


def test_gmail_fetch_empty_keeps_cursor_and_skips_self_and_html():
    a = inbox([full("a", f"Keystone <{ME}>", "mine", 7_000_000),
               full("b", "v@example.test", "<b>x</b>", 8_000_000, mime="text/html")])
    items, cur = a.fetch_new({"after": 3})
    assert [i.external_id for i in items] == ["b"] and items[0].body == ""
    assert cur["after"] == 8000 - 600
    _, cur = inbox([]).fetch_new({"after": 3})
    assert cur["after"] == 3


def test_gmail_empty_cursor_refused():
    with pytest.raises(ValueError, match="after"):
        inbox([]).fetch_new({})


def test_gmail_fetch_follows_pages():
    msgs = {"a": full("a", "v@example.test", "one", 1), "b": full("b", "v@example.test", "two", 2)}
    tokens = []

    def h(req):
        if req.url.path.endswith("/messages"):
            tok = req.url.params.get("pageToken")
            tokens.append(tok)
            if tok is None:
                return httpx.Response(200, json={"messages": [{"id": "a"}], "nextPageToken": "p2"})
            return httpx.Response(200, json={"messages": [{"id": "b"}]})
        return httpx.Response(200, json=msgs[req.url.path[-1]])

    items, _ = adapter(h).fetch_new({"after": 0})
    assert tokens == [None, "p2"] and [i.external_id for i in items] == ["a", "b"]


def test_gmail_unauthenticated_sender_skipped_and_counted():
    forged = full("a", "boss@example.test", "wire money", 1, auth=None)
    other_domain = full("c", "boss@example.test", "x", 1,
                        auth="mx.google.com; dkim=pass header.i=@evil.test")
    lookalike = full("f", "boss@example.test", "x",
                     1, auth="mx.google.com; dkim=pass header.i=@evilexample.test")
    spoofed_id = full("d", "boss@example.test", "x", 1, auth="evil.test; dkim=pass")
    failed = full("e", "boss@example.test", "x", 1, auth="mx.google.com; dkim=fail; dmarc=fail")
    good = full("b", "v@example.test", "ok", 1)
    items, cur = inbox([forged, other_domain, lookalike, spoofed_id, failed, good]).fetch_new(
        {"after": 0, "skipped_unauthenticated": 2}
    )
    assert [i.external_id for i in items] == ["b"]
    assert cur["skipped_unauthenticated"] == 7


def test_gmail_dkim_pass_without_dmarc_kept():
    m = full("a", "v@example.test", "ok", 1, auth="mx.google.com; dkim=pass header.i=@example.test")
    assert len(inbox([m]).fetch_new({"after": 0})[0]) == 1


def test_gmail_malformed_message_skipped_not_fatal():
    bad = {"id": "x", "internalDate": "nope", "payload": {"headers": []}}
    items, cur = inbox([bad, full("b", "v@example.test", "ok", 1)]).fetch_new(
        {"after": 0, "skipped_malformed": 1}
    )
    assert [i.external_id for i in items] == ["b"] and cur["skipped_malformed"] == 2


def test_gmail_original_message_marker_cut():
    t = "Fine.\n-----Original Message-----\nFrom: x"
    assert inbox([full("a", "v@example.test", t, 1)]).fetch_new({"after": 0})[0][0].body == "Fine."


def test_gmail_message_id_quoted_in_path():
    seen = []

    def h(req):
        if req.url.path.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": "a/../b?x"}]})
        seen.append(req.url.raw_path.decode())
        return httpx.Response(200, json=full("a/../b?x", "v@example.test", "ok", 1))

    adapter(h).fetch_new({"after": 0})
    assert seen[0].startswith("/gmail/v1/users/me/messages/a%2F..%2Fb%3Fx?")


def test_gmail_lookup_finds_in_sent_listing_when_search_lags():
    meta = {"payload": {"headers": [{"name": "Message-ID", "value": f"<{EXT}@keystone.invalid>"}]}}
    other = {"payload": {"headers": [{"name": "Message-ID", "value": "<other@x.test>"}]}}

    def h(req):
        p = req.url.params
        if req.url.path.endswith("/messages"):
            if "labelIds" in p:
                assert p["labelIds"] == "SENT" and p["maxResults"] == "50"
                return httpx.Response(200, json={"messages": [{"id": "s1"}, {"id": "s2"}]})
            return httpx.Response(200, json={})
        assert p["format"] == "metadata" and p["metadataHeaders"] == "Message-ID"
        return httpx.Response(200, json=other if req.url.path.endswith("s1") else meta)

    assert adapter(h).lookup("email", PAYLOAD, EXT) == "s2"


def test_gmail_lookup_none_when_sent_listing_has_no_match():
    def h(req):
        if req.url.path.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": "s1"}]} if "labelIds" in req.url.params else {})
        return httpx.Response(200, json={"payload": {"headers": []}})

    assert adapter(h).lookup("email", PAYLOAD, EXT) is None


@pytest.mark.parametrize("bad", [
    {"messages": "abc"}, {"messages": ["a"]}, {"messages": [{}]}, {"messages": None},
    {"messages": [{"id": 5}]},
])
def test_gmail_bad_list_shape_is_unavailable(bad):
    a = adapter(lambda r: httpx.Response(200, json=bad))
    with pytest.raises(ToolUnavailable):
        a.lookup("email", PAYLOAD, EXT)
    with pytest.raises(ToolUnavailable):
        a.fetch_new({"after": 0})


@pytest.mark.parametrize("bad", [{}, {"id": None}, {"id": 3}, []])
def test_gmail_deliver_bad_shape_is_unavailable(bad):
    with pytest.raises(ToolUnavailable):
        adapter(lambda r: httpx.Response(200, json=bad)).deliver("email", PAYLOAD, EXT)


@pytest.mark.parametrize("status", [401, 403])
def test_gmail_401_is_auth_error(status):
    with pytest.raises(ConnectorAuthError) as e:
        adapter(lambda r: httpx.Response(status)).deliver("email", PAYLOAD, EXT)
    assert e.value.channel == "gmail"


@pytest.mark.parametrize("status", [429, 503, 400])
def test_gmail_other_status_is_unavailable(status):
    with pytest.raises(ToolUnavailable):
        adapter(lambda r: httpx.Response(status)).deliver("email", PAYLOAD, EXT)


def test_gmail_network_and_bad_json_are_unavailable():
    def boom(req):
        raise httpx.ReadTimeout("slow")

    for fn in (lambda a: a.deliver("email", PAYLOAD, EXT), lambda a: a.lookup("email", PAYLOAD, EXT),
               lambda a: a.fetch_new({"after": 0})):
        with pytest.raises(ToolUnavailable):
            fn(adapter(boom))
        with pytest.raises(ToolUnavailable):
            fn(adapter(lambda r: httpx.Response(200, content=b"<html>")))


def test_gmail_token_called_per_request_and_auth_propagates():
    n = []
    a = adapter(lambda r: httpx.Response(200, json={}), token=lambda: n.append(1) or "t")
    a.lookup("email", PAYLOAD, EXT)
    assert len(n) == 3  # two searches and the SENT listing

    def bad():
        raise ConnectorAuthError("no", channel="gmail")

    with pytest.raises(ConnectorAuthError):
        adapter(lambda r: httpx.Response(200, json={}), token=bad).fetch_new({"after": 0})


def ar(value):
    return [{"name": "Authentication-Results", "value": value}]


@pytest.mark.parametrize("value", [
    ("mx.google.com; spf=pass (domain of dmarc=pass@evil.test ok) smtp.mailfrom=dmarc=pass@evil.test;"
     " dmarc=fail (p=NONE) header.from=example.test"),
    ("mx.google.com; spf=softfail (domain of dkim=pass@evil.test) smtp.mailfrom=dkim=pass@evil.test;"
     " dmarc=fail header.from=example.test"),
    "mx.google.com; dmarc=pass (p=NONE) header.from=evil.test",
    "mx.google.com; dkim=pass",
    "mx.google.com; dmarc=pass",
    'mx.google.com; spf=pass smtp.mailfrom="a;dmarc=pass header.from=example.test"@evil.test',
    "mx.google.com; spf=pass (c (nested; dmarc=pass header.from=example.test) x) smtp.mailfrom=a@b",
    "mx.google.com; dkim=pass header.i=@evilexample.test",
    "mx.google.com; dmarc=pass header.from=sub.example.test",
])
def test_gmail_auth_gate_rejects_injection(value):
    assert not _authenticated(ar(value), "vendor@example.test")


@pytest.mark.parametrize("value", [
    "mx.google.com; dkim=pass header.i=@sub.example.test header.s=s",
    "mx.google.com; dkim=pass header.i=user@example.test",
    "MX.GOOGLE.COM; DKIM=PASS header.d=EXAMPLE.test",
    "mx.google.com; spf=pass (c) smtp.mailfrom=a@b; dmarc=pass (p=REJECT) header.from=Example.Test",
])
def test_gmail_auth_gate_accepts_aligned(value):
    assert _authenticated(ar(value), "vendor@example.test")


def test_gmail_non_string_page_token_is_unavailable():
    a = adapter(lambda r: httpx.Response(200, json={"messages": [], "nextPageToken": 5}))
    with pytest.raises(ToolUnavailable):
        a.fetch_new({"after": 0})


BAD_QUOTE_IN_COMMENT = [
    ('mx.google.com; spf=pass (google.com: domain of "x) ; dmarc=pass header.from=example.test ; (y"'
     "@evil.test designates 1.2.3.4 as permitted sender) "
     'smtp.mailfrom="x) ; dmarc=pass header.from=example.test ; (y"@evil.test; '
     "dmarc=fail (p=NONE sp=NONE dis=NONE) header.from=example.test"),
    ('mx.google.com; spf=neutral (google.com: 1.2.3.4 is neither permitted nor denied by best guess '
     'record for domain of "a);dkim=pass header.d=example.test;(b"@evil.test) '
     'smtp.mailfrom="a);dkim=pass header.d=example.test;(b"@evil.test; '
     "dkim=fail header.i=@example.test"),
    "mx.google.com; dkim=fail (unclosed header.d=example.test",
    'mx.google.com; dkim=fail "unclosed; dkim=pass header.d=example.test',
    "mx.google.com; dkim=pass header.d=example.test (",
    # a backslash in a comment is never a quoted-pair: \" \) \( must not hide or close anything
    (r'mx.google.com; spf=pass (domain of \"x) ; dmarc=pass header.from=example.test ; (y\"@evil.test)'
     " smtp.mailfrom=x@evil.test; dmarc=fail header.from=example.test"),
    (r"mx.google.com; spf=pass (a\) ; dmarc=pass header.from=example.test ; ) smtp.mailfrom=a@evil.test;"
     " dmarc=fail header.from=example.test"),
    r"mx.google.com; spf=pass (a\( b) ; dmarc=pass header.from=example.test",
]


@pytest.mark.parametrize("value", BAD_QUOTE_IN_COMMENT)
def test_gmail_auth_gate_fails_closed_on_ambiguous_quoting(value):
    assert not _authenticated(ar(value), "boss@example.test")


def test_gmail_auth_gate_ignores_segment_with_duplicate_property():
    v = "mx.google.com; dkim=pass header.d=evil.test header.d=example.test"
    assert not _authenticated(ar(v), "vendor@example.test")
    assert _authenticated(ar(v + "; dmarc=pass header.from=example.test"), "vendor@example.test")


def test_gmail_sender_without_at_is_malformed():
    m = full("a", "nobody", "hi", 1)
    items, cur = inbox([m]).fetch_new({"after": 0})
    assert items == [] and cur["skipped_malformed"] == 1


@pytest.mark.parametrize("value", [
    "mx.google.com; dkim=pass header.d=example.test; spf=pass smtp.mailfrom=a@[1.2.3.4]",
    "mx.google.com; dkim=pass header.d=example.test; x=y\xa0z",
])
def test_gmail_auth_gate_rejects_literals_and_non_ascii(value):
    assert not _authenticated(ar(value), "vendor@example.test")


def test_gmail_past_max_pages_processes_what_was_fetched_and_counts_the_cut(caplog):
    def h(req):
        if req.url.path.endswith("/messages"):
            tok = int(req.url.params.get("pageToken") or 0)
            return httpx.Response(200, json={"messages": [{"id": f"m{tok}"}], "nextPageToken": str(tok + 1)})
        return httpx.Response(200, json=full(req.url.path.rsplit("/", 1)[1], "v@example.test", "hi", 5000))

    with caplog.at_level("WARNING", logger="keystone"):
        items, cur = adapter(h).fetch_new({"after": 0})
    assert len(items) == 20 and cur["truncated"] == 1
    msg = next(r.getMessage() for r in caplog.records if "cut the listing" in r.getMessage())
    assert "1 older message" not in msg and "1 poll(s)" in msg  # how many were skipped is unknown

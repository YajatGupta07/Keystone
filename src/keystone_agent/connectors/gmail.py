"""Gmail over plain httpx: send, find-by-key, and read new inbox mail."""
from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Callable
from email import policy
from email.message import EmailMessage
from email.utils import parseaddr
from urllib.parse import quote

import httpx

from keystone_agent.connectors._http import TIMEOUT, call
from keystone_agent.connectors.base import InboundItem
from keystone_agent.harness.faults import ToolUnavailable
from keystone_agent.logs import log

API = "https://gmail.googleapis.com/gmail/v1/users/me"
_HEX = re.compile(r"[0-9a-f]+")
_QUOTE_HEAD = re.compile(r"^(On .+ wrote:|-{2,}\s*Original Message\s*-{2,})$", re.IGNORECASE)
# Re-read recent mail so a late-indexed message is not lost. The poller (Task 17) must dedupe on
# external_id; the skipped_* counters over-count inside this window.
OVERLAP = 600
MAX_PAGES = 20


def _clean_body(text: str) -> str:
    """Keep only the text above the first quoted block, so Keystone never reads its own words."""
    kept: list[str] = []
    for line in text.splitlines():
        if line.startswith(">") or _QUOTE_HEAD.match(line.strip()):
            break
        kept.append(line)
    return "\n".join(kept).strip()


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def _plain_part(part: dict) -> str:
    """First text/plain body anywhere in the MIME tree ('' if none; HTML is never parsed)."""
    if part.get("mimeType") == "text/plain":
        return _decode(part.get("body", {}).get("data", ""))
    for sub in part.get("parts", []):
        if found := _plain_part(sub):
            return found
    return ""


def _strip_comments_and_quotes(value: str) -> str | None:
    """Drop RFC 5322 comments (nested) and quoted strings, so text a sender controls (a comment,
    a quoted local part) can never look like a result. Ambiguous input (a quote or backslash inside
    a comment, or a comment or quote left open) returns None: fail closed."""
    out, depth, quoted, i = [], 0, False, 0
    while i < len(value):
        c = value[i]
        # atext excludes ( ) ; " \, so with " and \ banned, comment text can't close it or add a segment
        if depth and c in '"\\':
            return None
        if c == "\\" and quoted:
            i += 2
            continue
        if quoted:
            quoted = c != '"'
        elif depth:
            depth += (c == "(") - (c == ")")
        elif c == '"':
            quoted = True
        elif c == "(":
            depth = 1
        else:
            out.append(c)
        i += 1
    return None if depth or quoted else "".join(out)


def _aligned(signer: str, domain: str) -> bool:
    signer = signer.rpartition("@")[2].lower()
    return signer == domain or signer.endswith("." + domain)


def _authenticated(headers: list[dict], sender: str) -> bool:
    """Gmail's own (topmost) Authentication-Results has a result segment that starts with
    dkim=pass signed by the From domain (or a subdomain), or dmarc=pass for exactly the From
    domain. Only whole segments count: never text inside comments, quotes or smtp.mailfrom."""
    values = [h["value"] for h in headers if h["name"].lower() == "authentication-results"]
    # real Gmail headers have neither address literals nor non-ASCII: fail closed on both
    if not values or "[" in values[0] or not values[0].isascii():
        return False
    stripped = _strip_comments_and_quotes(values[0])
    if stripped is None:
        return False
    first, *segments = stripped.split(";")
    if not first.split() or first.split()[0].lower() != "mx.google.com":
        return False
    domain = sender.rpartition("@")[2].lower()
    for seg in segments:
        tokens = seg.split()
        if not tokens:
            continue
        pairs = [(k.lower(), v) for k, _, v in (t.partition("=") for t in tokens[1:]) if v]
        props = dict(pairs)
        if len(props) != len(pairs):
            continue  # a duplicated property key is ambiguous: ignore the segment
        head = tokens[0].lower()
        if head == "dmarc=pass" and props.get("header.from", "").lower() == domain:
            return True
        signers = [props[k] for k in ("header.d", "header.i") if k in props]
        if head == "dkim=pass" and signers and all(_aligned(x, domain) for x in signers):
            return True
    return False


def _refs(data: dict) -> list[dict]:
    """The ``messages`` list of a listing; any unexpected shape is an outage, not a crash."""
    refs = data.get("messages", [])
    if not isinstance(refs, list) or not all(
        isinstance(r, dict) and isinstance(r.get("id"), str) and r["id"] for r in refs
    ):
        raise ToolUnavailable("gmail: unexpected listing shape")
    return refs


class GmailAdapter:
    channel = "gmail"

    def __init__(
        self, token: Callable[[], str], keystone_email: str, client: httpx.Client | None = None
    ) -> None:
        self._token = token
        self._me = keystone_email.lower()
        self._client = client or httpx.Client(timeout=TIMEOUT)

    def _call(self, method: str, path: str, **kw) -> dict:
        """One request; every failure becomes ConnectorAuthError or ToolUnavailable."""
        return call(self._client, self._token, "gmail", method, f"{API}{path}", **kw)[1]

    def deliver(self, kind: str, payload: dict, key: str) -> str:
        if not _HEX.fullmatch(key):
            raise ValueError("external key must be hex")
        msg = EmailMessage(policy=policy.SMTP)  # SMTP policy rejects CR/LF in header values
        msg["From"], msg["To"], msg["Subject"] = self._me, payload["to"], payload["subject"]
        msg["Message-ID"] = f"<{key}@keystone.invalid>"
        thread = payload.get("gmail_thread_id")
        if thread and payload.get("gmail_reply_to"):
            msg["In-Reply-To"] = msg["References"] = payload["gmail_reply_to"]
        msg.set_content(f"{payload['body'].rstrip()}\n\nKeystone ref: {key[:20]}\n")
        body = {"raw": base64.urlsafe_b64encode(msg.as_bytes()).decode()}
        if thread:
            body["threadId"] = thread
        mid = self._call("POST", "/messages/send", json=body).get("id")
        if not isinstance(mid, str) or not mid:
            raise ToolUnavailable("gmail: send returned no id")  # lookup finds it on retry
        return mid

    def _list(self, params: dict, partial: bool = False) -> tuple[list[dict], bool]:
        """All pages of a listing, and whether it was cut at MAX_PAGES (only if ``partial``;
        otherwise a cut raises)."""
        refs, token = [], None
        for _ in range(MAX_PAGES):
            data = self._call("GET", "/messages", params={**params, **({"pageToken": token} if token else {})})
            refs += _refs(data)
            token = data.get("nextPageToken")
            if token is not None and not isinstance(token, str):
                raise ToolUnavailable("gmail: bad page token")
            if not token:
                return refs, False
        if partial:
            return refs, True
        raise ToolUnavailable("gmail: too many result pages")

    def lookup(self, kind: str, payload: dict, key: str) -> str | None:
        if not _HEX.fullmatch(key):
            raise ValueError("external key must be hex")
        msgid = f"<{key}@keystone.invalid>"
        for q in (f"in:sent rfc822msgid:{msgid}", f'in:sent "Keystone ref: {key[:20]}"'):
            if found := self._list({"q": q})[0]:
                return found[0]["id"]
        # Search indexing lags a fresh send; the SENT label listing does not.
        data = self._call("GET", "/messages", params={"labelIds": "SENT", "maxResults": 50})
        for ref in _refs(data):
            m = self._call("GET", f"/messages/{quote(ref['id'], safe='')}",
                           params={"format": "metadata", "metadataHeaders": "Message-ID"})
            try:
                headers = m["payload"]["headers"]
                if any(h["name"].lower() == "message-id" and h["value"].strip() == msgid
                       for h in headers):
                    return ref["id"]
            except (KeyError, TypeError, AttributeError) as e:
                raise ToolUnavailable("gmail: malformed message") from e
        return None

    def fetch_new(self, cursor: dict) -> tuple[list[InboundItem], dict]:
        if "after" not in cursor:
            raise ValueError("cursor must carry 'after'")  # the poller seeds it with the run start
        after = int(cursor["after"])
        unauth, malformed = cursor.get("skipped_unauthenticated", 0), cursor.get("skipped_malformed", 0)
        items, newest = [], 0
        # shortcut: the listing is newest-first, so past MAX_PAGES the older unread messages are
        # skipped; the alternative is a dead poll. cursor["truncated"] counts cut polls, not messages.
        refs, cut = self._list({"q": f"in:inbox -from:me after:{after}"}, partial=True)
        truncated = cursor.get("truncated", 0) + cut
        if cut:  # older unread mail was skipped: a human must look in the inbox
            log.warning("gmail: page cap (%d pages) cut the listing; older unread messages were skipped, check "
                        "the inbox (%d poll(s) cut so far, after=%d)", MAX_PAGES, truncated, after)
        for ref in refs:
            m = self._call("GET", f"/messages/{quote(ref['id'], safe='')}", params={"format": "full"})
            try:
                headers = m["payload"]["headers"]
                hdr = {h["name"].lower(): h["value"] for h in headers}
                sender = parseaddr(hdr.get("from", ""), strict=True)[1].lower()
                at = int(m["internalDate"]) // 1000
                body = _clean_body(_plain_part(m["payload"]))
                mid = m["id"]
                if not isinstance(mid, str) or "@" not in sender:
                    raise ValueError("no id or sender")
                ok = sender != self._me and _authenticated(headers, sender)
            except (KeyError, TypeError, ValueError, AttributeError, binascii.Error):
                malformed += 1
                continue
            newest = max(newest, at)
            if sender == self._me:
                continue
            if not ok:
                unauth += 1
                continue
            items.append(InboundItem(
                channel="gmail", external_id=mid, kind="message", sender=sender,
                thread_ref=m.get("threadId"), subject=hdr.get("subject", ""), body=body,
                message_id=(hdr.get("message-id") or "").strip() or None,
            ))
        out = {"after": max(after, newest - OVERLAP), "skipped_unauthenticated": unauth,
               "skipped_malformed": malformed}
        if truncated:
            out["truncated"] = truncated
        return items, out

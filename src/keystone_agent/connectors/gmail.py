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

from keystone_agent.connectors.base import ConnectorAuthError, InboundItem
from keystone_agent.harness.faults import ToolUnavailable

API = "https://gmail.googleapis.com/gmail/v1/users/me"
_HEX = re.compile(r"[0-9a-f]+")
_QUOTE_HEAD = re.compile(r"^(On .+ wrote:|-{2,}\s*Original Message\s*-{2,})$", re.IGNORECASE)
_PASS = re.compile(r"\b(dkim|dmarc)=pass\b([^;]*)", re.IGNORECASE)
_SIGNER = re.compile(r"header\.(?:i|d)=@?([\w.-]+)", re.IGNORECASE)
OVERLAP = 600  # seconds: re-read recent mail so a late-indexed message is not lost; deduped downstream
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


def _authenticated(headers: list[dict], sender: str) -> bool:
    """Gmail's own (topmost) Authentication-Results shows dmarc=pass, or dkim=pass signed by the
    sender's domain. A sender cannot forge the topmost header: Gmail prepends its own."""
    values = [h["value"] for h in headers if h["name"].lower() == "authentication-results"]
    if not values or values[0].split(";")[0].strip().lower() != "mx.google.com":
        return False
    domain = sender.rpartition("@")[2]
    for kind, rest in _PASS.findall(values[0]):
        signer = _SIGNER.search(rest)
        if kind.lower() == "dmarc" or not signer or _same_domain(signer[1].lower(), domain):
            return True
    return False


def _same_domain(signer: str, domain: str) -> bool:
    return signer == domain or signer.endswith("." + domain)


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
        self._client = client or httpx.Client(timeout=20.0)

    def _call(self, method: str, path: str, **kw) -> dict:
        """One request; every failure becomes ConnectorAuthError or ToolUnavailable."""
        headers = {"Authorization": f"Bearer {self._token()}"}  # per call so refresh works
        try:
            r = self._client.request(method, f"{API}{path}", headers=headers, **kw)
            if r.status_code in (401, 403):
                raise ConnectorAuthError(f"gmail {r.status_code}", channel="gmail")
            if not r.is_success:
                raise ToolUnavailable(f"gmail HTTP {r.status_code}")
            data = r.json()
        except httpx.HTTPError as e:
            raise ToolUnavailable(f"gmail: {e}") from e
        except ValueError as e:  # malformed JSON
            raise ToolUnavailable("gmail: bad response body") from e
        if not isinstance(data, dict):
            raise ToolUnavailable("gmail: unexpected response")
        return data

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

    def _list(self, params: dict) -> list[dict]:
        """All pages of a listing."""
        refs, token = [], None
        for _ in range(MAX_PAGES):
            data = self._call("GET", "/messages", params={**params, **({"pageToken": token} if token else {})})
            refs += _refs(data)
            token = data.get("nextPageToken")
            if not token:
                return refs
        raise ToolUnavailable("gmail: too many result pages")

    def lookup(self, kind: str, payload: dict, key: str) -> str | None:
        if not _HEX.fullmatch(key):
            raise ValueError("external key must be hex")
        msgid = f"<{key}@keystone.invalid>"
        for q in (f"in:sent rfc822msgid:{msgid}", f'in:sent "Keystone ref: {key[:20]}"'):
            if found := self._list({"q": q}):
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
        for ref in self._list({"q": f"in:inbox -from:me after:{after}"}):
            m = self._call("GET", f"/messages/{quote(ref['id'], safe='')}", params={"format": "full"})
            try:
                headers = m["payload"]["headers"]
                hdr = {h["name"].lower(): h["value"] for h in headers}
                sender = parseaddr(hdr.get("from", ""), strict=True)[1].lower()
                at = int(m["internalDate"]) // 1000
                body = _clean_body(_plain_part(m["payload"]))
                mid = m["id"]
                if not isinstance(mid, str) or not sender:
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
            ))
        return items, {"after": max(after, newest - OVERLAP), "skipped_unauthenticated": unauth,
                       "skipped_malformed": malformed}

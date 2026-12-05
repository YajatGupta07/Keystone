"""Gmail over plain httpx: send, find-by-key, and read new inbox mail."""
from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Callable
from email import policy
from email.message import EmailMessage
from email.utils import parseaddr

import httpx

from keystone_agent.connectors.base import ConnectorAuthError, InboundItem
from keystone_agent.harness.faults import ToolUnavailable

API = "https://gmail.googleapis.com/gmail/v1/users/me"
_HEX = re.compile(r"[0-9a-f]+")
_QUOTE_HEAD = re.compile(r"^On .+ wrote:$")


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
        return self._call("POST", "/messages/send", json=body)["id"]

    def lookup(self, kind: str, payload: dict, key: str) -> str | None:
        if not _HEX.fullmatch(key):
            raise ValueError("external key must be hex")
        for q in (f"rfc822msgid:<{key}@keystone.invalid>", f'in:sent "Keystone ref: {key[:20]}"'):
            found = self._call("GET", "/messages", params={"q": q}).get("messages")
            if found:
                return found[0]["id"]
        return None

    def fetch_new(self, cursor: dict) -> tuple[list[InboundItem], dict]:
        after = int(cursor.get("after", 0))
        q = f"in:inbox -from:me after:{after}"
        items, newest = [], after
        for ref in self._call("GET", "/messages", params={"q": q}).get("messages", []):
            m = self._call("GET", f"/messages/{ref['id']}", params={"format": "full"})
            try:
                hdr = {h["name"].lower(): h["value"] for h in m["payload"]["headers"]}
                sender = parseaddr(hdr.get("from", ""), strict=True)[1].lower()
                newest = max(newest, int(m["internalDate"]) // 1000)
                body = _clean_body(_plain_part(m["payload"]))
            except (KeyError, TypeError, ValueError, binascii.Error) as e:
                raise ToolUnavailable("gmail: malformed message") from e
            if sender == self._me:
                continue
            items.append(InboundItem(
                channel="gmail", external_id=m["id"], kind="message", sender=sender,
                thread_ref=m.get("threadId"), subject=hdr.get("subject", ""), body=body,
            ))
        return items, {"after": newest}

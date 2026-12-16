"""Outgoing webhooks: tell Zapier, n8n, Power Automate or any HTTPS endpoint what the ledger says.

Read-only on the ledger. Each event is POSTed once, in ledger order, signed with an HMAC of the
body. The cursor (``webhooks.json`` in the run dir) moves only after a 2xx, so a crash re-sends
at worst, and every send carries a delivery id that is the same on a re-send (receivers dedupe).
A failing endpoint is logged and retried on a later tick; it never raises into the engine.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from keystone_agent.connectors import auth
from keystone_agent.connectors.config import ConnectorConfig, WebhookConfig
from keystone_agent.logs import log
from keystone_agent.runtime.explain import refusal_category
from keystone_agent.runtime.ledger import EventKind, Ledger, LedgerEvent
from keystone_agent.runtime.state import APPROVAL_STALE

STATE = "webhooks.json"
TIMEOUT = httpx.Timeout(10.0, connect=4.0)
_BASE_BACKOFF_S, _MAX_BACKOFF_S = 30, 3600


def _evidence(items: list) -> list[dict]:
    return [{"kind": e.get("kind"), "id": e.get("id"), "quote": e.get("quote")}
            for e in items if isinstance(e, dict)]


def _events_of(e: LedgerEvent, intents: dict[str, dict], approvals: dict[str, str]) -> list[tuple[str, dict]]:
    """The webhook events one ledger event stands for: (name, data) with ledger facts only."""
    p = e.payload
    if e.kind is EventKind.approval_requested:
        a = intents.get(p.get("key"), {})
        args = a.get("args", {})
        return [("approval_needed", {
            "approval_id": p["approval_id"], "action_type": a.get("type"), "target": a.get("target"),
            "subject": args.get("subject"), "body": args.get("body") or args.get("text"),
            "evidence": _evidence(a.get("evidence", []))})]
    if e.kind in (EventKind.approval_granted, EventKind.approval_denied):
        return [("approval_decided", {
            "approval_id": p["approval_id"], "by": p.get("by"), "note": p.get("note"),
            "decision": "granted" if e.kind is EventKind.approval_granted else "denied"})]
    if e.kind is EventKind.effect_confirmed:
        a = intents.get(p.get("key"), {})
        patch = a.get("args", {}).get("patch") or {}
        if a.get("type") == "update_record" and "promised_date" in patch:
            return [("date_recorded", {
                "entity": a["target"].get("entity"), "id": a["target"].get("id"),
                "promised_date": patch["promised_date"], "evidence": _evidence(a.get("evidence", []))})]
    if e.kind is EventKind.escalation:
        x = p["escalation"]
        data = {"about": x["about"], "question": x["question"], "reason": x["reason"],
                "options": x.get("options", []), "evidence": _evidence(x.get("evidence", []))}
        return [("refusal" if refusal_category(x["reason"]) else "escalation", data)]
    if e.kind is EventKind.effect_failed and p.get("error") == APPROVAL_STALE:
        a = intents.get(p.get("key"), {})
        return [("refusal", {"about": a.get("step_id"), "reason": APPROVAL_STALE,
                             "question": "Approved action was not sent: the world changed.",
                             "stale": p.get("stale", [])})]
    if e.kind is EventKind.report:
        r = p["report"]
        lines = [{"text": x["text"], "evidence": _evidence(x.get("evidence", []))} for x in r["lines"]]
        return [("report_ready", {"lines": lines, "at_risk": r.get("at_risk", [])}),
                ("job_finished", {"status": "done"})]
    return []


def _sign(secret: str, ts: str, body: bytes) -> str:
    """HMAC over ``"<ts>." + body``: the timestamp is signed, so a captured request cannot be
    replayed later with a fresh one."""
    return "sha256=" + hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()


def _post(client: httpx.Client, cfg: WebhookConfig, secret: str, payload: dict, delivery: str) -> int:
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    ts = str(int(time.time()))
    r = client.post(cfg.url, content=body, timeout=TIMEOUT, headers={
        "Content-Type": "application/json", "User-Agent": "keystone-webhook",
        "X-Keystone-Timestamp": ts, "X-Keystone-Signature": _sign(secret, ts, body),
        "X-Keystone-Event": payload["event"], "X-Keystone-Delivery": delivery})
    return r.status_code


def _load(run_dir: Path) -> dict:
    try:
        s = json.loads((run_dir / STATE).read_text(encoding="utf-8"))
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(run_dir: Path, state: dict) -> None:
    tmp = run_dir / (STATE + ".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, run_dir / STATE)


def deliver_pending(
    run_dir: Path, cfg: WebhookConfig, client: httpx.Client, secret: str | None = None,
    now: float | None = None,
) -> int:
    """POST every wanted ledger event after the cursor; returns how many were accepted. Stops at
    the first failure (order is kept) and waits a growing backoff before trying again."""
    run_dir = Path(run_dir)
    if secret is None or not (run_dir / "ledger.db").is_file():
        if secret is None:
            log.warning("webhooks configured but no secret file: run `keystone connect webhook`")
        return 0
    now = time.time() if now is None else now
    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    run_id, shadow = meta["run_id"], bool(meta.get("shadow"))
    state = _load(run_dir)
    if state.get("run_id") != run_id:  # a cursor left by an earlier run in this dir: start from seq 1
        state = {"run_id": run_id}
    if now < state.get("next_at", 0):
        return 0
    led = Ledger(run_dir / "ledger.db")
    try:
        events = led.events()
    finally:
        led.close()
    intents = {e.payload["key"]: e.payload["action"] for e in events if e.kind is EventKind.intent}
    sent, saved = 0, state.get("seq", 0)
    for e in events:
        if e.seq <= state.get("seq", 0):
            continue
        before = sent
        for name, data in _events_of(e, intents, {}):
            if name not in cfg.events:
                continue
            payload = {"event": name, "run_id": run_id, "job_id": e.job_id, "seq": e.seq,
                       "at": e.wall_time.isoformat(), "shadow": shadow, "data": data}
            delivery = hashlib.sha256(f"{run_id}:{e.seq}:{name}".encode()).hexdigest()
            try:
                status = _post(client, cfg, secret, payload, delivery)
            except httpx.HTTPError as err:
                status, why = 0, type(err).__name__
            else:
                why = f"HTTP {status}"
            if not 200 <= status < 300:
                fails = state.get("fails", 0) + 1
                state.update(fails=fails, next_at=now + min(_BASE_BACKOFF_S * 2 ** (fails - 1), _MAX_BACKOFF_S))
                _save(run_dir, state)
                log.warning("webhook %s seq=%d failed (%s); will retry", name, e.seq, why)
                return sent
            sent += 1
        state.update(seq=e.seq, fails=0, next_at=0)  # all of this event's deliveries were accepted
        if sent != before:
            _save(run_dir, state)
            saved = e.seq
    if events and saved < state.get("seq", 0):  # trailing events nobody wanted
        _save(run_dir, state)
    return sent


def send_ping(cfg: WebhookConfig, client: httpx.Client, secret: str) -> int:
    """One signed ``ping``; returns the receiver's HTTP status."""
    payload = {"event": "ping", "run_id": "ping", "job_id": "ping", "seq": 0,
               "at": datetime.now(UTC).isoformat(), "shadow": False, "data": {}}
    return _post(client, cfg, secret, payload, hashlib.sha256(payload["at"].encode()).hexdigest())


def push(run_dir: Path, ccfg: ConnectorConfig | None, client: httpx.Client | None = None) -> int:
    """``deliver_pending`` for callers (daemon tick, job, approve): does nothing when webhooks
    are not configured, and swallows every failure after logging it. A webhook must never stop
    the engine."""
    if ccfg is None or ccfg.webhooks is None:
        return 0
    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT)
    try:
        return deliver_pending(run_dir, ccfg.webhooks, client, auth.webhook_secret())
    except Exception as e:  # noqa: BLE001 - see docstring; the message never holds the secret
        log.warning("webhook delivery skipped: %s", type(e).__name__)
        return 0
    finally:
        if own:
            client.close()

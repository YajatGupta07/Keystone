import hashlib
import hmac
import json
import logging
import time
from datetime import datetime

import httpx
import pytest

from keystone_agent import webhooks
from keystone_agent.connectors.config import WEBHOOK_EVENTS, WebhookConfig
from keystone_agent.runtime.ledger import EventKind, Ledger

SECRET = "s3cret-value-xyz"
T = datetime(2027, 1, 11, 9)
URL = "https://hooks.example.test/in"


def run_dir(tmp_path, build=True):
    (tmp_path / "run.json").write_text(json.dumps({"run_id": "run1"}))
    led = Ledger(tmp_path / "ledger.db")
    if build:
        act = {"type": "send_email", "step_id": "chase-1", "target": {"party_id": "V-VOLTA"},
               "args": {"subject": "Chase SUB-1", "body": "Please confirm the date."},
               "evidence": [{"kind": "record", "id": "SUB-1", "quote": "status open"}],
               "confidence": 0.9, "rationale": "r"}
        led.append("J1", EventKind.intent, {"key": "k1", "action": act, "tier": 2}, T)
        led.append("J1", EventKind.approval_requested, {"key": "k1", "approval_id": "AP-1"}, T)
        led.append("J1", EventKind.approval_granted, {"approval_id": "AP-1", "by": "slack:U0AAAAAAA1"}, T)
        upd = {"type": "update_record", "step_id": "apply-M1-SUB-1", "target": {"entity": "submittal", "id": "SUB-1"},
               "args": {"patch": {"promised_date": "2027-02-01"}},
               "evidence": [{"kind": "message", "id": "M-1", "quote": "we ship Feb 1"}],
               "confidence": 0.9, "rationale": "r"}
        led.append("J1", EventKind.intent, {"key": "k2", "action": upd, "tier": 1}, T)
        led.append("J1", EventKind.effect_confirmed, {"key": "k2"}, T)
        led.append("J1", EventKind.escalation, {"escalation": {
            "about": "SUB-2", "question": "Silent vendor", "options": [], "evidence": [],
            "confidence": 0.5, "reason": "vendor_silent"}}, T)
        led.append("J1", EventKind.escalation, {"escalation": {
            "about": "PAY", "question": "Pay now?", "options": [], "evidence": [],
            "confidence": 0.5, "reason": "out_of_scope:payment"}}, T)
        led.append("J1", EventKind.report, {"report": {"lines": [
            {"text": "SUB-1 promised 2027-02-01", "evidence": [], "confidence": 0.9}], "at_risk": []}}, T)
    led.close()
    return tmp_path


class Receiver:
    def __init__(self, statuses=None):
        self.got, self.statuses = [], list(statuses or [])

    def __call__(self, req: httpx.Request) -> httpx.Response:
        body = req.content
        signed = (req.headers["x-keystone-timestamp"] + ".").encode() + body
        want = "sha256=" + hmac.new(SECRET.encode(), signed, hashlib.sha256).hexdigest()
        assert req.headers["x-keystone-signature"] == want
        assert abs(int(req.headers["x-keystone-timestamp"]) - time.time()) < 60
        self.got.append((req.headers, json.loads(body)))
        return httpx.Response(self.statuses.pop(0) if self.statuses else 204)


def client(recv):
    return httpx.Client(transport=httpx.MockTransport(recv))


CFG = WebhookConfig(URL)


def test_all_events_signed_in_ledger_order(tmp_path):
    rd, recv = run_dir(tmp_path), Receiver()
    webhooks.deliver_pending(rd, CFG, client(recv), secret=SECRET)
    names = [b["event"] for _, b in recv.got]
    assert names == ["approval_needed", "approval_decided", "date_recorded", "escalation",
                     "refusal", "report_ready", "job_finished"]
    assert set(names) == set(WEBHOOK_EVENTS)
    h, b = recv.got[0]
    assert h["x-keystone-event"] == "approval_needed" and b["run_id"] == "run1" and b["job_id"] == "J1"
    assert b["data"]["approval_id"] == "AP-1" and b["data"]["subject"] == "Chase SUB-1"
    assert b["data"]["evidence"][0]["quote"] == "status open"
    assert recv.got[1][1]["data"] == {"approval_id": "AP-1", "decision": "granted",
                                      "by": "slack:U0AAAAAAA1", "note": None}
    assert recv.got[2][1]["data"]["promised_date"] == "2027-02-01"
    ids = [h["x-keystone-delivery"] for h, _ in recv.got]
    assert len(set(ids)) == len(ids)


def test_cursor_advances_and_nothing_is_resent(tmp_path):
    rd, recv = run_dir(tmp_path), Receiver()
    webhooks.deliver_pending(rd, CFG, client(recv), secret=SECRET)
    n = len(recv.got)
    webhooks.deliver_pending(rd, CFG, client(recv), secret=SECRET)
    assert len(recv.got) == n


def test_event_filter(tmp_path):
    rd, recv = run_dir(tmp_path), Receiver()
    webhooks.deliver_pending(rd, WebhookConfig(URL, ("refusal",)), client(recv), secret=SECRET)
    assert [b["event"] for _, b in recv.got] == ["refusal"]


def test_retry_after_500_with_backoff_and_same_delivery_id(tmp_path):
    rd, recv = run_dir(tmp_path), Receiver([500])
    webhooks.deliver_pending(rd, CFG, client(recv), secret=SECRET, now=1000.0)
    assert len(recv.got) == 1  # stopped at the first failure: order is kept
    webhooks.deliver_pending(rd, CFG, client(recv), secret=SECRET, now=1001.0)
    assert len(recv.got) == 1  # still backing off
    webhooks.deliver_pending(rd, CFG, client(recv), secret=SECRET, now=1000.0 + 3600)
    assert recv.got[1][0]["x-keystone-delivery"] == recv.got[0][0]["x-keystone-delivery"]
    assert len(recv.got) == 1 + 7


def test_crash_after_post_before_cursor_resends_same_id(tmp_path, monkeypatch):
    rd, recv = run_dir(tmp_path), Receiver()
    real = webhooks._save
    monkeypatch.setattr(webhooks, "_save", lambda *a, **k: (_ for _ in ()).throw(OSError("crash")))
    with pytest.raises(OSError):
        webhooks.deliver_pending(rd, CFG, client(recv), secret=SECRET)
    monkeypatch.setattr(webhooks, "_save", real)
    webhooks.deliver_pending(rd, CFG, client(recv), secret=SECRET)
    assert recv.got[0][0]["x-keystone-delivery"] == recv.got[1][0]["x-keystone-delivery"]


def test_network_error_never_raises(tmp_path):
    def boom(req):
        raise httpx.ConnectError("down")

    rd = run_dir(tmp_path)
    webhooks.deliver_pending(rd, CFG, httpx.Client(transport=httpx.MockTransport(boom)), secret=SECRET)


def test_secret_never_logged_or_in_body(tmp_path, caplog):
    rd, recv = run_dir(tmp_path), Receiver([500])
    with caplog.at_level(logging.DEBUG):
        webhooks.deliver_pending(rd, CFG, client(recv), secret=SECRET)
    assert SECRET not in caplog.text
    assert all(SECRET not in json.dumps(b) for _, b in recv.got)


def test_missing_secret_sends_nothing(tmp_path):
    rd, recv = run_dir(tmp_path), Receiver()
    webhooks.deliver_pending(rd, CFG, client(recv), secret=None)
    assert recv.got == []


def test_ping_is_signed(tmp_path):
    recv = Receiver()
    status = webhooks.send_ping(CFG, client(recv), SECRET)
    assert status == 204 and recv.got[0][1]["event"] == "ping"


def test_no_ledger_is_quiet(tmp_path):
    webhooks.deliver_pending(tmp_path, CFG, client(Receiver()), secret=SECRET)


def test_cursor_skips_trailing_unwanted_events(tmp_path):
    rd, recv = run_dir(tmp_path), Receiver()
    webhooks.deliver_pending(rd, WebhookConfig(URL, ("approval_needed",)), client(recv), secret=SECRET)
    assert json.loads((rd / "webhooks.json").read_text())["seq"] == 8
    assert len(recv.got) == 1


def test_every_payload_says_whether_the_run_is_shadow(tmp_path):
    rd, recv = run_dir(tmp_path), Receiver()
    webhooks.deliver_pending(rd, CFG, client(recv), secret=SECRET)
    assert {b["shadow"] for _, b in recv.got} == {False}
    (tmp_path / "s").mkdir()
    other, recv2 = run_dir(tmp_path / "s"), Receiver()
    (other / "run.json").write_text(json.dumps({"run_id": "run1", "shadow": True}))
    webhooks.deliver_pending(other, CFG, client(recv2), secret=SECRET)
    assert recv2.got and {b["shadow"] for _, b in recv2.got} == {True}


def test_a_new_run_in_the_same_dir_delivers_from_seq_1(tmp_path):
    rd, recv = run_dir(tmp_path), Receiver()
    webhooks.deliver_pending(rd, CFG, client(recv), secret=SECRET)
    first = len(recv.got)
    (rd / "run.json").write_text(json.dumps({"run_id": "run2"}))  # same ledger, new run id
    webhooks.deliver_pending(rd, CFG, client(recv), secret=SECRET)
    assert len(recv.got) == 2 * first and recv.got[first][1]["run_id"] == "run2"
    assert json.loads((rd / "webhooks.json").read_text())["run_id"] == "run2"

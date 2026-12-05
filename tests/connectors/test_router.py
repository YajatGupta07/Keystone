"""Deliver-first world writes through the ChannelRouter, on FakeAdapter only (rule 9)."""
import json
from datetime import datetime
from pathlib import Path

import pytest

from keystone_agent.connectors.base import ConnectorAuthError, external_key
from keystone_agent.connectors.config import ConnectorConfig, PartyMap
from keystone_agent.connectors.router import ChannelRouter
from keystone_agent.harness.clock import VirtualClock
from keystone_agent.harness.faults import SimulatedCrash, ToolUnavailable
from keystone_agent.harness.simulation import CrashHook
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.decisions import Action, EvidenceRef
from keystone_agent.runtime.engine import Engine
from keystone_agent.runtime.gate import Gate, idempotency_key
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.runtime.outbox import Outbox
from keystone_agent.runtime.planner import load_prompt
from keystone_agent.runtime.state import JobState, fold
from keystone_agent.testing.fake_connectors import FakeAdapter
from keystone_agent.world.seed import load_seed
from keystone_agent.world.service import WorldService
from keystone_agent.world.store import WorldStore

SEED = Path(__file__).resolve().parents[2] / "data" / "alpha" / "base.json"
T0 = datetime(2027, 1, 11, 9, 0)
JOB = "J1"
CONFIG = ConnectorConfig(
    enabled={"gmail", "slack", "calendar"},
    parties={
        "V-VOLTA": PartyMap(email="ana@example.test"),
        "P-PM": PartyMap(email="pm@example.test", slack_user="U0000000001"),
    },
)


class Rig:
    """One run: files on disk survive ``restart()``; adapters and run_id are the 'outside world'."""

    def __init__(self, tmp_path, crash_at=None, run_id="run-a", config=CONFIG):
        self.config = config
        self.tmp, self.run_id, self.crash = tmp_path, run_id, CrashHook(crash_at)
        self.adapters = {c: FakeAdapter(c) for c in ("gmail", "slack", "calendar")}
        self.clock = VirtualClock(T0)
        self.restart(seed=True)

    def restart(self, seed=False):
        self.store = WorldStore(self.tmp / "world.db")
        if seed:
            load_seed(self.store, SEED, T0)
        self.router = ChannelRouter(self.config, self.adapters, self.run_id)
        self.world = WorldService(
            self.store, self.clock, router=self.router, crash_hook=self.crash
        )
        self.ledger = Ledger(self.tmp / "ledger.db")
        self.outbox = Outbox(self.ledger, self.world, self.crash)

    def run(self, action):
        """Submit and (Tier 2) approve; returns the outcome of the executing call."""
        out = self.outbox.submit(JOB, action, Gate().check(action, JobState(job_id=JOB), self.world), T0)
        if out.status == "awaiting_approval":
            self.ledger.append(JOB, EventKind.approval_granted, {"approval_id": out.approval_id}, T0)
            out = self.outbox.execute_approved(JOB, out.key, T0)
        return out


def email(party="V-VOLTA", step="s1", about=("S-262300-01",)):
    return Action(
        type="send_email", step_id=step, target={"party_id": party},
        args={"subject": "S", "body": "B", "about": list(about)},
        evidence=[EvidenceRef(kind="record", id="S-262300-01")], confidence=0.9, rationale="r",
    )


def messages(rig):
    return rig.store.query("message")


def test_unmapped_party_never_calls_adapter(tmp_path):
    rig = Rig(tmp_path, config=ConnectorConfig(enabled=set(CONFIG.enabled)))
    assert rig.run(email()).status == "executed"  # no party mapped: simulated only
    assert all(not a.delivered and a.lookups == 0 for a in rig.adapters.values())
    assert len(messages(rig)) == 1


def test_mapped_email_delivered_once_then_recorded(tmp_path):
    rig = Rig(tmp_path)
    a = email()
    assert rig.run(a).status == "executed"
    assert rig.run(a).status == "duplicate"
    (sent,) = rig.adapters["gmail"].delivered
    assert sent["kind"] == "email" and sent["payload"]["to"] == "ana@example.test"
    (event,) = [e for e in rig.store.events() if e.kind == "message_delivered"]
    assert event.payload["external"] == {"channel": "gmail", "id": sent["id"]}
    assert len(messages(rig)) == 1


def test_outage_writes_nothing_to_world(tmp_path):
    rig = Rig(tmp_path)
    rig.adapters["gmail"].fail_next = ToolUnavailable("down")
    a = email()
    out = rig.run(a)
    assert out.status == "failed" and out.error == "tool_unavailable"
    assert messages(rig) == [] and rig.store.effect(out.key) is None
    assert fold(rig.ledger.events(JOB)).intents[out.key].status == "failed"
    rig.adapters["gmail"].fail_next = None
    assert rig.outbox.submit(JOB, a, Gate().check(a, JobState(job_id=JOB), rig.world), T0).status == "executed"
    assert len(rig.adapters["gmail"].delivered) == 1 and len(messages(rig)) == 1


def test_crash_after_deliver_repairs_without_resend(tmp_path):
    rig = Rig(tmp_path, crash_at="after_deliver:send_email")
    a = email()
    with pytest.raises(SimulatedCrash):
        rig.run(a)
    assert len(rig.adapters["gmail"].delivered) == 1 and messages(rig) == []
    rig.restart()
    assert rig.run(a).status == "executed"
    assert len(rig.adapters["gmail"].delivered) == 1  # lookup found it
    (m,) = messages(rig)
    assert m["idempotency_key"] == fold(rig.ledger.events(JOB)).intents.popitem()[0]


def test_crash_after_data_records_effect_without_adapter_call(tmp_path):
    rig = Rig(tmp_path, crash_at="after_data:send_email")
    a = email()
    with pytest.raises(SimulatedCrash):
        rig.run(a)
    assert len(messages(rig)) == 1
    rig.restart()
    lookups = rig.adapters["gmail"].lookups
    assert rig.run(a).status == "executed"
    assert rig.adapters["gmail"].lookups == lookups and len(rig.adapters["gmail"].delivered) == 1


def test_stale_check_skipped_when_delivered_but_not_recorded(tmp_path):
    """Delivered, world torn, then the world changed: it must finish, never void a sent mail."""
    rig = Rig(tmp_path, crash_at="after_deliver:send_email")
    a = email()
    with pytest.raises(SimulatedCrash):
        rig.run(a)
    rig.restart()
    rig.store.append(
        "entity_patch", {"entity": "submittal", "id": "S-262300-01", "patch": {"status": "x"}}, T0
    )
    assert rig.run(a).status == "executed"
    assert len(rig.adapters["gmail"].delivered) == 1 and len(messages(rig)) == 1


def test_external_key_differs_per_run(tmp_path):
    a = email()
    key = idempotency_key(JOB, a.step_id, a.type, a.target, a.args)
    keys = []
    for run_id in ("run-a", "run-b"):
        rig = Rig(tmp_path / run_id, run_id=run_id) if (tmp_path / run_id).mkdir() is None else None
        out = rig.run(a)
        assert out.key == key  # ledger key unchanged
        keys.append(rig.adapters["gmail"].delivered[0]["key"])
    assert keys[0] != keys[1] and keys == [external_key("run-a", key), external_key("run-b", key)]


def test_po_resume_finds_delivered_email_via_lookup(tmp_path):
    rig = Rig(tmp_path, crash_at="after_deliver:issue_po")
    a = Action(
        type="issue_po", step_id="order-1", target={"party_id": "V-VOLTA", "package": "SWGR-2A"},
        args={"subject": "PO", "body": "B", "about": ["SWGR-2A"]},
        evidence=[EvidenceRef(kind="record", id="S-262300-01")], confidence=0.9, rationale="r",
    )
    with pytest.raises(SimulatedCrash):
        rig.run(a)
    rig.restart()
    assert rig.run(a).status == "executed"
    assert len(rig.adapters["gmail"].delivered) == 1
    assert len(rig.store.query("po", idempotency_key=rig.store.query("message")[0]["idempotency_key"])) == 1


def test_team_and_meeting_route_and_internal_types_never_do(tmp_path):
    rig = Rig(tmp_path)
    team = Action(
        type="post_team_update", step_id="t1", target={"party_id": "P-PM"},
        args={"text": "FAT slipped", "about": []},
        evidence=[EvidenceRef(kind="record", id="S-262300-01")], confidence=0.9, rationale="r",
    )
    meet = Action(
        type="schedule_meeting", step_id="m1", target={},
        args={"title": "T", "start": "2027-01-14T09:00:00", "end": "2027-01-14T10:00:00",
              "attendees": ["P-PM", "KEYSTONE"], "about": [], "agenda": "A"},
        evidence=[EvidenceRef(kind="record", id="S-262300-01")], confidence=0.9, rationale="r",
    )
    doc = Action(
        type="update_record", step_id="u1", target={"entity": "submittal", "id": "S-262300-01"},
        args={"patch": {"status": "y"}},
        evidence=[EvidenceRef(kind="record", id="S-262300-01")], confidence=0.9, rationale="r",
    )
    for a in (team, meet, doc):
        assert rig.run(a).status == "executed"
    assert [d["kind"] for d in rig.adapters["slack"].delivered] == ["team"]
    (m,) = rig.adapters["calendar"].delivered
    assert m["kind"] == "meeting" and m["payload"]["unmapped"] == ["KEYSTONE"]
    assert m["payload"]["attendees"] == [{"party_id": "P-PM", "email": "pm@example.test"}]
    assert rig.store.query("meeting")[0]["external_id"] == m["id"]
    assert not rig.adapters["gmail"].delivered


def test_route_rules():
    r = ChannelRouter(CONFIG, {}, "x")
    assert r.route("email", ["V-VOLTA"]) == "gmail" and r.route("email", ["V-POLAR"]) is None
    assert r.route("team", ["P-PM"]) == "slack" and r.route("team", ["V-VOLTA"]) == "gmail"
    assert r.route("meeting", ["KEYSTONE", "V-VOLTA"]) == "calendar"
    off = ChannelRouter(ConnectorConfig(enabled={"slack"}, parties=CONFIG.parties), {}, "x")
    assert off.route("email", ["V-VOLTA"]) is None and off.route("team", ["P-PM"]) == "slack"


def test_auth_error_escalates_once_and_retries(tmp_path):
    rig = Rig(tmp_path)
    rig.adapters["gmail"].fail_next = ConnectorAuthError("401")

    plan = {"steps": [
        {"id": "chase", "description": "Chase", "status": "doing"},
        {"id": "wait", "description": "Wait", "status": "todo"},
        {"id": "report", "description": "Report", "status": "todo"},
    ]}
    decision = {"actions": [{
        "type": "send_email", "step_id": "c1", "target": {"party_id": "V-VOLTA"},
        "args": {"subject": "S", "body": "B", "about": ["S-262300-01"]},
        "evidence": [{"kind": "record", "id": "S-262300-01"}],
        "confidence": 0.9, "rationale": "late"}], "waits": []}
    plan_prompt = load_prompt("plan")

    def responder(messages):
        return json.dumps(plan if messages[0]["content"] == plan_prompt else decision)

    gw = Gateway(FakeProvider(responder), "live", None, {})
    ex = Gateway(FakeProvider(lambda m: "{}"), "live", None, {})
    engine = Engine(rig.ledger, rig.world, gw, ex, rig.clock, rig.outbox, Gate(), T0.date())
    job = engine.start_job("Chase the late submittal")
    awaiting = engine.wake(job, "start").awaiting
    assert len(awaiting) == 1
    assert engine.approve(awaiting[0]).error == "connector_auth"
    engine.wake(job, "retry")
    escs = [e for e in engine.state(job).escalations if e.reason == "connector_auth:gmail"]
    assert len(escs) == 1 and messages(rig) == [] and not rig.adapters["gmail"].delivered
    rig.adapters["gmail"].fail_next = None
    engine.wake(job, "retry")
    assert len(rig.adapters["gmail"].delivered) == 1 and len(messages(rig)) == 1

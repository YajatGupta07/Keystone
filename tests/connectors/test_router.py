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
        self.sent, self.meetings = [], []  # what the simulated NPCs would be told about
        self.restart(seed=True)

    def restart(self, seed=False):
        self.store = WorldStore(self.tmp / "world.db")
        if seed:
            load_seed(self.store, SEED, T0)
        self.router = ChannelRouter(self.config, self.adapters, self.run_id)
        self.world = WorldService(
            self.store, self.clock, on_outbound=self.sent.append, on_meeting=self.meetings.append,
            router=self.router, crash_hook=self.crash,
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
    engine = Engine(rig.ledger, rig.world, gw, ex, rig.clock, rig.outbox, Gate(), T0.date(), late_mode="planner")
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


# ---- review fixes ----------------------------------------------------------------


def team(party="P-PM", step="t1"):
    return Action(
        type="post_team_update", step_id=step, target={"party_id": party},
        args={"text": "FAT slipped", "about": []},
        evidence=[EvidenceRef(kind="record", id="S-262300-01")], confidence=0.9, rationale="r",
    )


def meeting(step="m1"):
    return Action(
        type="schedule_meeting", step_id=step, target={},
        args={"title": "T", "start": "2027-01-14T09:00:00", "end": "2027-01-14T10:00:00",
              "attendees": ["P-PM", "KEYSTONE"], "about": [], "agenda": "A"},
        evidence=[EvidenceRef(kind="record", id="S-262300-01")], confidence=0.9, rationale="r",
    )


def po():
    return Action(
        type="issue_po", step_id="order-1", target={"party_id": "V-VOLTA", "package": "SWGR-2A"},
        args={"subject": "PO", "body": "B", "about": ["SWGR-2A"]},
        evidence=[EvidenceRef(kind="record", id="S-262300-01")], confidence=0.9, rationale="r",
    )


def test_lookup_failure_never_voids_a_delivered_send(tmp_path):
    rig = Rig(tmp_path, crash_at="after_deliver:send_email")
    a = email()
    with pytest.raises(SimulatedCrash):
        rig.run(a)
    rig.restart()
    gmail = rig.adapters["gmail"]
    gmail.fail_lookup = ToolUnavailable("down")
    rig.store.append(
        "entity_patch", {"entity": "submittal", "id": "S-262300-01", "patch": {"status": "x"}}, T0
    )
    out = rig.run(a)
    assert out.status == "failed" and out.error == "tool_unavailable"
    assert messages(rig) == []
    gmail.fail_lookup = None
    assert rig.run(a).status == "executed"
    assert len(gmail.delivered) == 1 and len(messages(rig)) == 1
    assert fold(rig.ledger.events(JOB)).intents[out.key].status == "confirmed"


def test_lookup_auth_failure_is_connector_auth(tmp_path):
    rig = Rig(tmp_path, crash_at="after_deliver:send_email")
    a = email()
    with pytest.raises(SimulatedCrash):
        rig.run(a)
    rig.restart()
    rig.adapters["gmail"].fail_lookup = ConnectorAuthError("401")
    out = rig.run(a)
    assert out.error == "connector_auth" and out.channel == "gmail" and messages(rig) == []


def test_reconcile_records_adapter_only_send_even_if_gate_now_refuses(tmp_path):
    rig = Rig(tmp_path, crash_at="after_deliver:send_email")
    a = email()
    with pytest.raises(SimulatedCrash):
        rig.run(a)
    rig.restart()
    rig.store.append(  # the ball moves to the architect: the gate would now refuse the chase
        "entity_patch",
        {"entity": "submittal", "id": "S-262300-01", "patch": {"ball_in_court": "ARCH"}}, T0,
    )
    assert rig.run(a).status == "blocked"  # the gate alone would strand the delivered mail
    (key,) = fold(rig.ledger.events(JOB)).intents
    assert rig.outbox.reconcile(JOB, T0) == [key]
    assert len(messages(rig)) == 1 and len(rig.adapters["gmail"].delivered) == 1
    assert fold(rig.ledger.events(JOB)).intents[key].status == "confirmed"
    assert rig.outbox.reconcile(JOB, T0) == []


def test_reconcile_leaves_intent_when_lookup_fails_or_nothing_delivered(tmp_path):
    rig = Rig(tmp_path, crash_at="after_deliver:send_email")
    a = email()
    with pytest.raises(SimulatedCrash):
        rig.run(a)
    rig.restart()
    rig.adapters["gmail"].fail_lookup = ToolUnavailable("down")
    assert rig.outbox.reconcile(JOB, T0) == [] and messages(rig) == []
    rig.adapters["gmail"].fail_lookup = None
    (tmp_path / "o").mkdir()
    other = Rig(tmp_path / "o")
    out = other.outbox.submit(JOB, a, Gate().check(a, JobState(job_id=JOB), other.world), T0)
    assert out.status == "awaiting_approval"
    assert other.outbox.reconcile(JOB, T0) == []
    assert other.adapters["gmail"].lookups == 0 and not other.adapters["gmail"].delivered


def test_awaiting_approval_touches_no_adapter(tmp_path):
    rig = Rig(tmp_path)
    a = email()  # team posts and PM meetings are Tier 1; an email to a vendor is Tier 2
    assert rig.outbox.submit(
        JOB, a, Gate().check(a, JobState(job_id=JOB), rig.world), T0
    ).status == "awaiting_approval"
    rig.outbox.reconcile(JOB, T0)
    assert all(not x.delivered and x.lookups == 0 for x in rig.adapters.values())


def test_unfaulted_view_has_no_router(tmp_path):
    rig = Rig(tmp_path)
    view = rig.world.unfaulted()
    view.mail_send("V-VOLTA", "S", "B", None, "raw1")
    assert not rig.adapters["gmail"].delivered and rig.adapters["gmail"].lookups == 0
    assert len(messages(rig)) == 1


def test_mapped_writes_skip_npc_callbacks_unmapped_do_not(tmp_path):
    rig = Rig(tmp_path)
    for a in (email(), team(), meeting()):
        assert rig.run(a).status == "executed"
    assert rig.sent == [] and rig.meetings == []
    (tmp_path / "p").mkdir()
    plain = Rig(tmp_path / "p", config=ConnectorConfig(enabled=set(CONFIG.enabled)))
    plain.run(email())
    plain.run(meeting())
    assert len(plain.sent) == 1 and len(plain.meetings) == 1


@pytest.mark.parametrize(
    ("factory", "type_", "channel"),
    [(team, "post_team_update", "slack"), (meeting, "schedule_meeting", "calendar")],
)
@pytest.mark.parametrize("point", ["after_deliver", "after_data"])
def test_crash_points_for_team_and_meeting(tmp_path, factory, type_, channel, point):
    rig = Rig(tmp_path, crash_at=f"{point}:{type_}")
    a = factory()
    with pytest.raises(SimulatedCrash):
        rig.run(a)
    rig.restart()
    assert rig.run(a).status == "executed"
    assert len(rig.adapters[channel].delivered) == 1
    entity = "meeting" if channel == "calendar" else "message"
    assert len(rig.store.query(entity)) == 1


def test_po_after_data_completes_po_without_resend(tmp_path):
    rig = Rig(tmp_path, crash_at="after_data:issue_po")
    a = po()
    with pytest.raises(SimulatedCrash):
        rig.run(a)
    assert len(messages(rig)) == 1 and rig.store.query("po", idempotency_key=messages(rig)[0]["idempotency_key"]) == []
    rig.restart()
    assert rig.run(a).status == "executed"
    key = messages(rig)[0]["idempotency_key"]
    assert len(rig.adapters["gmail"].delivered) == 1 and len(rig.store.query("po", idempotency_key=key)) == 1


def test_team_post_to_email_only_party_goes_on_gmail(tmp_path):
    rig = Rig(tmp_path)
    res = rig.world.team_post("V-VOLTA", "hi", [], None, "tp1")
    (sent,) = rig.adapters["gmail"].delivered
    assert sent["kind"] == "email" and sent["payload"]["to"] == "ana@example.test"
    assert not rig.adapters["slack"].delivered
    assert rig.world.mail_read(res.message_id).channel == "team"
    assert rig.world.store.effect("tp1") is not None


# ---- review round 2 --------------------------------------------------------------


def test_reconcile_skips_intents_that_cannot_have_been_delivered(tmp_path):
    rig = Rig(tmp_path, crash_at="after_intent:send_email")
    a = email()
    with pytest.raises(SimulatedCrash):
        rig.run(a)  # Tier-2 intent recorded, never approved
    rig.restart()
    for _ in range(3):
        rig.outbox.reconcile(JOB, T0)
    assert rig.adapters["gmail"].lookups == 0
    b = email(step="s2")  # awaiting approval
    rig.outbox.submit(JOB, b, Gate().check(b, JobState(job_id=JOB), rig.world), T0)
    for _ in range(3):
        rig.outbox.reconcile(JOB, T0)
    assert rig.adapters["gmail"].lookups == 0


def test_found_external_id_is_reused_never_looked_up_twice(tmp_path):
    rig = Rig(tmp_path, crash_at="after_deliver:send_email")
    a = email()
    with pytest.raises(SimulatedCrash):
        rig.run(a)
    rig.restart()
    gmail = rig.adapters["gmail"]
    real_lookup, calls = gmail.lookup, []

    def once_then_miss(kind, payload, key):  # an eventually consistent API
        calls.append(key)
        return real_lookup(kind, payload, key) if len(calls) == 1 else None

    gmail.lookup = once_then_miss
    (key,) = fold(rig.ledger.events(JOB)).intents
    assert rig.outbox.reconcile(JOB, T0) == [key]
    assert len(gmail.delivered) == 1 and len(messages(rig)) == 1 and len(calls) == 1
    (event,) = [e for e in rig.store.events() if e.kind == "message_delivered"]
    assert event.payload["external"]["id"] == gmail.delivered[0]["id"]


def _engine(rig):
    plan = {"steps": [{"id": "chase", "description": "Chase", "status": "doing"},
                      {"id": "wait", "description": "Wait", "status": "todo"},
                      {"id": "report", "description": "Report", "status": "todo"}]}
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
    return Engine(rig.ledger, rig.world, gw, ex, rig.clock, rig.outbox, Gate(), T0.date(), late_mode="planner")


def test_reconcile_auth_failure_escalates_once_even_if_gate_refuses(tmp_path):
    rig = Rig(tmp_path, crash_at="after_deliver:send_email")
    engine = _engine(rig)
    job = engine.start_job("Chase the late submittal")
    (aid,) = engine.wake(job, "start").awaiting
    with pytest.raises(SimulatedCrash):
        engine.approve(aid)
    rig.restart()
    rig.store.append(  # the gate would now refuse the chase
        "entity_patch",
        {"entity": "submittal", "id": "S-262300-01", "patch": {"ball_in_court": "ARCH"}}, T0,
    )
    gmail = rig.adapters["gmail"]
    gmail.fail_lookup = ConnectorAuthError("401")
    engine = _engine(rig)
    for _ in range(2):
        engine.wake(job, "restart")
    escs = [e for e in engine.state(job).escalations if e.reason == "connector_auth:gmail"]
    assert len(escs) == 1 and messages(rig) == [] and len(gmail.delivered) == 1
    gmail.fail_lookup = None
    engine.wake(job, "restart")
    assert len(messages(rig)) == 1 and len(gmail.delivered) == 1


def test_build_router_wires_enabled_channels_with_lazy_credentials(monkeypatch, tmp_path):
    from keystone_agent.connectors import auth, build_router

    monkeypatch.setattr(auth, "DEFAULT_DIR", tmp_path)  # no credentials anywhere
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    monkeypatch.setattr(auth, "slack_token", lambda path=None: None)
    cfg = ConnectorConfig(enabled={"slack", "gmail"}, keystone_email="k@example.test",
                          slack_team_channel="CTEAM0001")
    router = build_router(cfg, "run-1")  # building never touches a credential
    assert set(router.adapters) == {"slack", "gmail"} and router.run_id == "run-1"
    with pytest.raises(ConnectorAuthError):
        router.adapters["slack"]._token()
    with pytest.raises(ValueError, match="slack_team_channel"):
        build_router(ConnectorConfig(enabled={"slack"}), "r")


def _chase_engine(rig):
    plan = {"steps": [{"id": "chase", "description": "Chase", "status": "doing"},
                      {"id": "wait", "description": "Wait", "status": "todo"},
                      {"id": "report", "description": "Report", "status": "todo"}]}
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
    return Engine(rig.ledger, rig.world, gw, ex, rig.clock, rig.outbox, Gate(), T0.date(), late_mode="planner")


def _failed_send(tmp_path, response_lost: bool):
    rig = Rig(tmp_path)
    ad = rig.adapters["gmail"]
    real = ad.deliver

    def deliver(kind, payload, key):
        if response_lost:
            real(kind, payload, key)  # the mail went out, the answer never came back
        raise ToolUnavailable("timeout")

    ad.deliver = deliver
    engine = _chase_engine(rig)
    job = engine.start_job("Chase the late submittal")
    aid = engine.wake(job, "start").awaiting[0]
    assert engine.approve(aid).status == "failed"
    return rig, engine, aid


def _wake_later(rig, engine, job):
    from datetime import timedelta

    rig.clock.advance_to(rig.clock.now() + timedelta(hours=2))
    engine.wake(job, "timer")


def _status(engine, aid):
    job = next(iter({e.job_id for e in engine.ledger.events()}))
    return next(i.status for i in engine.state(job).intents.values() if i.approval_id == aid)


def test_reject_of_a_failed_send_the_service_holds_is_refused(tmp_path):
    _rig, engine, aid = _failed_send(tmp_path, response_lost=True)
    with pytest.raises(ValueError, match="already delivered"):
        engine.reject(aid, "no")


def test_cancel_while_the_check_is_down_is_never_resent_and_closes_as_rejected(tmp_path):
    rig, engine, aid = _failed_send(tmp_path, response_lost=False)
    ad = rig.adapters["gmail"]
    ad.fail_lookup = ToolUnavailable("down")
    msg = engine.reject(aid, "cancel this")
    assert "will not be resent" in msg and "closed once the check succeeds" in msg
    job = next(iter({e.job_id for e in engine.ledger.events()}))
    ad.deliver = lambda kind, payload, key: pytest.fail("a cancelled send was redelivered")
    _wake_later(rig, engine, job)  # lookup still down: left alone, retried next wake
    assert _status(engine, aid) == "failed"
    ad.fail_lookup = None
    _wake_later(rig, engine, job)
    assert _status(engine, aid) == "rejected" and not ad.delivered
    assert any(e.payload.get("by") == "human" for e in engine.ledger.events(job)
               if e.kind is EventKind.approval_denied)


def test_cancel_that_came_too_late_is_confirmed_once(tmp_path):
    rig, engine, aid = _failed_send(tmp_path, response_lost=True)
    ad = rig.adapters["gmail"]
    ad.fail_lookup = ToolUnavailable("down")
    assert "will not be resent" in engine.reject(aid, "cancel this")
    ad.fail_lookup = None
    job = next(iter({e.job_id for e in engine.ledger.events()}))
    _wake_later(rig, engine, job)
    assert _status(engine, aid) == "confirmed" and len(ad.delivered) == 1
    notes = [e.payload for e in engine.ledger.events(job) if e.kind is EventKind.engine_note]
    assert sum("cancel_too_late" in n for n in notes) == 1


def test_reject_of_a_failed_send_the_service_never_saw_is_allowed(tmp_path):
    _rig, engine, aid = _failed_send(tmp_path, response_lost=False)
    engine.reject(aid, "no")


def test_resubmitting_a_cancel_pending_send_is_blocked_then_closes_rejected(tmp_path):
    rig, engine, aid = _failed_send(tmp_path, response_lost=False)
    ad = rig.adapters["gmail"]
    ad.fail_lookup = ToolUnavailable("down")
    engine.reject(aid, "cancel this")
    job = next(iter({e.job_id for e in engine.ledger.events()}))
    record = next(i for i in engine.state(job).intents.values() if i.approval_id == aid)
    ad.deliver = lambda kind, payload, key: pytest.fail("a cancelled send was redelivered")
    n = len(engine.ledger.events(job))
    out = rig.outbox.submit(job, record.action, Gate().check(
        record.action, engine.state(job), rig.world), T0)  # a later wake re-decides the step
    assert out.status == "blocked" and len(engine.ledger.events(job)) == n
    assert rig.outbox.execute_approved(job, record.key, T0).status == "failed"  # passive
    ad.fail_lookup = None
    _wake_later(rig, engine, job)
    assert _status(engine, aid) == "rejected" and not ad.delivered


def test_team_falls_back_to_gmail_when_slack_disabled():
    cfg = ConnectorConfig(enabled={"gmail"}, parties=CONFIG.parties)
    assert ChannelRouter(cfg, {}, "x").route("team", ["P-PM"]) == "gmail"

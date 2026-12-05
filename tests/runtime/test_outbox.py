from datetime import datetime
from pathlib import Path

import pytest

from keystone_agent.harness.clock import VirtualClock
from keystone_agent.harness.faults import FaultInjector, FaultRule, SimulatedCrash
from keystone_agent.runtime.decisions import Action, EvidenceRef
from keystone_agent.runtime.gate import Gate, GateResult, idempotency_key
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.runtime.outbox import Outbox
from keystone_agent.runtime.state import fold
from keystone_agent.world.seed import load_seed
from keystone_agent.world.service import WorldService
from keystone_agent.world.store import WorldStore

SEED = Path(__file__).resolve().parents[2] / "data" / "alpha" / "base.json"
T0 = datetime(2027, 1, 11, 9, 0)
JOB = "J1"
SUB = "S-262300-01"


@pytest.fixture
def env(tmp_path):
    store = WorldStore(tmp_path / "world.db")
    load_seed(store, SEED, T0)
    return tmp_path, store


def make(env, faults=None, hook=None):
    tmp_path, store = env
    world = WorldService(store, VirtualClock(T0), faults)
    ledger = Ledger(tmp_path / "ledger.db")
    kwargs = {"crash_hook": hook} if hook else {}
    return Outbox(ledger, world, **kwargs), ledger, world


def act(type_="send_email", step="s1", target=None, args=None):
    defaults = {
        "send_email": ({"party_id": "V-VOLTA"}, {"subject": "S", "body": "B", "about": ["S-262300-01"]}),
        "update_record": ({"entity": "submittal", "id": SUB}, {"patch": {"status": "x"}}),
        "note": ({}, {"text": "hello"}),
        "read": ({"entity": "submittal", "id": SUB}, {}),
    }
    t, a = defaults[type_]
    return Action(
        type=type_, step_id=step, target=target or t, args=args or a,
        evidence=[EvidenceRef(kind="record", id=SUB)], confidence=0.9, rationale="r",
    )


def gate(action, world, state=None):
    from keystone_agent.runtime.state import JobState

    return Gate().check(action, state or JobState(job_id=JOB), world)


def key_of(action):
    args = action.args
    return idempotency_key(JOB, action.step_id, action.type, action.target, args)


def kinds(ledger):
    return [e.kind for e in ledger.events(JOB)]


def crash_at(point):
    def hook(p):
        if p == point:
            raise SimulatedCrash(p)

    return hook


def test_blocked_gate_appends_nothing(env):
    ob, ledger, _world = make(env)
    a = act()
    out = ob.submit(JOB, a, GateResult(allowed=False, needs_approval=False, reason="x", tier=2), T0)
    assert out.status == "blocked" and ledger.events(JOB) == []


def test_tier2_waits_for_approval(env):
    ob, ledger, world = make(env)
    a = act()
    out = ob.submit(JOB, a, gate(a, world), T0)
    key = key_of(a)
    assert out.status == "awaiting_approval" and out.key == key
    assert out.approval_id == "AP-" + key[:10]
    assert kinds(ledger) == [EventKind.intent, EventKind.approval_requested]
    assert world.store.query("message") == []
    # resubmitting while waiting appends nothing
    again = ob.submit(JOB, a, gate(a, world), T0)
    assert again.status == "awaiting_approval" and again.approval_id == out.approval_id
    assert len(ledger.events(JOB)) == 2


def test_execute_approved_sends_once(env):
    ob, ledger, world = make(env)
    a = act()
    out = ob.submit(JOB, a, gate(a, world), T0)
    ledger.append(JOB, EventKind.approval_granted, {"approval_id": out.approval_id, "by": "pm"}, T0)
    done = ob.execute_approved(JOB, out.key, T0)
    assert done.status == "executed"
    assert fold(ledger.events(JOB)).intents[out.key].status == "confirmed"
    assert len(world.store.query("message")) == 1
    assert ob.execute_approved(JOB, out.key, T0).status == "duplicate"
    assert len(world.store.query("message")) == 1


def test_execute_approved_requires_approval_and_maps_status(env):
    ob, ledger, world = make(env)
    a = act()
    out = ob.submit(JOB, a, gate(a, world), T0)
    waiting = ob.execute_approved(JOB, out.key, T0)
    assert waiting.status == "awaiting_approval" and world.store.query("message") == []
    ledger.append(JOB, EventKind.approval_denied, {"approval_id": out.approval_id, "note": "no"}, T0)
    assert ob.execute_approved(JOB, out.key, T0).status == "blocked"
    assert ob.submit(JOB, a, gate(a, world), T0).status == "blocked"
    assert world.store.query("message") == []


def test_tier1_update_executes_immediately(env):
    ob, ledger, world = make(env)
    a = act("update_record")
    out = ob.submit(JOB, a, gate(a, world), T0)
    assert out.status == "executed"
    assert kinds(ledger) == [EventKind.intent, EventKind.effect_executed, EventKind.effect_confirmed]
    assert world.records_get("submittal", SUB)["status"] == "x"


def test_note_and_read(env):
    ob, ledger, world = make(env)
    n = act("note")
    assert ob.submit(JOB, n, gate(n, world), T0).status == "executed"
    r = act("read")
    assert ob.submit(JOB, r, gate(r, world), T0).status == "executed"
    ev = [e for e in ledger.events(JOB) if e.kind is EventKind.effect_executed]
    assert ev[0].payload["result"] == {}
    assert ev[1].payload["result"]["data"]["id"] == SUB


def test_resubmit_same_key_is_duplicate(env):
    ob, ledger, world = make(env)
    a = act("update_record")
    assert ob.submit(JOB, a, gate(a, world), T0).status == "executed"
    n = len(ledger.events(JOB))
    assert ob.submit(JOB, a, gate(a, world), T0).status == "duplicate"
    assert len(ledger.events(JOB)) == n
    assert len(world.records_get("submittal", SUB)["history"]) == 1


def test_reworded_body_collapses_to_duplicate(env):
    ob, ledger, world = make(env)
    a = act()
    out = ob.submit(JOB, a, gate(a, world), T0)
    ledger.append(JOB, EventKind.approval_granted, {"approval_id": out.approval_id, "by": "pm"}, T0)
    ob.execute_approved(JOB, out.key, T0)
    b = act(args={"subject": "S", "body": "different words", "about": ["S-262300-01"]})
    assert ob.submit(JOB, b, gate(b, world), T0).status == "duplicate"
    assert len(world.store.query("message")) == 1


def test_tool_unavailable_fails_then_retry_succeeds(env):
    faults = FaultInjector([FaultRule("records_update", T0, None, 1)])
    ob, ledger, world = make(env, faults)
    a = act("update_record")
    out = ob.submit(JOB, a, gate(a, world), T0)
    assert out.status == "failed"
    assert ledger.events(JOB)[-1].payload == {"key": out.key, "error": "tool_unavailable"}
    assert fold(ledger.events(JOB)).intents[out.key].status == "failed"
    retry = ob.submit(JOB, a, gate(a, world), T0)
    assert retry.status == "executed"
    assert kinds(ledger).count(EventKind.intent) == 1
    assert fold(ledger.events(JOB)).intents[out.key].status == "confirmed"


def test_world_errors_become_failed_with_class_name(env):
    ob, ledger, world = make(env)
    a = act("update_record", args={"patch": {"id": "hack"}})
    out = ob.submit(JOB, a, gate(a, world), T0)
    assert out.status == "failed"
    assert ledger.events(JOB)[-1].payload["error"] == "ValueError"


def test_approved_unknown_action_type_fails_instead_of_faking_success(env):
    ob, ledger, world = make(env)
    a = Action(
        type="book_crane", step_id="p1", target={"party_id": "V-VOLTA"}, args={},
        evidence=[EvidenceRef(kind="record", id=SUB)], confidence=0.9, rationale="r",
    )
    out = ob.submit(JOB, a, gate(a, world), T0)
    assert out.status == "awaiting_approval"  # unknown types are Tier 2
    ledger.append(JOB, EventKind.approval_granted, {"approval_id": out.approval_id, "by": "pm"}, T0)

    done = ob.execute_approved(JOB, out.key, T0)

    # nothing in the world can carry it out, so it must not be logged as executed
    assert done.status == "failed" and done.error == "ValueError"
    assert fold(ledger.events(JOB)).intents[out.key].status == "failed"
    assert EventKind.effect_confirmed not in kinds(ledger)


def test_reconcile_after_crash_after_execute_confirms_without_resend(env):
    ob, ledger, world = make(env, hook=crash_at("after_execute:send_email"))
    a = act()
    out = ob.submit(JOB, a, gate(a, world), T0)
    ledger.append(JOB, EventKind.approval_granted, {"approval_id": out.approval_id, "by": "pm"}, T0)
    with pytest.raises(SimulatedCrash):
        ob.execute_approved(JOB, out.key, T0)
    assert len(world.store.query("message")) == 1

    ob2, ledger2, world2 = make(env)  # fresh process, same files
    assert fold(ledger2.events(JOB)).intents[out.key].status == "approved"
    assert ob2.reconcile(JOB, T0) == [out.key]
    assert fold(ledger2.events(JOB)).intents[out.key].status == "confirmed"
    assert ledger2.events(JOB)[-1].kind is EventKind.reconcile
    assert ledger2.events(JOB)[-1].payload == {"confirmed": [out.key]}
    assert ob2.reconcile(JOB, T0) == []
    assert ob2.submit(JOB, a, gate(a, world2), T0).status == "duplicate"
    assert len(world2.store.query("message")) == 1


def test_reconcile_after_crash_after_intent_resends_once(env):
    ob, ledger, world = make(env, hook=crash_at("after_intent:update_record"))
    a = act("update_record")
    with pytest.raises(SimulatedCrash):
        ob.submit(JOB, a, gate(a, world), T0)
    assert kinds(ledger) == [EventKind.intent]

    ob2, ledger2, world2 = make(env)
    assert ob2.reconcile(JOB, T0) == []  # nothing happened in the world yet
    assert ob2.submit(JOB, a, gate(a, world2), T0).status == "executed"
    assert kinds(ledger2).count(EventKind.intent) == 1
    assert len(world2.records_get("submittal", SUB)["history"]) == 1


def test_crash_after_intent_for_email_resends_exactly_once(env):
    ob, _ledger, world = make(env, hook=crash_at("after_intent:send_email"))
    a = act()
    with pytest.raises(SimulatedCrash):
        ob.submit(JOB, a, gate(a, world), T0)
    ob2, ledger2, world2 = make(env)
    out = ob2.submit(JOB, a, gate(a, world2), T0)
    assert out.status == "awaiting_approval"
    ledger2.append(JOB, EventKind.approval_granted, {"approval_id": out.approval_id, "by": "pm"}, T0)
    ob2.execute_approved(JOB, out.key, T0)
    assert len(world2.store.query("message")) == 1


def test_reconcile_confirms_failed_intent_whose_effect_exists(env):
    ob, ledger, world = make(env, hook=crash_at("after_execute:update_record"))
    a = act("update_record")
    with pytest.raises(SimulatedCrash):
        ob.submit(JOB, a, gate(a, world), T0)
    key = key_of(a)
    ledger.append(JOB, EventKind.effect_failed, {"key": key, "error": "tool_unavailable"}, T0)
    ob2, ledger2, _ = make(env)
    assert ob2.reconcile(JOB, T0) == [key]
    assert fold(ledger2.events(JOB)).intents[key].status == "confirmed"


def test_reconcile_after_executed_only_appends_confirmed(env):
    ob, _ledger, world = make(env)
    a = act("update_record")
    key = key_of(a)
    ob.submit(JOB, a, gate(a, world), T0)
    # simulate crash between effect_executed and effect_confirmed by dropping the confirm
    ob2, ledger2, _ = make(env)
    ledger2._conn.execute("DELETE FROM ledger_events WHERE kind = 'effect_confirmed'")
    assert fold(ledger2.events(JOB)).intents[key].status == "executed"
    assert ob2.reconcile(JOB, T0) == [key]
    assert kinds(ledger2).count(EventKind.effect_executed) == 1
    assert fold(ledger2.events(JOB)).intents[key].status == "confirmed"


def test_reconcile_leaves_waiting_and_note_intents(env):
    ob, ledger, world = make(env, hook=crash_at("after_intent:note"))
    e = act()
    ob.submit(JOB, e, gate(e, world), T0)
    n = act("note")
    with pytest.raises(SimulatedCrash):
        ob.submit(JOB, n, gate(n, world), T0)
    n_events = len(ledger.events(JOB))
    ob2, ledger2, world2 = make(env)
    assert ob2.reconcile(JOB, T0) == []
    assert len(ledger2.events(JOB)) == n_events  # no empty reconcile event
    assert ob2.submit(JOB, n, gate(n, world2), T0).status == "executed"


def test_resubmit_after_approval_sends_recorded_action(env):
    ob, ledger, world = make(env)
    a = act(args={"subject": "S", "body": "APPROVED BODY", "about": ["S-262300-01"]})
    out = ob.submit(JOB, a, gate(a, world), T0)
    ledger.append(JOB, EventKind.approval_granted, {"approval_id": out.approval_id, "by": "pm"}, T0)
    b = act(args={"subject": "S", "body": "UNAPPROVED DIFFERENT BODY", "about": ["S-262300-01"]})
    assert key_of(b) == out.key
    assert ob.submit(JOB, b, gate(b, world), T0).status == "executed"
    msgs = world.store.query("message")
    assert [m["body"] for m in msgs] == ["APPROVED BODY"]
    intent = next(e for e in ledger.events(JOB) if e.kind is EventKind.intent)
    assert intent.payload["action"]["args"]["body"] == "APPROVED BODY"


def test_submit_after_crash_after_execute_without_reconcile_no_resend(env):
    ob, ledger, world = make(env, hook=crash_at("after_execute:send_email"))
    a = act()
    out = ob.submit(JOB, a, gate(a, world), T0)
    ledger.append(JOB, EventKind.approval_granted, {"approval_id": out.approval_id, "by": "pm"}, T0)
    with pytest.raises(SimulatedCrash):
        ob.execute_approved(JOB, out.key, T0)
    ob2, ledger2, world2 = make(env)
    assert ob2.submit(JOB, a, gate(a, world2), T0).status == "executed"
    assert len(world2.store.query("message")) == 1
    assert fold(ledger2.events(JOB)).intents[out.key].status == "confirmed"


def test_intent_payload_records_tier(env):
    ob, ledger, world = make(env)
    a = act("note")
    ob.submit(JOB, a, gate(a, world), T0)
    intent = next(e for e in ledger.events(JOB) if e.kind is EventKind.intent)
    assert intent.payload["tier"] == 1


def test_intent_payload_records_tier2_for_email(env):
    ob, ledger, world = make(env)
    a = act("send_email")
    ob.submit(JOB, a, gate(a, world), T0)
    intent = next(e for e in ledger.events(JOB) if e.kind is EventKind.intent)
    assert intent.payload["tier"] == 2


def test_recorded_tier2_meeting_stays_gated_after_role_change(env):
    _, store = env
    a = Action(
        type="schedule_meeting", step_id="m1", args={"attendees": ["P-PM", "V-VOLTA"]},
        evidence=[EvidenceRef(kind="record", id=SUB)], confidence=0.9, rationale="r",
    )
    ob, ledger, world = make(env, hook=crash_at("after_intent:schedule_meeting"))
    with pytest.raises(SimulatedCrash):
        ob.submit(JOB, a, gate(a, world), T0)
    assert kinds(ledger) == [EventKind.intent]
    store.append(
        "entity_patch", {"entity": "party", "id": "V-VOLTA", "patch": {"role": "owner"}}, T0
    )
    ob2, ledger2, world2 = make(env)
    out = ob2.submit(JOB, a, gate(a, world2), T0)
    assert out.status == "awaiting_approval"
    assert kinds(ledger2) == [EventKind.intent, EventKind.approval_requested]

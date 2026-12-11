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
        type="schedule_meeting", step_id="m1", args={
            "attendees": ["P-PM", "V-VOLTA"], "start": "2027-01-14T09:00:00",
            "end": "2027-01-14T10:00:00"},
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


def _new_action(type_):
    ev = [EvidenceRef(kind="record", id=SUB)]
    cases = {
        "issue_po": ({"party_id": "V-VOLTA", "package": "SWGR-2A"},
                     {"subject": "PO", "body": "B", "about": ["SWGR-2A"]}),
        "update_schedule": ({"activity_id": "A100"},
                            {"duration_days": 33, "baseline_duration_days": 30, "reason": "slip"}),
        "post_team_update": ({"party_id": "P-PM"}, {"text": "FAT slipped", "about": ["SWGR-2A"]}),
        "schedule_meeting": ({}, {"title": "T", "start": "2027-01-14T09:00:00",
                                  "end": "2027-01-14T10:00:00", "attendees": ["P-PM", "KEYSTONE"],
                                  "about": [], "agenda": "A"}),
        "file_document": ({"message_id": "M-0001"}, {"kind": "ack", "package": None}),
    }
    target, args = cases[type_]
    step = {"issue_po": "order-1", "update_schedule": "apply-1"}.get(type_, "s1")
    return Action(type=type_, step_id=step, target=target, args=args, evidence=ev,
                  confidence=0.9, rationale="r")


def _world_snapshot(store):
    return {e: store.query(e) for e in ("message", "po", "meeting", "doc", "activity")}


@pytest.mark.parametrize(
    "type_", ["issue_po", "update_schedule", "post_team_update", "schedule_meeting", "file_document"]
)
def test_reconcile_confirms_each_new_type(env, type_):
    _, store = env
    ob, ledger, world = make(env)
    if type_ == "file_document":
        world.mail_send("V-VOLTA", "S", "B", None, "seed")
        store.append(
            "entity_patch", {"entity": "message", "id": "M-0001",
                             "patch": {"from_party": "V-VOLTA", "to_party": "KEYSTONE"}}, T0)
    a = _new_action(type_)
    out = ob.submit(JOB, a, gate(a, world), T0)
    if out.status == "awaiting_approval":
        ledger.append(JOB, EventKind.approval_granted, {"approval_id": out.approval_id, "by": "pm"}, T0)
        out = ob.execute_approved(JOB, out.key, T0)
    assert out.status == "executed"
    before = _world_snapshot(store)
    # simulate a crash: the world did it, the ledger lost the effect events
    events = ledger.events(JOB)
    keep = [e for e in events if e.kind not in (EventKind.effect_executed, EventKind.effect_confirmed)]
    ledger2 = Ledger(env[0] / f"ledger-{type_}.db")
    for e in keep:
        ledger2.append(JOB, e.kind, e.payload, e.sim_time)
    ob2 = Outbox(ledger2, WorldService(store, VirtualClock(T0)))
    assert fold(ledger2.events(JOB)).intents[out.key].status != "confirmed"
    assert ob2.reconcile(JOB, T0) == [out.key]
    assert fold(ledger2.events(JOB)).intents[out.key].status == "confirmed"
    assert _world_snapshot(store) == before


def test_recorded_tier1_meeting_regated_when_attendee_becomes_external(env):
    _, store = env
    a = _new_action("schedule_meeting")  # P-PM (owner) + KEYSTONE (agent): internal, Tier 1
    ob, ledger, world = make(env, hook=crash_at("after_intent:schedule_meeting"))
    with pytest.raises(SimulatedCrash):
        ob.submit(JOB, a, gate(a, world), T0)
    intent = next(e for e in ledger.events(JOB) if e.kind is EventKind.intent)
    assert intent.payload["tier"] == 1
    store.append("entity_patch", {"entity": "party", "id": "P-PM", "patch": {"role": "vendor"}}, T0)
    ob2, ledger2, world2 = make(env)
    out = ob2.submit(JOB, a, gate(a, world2), T0)
    assert out.status == "awaiting_approval"
    assert store.query("meeting") == []
    assert kinds(ledger2)[-1] is EventKind.approval_requested


def test_idempotency_key_special_cases_for_new_types():
    k = idempotency_key
    tm = {"about": ["B", "A"], "text": "x" * 200 + "tail"}
    assert k("J", "s", "post_team_update", {}, tm) == k(
        "J", "s", "post_team_update", {}, {"about": ["A", "B"], "text": "x" * 200 + "other"}
    )
    mt = {"title": "T", "start": "s", "attendees": ["b", "a"], "about": [], "agenda": "1"}
    assert k("J", "s", "schedule_meeting", {}, mt) == k(
        "J", "s", "schedule_meeting", {}, {**mt, "attendees": ["a", "b"], "agenda": "2"}
    )
    assert k("J", "s", "issue_po", {}, {"a": 1}) != k("J", "s", "issue_po", {}, {"a": 2})


def test_failed_tier1_meeting_regated_when_attendee_becomes_external(env):
    _, store = env
    a = _new_action("schedule_meeting")
    ob, ledger, world = make(env, faults=FaultInjector([FaultRule("meeting_create", T0, None, 1)]))
    assert ob.submit(JOB, a, gate(a, world), T0).status == "failed"
    store.append("entity_patch", {"entity": "party", "id": "P-PM", "patch": {"role": "vendor"}}, T0)
    out = ob.submit(JOB, a, gate(a, world), T0)
    assert out.status == "awaiting_approval" and store.query("meeting") == []
    requested = ledger.events(JOB)[-1]
    assert requested.kind is EventKind.approval_requested and "fresh" in requested.payload


def test_half_done_po_resumes_not_voided_after_vendor_reply(env):
    _, store = env
    ob, ledger, world = make(env)
    a = _new_action("issue_po")
    out = ob.submit(JOB, a, gate(a, world), T0)
    assert out.status == "awaiting_approval"
    ledger.append(JOB, EventKind.approval_granted, {"approval_id": out.approval_id, "by": "pm"}, T0)
    # the PO email landed, the PO record did not; then the vendor replied
    for mid, frm, to, key in (("M-0001", "KEYSTONE", "V-VOLTA", out.key),
                              ("M-0002", "V-VOLTA", "KEYSTONE", None)):
        msg = {"id": mid, "channel": "email", "thread_id": "T-1", "from_party": frm, "to_party": to,
               "sent_at": T0.isoformat(), "subject": "PO", "body": "x", "idempotency_key": key,
               "about": [], "language": "en"}
        store.append("message_delivered", {"message": msg}, T0)
    done = ob.execute_approved(JOB, out.key, T0)
    assert done.status == "executed"
    assert len(store.query("po", idempotency_key=out.key)) == 1
    assert len(store.query("message", idempotency_key=out.key)) == 1
    assert EventKind.effect_failed not in kinds(ledger)


def _drop_effect(store, key):
    store._conn.execute("DELETE FROM effects WHERE key = ?", (key,))


@pytest.mark.parametrize(
    "type_", ["issue_po", "update_schedule", "post_team_update", "schedule_meeting", "file_document"]
)
def test_reconcile_confirms_torn_world_without_effect_record(env, type_):
    _, store = env
    ob, ledger, world = make(env)
    if type_ == "file_document":
        world.mail_send("V-VOLTA", "S", "B", None, "seed")
        store.append("entity_patch", {"entity": "message", "id": "M-0001",
                                      "patch": {"from_party": "V-VOLTA", "to_party": "KEYSTONE"}}, T0)
    a = _new_action(type_)
    out = ob.submit(JOB, a, gate(a, world), T0)
    if out.status == "awaiting_approval":
        ledger.append(JOB, EventKind.approval_granted, {"approval_id": out.approval_id, "by": "pm"}, T0)
        out = ob.execute_approved(JOB, out.key, T0)
    assert out.status == "executed"
    _drop_effect(store, out.key)
    ledger2 = Ledger(env[0] / f"ledger2-{type_}.db")
    for e in ledger.events(JOB):
        if e.kind not in (EventKind.effect_executed, EventKind.effect_confirmed):
            ledger2.append(JOB, e.kind, e.payload, e.sim_time)
    ob2 = Outbox(ledger2, WorldService(store, VirtualClock(T0)))
    assert ob2.reconcile(JOB, T0) == [out.key]


def test_reconcile_does_not_confirm_message_only_po(env):
    _, store = env
    ob, ledger, world = make(env)
    a = _new_action("issue_po")
    out = ob.submit(JOB, a, gate(a, world), T0)
    ledger.append(JOB, EventKind.approval_granted, {"approval_id": out.approval_id, "by": "pm"}, T0)
    ob.execute_approved(JOB, out.key, T0)
    _drop_effect(store, out.key)
    store._conn.execute("DELETE FROM entities WHERE entity = 'po' AND json_extract(data, '$.idempotency_key') = ?", (out.key,))
    ledger2 = Ledger(env[0] / "ledger2-po.db")
    for e in ledger.events(JOB):
        if e.kind not in (EventKind.effect_executed, EventKind.effect_confirmed):
            ledger2.append(JOB, e.kind, e.payload, e.sim_time)
    assert Outbox(ledger2, WorldService(store, VirtualClock(T0))).reconcile(JOB, T0) == []


def test_update_schedule_missing_activity_fails_and_missing_baseline_kept(env):
    _, store = env
    ob, _, world = make(env)
    bad = _new_action("update_schedule").model_copy(update={"target": {"activity_id": "NOPE"}})
    assert gate(bad, world).reason == "missing_target"  # the gate now stops it first
    forced = gate(bad, world).model_copy(update={"allowed": True, "reason": "ok"})
    assert ob.submit(JOB, bad, forced, T0).error == "KeyError"  # the executor still refuses
    good = _new_action("update_schedule")
    good = good.model_copy(update={"step_id": "apply-2", "args": {"duration_days": 35}})
    assert ob.submit(JOB, good, gate(good, world), T0).status == "executed"
    act_ = store.get("activity", "A100")
    assert act_["duration_days"] == 35 and act_["baseline_duration_days"] is None


def test_meeting_aware_times_stored_naive_utc(env):
    a = Action(
        type="schedule_meeting", step_id="m1", args={
            "attendees": ["P-PM", "KEYSTONE"], "title": "T",
            "start": "2027-01-14T14:30:00+05:30", "end": "2027-01-14T10:00:00Z"},
        evidence=[EvidenceRef(kind="record", id=SUB)], confidence=0.9, rationale="r",
    )
    ob, _, world = make(env)
    ob.submit(JOB, a, gate(a, world), T0)
    (m,) = world.store.query("meeting")
    assert (m["start"], m["end"]) == ("2027-01-14T09:00:00", "2027-01-14T10:00:00")


def test_meeting_key_same_instant_in_any_offset():
    k = idempotency_key
    base = {"title": "T", "attendees": ["a"], "about": []}
    z = {**base, "start": "2027-01-12T10:00:00Z"}
    ist = {**base, "start": "2027-01-12T15:30:00+05:30"}
    assert k("J", "s", "schedule_meeting", {}, z) == k("J", "s", "schedule_meeting", {}, ist)
    bad1, bad2 = ({**base, "start": x} for x in ("soon", "later"))
    assert k("J", "s", "schedule_meeting", {}, bad1) != k("J", "s", "schedule_meeting", {}, bad2)


def test_idempotency_key_tolerates_null_or_non_str_list_fields():
    k = idempotency_key
    for args in ({"about": None, "subject": "s"}, {"about": ["S-1", 3, None], "subject": "s"}):
        k("J", "s", "send_email", {}, args)
        k("J", "s", "post_team_update", {}, args)
        k("J", "s", "schedule_meeting", {}, {**args, "attendees": None})
    assert k("J", "s", "send_email", {}, {"about": ["B", "A"], "subject": "s"}) == k(
        "J", "s", "send_email", {}, {"about": ["A", "B"], "subject": "s"}
    )

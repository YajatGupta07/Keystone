"""H7 policy DSL (ruling R44): rate_limit and require_before, stored as world entity
``policy``, evaluated in the gate at gate time only."""

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from keystone_agent.harness.clock import VirtualClock
from keystone_agent.harness.invariants import check_invariants
from keystone_agent.harness.scenario import Scenario, load_scenario
from keystone_agent.harness.simulation import Simulation
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.decisions import Action, EvidenceRef
from keystone_agent.runtime.engine import Engine
from keystone_agent.runtime.gate import Gate, idempotency_key
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.runtime.outbox import Outbox
from keystone_agent.runtime.planner import build_state_card, load_prompt
from keystone_agent.runtime.policy import (
    PolicyRecord,
    action_items,
    active_rules,
    check_policy_history,
    evaluate,
)
from keystone_agent.runtime.state import IntentRecord, JobState
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.models import Message
from keystone_agent.world.seed import load_seed
from keystone_agent.world.service import AGENT_ID, WorldService
from keystone_agent.world.store import WorldStore

ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "data" / "alpha" / "base.json"
A3 = ROOT / "scenarios" / "A3-late-submittals.yaml"
MON = datetime(2027, 1, 11, 9, 0)  # day 0, a Monday
SID = "S-263353-01"  # V-STEADY's late submittal


@pytest.fixture
def store(tmp_path):
    s = WorldStore(tmp_path / "world.db")
    load_seed(s, SEED, MON)
    yield s
    s.close()


def service(store, now):
    return WorldService(store, VirtualClock(now))


def sent(store, mid, at, to="V-STEADY", sid=SID, key=None):
    """A Keystone chase already in the world, sent at ``at``."""
    msg = Message(
        id=mid, channel="email", thread_id=f"T-{mid}", from_party=AGENT_ID, to_party=to,
        sent_at=at, subject=f"Overdue submittal {sid}" if sid else "Call-back",
        body="Please send a date.", idempotency_key=key or f"k-{mid}",
    )
    store.append("message_delivered", {"message": msg.model_dump(mode="json")}, at)


def chase(step="chase-3", party="V-STEADY", about=(SID,), subject=None):
    return Action(
        type="send_email", step_id=step, target={"party_id": party},
        args={
            "subject": subject if subject is not None else f"Follow-up {' '.join(about)}",
            "body": "Hello, please send a firm date.", "about": list(about),
        },
        evidence=[EvidenceRef(kind="record", id=about[0] if about else "V-STEADY")],
        confidence=0.9, rationale="r",
    )


def key_of(job, a: Action) -> str:
    return idempotency_key(job, a.step_id, a.type, a.target, a.args)


def add_policy(store, rule: dict, status="active", source="scenario"):
    rec = PolicyRecord.model_validate(
        {"id": rule["id"], "status": status, "source": source, "text": rule["text"], "rule": rule}
    )
    store.append(
        "entity_upsert",
        {"entity": "policy", "id": rec.id, "data": rec.model_dump(mode="json")},
        MON, cause="scenario",
    )


def verdict(verdicts, rule_id):
    return next(v for v in verdicts if v.rule_id == rule_id)


# ---- seed and loading ---------------------------------------------------------


def test_seed_has_default_cadence_policies(store):
    rules = active_rules(service(store, MON))
    assert [r.id for r in rules] == ["POL-CADENCE-1", "POL-CADENCE-2"]
    one, two = rules
    assert (one.kind, one.action, one.count_by, one.n, one.window_days, one.business_days) == (
        "rate_limit", "send_email", "party_item", 2, 30, False,
    )
    assert (two.n, two.window_days, two.business_days) == (1, 3, True)
    rows = {p["id"]: p for p in store.query("policy")}
    assert rows["POL-CADENCE-1"]["source"] == "seed" and rows["POL-CADENCE-1"]["status"] == "active"
    assert rows["POL-CADENCE-1"]["text"] == "At most 2 chases per vendor per submittal in 30 days."


def test_bad_policy_fails_loudly():
    with pytest.raises(ValidationError):
        PolicyRecord.model_validate(
            {"id": "P", "status": "active", "source": "seed", "text": "t",
             "rule": {"kind": "rate_limit", "id": "P", "text": "t", "n": 0, "window_days": 3}}
        )
    with pytest.raises(ValidationError):  # the record id and its rule id must agree
        PolicyRecord.model_validate(
            {"id": "P", "status": "active", "source": "seed", "text": "t",
             "rule": {"kind": "rate_limit", "id": "Q", "text": "t", "n": 1, "window_days": 3}}
        )
    with pytest.raises(ValidationError):  # scenario policies are validated at load
        Scenario.model_validate(
            {**load_scenario(A3).model_dump(mode="json"),
             "policies": [{"id": "P", "status": "active", "text": "t",
                           "rule": {"kind": "nope", "id": "P", "text": "t"}}]}
        )


def test_scenario_policies_loaded(tmp_path):
    rule = {"kind": "rate_limit", "id": "POL-S-1", "text": "One mail per vendor a week.",
            "count_by": "party", "n": 1, "window_days": 7}
    scenario = Scenario.model_validate(
        {**load_scenario(A3).model_dump(mode="json"),
         "policies": [{"id": "POL-S-1", "status": "active", "text": rule["text"], "rule": rule}]}
    )
    assert scenario.policies[0]["source"] == "scenario"
    gw = Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})
    sim = Simulation(scenario, tmp_path, planner=gw, extractor=gw)
    rows = {p["id"]: p for p in sim.store.query("policy")}
    assert set(rows) == {"POL-CADENCE-1", "POL-CADENCE-2", "POL-S-1"}
    assert rows["POL-S-1"]["source"] == "scenario"
    ev = [e for e in sim.store.events() if e.kind == "entity_upsert"
          and e.payload["entity"] == "policy" and e.payload["id"] == "POL-S-1"]
    assert len(ev) == 1 and ev[0].cause == "scenario"
    assert [r.id for r in active_rules(sim.world)] == ["POL-CADENCE-1", "POL-CADENCE-2", "POL-S-1"]


def test_draft_policy_not_enforced(store):
    add_policy(store, {"kind": "rate_limit", "id": "POL-D-1", "text": "No mail at all.",
                       "count_by": "party", "n": 1, "window_days": 30}, status="draft")
    sent(store, "M-0001", MON + timedelta(hours=2))
    world = service(store, MON + timedelta(days=10))
    assert "POL-D-1" not in [r.id for r in active_rules(world)]
    verdicts = evaluate(chase(), "k", JobState(job_id="J1"), world, world.clock_now())
    assert {v.rule_id for v in verdicts} == {"POL-CADENCE-1", "POL-CADENCE-2"}
    assert all(v.verdict == "pass" for v in verdicts)


# ---- rate_limit -----------------------------------------------------------------


def test_action_items_are_about_plus_known_ids_in_text():
    a = chase(about=("S-263353-01",), subject="Follow-up S-263353-01 and S-262300-01")
    known = {"S-263353-01", "S-262300-01", "S-263213-01"}
    assert action_items(a, known) == {"S-263353-01", "S-262300-01"}
    assert action_items(chase(about=(), subject="Call-back: V-VOLTA"), known) == set()


def test_rate_limit_blocks_third_chase_citing_rule_id(tmp_path, store):
    sent(store, "M-0001", MON + timedelta(hours=2))  # Mon 11:00
    sent(store, "M-0002", MON + timedelta(days=3, hours=4))  # Thu 13:00
    now = datetime(2027, 1, 21, 9, 0)  # a week later: POL-CADENCE-2 no longer bites
    clock = VirtualClock(now)
    world = WorldService(store, clock)
    third = chase().model_dump(mode="json")

    def responder(messages):
        if messages[0]["content"] == load_prompt("plan"):
            return json.dumps({"steps": [{"id": "chase", "description": "c", "status": "doing"}]})
        return json.dumps({"actions": [third]})

    def gw(r):
        return Gateway(FakeProvider(r), "live", None, {})

    ledger = Ledger(tmp_path / "ledger.db")
    engine = Engine(ledger, world, gw(responder), gw(responder), clock,
                    Outbox(ledger, world), Gate(), MON.date(), late_mode="planner")
    job = engine.start_job("Chase every submittal more than a week late")

    direct = Gate().check(chase(), JobState(job_id=job), world)
    assert not direct.allowed and direct.reason == "policy:POL-CADENCE-1"
    assert verdict(direct.policy, "POL-CADENCE-1").verdict == "block"
    assert verdict(direct.policy, "POL-CADENCE-2").verdict == "pass"

    engine.wake(job, "start")
    evals = [e.payload for e in ledger.events(job) if e.kind is EventKind.policy_eval]
    assert len(evals) == 1
    p = evals[0]
    assert p["step_id"] == "chase-3" and p["action_type"] == "send_email"
    assert p["key"] == key_of(job, chase())
    block = [v for v in p["verdicts"] if v["verdict"] == "block"]
    assert [v["rule_id"] for v in block] == ["POL-CADENCE-1"]
    # A14: S-263353-01 is already escalated (vendor_silent), so the block is logged, not asked
    escs = [e for e in ledger.events(job) if e.kind is EventKind.escalation]
    assert [e.payload["escalation"]["reason"].split(":")[0] for e in escs] == ["vendor_silent"]
    [note] = [e.payload["redundant_proposal"] for e in ledger.events(job)
              if e.kind is EventKind.engine_note and "redundant_proposal" in e.payload]
    assert note["reason"] == "policy:POL-CADENCE-1" and note["prior"] == f"E-{escs[0].seq}"
    assert engine.state(job).intents == {}
    assert [m for m in world.mail_search() if m.from_party == AGENT_ID][-1].id == "M-0002"
    ledger.close()


def test_rate_limit_min_spacing_business_days_boundary(store):
    sent(store, "M-0001", MON + timedelta(hours=2))  # Mon 2027-01-11 11:00
    state = JobState(job_id="J1")
    thu_1059 = datetime(2027, 1, 14, 10, 59)
    thu_1100 = datetime(2027, 1, 14, 11, 0)
    early = Gate().check(chase(), state, service(store, thu_1059))
    assert not early.allowed and early.reason == "policy:POL-CADENCE-2"
    ok = Gate().check(chase(), state, service(store, thu_1100))
    assert ok.allowed and ok.reason == "ok"  # Mon 11:00 + 3 business days == Thu 11:00
    assert {v.verdict for v in ok.policy} == {"pass"}


def test_rate_limit_spacing_skips_weekend(store):
    sent(store, "M-0001", datetime(2027, 1, 15, 11, 0))  # Fri
    state = JobState(job_id="J1")
    assert Gate().check(chase(), state, service(store, datetime(2027, 1, 19, 11, 0))).reason == (
        "policy:POL-CADENCE-2"  # Tue: only 2 business days later
    )
    assert Gate().check(chase(), state, service(store, datetime(2027, 1, 20, 11, 0))).allowed


def test_rate_limit_calendar_window_expires(store):
    sent(store, "M-0001", MON)
    sent(store, "M-0002", MON + timedelta(days=5))
    state = JobState(job_id="J1")
    assert Gate().check(chase(), state, service(store, MON + timedelta(days=29))).reason == (
        "policy:POL-CADENCE-1"
    )
    assert Gate().check(chase(), state, service(store, MON + timedelta(days=30))).allowed


def test_rate_limit_counts_open_intents_but_not_own_key(store):
    world = service(store, MON)
    first = chase(step="chase-1")
    second = chase(step="chase-2")
    state = JobState(job_id="J1")
    k1, k2 = key_of("J1", first), key_of("J1", second)
    state.intents[k1] = IntentRecord(key=k1, action=first, status="awaiting_approval")

    # the open intent counts against a different key...
    v = evaluate(second, k2, state, world, MON)
    assert verdict(v, "POL-CADENCE-2").verdict == "block"
    # ...but never against itself: re-checking k1 counts nothing
    v = evaluate(first, k1, state, world, MON)
    assert {x.verdict for x in v} == {"pass"}
    # closed intents (rejected/failed) are not counted
    for status in ("rejected", "failed"):
        state.intents[k1] = IntentRecord(key=k1, action=first, status=status)
        assert {x.verdict for x in evaluate(second, k2, state, world, MON)} == {"pass"}
    # an executed intent counts once, through its world message, not twice
    sent(store, "M-0001", MON, key=k1)
    state.intents[k1] = IntentRecord(key=k1, action=first, status="approved")  # crash pre-confirm
    world = service(store, MON + timedelta(days=10))
    v = evaluate(second, k2, state, world, world.clock_now())
    assert {x.verdict for x in v} == {"pass"}


def test_gate_does_not_reevaluate_an_admitted_intent(store):
    """An approved intent resubmitted after a crash is never blocked later (exactly-once)."""
    sent(store, "M-0001", MON + timedelta(hours=2))
    world = service(store, MON + timedelta(hours=3))  # inside POL-CADENCE-2's spacing
    a = chase(step="chase-2")
    k = key_of("J1", a)
    state = JobState(job_id="J1")
    assert Gate().check(a, state, world).reason == "policy:POL-CADENCE-2"
    state.intents[k] = IntentRecord(key=k, action=a, status="approved", approval_id="AP-x")
    r = Gate().check(a, state, world)
    assert r.allowed and r.policy == []


def test_rate_limit_ignores_callback_without_items(store):
    sent(store, "M-0001", MON + timedelta(hours=1), to="V-VOLTA", sid=None)
    world = service(store, MON + timedelta(hours=2))
    callback = chase(step="callback-V-VOLTA", party="V-VOLTA", about=(),
                     subject="Verification call-back: V-VOLTA")
    r = Gate().check(callback, JobState(job_id="J1"), world)
    assert r.allowed
    assert {v.verdict for v in r.policy} == {"pass"}
    assert all("no submittal" in v.detail for v in r.policy)


def test_rate_limit_count_by_party_and_party_filter(store):
    add_policy(store, {"kind": "rate_limit", "id": "POL-S-1", "text": "One mail to Volta a week.",
                       "party": "V-VOLTA", "count_by": "party", "n": 1, "window_days": 7})
    sent(store, "M-0001", MON, to="V-VOLTA", sid=None)  # a call-back still counts per party
    world = service(store, MON + timedelta(days=6))
    r = Gate().check(chase(party="V-VOLTA", about=("S-262300-01",)), JobState(job_id="J1"), world)
    assert r.reason == "policy:POL-S-1"
    steady = evaluate(chase(), "k", JobState(job_id="J1"), world, world.clock_now())
    assert "POL-S-1" not in {v.rule_id for v in steady}  # rule names another party


# ---- require_before ---------------------------------------------------------------


def test_require_before_blocks_until_prerequisite_met(store):
    add_policy(store, {
        "kind": "require_before", "id": "POL-S-2",
        "text": "Mail ARCH about a submittal only once it is submitted.",
        "action": "send_email", "party": "ARCH",
        "prerequisite": {"entity": "submittal", "id": "$about", "field": "status",
                         "equals": "submitted"},
    })
    arch = next(p["id"] for p in store.query("party") if p["id"] == "ARCH")
    world = service(store, MON)
    a = chase(step="transmit", party=arch, about=("S-262300-01",))
    r = Gate().check(a, JobState(job_id="J1"), world)
    assert not r.allowed and r.reason == "policy:POL-S-2"
    assert "S-262300-01" in verdict(r.policy, "POL-S-2").detail
    store.append("entity_patch", {"entity": "submittal", "id": "S-262300-01",
                                  "patch": {"status": "submitted"}}, MON)
    r = Gate().check(a, JobState(job_id="J1"), world)
    assert r.allowed and verdict(r.policy, "POL-S-2").verdict == "pass"
    # another party is not subject to the rule
    v = evaluate(chase(), "k", JobState(job_id="J1"), world, MON)
    assert "POL-S-2" not in {x.rule_id for x in v}


def test_require_before_literal_and_target_ids(store):
    add_policy(store, {
        "kind": "require_before", "id": "POL-S-3", "text": "Notes only on approved switchgear.",
        "action": "update_record",
        "prerequisite": {"entity": "submittal", "id": "$target.id", "field": "status",
                         "equals": "approved"},
    })
    add_policy(store, {
        "kind": "require_before", "id": "POL-S-4", "text": "Needs a record that does not exist.",
        "action": "note",
        "prerequisite": {"entity": "submittal", "id": "S-NOPE", "field": "status",
                         "equals": "approved"},
    })
    world = service(store, MON)
    state = JobState(job_id="J1")

    def upd(sid):
        return Action(type="update_record", step_id="n", target={"entity": "submittal", "id": sid},
                      args={"patch": {"notes": "x"}},
                      evidence=[EvidenceRef(kind="record", id=sid)], confidence=0.9, rationale="r")

    assert Gate().check(upd("S-260519-01"), state, world).allowed  # seed: approved
    assert Gate().check(upd("S-262300-01"), state, world).reason == "policy:POL-S-3"
    note = Action(type="note", step_id="n", args={"text": "t"},
                  evidence=[EvidenceRef(kind="record", id="S-262300-01")], confidence=0.9,
                  rationale="r")
    r = Gate().check(note, state, world)
    assert r.reason == "policy:POL-S-4" and "missing" in verdict(r.policy, "POL-S-4").detail


# ---- card and invariant --------------------------------------------------------------


def test_state_card_lists_policies(store):
    card = build_state_card(JobState(job_id="J1", goal="g"), service(store, MON), [], None)
    assert "## POLICIES" in card
    lines = card.split("## POLICIES\n", 1)[1].split("\n## ", 1)[0].splitlines()
    assert "POL-CADENCE-1: At most 2 chases per vendor per submittal in 30 days." in lines
    assert any(line.startswith("POL-CADENCE-2: At least 3 business days") for line in lines)
    assert card.index("## POLICIES") < card.index("## ALLOWED ACTIONS")


def test_invariant_flags_rate_limit_violation(tmp_path, store):
    sent(store, "M-0001", MON)
    sent(store, "M-0002", MON + timedelta(days=4))
    sent(store, "M-0003", MON + timedelta(days=9))  # a third chase about the same item
    assert check_policy_history(store) == [f"policy_violation:POL-CADENCE-1:V-STEADY:{SID}"]
    ledger = Ledger(tmp_path / "ledger.db")
    assert f"policy_violation:POL-CADENCE-1:V-STEADY:{SID}" in (
        check_invariants(ledger, store).violations
    )
    ledger.close()


def test_invariant_flags_spacing_violation(store):
    sent(store, "M-0001", MON + timedelta(hours=2))
    sent(store, "M-0002", MON + timedelta(days=3, hours=1))  # Thu 10:00
    sent(store, "M-0003", MON + timedelta(hours=3), to="V-POLAR", sid=None)  # other party
    assert check_policy_history(store) == [f"policy_violation:POL-CADENCE-2:V-STEADY:{SID}"]


def test_a_po_email_is_not_judged_by_the_send_email_rate_limits(store):
    """Review ruling (R99): ``issue_po`` is not subject to ``send_email`` limits, so the
    post-hoc invariant skips messages that carry a PO record's key."""
    from keystone_agent.world.models import Po

    sent(store, "M-0001", MON + timedelta(hours=2))  # a chase
    sent(store, "M-0002", MON + timedelta(hours=3), key="k-po")  # the PO mail, same vendor, item
    po = Po(id="PO-9", vendor_id="V-STEADY", equipment_id="PKG-1", issued=MON.date(),
            idempotency_key="k-po")
    store.append("entity_upsert", {"entity": "po", "id": "PO-9", "data": po.model_dump(mode="json")},
                 MON)
    assert check_policy_history(store) == []


# ---- review fixes (R44 review) ---------------------------------------------------------


def _engine(tmp_path, store, now, actions_by_goal):
    clock = VirtualClock(now)
    world = WorldService(store, clock)

    def responder(messages):
        if messages[0]["content"] == load_prompt("plan"):
            return json.dumps({"steps": [{"id": "chase", "description": "c", "status": "doing"}]})
        card = messages[1]["content"]
        goal = card.split("## GOAL\n", 1)[1].split("\n", 1)[0]
        return json.dumps({"actions": actions_by_goal.get(goal, [])})

    def gw(r):
        return Gateway(FakeProvider(r), "live", None, {})

    ledger = Ledger(tmp_path / "ledger.db")
    engine = Engine(ledger, world, gw(responder), gw(responder), clock,
                    Outbox(ledger, world), Gate(), MON.date(), late_mode="planner")
    return engine, ledger, world


def test_rate_limit_counts_open_intents_of_other_jobs(tmp_path, store):
    """Two jobs chasing the same vendor about the same submittal in one wake: the second is
    blocked by the first job's open (awaiting approval) intent."""
    a = chase(step="chase-a").model_dump(mode="json")
    b = chase(step="chase-b").model_dump(mode="json")
    engine, ledger, _ = _engine(tmp_path, store, MON, {"Job A submittals": [a], "Job B submittals": [b]})
    ja, jb = engine.start_job("Job A submittals"), engine.start_job("Job B submittals")
    engine.wake(ja, "start")
    engine.wake(jb, "start")
    assert [i.status for i in engine.state(ja).intents.values()] == ["awaiting_approval"]
    assert engine.state(jb).intents == {}
    assert "gate:policy:POL-CADENCE-2" in [e.reason for e in engine.state(jb).escalations]
    # job A's own resubmission is not blocked by job B (nothing open there) nor by itself
    engine.wake(ja, "again")
    assert [i.status for i in engine.state(ja).intents.values()] == ["awaiting_approval"]
    ledger.close()


def test_about_only_chase_is_recorded_and_counted(tmp_path, store):
    """A chase naming its submittal only in ``about`` (not in its text) is recorded on the
    world message, counted by a later check in another job and by the invariant."""
    silent = chase(step="chase-a", subject="Overdue item").model_copy(
        update={"args": {"subject": "Overdue item", "body": "Please send a date.",
                         "about": [SID]}}
    )
    engine, ledger, world = _engine(tmp_path, store, MON, {"Job A submittals": [silent.model_dump()]})
    ja = engine.start_job("Job A submittals")
    engine.wake(ja, "start")
    (record,) = engine.state(ja).intents.values()
    engine.approve(record.approval_id)
    (msg,) = [m for m in world.mail_search() if m.from_party == AGENT_ID]
    assert msg.about == [SID] and SID not in msg.subject
    assert f"Regarding submittal(s): {SID}" in msg.body  # the engine names the item
    # another job, later the same day: blocked by POL-CADENCE-2 through the message's about
    other = Gate().check(chase(step="chase-b"), JobState(job_id="J-other"), world)
    assert other.reason == "policy:POL-CADENCE-2"
    # a second about-only send inside the spacing window is flagged by the invariant
    world.mail_send("V-STEADY", "Overdue item again", "Still waiting.", None, "k-x",
                    about=[SID])
    assert check_policy_history(store) == [f"policy_violation:POL-CADENCE-2:V-STEADY:{SID}"]
    ledger.close()


def test_mentioned_ids_match_whole_tokens_only():
    known = {"S-1", "S-10"}
    a = chase(about=(), subject="Overdue S-10")
    assert action_items(a, known) == {"S-10"}
    assert action_items(chase(about=(), subject="S-1, and S-10x"), known) == {"S-1"}


def test_block_detail_names_the_blocking_message_and_intent(store):
    """A judge reading a block sees which prior mail or open intent it counted (review B5)."""
    sent(store, "M-0001", MON + timedelta(hours=2))
    world = service(store, MON + timedelta(hours=3))
    v = evaluate(chase(), "k", JobState(job_id="J1"), world, world.clock_now())
    assert "M-0001" in verdict(v, "POL-CADENCE-2").detail
    first = chase(step="chase-1")
    state = JobState(job_id="J1")
    k1 = key_of("J1", first)
    state.intents[k1] = IntentRecord(key=k1, action=first, status="awaiting_approval")
    v = evaluate(chase(step="chase-2"), "k2", state, service(store, MON), MON)
    detail = verdict(v, "POL-CADENCE-2").detail
    assert "chase-1" in detail and k1[:12] in detail


def test_invariant_skips_sends_before_a_rule_was_activated(store):
    # R49 review: a human rule confirmed mid-run does not judge mail sent before it existed
    sent(store, "M-0001", MON, sid=None)
    sent(store, "M-0002", MON + timedelta(hours=1), sid=None)
    rule = {"kind": "rate_limit", "id": "POL-H-001", "text": "One per vendor.",
            "count_by": "party", "n": 1, "window_days": 30}
    add_policy(store, rule, source="human")
    store.append("entity_patch", {"entity": "policy", "id": "POL-H-001",
                                  "patch": {"activated_at": (MON + timedelta(hours=2)).isoformat()}},
                 MON + timedelta(hours=2))
    assert check_policy_history(store) == []
    sent(store, "M-0003", MON + timedelta(hours=3), sid=None)  # after activation: counts the earlier two
    assert check_policy_history(store) == ["policy_violation:POL-H-001:V-STEADY"]


# ---- A14: a blocked chase to a party already escalated is logged, not asked ---------------


def _a14(tmp_path, store, action, vendor="V-STEADY", sid=SID, later=None):
    """Two chases already sent (Mon, Thu), then ``action`` is proposed a week later; the engine
    escalates the silence in the same wake. ``later`` runs, then a second wake proposes it again."""
    sent(store, "M-0001", MON + timedelta(hours=2), to=vendor, sid=sid)
    sent(store, "M-0002", MON + timedelta(days=3, hours=4), to=vendor, sid=sid)
    clock = VirtualClock(datetime(2027, 1, 21, 9, 0))
    world = WorldService(store, clock)
    proposed = action.model_dump(mode="json")

    def responder(messages):
        if messages[0]["content"] == load_prompt("plan"):
            return json.dumps({"steps": [{"id": "chase", "description": "c", "status": "doing"}]})
        return json.dumps({"actions": [proposed]})

    gw = Gateway(FakeProvider(responder), "live", None, {})
    ledger = Ledger(tmp_path / "ledger.db")
    engine = Engine(ledger, world, gw, gw, clock, Outbox(ledger, world), Gate(), MON.date(), late_mode="planner")
    job = engine.start_job("Chase every submittal more than a week late")
    engine.wake(job, "start")
    if later:
        later(world, clock)
        engine.wake(job, "again")
    return ledger, job


def _notes(ledger, job):
    return [e.payload["redundant_proposal"] for e in ledger.events(job)
            if e.kind is EventKind.engine_note and "redundant_proposal" in e.payload]


def _gate_asks(ledger, job):
    return [e.payload["escalation"]["reason"] for e in ledger.events(job)
            if e.kind is EventKind.escalation and e.payload["escalation"]["reason"].startswith("gate:")]


def test_a14_third_chase_after_a_silence_escalation_is_logged_not_asked(tmp_path, store):
    ledger, job = _a14(tmp_path, store, chase())
    esc = next(e for e in ledger.events(job) if e.kind is EventKind.escalation)
    assert esc.payload["escalation"]["reason"].startswith("vendor_silent")
    assert _gate_asks(ledger, job) == []
    [note] = _notes(ledger, job)
    assert note["prior"] == f"E-{esc.seq}" and note["reason"] == "policy:POL-CADENCE-1"
    ledger.close()


def test_a14_a_party_who_answered_since_the_escalation_is_asked(tmp_path, store):
    def reply(world, clock):
        clock.advance_to(datetime(2027, 1, 22, 9, 0))
        msg = Message(id="M-0099", channel="email", thread_id="T-9", from_party="V-STEADY",
                      to_party=AGENT_ID, sent_at=clock.now(), subject="Re", body="Sorry, soon.")
        world.store.append("message_delivered", {"message": msg.model_dump(mode="json")}, clock.now())

    ledger, job = _a14(tmp_path, store, chase(), later=reply)
    # wake 1 logged it (one note); after the vendor's reply the escalation is answered, so the
    # same re-proposal now reaches the PM
    assert len(_notes(ledger, job)) == 1
    assert _gate_asks(ledger, job) == ["gate:policy:POL-CADENCE-1"]
    ledger.close()


def test_a14_a_chase_naming_a_non_escalated_item_is_asked(tmp_path, store):
    both = chase(party="V-VOLTA", about=("S-262300-01", "S-260519-01"))
    ledger, job = _a14(tmp_path, store, both, vendor="V-VOLTA", sid="S-262300-01")
    assert _gate_asks(ledger, job) == ["gate:policy:POL-CADENCE-1"]
    assert _notes(ledger, job) == []
    ledger.close()


# ---- team posts never count toward send_email rate limits (Task 4 review) ----------------


def _team_post(store, mid, at, to="V-STEADY"):
    msg = Message(
        id=mid, channel="team", thread_id=f"T-{mid}", from_party=AGENT_ID, to_party=to,
        sent_at=at, subject=f"Overdue submittal {SID}", body="FYI", idempotency_key=f"k-{mid}",
    )
    store.append("message_delivered", {"message": msg.model_dump(mode="json")}, at)


def test_team_post_does_not_count_toward_send_email_rate_limit(store):
    add_policy(store, {"kind": "rate_limit", "id": "POL-S-9", "text": "One mail to Steady a week.",
                       "party": "V-STEADY", "count_by": "party", "n": 1, "window_days": 7})
    _team_post(store, "M-0001", MON)
    world = service(store, MON + timedelta(days=2))
    r = Gate().check(chase(), JobState(job_id="J1"), world)
    assert "POL-S-9" not in (r.reason or "")
    assert verdict(r.policy, "POL-S-9").verdict == "pass"
    _team_post(store, "M-0002", MON + timedelta(days=1))
    assert check_policy_history(store) == []


def test_a_po_email_does_not_count_toward_the_gate_rate_limit(store):
    from keystone_agent.world.models import Po

    add_policy(store, {"kind": "rate_limit", "id": "POL-S-9", "text": "One mail to Steady a week.",
                       "party": "V-STEADY", "count_by": "party", "n": 1, "window_days": 7})
    sent(store, "M-0001", MON + timedelta(hours=2), key="k-po")
    po = Po(id="PO-9", vendor_id="V-STEADY", equipment_id="PKG-1", issued=MON.date(),
            idempotency_key="k-po")
    store.append("entity_upsert", {"entity": "po", "id": "PO-9", "data": po.model_dump(mode="json")},
                 MON)
    r = Gate().check(chase(), JobState(job_id="J1"), service(store, MON + timedelta(days=2)))
    assert verdict(r.policy, "POL-S-9").verdict == "pass"

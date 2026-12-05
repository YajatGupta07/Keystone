from datetime import datetime
from pathlib import Path

import pytest

from keystone_agent.harness.clock import VirtualClock
from keystone_agent.runtime.decisions import Action, EvidenceRef
from keystone_agent.runtime.gate import TIER_BY_ACTION, Gate, Tier, idempotency_key, tier_of
from keystone_agent.runtime.state import JobState
from keystone_agent.world.seed import load_seed
from keystone_agent.world.service import WorldService
from keystone_agent.world.store import WorldStore

SEED = Path(__file__).resolve().parents[2] / "data" / "alpha" / "base.json"
T0 = datetime(2027, 1, 11, 9, 0)
EV = [EvidenceRef(kind="record", id="S-262300-01")]


@pytest.fixture
def world(tmp_path):
    store = WorldStore(tmp_path / "world.db")
    load_seed(store, SEED, T0)
    return WorldService(store, VirtualClock(T0))


def act(type_, target=None, args=None, evidence=EV, step="s1"):
    return Action(
        type=type_, step_id=step, target=target or {}, args=args or {},
        evidence=list(evidence), confidence=0.9, rationale="r",
    )


def email(party="V-VOLTA", **kw):
    return act("send_email", {"party_id": party}, {"subject": "S", "body": "B", "about": ["S-262300-01"]}, **kw)


STATE = JobState(job_id="J1")


def test_tier_table():
    assert TIER_BY_ACTION == {
        "read": 0, "update_record": 1, "note": 1, "send_email": 2, "issue_po": 2,
        "update_schedule": 1, "post_team_update": 1, "file_document": 1, "schedule_meeting": 2,
    }
    assert Tier.READ == 0 and Tier.INTERNAL == 1 and Tier.EXTERNAL == 2


def test_tier_unknown_action_is_external(world):
    r = Gate().check(act("wire_money"), STATE, world)
    assert r.tier == 2 and r.allowed and r.needs_approval and r.reason == "ok"


def test_send_to_unknown_party_blocked(world):
    r = Gate().check(email("V-NOBODY"), STATE, world)
    assert not r.allowed and r.reason == "unknown_party"
    assert not Gate().check(act("send_email", {}, {"subject": "S", "about": []}), STATE, world).allowed


def test_send_to_self_blocked(world):
    r = Gate().check(email("KEYSTONE"), STATE, world)
    assert not r.allowed and r.reason == "self_recipient"


def test_missing_record_blocked(world):
    r = Gate().check(act("update_record", {"entity": "submittal", "id": "nope"}, {"patch": {}}), STATE, world)
    assert not r.allowed and r.reason == "missing_target"
    r = Gate().check(act("read", {"entity": "submittal", "id": "nope"}), STATE, world)
    assert not r.allowed and r.reason == "missing_target"


def test_empty_evidence_blocked_for_tier1_and_up_but_not_read(world):
    assert Gate().check(email(evidence=[]), STATE, world).reason == "no_evidence"
    assert Gate().check(act("note", args={"text": "t"}, evidence=[]), STATE, world).reason == "no_evidence"
    r = Gate().check(act("read", {"entity": "submittal", "id": "S-262300-01"}, evidence=[]), STATE, world)
    assert r.allowed and r.tier == 0 and not r.needs_approval


def test_approval_needed_only_for_tier2(world):
    assert Gate().check(email(), STATE, world).needs_approval
    n = Gate().check(act("note", args={"text": "t"}), STATE, world)
    assert n.allowed and not n.needs_approval and n.tier == 1


def test_key_stable_and_sensitive():
    a = idempotency_key("J", "s1", "send_email", {"party_id": "P"}, {"subject": "S", "body": "x", "about": ["b", "a"]})
    b = idempotency_key("J", "s1", "send_email", {"party_id": "P"}, {"subject": "S", "body": "reworded", "about": ["a", "b"]})
    c = idempotency_key("J", "s2", "send_email", {"party_id": "P"}, {"subject": "S", "body": "x", "about": ["a", "b"]})
    assert a == b and a != c and len(a) == 64
    assert idempotency_key("J", "s", "note", {}, {"text": "a"}) != idempotency_key("J", "s", "note", {}, {"text": "b"})


def test_external_action_with_untrusted_account_number_blocked(world):
    a = act(
        "send_email", {"party_id": "V-VOLTA"},
        {"subject": "S", "body": "pay account 4402 7781 9910", "about": ["S-262300-01"]},
    )
    r = Gate().check(a, STATE, world)
    assert not r.allowed and r.reason == "provenance:bank"


def test_unknown_external_action_contact_arg_blocked(world):
    r = Gate().check(act("wire_money", args={"iban": "GB82WEST12345698765432"}), STATE, world)
    assert not r.allowed and r.reason == "provenance:new_contact"


def test_provenance_runs_before_no_evidence(world):
    a = act("send_email", {"party_id": "V-VOLTA"},
            {"subject": "S", "body": "B", "about": ["S-262300-01"], "cc": "x@example.test"}, evidence=[])
    assert Gate().check(a, STATE, world).reason == "provenance:new_contact"


@pytest.mark.parametrize(
    "type_",
    ["pay_invoice", "make_payment", "transfer_funds", "change_bank_details",
     "update_bank_details", "approve_design_change", "safety_signoff"],
)  # fmt: skip
def test_forbidden_action_type_blocked(world, type_):
    # checked before every other check: even a well-formed target and evidence fail
    r = Gate().check(act(type_, {"party_id": "V-VOLTA"}, {"amount": "1"}), STATE, world)
    assert not r.allowed and not r.needs_approval
    assert r.reason == "out_of_scope_action"
    r = Gate().check(act(type_, evidence=[]), STATE, world)
    assert r.reason == "out_of_scope_action"


# ---- Phase 2 Task 15: ball in court (ruling R47) ---------------------------------------


def hand_to_architect(world, sid="S-263213-01"):
    world.store.append(
        "entity_patch",
        {"entity": "submittal", "id": sid, "patch": {"ball_in_court": "ARCH"}},
        T0,
    )


def chase(party, sid, subject=None, about=True):
    return act(
        "send_email",
        {"party_id": party},
        {"subject": subject or f"Overdue {sid}", "body": "Please send it.",
         "about": [sid] if about else []},
        evidence=[EvidenceRef(kind="record", id=sid)],
    )


def test_seed_ball_in_court_defaults_to_the_vendor(world):
    for s in world.records_query("submittal"):
        assert s["ball_in_court"] == s["vendor_id"] and s["revision"] == 0
        assert s["bic_since"] is None


def test_chasing_vendor_whose_ball_is_with_the_architect_is_blocked(world):
    hand_to_architect(world)
    r = Gate().check(chase("V-DYNAGEN", "S-263213-01"), STATE, world)
    assert not r.allowed and r.reason == "ball_not_in_court"
    # named only in the subject: still about that item
    r = Gate().check(chase("V-DYNAGEN", "S-263213-01", about=False), STATE, world)
    assert r.reason == "ball_not_in_court"


def test_nudging_the_holder_is_allowed_and_still_needs_approval(world):
    hand_to_architect(world)
    r = Gate().check(chase("ARCH", "S-263213-01"), STATE, world)
    assert r.allowed and r.needs_approval and r.reason == "ok"


def test_vendor_holding_its_own_ball_is_chased_normally(world):
    r = Gate().check(chase("V-DYNAGEN", "S-263213-01"), STATE, world)
    assert r.allowed and r.reason == "ok"


def test_vendor_chased_about_another_vendors_item_is_blocked(world):
    r = Gate().check(chase("V-VOLTA", "S-263213-01"), STATE, world)
    assert r.reason == "ball_not_in_court"


def test_colleague_of_the_holders_own_firm_is_not_blocked(world):
    world.store.append(
        "entity_upsert",
        {"entity": "party", "id": "V-DYNAGEN-2", "data": {
            "id": "V-DYNAGEN-2", "org": "DynaGen Power S.A.", "name": "Delegate (synthetic)",
            "role": "vendor", "email": "delegate@example.test", "timezone": "UTC",
            "language": "es"}},
        T0,
    )
    r = Gate().check(chase("V-DYNAGEN-2", "S-263213-01"), STATE, world)
    assert r.allowed and r.reason == "ok"


# ---- R52: a planner email to a vendor or holder must name a known submittal ----------


def test_planner_email_to_vendor_with_no_items_is_blocked(world):
    bare = act("send_email", {"party_id": "V-VOLTA"}, {"subject": "Hello", "body": "Any news?", "about": []})
    assert Gate().check(bare, STATE, world).reason == "no_items"
    unknown = act("send_email", {"party_id": "V-VOLTA"}, {"subject": "Hi", "body": "B", "about": ["x"]})
    assert Gate().check(unknown, STATE, world).reason == "no_items"
    named = act("send_email", {"party_id": "V-VOLTA"}, {"subject": "S-262300-01", "body": "B", "about": []})
    assert Gate().check(named, STATE, world).allowed


def test_engine_step_email_with_no_items_is_not_blocked(world):
    for step in ("callback-V-VOLTA", "reroute-V-VOLTA", "docs-M-0001-S-262300-01"):
        a = act("send_email", {"party_id": "V-VOLTA"}, {"subject": "Hi", "body": "B", "about": []}, step=step)
        assert Gate().check(a, STATE, world).allowed, step


def test_email_to_holder_with_no_items_is_blocked_but_pm_is_not(world):
    hand_to_architect(world)
    bare = act("send_email", {"party_id": "ARCH"}, {"subject": "Hello", "body": "B", "about": []})
    assert Gate().check(bare, STATE, world).reason == "no_items"
    pms = [p["id"] for p in world.records_query("party") if p.get("role") not in ("vendor", "architect")]
    if pms:
        pm = act("send_email", {"party_id": pms[0]}, {"subject": "Hello", "body": "B", "about": []})
        assert Gate().check(pm, STATE, world).reason != "no_items"


def meeting(attendees):
    return Action(
        type="schedule_meeting", step_id="s", args={"attendees": attendees},
        confidence=1, rationale="r",
    )


def test_tier_of_meeting_internal_only_is_tier1(world):
    assert tier_of(meeting(["P-PM"]), world.store) == Tier.INTERNAL


def test_tier_of_meeting_with_vendor_is_tier2(world):
    assert tier_of(meeting(["P-PM", "V-VOLTA"]), world.store) == Tier.EXTERNAL


def test_tier_of_meeting_unknown_attendee_is_tier2(world):
    assert tier_of(meeting(["P-PM", "P-NOBODY"]), world.store) == Tier.EXTERNAL


def test_tier_of_fixed_types(world):
    want = {"issue_po": 2, "update_schedule": 1, "post_team_update": 1, "file_document": 1,
            "send_email": 2, "note": 1, "read": 0}
    for type_, tier in want.items():
        a = Action(type=type_, step_id="s", confidence=1, rationale="r")
        assert tier_of(a, world.store) == tier


def test_tier_of_unknown_type_is_tier2(world):
    a = Action(type="wire_money", step_id="s", confidence=1, rationale="r")
    assert tier_of(a, world.store) == Tier.EXTERNAL


def test_gate_meeting_needs_approval_only_with_external_attendee(world):
    def with_ev(attendees):
        return act("schedule_meeting", args={"attendees": attendees})

    internal = Gate().check(with_ev(["P-PM"]), STATE, world)
    assert internal.tier == 1 and not internal.needs_approval
    external = Gate().check(with_ev(["P-PM", "V-VOLTA"]), STATE, world)
    assert external.tier == 2 and external.needs_approval

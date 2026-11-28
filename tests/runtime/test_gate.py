from datetime import datetime
from pathlib import Path

import pytest

from keystone.harness.clock import VirtualClock
from keystone.runtime.decisions import Action, EvidenceRef
from keystone.runtime.gate import TIER_BY_ACTION, Gate, Tier, idempotency_key
from keystone.runtime.state import JobState
from keystone.world.seed import load_seed
from keystone.world.service import WorldService
from keystone.world.store import WorldStore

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
    return act("send_email", {"party_id": party}, {"subject": "S", "body": "B", "about": ["a"]}, **kw)


STATE = JobState(job_id="J1")


def test_tier_table():
    assert TIER_BY_ACTION == {"read": 0, "update_record": 1, "note": 1, "send_email": 2}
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
            {"subject": "S", "body": "B", "about": [], "cc": "x@example.test"}, evidence=[])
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

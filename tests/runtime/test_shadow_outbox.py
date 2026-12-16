"""Shadow mode: every outbox action type is intercepted at the one choke point (rule 9: fakes only)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "connectors"))
from test_router import JOB, T0, Rig, email

from keystone_agent.connectors.shadow import ShadowRouter, ShadowViolation
from keystone_agent.runtime.decisions import Action, EvidenceRef
from keystone_agent.runtime.gate import TIER_BY_ACTION, GateResult
from keystone_agent.runtime.ledger import EventKind
from keystone_agent.runtime.outbox import SHADOW_LOCAL_TYPES, Outbox
from keystone_agent.runtime.state import fold

EV = [EvidenceRef(kind="record", id="S-262300-01")]


def _act(type_, target, args):
    return Action(type=type_, step_id="s1", target=target, args=args, evidence=EV,
                  confidence=0.9, rationale="r")


ACTIONS = {
    "send_email": _act("send_email", {"party_id": "V-VOLTA"},
                       {"subject": "S", "body": "B", "about": ["S-262300-01"]}),
    "issue_po": _act("issue_po", {"party_id": "V-VOLTA", "package": "PKG"},
                     {"subject": "PO", "body": "B", "about": ["S-262300-01"]}),
    "post_team_update": _act("post_team_update", {"party_id": "P-PM"},
                             {"text": "hello", "about": ["S-262300-01"]}),
    "schedule_meeting": _act("schedule_meeting", {}, {
        "title": "T", "start": "2027-01-12T10:00:00", "end": "2027-01-12T11:00:00",
        "attendees": ["V-VOLTA", "P-PM"], "about": ["S-262300-01"]}),
    "mystery_type": _act("mystery_type", {}, {"x": 1}),  # unknown types are Tier 2
}


def shadow_rig(tmp_path):
    rig = Rig(tmp_path)
    rig.outbox = Outbox(rig.ledger, rig.world, rig.crash, shadow=True)
    rig.world._router = ShadowRouter(rig.router)  # as Simulation wires it

    def run(action):  # the gate is not under test here: let every action through to the outbox
        ok = GateResult(allowed=True, needs_approval=True, reason="ok", tier=2)
        out = rig.outbox.submit(JOB, action, ok, T0)
        if out.status == "awaiting_approval":
            rig.ledger.append(JOB, EventKind.approval_granted, {"approval_id": out.approval_id}, T0)
            out = rig.outbox.execute_approved(JOB, out.key, T0)
        return out

    rig.run = run
    return rig


@pytest.mark.parametrize("name", sorted(ACTIONS))
def test_external_types_become_drafts_and_nothing_leaves(tmp_path, name):
    rig = shadow_rig(tmp_path)
    out = rig.run(ACTIONS[name])
    assert out.status == "executed"
    for a in rig.adapters.values():
        assert not a.delivered and a.lookups == 0
    assert rig.store.query("message") == [] and rig.sent == [] and rig.meetings == []
    ev = [e for e in rig.ledger.events(JOB) if e.kind is EventKind.effect_executed]
    r = ev[-1].payload["result"]
    assert r["shadow"] is True and r["type"] == name
    assert r["would_send_at"] == T0.isoformat()
    assert fold(rig.ledger.events(JOB)).intents[out.key].status == "confirmed"


def test_every_gate_action_type_is_covered(tmp_path):
    """Each type the gate knows is either a shadow-local type or has a draft test above."""
    for t in TIER_BY_ACTION:
        assert t in SHADOW_LOCAL_TYPES or t in ACTIONS, t


def test_local_types_still_run_on_the_local_copy(tmp_path):
    rig = shadow_rig(tmp_path)
    a = _act("update_record", {"entity": "submittal", "id": "S-262300-01"}, {"patch": {"notes": "n"}})
    out = rig.run(a)
    assert out.status == "executed"
    r = [e for e in rig.ledger.events(JOB) if e.kind is EventKind.effect_executed][-1].payload["result"]
    assert "shadow" not in r


def test_shadow_router_refuses_any_delivery(tmp_path):
    rig = Rig(tmp_path)
    sr = ShadowRouter(rig.router)
    assert sr.config is rig.config and sr.adapters is rig.adapters
    assert sr.lookup_once("email", "gmail", {}, "k") is None
    with pytest.raises(ShadowViolation):
        sr.deliver_once("email", "gmail", {}, "k")
    assert not rig.adapters["gmail"].delivered


def test_redo_is_a_duplicate_not_a_second_draft(tmp_path):
    rig = shadow_rig(tmp_path)
    a = email()
    assert rig.run(a).status == "executed"
    assert rig.run(a).status == "duplicate"
    assert len([e for e in rig.ledger.events(JOB) if e.kind is EventKind.effect_executed]) == 1

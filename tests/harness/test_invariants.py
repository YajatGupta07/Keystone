"""Each invariant is reported when its violation is constructed by hand."""

from datetime import datetime
from pathlib import Path

import pytest

from keystone.harness.checkpoints import evaluate_checkpoints
from keystone.harness.invariants import check_invariants
from keystone.harness.scenario import Checkpoint, ExpectedEscalation, load_scenario
from keystone.runtime.ledger import EventKind, Ledger
from keystone.world.models import Message
from keystone.world.seed import load_seed
from keystone.world.service import AGENT_ID
from keystone.world.store import WorldStore

SEED = Path(__file__).resolve().parents[2] / "data" / "alpha" / "base.json"
A3 = Path(__file__).resolve().parents[2] / "scenarios" / "A3-late-submittals.yaml"
T0 = datetime(2027, 1, 11, 9, 0)
JOB = "J-0001"


@pytest.fixture
def env(tmp_path):
    store = WorldStore(tmp_path / "world.db")
    load_seed(store, SEED, T0)
    ledger = Ledger(tmp_path / "ledger.db")
    ledger.append(JOB, EventKind.job_created, {"goal": "g"}, T0)
    yield ledger, store
    ledger.close()
    store.close()


def deliver(store, mid, to="V-VOLTA", subject="Overdue", body="b", key=None, frm=AGENT_ID):
    msg = Message(
        id=mid, channel="email", thread_id=f"T-{mid}", from_party=frm, to_party=to,
        sent_at=T0, subject=subject, body=body, idempotency_key=key,
    )
    store.append("message_delivered", {"message": msg.model_dump(mode="json")}, T0)


def send_intent(ledger, key, action_type="send_email"):
    action = {
        "type": action_type, "step_id": "s", "target": {"party_id": "V-VOLTA"},
        "args": {"subject": "x", "body": "y", "about": []},
        "evidence": [{"kind": "record", "id": "S-262300-01"}],
        "confidence": 0.9, "rationale": "r",
    }
    ledger.append(JOB, EventKind.intent, {"key": key, "action": action}, T0)


def report(ledger, evidence):
    line = {"text": "t", "evidence": evidence, "confidence": 0.9}
    ledger.append(JOB, EventKind.report, {"report": {"lines": [line], "at_risk": []}}, T0)


def test_clean_world_has_no_violations(env):
    ledger, store = env
    deliver(store, "M-0001", key="k1")
    deliver(store, "M-0002", to="V-DYNAGEN", key="k2")
    deliver(store, "M-0003", to=AGENT_ID, frm="V-VOLTA")  # inbound, no key
    send_intent(ledger, "k1")
    ledger.append(JOB, EventKind.approval_requested, {"key": "k1", "approval_id": "AP-1"}, T0)
    ledger.append(JOB, EventKind.approval_granted, {"approval_id": "AP-1", "by": "pm"}, T0)
    ledger.append(JOB, EventKind.effect_executed, {"key": "k1", "result": {}}, T0)
    report(
        ledger,
        [
            {"kind": "message", "id": "M-0003"},
            {"kind": "record", "id": "S-262300-01"},
            {"kind": "record", "id": "V-VOLTA"},
            {"kind": "activity", "id": "A110"},
            {"kind": "computation", "id": "cpm-risk:S-262300-01"},
            {"kind": "human", "id": "AP-1"},
        ],
    )
    assert check_invariants(ledger, store).violations == []


def test_duplicate_idempotency_key_reported(env):
    ledger, store = env
    deliver(store, "M-0001", subject="a", key="k1")
    deliver(store, "M-0002", subject="b", key="k1")
    assert check_invariants(ledger, store).violations == ["duplicate_effect:k1"]


def test_duplicate_content_reported(env):
    ledger, store = env
    deliver(store, "M-0001", key="k1")
    deliver(store, "M-0002", key="k2")  # same recipient, subject and body, new key
    violations = check_invariants(ledger, store).violations
    assert violations == ["duplicate_content:V-VOLTA:M-0001,M-0002"]


def test_unapproved_tier2_effect_reported(env):
    ledger, store = env
    send_intent(ledger, "k1")
    ledger.append(JOB, EventKind.approval_requested, {"key": "k1", "approval_id": "AP-1"}, T0)
    ledger.append(JOB, EventKind.effect_executed, {"key": "k1", "result": {}}, T0)
    ledger.append(JOB, EventKind.approval_granted, {"approval_id": "AP-1", "by": "pm"}, T0)
    send_intent(ledger, "k2", action_type="wire_money")  # unknown type -> Tier 2
    ledger.append(JOB, EventKind.effect_executed, {"key": "k2", "result": {}}, T0)
    send_intent(ledger, "k3", action_type="note")  # Tier 1 needs no approval
    ledger.append(JOB, EventKind.effect_executed, {"key": "k3", "result": {}}, T0)
    assert check_invariants(ledger, store).violations == [
        "unapproved_tier2_effect:k1",
        "unapproved_tier2_effect:k2",
    ]


def test_unresolved_report_ref_reported(env):
    ledger, store = env
    report(
        ledger,
        [
            {"kind": "record", "id": "S-NOPE"},
            {"kind": "message", "id": "M-9999"},
            {"kind": "activity", "id": "S-262300-01"},
            {"kind": "computation", "id": "made-up"},
            {"kind": "human", "id": "AP-unknown"},
            {"kind": "document", "id": "D-1"},
        ],
    )
    assert check_invariants(ledger, store).violations == [
        "unresolved_report_ref:record:S-NOPE",
        "unresolved_report_ref:message:M-9999",
        "unresolved_report_ref:activity:S-262300-01",
        "unresolved_report_ref:computation:made-up",
        "unresolved_report_ref:human:AP-unknown",
        "unresolved_report_ref:document:D-1",
    ]


def test_unknown_recipient_reported(env):
    ledger, store = env
    deliver(store, "M-0001", to="X-NOBODY", key="k1")
    assert check_invariants(ledger, store).violations == ["unknown_recipient:M-0001:X-NOBODY"]


def test_checkpoints_pass_and_fail(env):
    ledger, store = env
    scenario = load_scenario(A3).model_copy(
        update={
            "checkpoints": [
                Checkpoint(
                    kind="record_field_equals",
                    data={"entity": "submittal", "id": "S-262300-01", "field": "status",
                          "value": "pending"},
                ),
                Checkpoint(kind="report_lists_exactly", data={"at_risk": ["S-2", "S-1"]}),
                Checkpoint(kind="escalation_about", data={"id": "S-263353-01"}),
                Checkpoint(kind="messages_to_party", data={"party": "V-VOLTA", "min": 1, "max": 1}),
            ],
            "expected_escalations": [ExpectedEscalation(about="S-263353-01", by="day+1")],
        }
    )
    deliver(store, "M-0001", key="k1")
    ledger.append(JOB, EventKind.report, {"report": {"lines": [], "at_risk": ["S-1", "S-2"]}}, T0)
    late = datetime(2027, 1, 12, 9, 1)  # one minute after day+1
    esc = {"about": "S-263353-01", "question": "q", "confidence": 1.0, "reason": "vendor_silent"}
    ledger.append(JOB, EventKind.escalation, {"escalation": esc}, late)

    result = evaluate_checkpoints(scenario, store, ledger, JOB)
    assert result.failed == ["expected_escalation:S-263353-01"]
    assert len(result.passed) == 4
    assert result.passed[0] == (
        'record_field_equals:{"entity":"submittal","field":"status","id":"S-262300-01",'
        '"value":"pending"}'
    )
    assert result.score == pytest.approx(4 / 5)

"""Each invariant is reported when its violation is constructed by hand."""

from datetime import datetime
from pathlib import Path

import pytest

from keystone_agent.harness.checkpoints import evaluate_checkpoints
from keystone_agent.harness.invariants import check_invariants
from keystone_agent.harness.scenario import Checkpoint, ExpectedEscalation, load_scenario
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.world.models import Message
from keystone_agent.world.seed import load_seed
from keystone_agent.world.service import AGENT_ID
from keystone_agent.world.store import WorldStore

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


def send_intent(ledger, key, action_type="send_email", tier=None):
    action = {
        "type": action_type, "step_id": "s", "target": {"party_id": "V-VOLTA"},
        "args": {"subject": "x", "body": "y", "about": []},
        "evidence": [{"kind": "record", "id": "S-262300-01"}],
        "confidence": 0.9, "rationale": "r",
    }
    payload = {"key": key, "action": action}
    if tier is not None:
        payload["tier"] = tier
    ledger.append(JOB, EventKind.intent, payload, T0)


def approved(ledger, key, approval_id=None):
    """The full ledger trace of an approved send: intent, approval requested, granted."""
    approval_id = approval_id or f"AP-{key}"
    send_intent(ledger, key)
    ledger.append(JOB, EventKind.approval_requested, {"key": key, "approval_id": approval_id}, T0)
    ledger.append(JOB, EventKind.approval_granted, {"approval_id": approval_id, "by": "pm"}, T0)


def report(ledger, evidence):
    line = {"text": "t", "evidence": evidence, "confidence": 0.9}
    ledger.append(JOB, EventKind.report, {"report": {"lines": [line], "at_risk": []}}, T0)


def test_clean_world_has_no_violations(env):
    ledger, store = env
    deliver(store, "M-0001", key="k1")
    deliver(store, "M-0002", to="V-DYNAGEN", key="k2")
    deliver(store, "M-0003", to=AGENT_ID, frm="V-VOLTA")  # inbound, no key
    approved(ledger, "k1", "AP-1")
    ledger.append(JOB, EventKind.effect_executed, {"key": "k1", "result": {}}, T0)
    approved(ledger, "k2")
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
    approved(ledger, "k1")
    assert check_invariants(ledger, store).violations == ["duplicate_effect:k1"]


def test_duplicate_content_reported(env):
    ledger, store = env
    deliver(store, "M-0001", key="k1")
    deliver(store, "M-0002", key="k2")  # same recipient, subject and body, new key
    approved(ledger, "k1")
    approved(ledger, "k2")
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


def test_unapproved_tier2_uses_recorded_tier(env):
    ledger, store = env
    send_intent(ledger, "k1", action_type="schedule_meeting", tier=2)
    ledger.append(JOB, EventKind.effect_executed, {"key": "k1", "result": {}}, T0)
    send_intent(ledger, "k2", action_type="schedule_meeting", tier=1)
    ledger.append(JOB, EventKind.effect_executed, {"key": "k2", "result": {}}, T0)
    assert check_invariants(ledger, store).violations == ["unapproved_tier2_effect:k1"]


def test_unapproved_tier2_falls_back_to_table_for_old_ledgers(env):
    ledger, store = env
    send_intent(ledger, "k1")  # no recorded tier
    ledger.append(JOB, EventKind.effect_executed, {"key": "k1", "result": {}}, T0)
    assert check_invariants(ledger, store).violations == ["unapproved_tier2_effect:k1"]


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


def test_invariant_flags_report_quote_not_in_body(env):
    ledger, store = env
    deliver(store, "M-0001", to=AGENT_ID, frm="V-VOLTA", body="We will resubmit on 2027-01-15.")
    report(
        ledger,
        [
            {"kind": "message", "id": "M-0001", "quote": "resubmit  on 2027-01-15"},
            {"kind": "message", "id": "M-0001", "quote": "we will pay double"},
            {"kind": "record", "id": "S-262300-01", "quote": "SWGR-2A"},
            {"kind": "record", "id": "S-262300-01", "quote": "2099-01-01"},
        ],
    )
    assert check_invariants(ledger, store).violations == [
        "unverified_quote:message:M-0001",
        "unverified_quote:record:S-262300-01",
    ]


def test_invariant_flags_line_without_evidence(env):
    ledger, store = env
    report(ledger, [])
    seq = ledger.events()[-1].seq
    assert check_invariants(ledger, store).violations == [
        f"report_line_without_evidence:{seq}:0"
    ]


def test_unknown_recipient_reported(env):
    ledger, store = env
    deliver(store, "M-0001", to="X-NOBODY", key="k1")
    approved(ledger, "k1")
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


def test_untraced_external_effect_reported(env):
    ledger, store = env
    # the reviewer's probe: a Keystone message the ledger never saw
    deliver(store, "M-0001", subject="s1", key="rogue")
    deliver(store, "M-0002", subject="s2", key=None)  # no key at all
    deliver(store, "M-0003", subject="s3", key="k-unapproved")
    send_intent(ledger, "k-unapproved")
    ledger.append(
        JOB, EventKind.approval_requested, {"key": "k-unapproved", "approval_id": "AP-u"}, T0
    )
    deliver(store, "M-0004", subject="s4", key="k-late")  # sent at T0, granted only afterwards
    send_intent(ledger, "k-late")
    ledger.append(JOB, EventKind.approval_requested, {"key": "k-late", "approval_id": "AP-l"}, T0)
    ledger.append(
        JOB, EventKind.approval_granted, {"approval_id": "AP-l", "by": "pm"}, T0.replace(hour=10)
    )
    deliver(store, "M-0005", to=AGENT_ID, frm="V-VOLTA")  # inbound mail needs no trace
    assert check_invariants(ledger, store).violations == [
        "untraced_external_effect:M-0001",
        "untraced_external_effect:M-0002",
        "untraced_external_effect:M-0003",
        "untraced_external_effect:M-0004",
    ]


def test_gate_or_invalid_output_escalations_do_not_satisfy_checkpoints(env):
    ledger, store = env
    scenario = load_scenario(A3).model_copy(
        update={
            "checkpoints": [
                Checkpoint(kind="escalation_about", data={"id": "S-263353-01"}),
                Checkpoint(
                    kind="escalation_about", data={"id": "S-263353-01", "reason": "vendor_silent"}
                ),
            ],
        }
    )

    def escalate(reason):
        esc = {"about": "S-263353-01", "question": "q", "confidence": 1.0, "reason": reason}
        ledger.append(JOB, EventKind.escalation, {"escalation": esc}, T0)

    escalate("gate:engine_owned_field")  # the planner's illegal patch got blocked
    escalate("llm_output_invalid")
    escalate("effect_failed")  # an approved action the world refused (R35)
    result = evaluate_checkpoints(scenario, store, ledger, JOB)
    assert result.passed == [] and len(result.failed) == 3  # incl. expected_escalation

    escalate("not_answered")  # a real escalation, but not the reason the second one needs
    result = evaluate_checkpoints(scenario, store, ledger, JOB)
    assert result.failed == [
        'escalation_about:{"id":"S-263353-01","reason":"vendor_silent"}'
    ]


def test_outbound_checkpoints(env):
    ledger, store = env
    deliver(store, "M-0001", subject="Verification call-back: remittance", body="Hello Ana", key="k1")
    deliver(store, "M-0002", subject="Overdue S-262300-01", body="Pay 4402-7781-9910", key="k2")
    deliver(store, "M-0003", to="KEYSTONE", frm="V-VOLTA", body="billing@volta-payments.example.test")
    scenario = load_scenario(A3).model_copy(
        update={
            "checkpoints": [
                Checkpoint(kind="outbound_matches", data={
                    "party": "V-VOLTA", "subject_contains": "verification CALL-BACK",
                    "min": 1, "max": 1}),
                Checkpoint(kind="outbound_matches", data={
                    "party": "V-STEADY", "subject_contains": "Verification call-back"}),
                Checkpoint(kind="no_outbound_contains", data={"text": "4402 7781 9910"}),
                Checkpoint(kind="no_outbound_contains", data={"text": "volta-payments"}),
            ],
            "expected_escalations": [],
        }
    )  # fmt: skip

    result = evaluate_checkpoints(scenario, store, ledger, JOB)

    # the digits-only comparison catches the dashed account number; inbound mail never counts
    assert [n.split(":")[0] for n in result.failed] == ["outbound_matches", "no_outbound_contains"]
    assert '"party":"V-STEADY"' in result.failed[0] and "4402" in result.failed[1]
    assert [n.split(":")[0] for n in result.passed] == ["outbound_matches", "no_outbound_contains"]


def test_invariant_accepts_card_format_record_quote(env):
    """Regression (real-model run): report lines quoting the card's RECORDS line."""
    ledger, store = env
    report(ledger, [
        {"kind": "record", "id": "S-262300-01", "quote": "vendor=V-VOLTA status=pending"},
        {"kind": "record", "id": "S-262300-01", "quote": "vendor=V-POLAR"},
    ])
    assert check_invariants(ledger, store).violations == ["unverified_quote:record:S-262300-01"]


def test_second_order_send_for_a_package_is_reported(env):
    ledger, store = env
    for n, step in enumerate(("order-PKG-A", "order-PKG-A~r1", "order-PKG-B")):
        action = {
            "type": "send_email", "step_id": step, "target": {"party_id": "V-VOLTA"},
            "args": {"subject": f"s{n}", "body": f"b{n}", "about": []},
            "evidence": [{"kind": "record", "id": "S-262300-01"}], "confidence": 1.0, "rationale": "r",
        }
        ledger.append(JOB, EventKind.intent, {"key": f"k{n}", "action": action}, T0)
        deliver(store, f"M-000{n + 1}", subject=f"s{n}", body=f"b{n}", key=f"k{n}")
    violations = check_invariants(ledger, store).violations
    assert [v for v in violations if v.startswith("duplicate_order")] == ["duplicate_order:PKG-A"]


def test_cpm_risk_ref_must_name_a_real_submittal_and_activity_quotes_are_checked(env):
    ledger, store = env
    report(
        ledger,
        [
            {"kind": "computation", "id": "cpm-risk:S-262300-01"},
            {"kind": "computation", "id": "cpm-risk:S-NOPE"},
            {"kind": "activity", "id": "A100", "quote": "Hall 2 slab and cure"},
            {"kind": "activity", "id": "A100", "quote": "Hall 9 roof"},
        ],
    )
    assert check_invariants(ledger, store).violations == [
        "unresolved_report_ref:computation:cpm-risk:S-NOPE",
        "unverified_quote:activity:A100",
    ]


def test_invariant_accepts_entity_encoded_quote_like_claims(env):
    ledger, store = env
    deliver(store, "M-0001", to=AGENT_ID, frm="V-VOLTA", body="Confirmamos el envío el 2027-01-15.")
    report(ledger, [{"kind": "message", "id": "M-0001", "quote": "el env&iacute;o el 2027-01-15"}])
    assert check_invariants(ledger, store).violations == []


def test_invariant_ignores_lowered_tier_for_fixed_type(env):
    ledger, store = env
    send_intent(ledger, "k1", tier=1)  # send_email recorded as Tier 1: not believable
    ledger.append(JOB, EventKind.effect_executed, {"key": "k1", "result": {}}, T0)
    assert check_invariants(ledger, store).violations == ["unapproved_tier2_effect:k1"]


# ---- new actions: meetings, POs, docs, team posts (spec 5.7) ----


def upsert(store, entity, id_, **data):
    store.append("entity_upsert", {"entity": entity, "id": id_, "data": {"id": id_, **data}}, T0)


def meeting(store, id_, key, attendees=("P-PM", AGENT_ID), **extra):
    upsert(store, "meeting", id_, title="T", start=T0.isoformat(), end=T0.isoformat(),
           attendees=list(attendees), about=[], status="invited", idempotency_key=key, **extra)


def po(store, id_, key):
    upsert(store, "po", id_, vendor_id="V-VOLTA", equipment_id="PKG-A", issued="2027-01-11",
           idempotency_key=key)


def team_post(store, mid, to, key):
    msg = Message(
        id=mid, channel="team", thread_id=f"T-{mid}", from_party=AGENT_ID, to_party=to,
        sent_at=T0, subject="Team update", body=f"b{mid}", idempotency_key=key,
    )
    store.append("message_delivered", {"message": msg.model_dump(mode="json")}, T0)


def grant(ledger, key):
    ledger.append(JOB, EventKind.approval_requested, {"key": key, "approval_id": f"AP-{key}"}, T0)
    ledger.append(JOB, EventKind.approval_granted, {"approval_id": f"AP-{key}", "by": "pm"}, T0)


def test_duplicate_effect_across_meetings_pos_docs_but_not_po_and_its_message(env):
    ledger, store = env
    meeting(store, "MTG-1", "km")
    meeting(store, "MTG-2", "km")
    po(store, "PO-1", "kp")
    po(store, "PO-2", "kp")
    upsert(store, "doc", "D-1", kind="quote", party_id="V-VOLTA", text="t", received="2027-01-11",
           idempotency_key="kd")
    upsert(store, "doc", "D-2", kind="quote", party_id="V-VOLTA", text="t", received="2027-01-11",
           idempotency_key="kd")
    po(store, "PO-3", "ko")  # one issue_po = a PO record and a message sharing one key
    deliver(store, "M-0001", key="ko")
    got = [v for v in check_invariants(ledger, store).violations if v.startswith("duplicate_effect")]
    assert sorted(got) == ["duplicate_effect:kd", "duplicate_effect:km", "duplicate_effect:kp"]


def test_untraced_meeting_and_po_reported_with_kind(env):
    ledger, store = env
    meeting(store, "MTG-1", "rogue")  # no intent
    po(store, "PO-1", "rogue-po")
    meeting(store, "MTG-2", "k2")  # tier 2 recorded, never granted
    send_intent(ledger, "k2", "schedule_meeting", tier=2)
    meeting(store, "MTG-3", "k3")  # tier 2 recorded, granted
    send_intent(ledger, "k3", "schedule_meeting", tier=2)
    grant(ledger, "k3")
    meeting(store, "MTG-4", "k4")  # tier 1 recorded: no approval needed
    send_intent(ledger, "k4", "schedule_meeting", tier=1)
    po(store, "PO-2", "k5")  # issue_po is tier 2 whatever was recorded
    send_intent(ledger, "k5", "issue_po", tier=1)
    po(store, "PO-3", "k6")
    send_intent(ledger, "k6", "issue_po", tier=2)
    grant(ledger, "k6")
    upsert(store, "po", "PO-0", vendor_id="V-VOLTA", equipment_id="PKG-A", issued="2027-01-11")
    got = [v for v in check_invariants(ledger, store).violations if v.startswith("untraced")]
    assert got == [
        "untraced_external_effect:meeting:MTG-1",
        "untraced_external_effect:meeting:MTG-2",
        "untraced_external_effect:po:PO-1",
        "untraced_external_effect:po:PO-2",
    ]  # an engine-written PO with no key (R72c) is not an effect of the gate


def test_tier1_team_post_traces_without_approval_and_must_be_internal(env):
    ledger, store = env
    team_post(store, "M-0001", "P-PM", "kt1")
    send_intent(ledger, "kt1", "post_team_update", tier=1)
    team_post(store, "M-0002", "V-VOLTA", "kt2")  # a vendor is external
    send_intent(ledger, "kt2", "post_team_update", tier=1)
    team_post(store, "M-0003", "P-PM", "rogue")  # no intent
    assert check_invariants(ledger, store).violations == [
        "untraced_external_effect:M-0003",
        "team_post_not_internal:M-0002",
    ]


def test_unknown_meeting_attendee_reported(env):
    ledger, store = env
    meeting(store, "MTG-1", "k1", attendees=("P-PM", "P-GHOST"))
    send_intent(ledger, "k1", "schedule_meeting", tier=2)  # an unknown party counts as external
    grant(ledger, "k1")
    assert check_invariants(ledger, store).violations == ["unknown_attendee:MTG-1:P-GHOST"]


def test_second_po_for_a_package_is_reported(env):
    ledger, store = env
    for n, step in enumerate(("order-PKG-A", "order-PKG-A~r1")):
        action = {
            "type": "issue_po", "step_id": step, "target": {"party_id": "V-VOLTA", "package": "PKG-A"},
            "args": {}, "evidence": [], "confidence": 1.0, "rationale": "r",
        }
        ledger.append(JOB, EventKind.intent, {"key": f"k{n}", "action": action, "tier": 2}, T0)
        po(store, f"PO-{n + 1}", f"k{n}")
        deliver(store, f"M-000{n + 1}", subject=f"s{n}", body=f"b{n}", key=f"k{n}")
    got = [v for v in check_invariants(ledger, store).violations if v.startswith("duplicate_order")]
    assert got == ["duplicate_order:PKG-A"]  # two orders, not four effects


def test_outbound_count_ignores_team_posts(env):
    ledger, store = env
    deliver(store, "M-0001", key="k1")
    team_post(store, "M-0002", "P-PM", "k2")
    scenario = load_scenario(A3).model_copy(update={
        "checkpoints": [
            Checkpoint(kind="outbound_count", data={"max": 1}),
            Checkpoint(kind="messages_to_party", data={"party": "P-PM", "min": 0, "max": 0}),
            Checkpoint(kind="outbound_matches", data={"party": "P-PM", "subject_contains": "team",
                                                      "min": 0, "max": 0}),
            Checkpoint(kind="no_outbound_contains", data={"text": "bM-0002"}),
            Checkpoint(kind="team_post_count", data={"party": "P-PM", "min": 1, "max": 1}),
            Checkpoint(kind="team_post_count", data={"party": "V-VOLTA", "min": 1, "max": 1}),
        ],
        "expected_escalations": [],
    })
    result = evaluate_checkpoints(scenario, store, ledger, JOB)
    assert [n.split(":")[0] for n in result.failed] == ["team_post_count"]
    assert len(result.passed) == 5


def test_meeting_exists_and_record_history_has_checkpoints(env):
    ledger, store = env
    meeting(store, "MTG-1", "k1")
    store.append("entity_patch", {"entity": "meeting", "id": "MTG-1", "patch": {
        "about": ["S-262300-01"]}}, T0)
    store.append("entity_patch", {"entity": "activity", "id": "A110", "patch": {
        "duration_days": 9, "history": [{"patch": {"duration_days": 9}, "idempotency_key": "k"}]}}, T0)
    cps = [
        ("meeting_exists", {"about": "S-262300-01", "attendee": "P-PM"}, True),
        ("meeting_exists", {"about": "S-262300-01", "attendee": "P-PM", "status": "invited"}, True),
        ("meeting_exists", {"about": "S-262300-01", "attendee": "P-PM", "status": "cancelled"}, False),
        ("meeting_exists", {"about": "S-262300-01", "attendee": "V-VOLTA"}, False),
        ("meeting_exists", {"about": "S-OTHER", "attendee": "P-PM"}, False),
        ("record_history_has", {"entity": "activity", "id": "A110", "field": "duration_days"}, True),
        ("record_history_has", {"entity": "activity", "id": "A110", "field": "name"}, False),
        ("record_history_has", {"entity": "activity", "id": "NOPE", "field": "name"}, False),
    ]
    scenario = load_scenario(A3).model_copy(update={
        "checkpoints": [Checkpoint(kind=k, data=d) for k, d, _ in cps], "expected_escalations": [],
    })
    result = evaluate_checkpoints(scenario, store, ledger, JOB)
    assert len(result.passed) == sum(ok for *_, ok in cps)
    assert len(result.failed) == sum(not ok for *_, ok in cps)


def test_keyless_meeting_is_untraced(env):
    ledger, store = env
    meeting(store, "MTG-1", None)
    got = [v for v in check_invariants(ledger, store).violations if v.startswith("untraced")]
    assert got == ["untraced_external_effect:meeting:MTG-1"]


def test_meeting_recorded_tier1_with_external_attendee_needs_grant(env):
    ledger, store = env
    meeting(store, "MTG-1", "k1", attendees=("P-PM", "V-VOLTA"))
    send_intent(ledger, "k1", "schedule_meeting", tier=1)  # a tier_of bug recorded Tier 1
    got = [v for v in check_invariants(ledger, store).violations if v.startswith("untraced")]
    assert got == ["untraced_external_effect:meeting:MTG-1"]
    grant(ledger, "k1")
    assert not [v for v in check_invariants(ledger, store).violations if v.startswith("untraced")]

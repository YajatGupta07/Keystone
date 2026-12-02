from datetime import datetime, timedelta

import pytest

from keystone_agent.runtime.decisions import Action
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.runtime.state import fold

T0 = datetime(2026, 1, 5, 9, 0)


def t(n: int) -> datetime:
    return T0 + timedelta(hours=n)


ACTION = {
    "type": "send_email",
    "step_id": "s1",
    "target": {"party_id": "p1"},
    "args": {"subject": "x", "body": "y", "about": ["sub1"]},
    "evidence": [],
    "confidence": 0.9,
    "rationale": "r",
}
PLAN = {"steps": [{"id": "s1", "description": "chase", "status": "todo"}]}
WAIT = {"what": "reply", "until": "2026-01-08T09:00:00", "on_party": "p1"}
ESC = {
    "about": "a", "question": "q", "options": [], "evidence": [], "confidence": 0.5,
    "reason": "llm_output_invalid",
}


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path / "ledger.db")


def add(ledger, kind, payload, n=0, job="j1"):
    return ledger.append(job, kind, payload, t(n))


def intent_events(ledger):
    add(ledger, EventKind.job_created, {"goal": "chase"}, 0)
    add(ledger, EventKind.intent, {"key": "k1", "action": ACTION}, 1)
    add(ledger, EventKind.approval_requested, {"key": "k1", "approval_id": "a1"}, 2)
    add(ledger, EventKind.approval_granted, {"approval_id": "a1", "by": "human"}, 3)
    add(ledger, EventKind.effect_executed, {"key": "k1", "result": {"ok": 1}}, 4)
    add(ledger, EventKind.effect_confirmed, {"key": "k1"}, 5)


def test_fold_intent_lifecycle(ledger):
    intent_events(ledger)
    expected = ["recorded", "awaiting_approval", "approved", "executed", "confirmed"]
    for n, status in enumerate(expected, start=2):
        st = fold(ledger.events(job_id="j1", upto_seq=n))
        assert st.intents["k1"].status == status
        assert isinstance(st.intents["k1"].action, Action)
    st = fold(ledger.events("j1"))
    assert st.intents["k1"].approval_id == "a1"
    assert st.goal == "chase"


def test_fold_upto_seq_is_time_travel(ledger):
    add(ledger, EventKind.job_created, {"goal": "g"}, 0)
    add(ledger, EventKind.plan_proposed, {"plan": PLAN}, 1)
    add(ledger, EventKind.wake, {"reason": "r"}, 2)
    add(ledger, EventKind.observation, {"message_id": "m1", "facts": {}}, 3)
    full = fold(ledger.events("j1"))
    early = fold(ledger.events("j1", upto_seq=2))
    assert full.wakes == 1 and early.wakes == 0
    assert full.seen_message_ids == {"m1"} and early.seen_message_ids == set()
    assert early.status == "active" and early.plan is not None
    assert fold(ledger.events("j1", upto_seq=1)).status == "planning"


def test_fold_intent_keep_first_and_rejection(ledger):
    add(ledger, EventKind.job_created, {"goal": "g"})
    add(ledger, EventKind.intent, {"key": "k1", "action": ACTION})
    add(ledger, EventKind.approval_requested, {"key": "k1", "approval_id": "a1"})
    add(ledger, EventKind.intent, {"key": "k1", "action": {**ACTION, "rationale": "again"}})
    st = fold(ledger.events("j1"))
    assert st.intents["k1"].status == "awaiting_approval"
    assert st.intents["k1"].action.rationale == "r"
    assert st.status == "blocked_on_human"
    add(ledger, EventKind.approval_denied, {"approval_id": "a1", "note": "no"})
    st = fold(ledger.events("j1"))
    assert st.intents["k1"].status == "rejected"
    assert st.status == "planning"


def test_fold_failed_effect(ledger):
    add(ledger, EventKind.intent, {"key": "k1", "action": ACTION})
    add(ledger, EventKind.effect_failed, {"key": "k1", "error": "boom"})
    assert fold(ledger.events("j1")).intents["k1"].status == "failed"


def test_fold_decision_waits_replace_and_status(ledger):
    add(ledger, EventKind.job_created, {"goal": "g"})
    add(ledger, EventKind.plan_proposed, {"plan": PLAN})
    add(ledger, EventKind.decision, {"decision": {"waits": [WAIT], "plan_diff": "ignored"}})
    st = fold(ledger.events("j1"))
    assert len(st.waits) == 1 and st.status == "waiting"
    assert st.waits[0].until == datetime(2026, 1, 8, 9, 0)
    add(ledger, EventKind.decision, {"decision": {"waits": []}})
    st = fold(ledger.events("j1"))
    assert st.waits == [] and st.status == "active"


def test_fold_plan_diff_updates_plan(ledger):
    add(ledger, EventKind.plan_proposed, {"plan": PLAN})
    new = {"steps": [{"id": "s1", "description": "chase", "status": "done"}]}
    add(ledger, EventKind.plan_diff, {"plan": new, "diff": "s1 done"})
    assert fold(ledger.events("j1")).plan.steps[0].status == "done"


def test_fold_escalation_blocks_until_next_decision(ledger):
    add(ledger, EventKind.job_created, {"goal": "g"})
    add(ledger, EventKind.plan_proposed, {"plan": PLAN})
    add(ledger, EventKind.escalation, {"escalation": ESC})
    st = fold(ledger.events("j1"))
    assert len(st.escalations) == 1 and st.status == "blocked_on_human"
    add(ledger, EventKind.decision, {"decision": {}})
    assert fold(ledger.events("j1")).status == "active"
    add(ledger, EventKind.escalation, {"escalation": {**ESC, "reason": "other"}})
    st = fold(ledger.events("j1"))
    assert len(st.escalations) == 2 and st.status == "active"


def test_fold_report_is_done(ledger):
    add(ledger, EventKind.job_created, {"goal": "g"})
    add(ledger, EventKind.report, {"report": {"lines": [], "at_risk": ["x"]}})
    st = fold(ledger.events("j1"))
    assert st.status == "done" and st.report.at_risk == ["x"]


def test_fold_ignores_other_kinds_and_restart(ledger):
    add(ledger, EventKind.job_created, {"goal": "g"})
    add(ledger, EventKind.restart, {})
    add(ledger, EventKind.memory_write, {"anything": 1})
    assert fold(ledger.events("j1")).status == "planning"


def test_fold_rejects_two_jobs_and_does_not_mutate(ledger):
    add(ledger, EventKind.job_created, {"goal": "g"}, job="j1")
    add(ledger, EventKind.job_created, {"goal": "h"}, job="j2")
    with pytest.raises(ValueError):
        fold(ledger.events())
    intent_events(ledger)
    events = ledger.events("j1")
    snapshot = [e.model_copy(deep=True) for e in events]
    fold(events)
    assert events == snapshot


def test_fold_refused_status(ledger):
    add(ledger, EventKind.job_created, {"goal": "Pay invoice #442"})
    st = fold(ledger.events("j1"))
    assert st.refused is False and st.status == "planning"
    refusal = {**ESC, "about": "job_scope", "reason": "out_of_scope:payment", "confidence": 1.0}
    add(ledger, EventKind.escalation, {"escalation": refusal}, 1)
    st = fold(ledger.events("j1"))
    assert st.refused is True and st.status == "blocked_on_human"
    # a later decision does not unblock a refused job (unlike llm_output_invalid)
    add(ledger, EventKind.decision, {"decision": {"waits": [WAIT]}}, 2)
    assert fold(ledger.events("j1")).status == "blocked_on_human"
    # a report still wins (done is terminal)
    add(ledger, EventKind.report, {"report": {"lines": [], "at_risk": []}}, 3)
    assert fold(ledger.events("j1")).status == "done"


def test_fold_other_escalation_reasons_do_not_refuse(ledger):
    add(ledger, EventKind.job_created, {"goal": "g"})
    for reason in ("gate:out_of_scope_action", "fraud_guard:bank_change", "out_of_scope"):
        add(ledger, EventKind.escalation, {"escalation": {**ESC, "reason": reason}})
    assert fold(ledger.events("j1")).refused is False


def test_fold_scope_override_clears_refused(ledger):
    add(ledger, EventKind.job_created, {"goal": "Pay invoice #442"})
    refusal = {**ESC, "about": "job_scope", "reason": "out_of_scope:payment", "confidence": 1.0}
    add(ledger, EventKind.escalation, {"escalation": refusal}, 1)
    assert fold(ledger.events("j1")).refused
    add(ledger, EventKind.engine_note, {"scope_override": {"by": "lee", "note": "AP ok"}}, 2)
    st = fold(ledger.events("j1"))
    assert not st.refused and st.scope_overridden and st.status == "planning"
    # an out_of_scope escalation after the override does not re-refuse the job
    add(ledger, EventKind.escalation, {"escalation": {**refusal, "about": "x"}}, 3)
    assert not fold(ledger.events("j1")).refused


def _plan_ev(ledger, ids, composed):
    steps = [{"id": i, "description": d, "status": "todo"} for i, d in ids]
    p = {"plan": {"steps": steps}}
    if composed is not None:
        p["jobspec"] = {"steps": composed}
    add(ledger, EventKind.job_created, {"goal": "g"})
    add(ledger, EventKind.plan_proposed, p)


def test_fold_composed_chase_not_done_until_later_step_runs(ledger):
    _plan_ev(ledger, [("step-1", "chase {}"), ("step-2", "report {}")], [{}, {}])
    seq = ledger.events("j1")[-1].seq
    add(ledger, EventKind.specialist_call, {"name": "chase", "cascade_id": f"CAS-{seq}", "key": "0"})
    assert [s.status for s in fold(ledger.events("j1")).plan.steps] == ["todo", "todo"]
    add(ledger, EventKind.specialist_call, {"name": "x", "cascade_id": f"CAS-{seq}", "key": "1"})
    assert fold(ledger.events("j1")).plan.steps[0].status == "done"


def test_fold_step_prefixed_ids_need_composed_marker(ledger):
    _plan_ev(ledger, [("step-check-late", "x")], None)  # planner plan, no jobspec
    assert fold(ledger.events("j1")).plan.steps[0].status == "todo"

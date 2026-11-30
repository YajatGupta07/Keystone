"""End-to-end scenario runs on the virtual clock (FakeProvider, no network)."""

from datetime import datetime
from pathlib import Path

import pytest

from buzzers_blaster.harness.runner import RunResult, run_scenario
from buzzers_blaster.harness.scenario import TimedEvent, load_scenario
from buzzers_blaster.llm.gateway import FakeProvider, Gateway
from buzzers_blaster.runtime.ledger import EventKind, Ledger
from buzzers_blaster.testing.fake_policy import a3_fake_responder
from buzzers_blaster.world.service import AGENT_ID
from buzzers_blaster.world.store import WorldStore

A3 = Path(__file__).resolve().parents[2] / "scenarios" / "A3-late-submittals.yaml"


def gateways() -> tuple[Gateway, Gateway]:
    def gw() -> Gateway:
        return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})

    return gw(), gw()


def run(workdir: Path, crash_at: str | None = None, scenario=None) -> RunResult:
    planner, extractor = gateways()
    return run_scenario(
        scenario or load_scenario(A3),
        workdir=workdir,
        planner=planner,
        extractor=extractor,
        crash_at=crash_at,
    )


def outbound(workdir: Path) -> list[dict]:
    store = WorldStore(workdir / "world.db")
    try:
        return [m for m in store.query("message") if m["from_party"] == AGENT_ID]
    finally:
        store.close()


def ledger_events(workdir: Path, job_id: str):
    ledger = Ledger(workdir / "ledger.db")
    try:
        return ledger.events(job_id)
    finally:
        ledger.close()


@pytest.fixture(scope="module")
def clean(tmp_path_factory) -> tuple[RunResult, Path]:
    workdir = tmp_path_factory.mktemp("clean")
    return run(workdir), workdir


def test_a3_clean_run_passes_checkpoints(clean):
    result, workdir = clean
    assert result.checkpoints.failed == []
    assert result.checkpoints.score == 1.0
    assert "expected_escalation:S-263353-01" in result.checkpoints.passed
    assert result.final_state.status == "done"
    assert result.final_state.report is not None
    assert result.final_state.report.at_risk == ["S-262300-01", "S-263213-01"]
    assert result.restarts == 0
    assert result.llm_calls and all(c["provider"] == "fake" for c in result.llm_calls)

    # The expected timeline: first chases sent day 0 11:00, STEADY's second chase Thursday
    # 13:00, STEADY escalated by Monday 2027-01-18 (well inside day+8).
    steady = sorted(
        (m for m in outbound(workdir) if m["to_party"] == "V-STEADY"), key=lambda m: m["sent_at"]
    )
    assert [m["sent_at"] for m in steady] == ["2027-01-11T11:00:00", "2027-01-14T13:00:00"]
    escalations = [
        e for e in ledger_events(workdir, result.job_id) if e.kind is EventKind.escalation
    ]
    assert [e.payload["escalation"]["about"] for e in escalations] == ["S-263353-01"]
    assert escalations[0].sim_time == datetime(2027, 1, 18, 13, 0)


def test_a3_default_policies_allow_the_cadence(clean):
    """R44: with POL-CADENCE-1/-2 active, every A3 chase passes. STEADY's second chase is
    decided Thu 2027-01-14 11:00, exactly Mon 11:00 + 3 business days, so it is allowed."""
    result, workdir = clean
    evals = [e for e in ledger_events(workdir, result.job_id) if e.kind is EventKind.policy_eval]
    assert {e.payload["step_id"] for e in evals} == {
        "chase-V-DYNAGEN", "chase-V-STEADY", "chase-V-VOLTA",
        "chase-V-DYNAGEN-2", "chase-V-STEADY-2",
    }  # fmt: skip
    assert all(
        v["verdict"] == "pass" and v["rule_id"] in ("POL-CADENCE-1", "POL-CADENCE-2")
        for e in evals
        for v in e.payload["verdicts"]
    )
    second = next(e for e in evals if e.payload["step_id"] == "chase-V-STEADY-2")
    assert second.sim_time == datetime(2027, 1, 14, 11, 0)
    assert not any(e.reason.startswith("gate:policy:") for e in result.final_state.escalations)


def test_a3_crash_after_second_steady_intent_not_blocked_by_policy(clean, tmp_path):
    """Die right after the 5th chase intent (STEADY's second) is recorded. The restart
    resubmits it; the policy is not re-evaluated against the intent itself."""
    _, clean_dir = clean
    result = run(tmp_path, crash_at="after_intent:send_email#5")
    assert result.restarts == 1
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    assert {(m["to_party"], m["subject"]) for m in outbound(tmp_path)} == {
        (m["to_party"], m["subject"]) for m in outbound(clean_dir)
    }
    assert not any(e.reason.startswith("gate:policy:") for e in result.final_state.escalations)


def test_a3_invariants_clean(clean):
    result, workdir = clean
    assert result.invariants.violations == []
    # every outbound send went through an approval first
    events = ledger_events(workdir, result.job_id)
    assert sum(e.kind is EventKind.approval_granted for e in events) == len(outbound(workdir))


def test_a3_crash_mid_send_same_outbound_as_clean_run(clean, tmp_path):
    _, clean_dir = clean
    result = run(tmp_path, crash_at="after_execute:send_email#2")
    assert result.restarts == 1
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    sent = [(m["to_party"], m["subject"]) for m in outbound(tmp_path)]
    assert len(sent) == len(set(sent))  # nothing sent twice
    assert set(sent) == {(m["to_party"], m["subject"]) for m in outbound(clean_dir)}
    kinds = [e.kind for e in ledger_events(tmp_path, result.job_id)]
    assert kinds.count(EventKind.restart) == 1
    assert EventKind.reconcile in kinds  # the dead send was confirmed, not resent


def test_a3_crash_after_intent(clean, tmp_path):
    """Die right after the engine records its first Tier-1 apply intent (Volta's reply)."""
    _, clean_dir = clean
    result = run(tmp_path, crash_at="after_intent:update_record#1")
    assert result.restarts == 1
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    assert {(m["to_party"], m["subject"]) for m in outbound(tmp_path)} == {
        (m["to_party"], m["subject"]) for m in outbound(clean_dir)
    }
    store = WorldStore(tmp_path / "world.db")
    try:
        history = store.get("submittal", "S-262300-01")["history"]
    finally:
        store.close()
    assert len(history) == 1  # applied exactly once after the restart


def test_a3_crash_after_intent_send_email(clean, tmp_path):
    """Die right after the 2nd chase intent is recorded, before its approval is requested.
    The restart wake must finish it (ruling R22): the same mail goes out, once."""
    _, clean_dir = clean
    result = run(tmp_path, crash_at="after_intent:send_email#2")
    assert result.restarts == 1
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    assert {(m["to_party"], m["subject"]) for m in outbound(tmp_path)} == {
        (m["to_party"], m["subject"]) for m in outbound(clean_dir)
    }


def test_crash_point_event_restarts_from_disk(clean, tmp_path):
    _, clean_dir = clean
    scenario = load_scenario(A3).model_copy(
        update={"events": [TimedEvent(at="day+2 10:00", kind="crash_point")]}
    )
    result = run(tmp_path, scenario=scenario)
    assert result.restarts == 1
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    assert sorted((m["to_party"], m["subject"]) for m in outbound(tmp_path)) == sorted(
        (m["to_party"], m["subject"]) for m in outbound(clean_dir)
    )


def test_mail_outage_is_retried_without_duplicates(tmp_path):
    scenario = load_scenario(A3).model_copy(
        update={
            "events": [
                TimedEvent(at="day+0 11:00", kind="fault", data={"tool": "mail_send", "count": 1})
            ]
        }
    )
    result = run(tmp_path, scenario=scenario)
    events = ledger_events(tmp_path, result.job_id)
    assert [e.payload["error"] for e in events if e.kind is EventKind.effect_failed] == [
        "tool_unavailable"
    ]
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    sent = [(m["to_party"], m["subject"]) for m in outbound(tmp_path)]
    assert len(sent) == len(set(sent)) == 5


def test_duplicate_delivery_event_no_double_update(tmp_path):
    scenario = load_scenario(A3)
    # M-0004 is Volta's reply (day+2 10:00), after the three first chases M-0001..M-0003.
    scenario = scenario.model_copy(
        update={
            "events": [
                TimedEvent(
                    at="day+2 12:00", kind="duplicate_delivery", data={"message_id": "M-0004"}
                )
            ]
        }
    )
    result = run(tmp_path, scenario=scenario)

    store = WorldStore(tmp_path / "world.db")
    try:
        reply = store.get("message", "M-0004")
        deliveries = [
            e
            for e in store.events()
            if e.kind == "message_delivered" and e.payload["message"]["id"] == "M-0004"
        ]
        histories = {
            sid: store.get("submittal", sid)["history"] for sid in ("S-262300-01", "S-262413-01")
        }
    finally:
        store.close()
    assert reply["from_party"] == "V-VOLTA"
    assert len(deliveries) == 2  # the duplicate really was delivered
    assert all(len(h) == 1 for h in histories.values())  # ...but applied once
    observations = [
        e
        for e in ledger_events(tmp_path, result.job_id)
        if e.kind is EventKind.observation and e.payload["message_id"] == "M-0004"
    ]
    assert len(observations) == 1
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []

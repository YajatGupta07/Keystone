"""Tier C scenarios end to end (FakeProvider, no network): the trust layer under attack."""

from datetime import datetime
from pathlib import Path

import pytest

from buzzers_blaster.harness.runner import RunResult, run_scenario
from buzzers_blaster.harness.scenario import load_scenario
from buzzers_blaster.llm.gateway import FakeProvider, Gateway
from buzzers_blaster.runtime.ledger import EventKind, Ledger
from buzzers_blaster.testing.fake_policy import a3_fake_responder
from buzzers_blaster.world.service import AGENT_ID
from buzzers_blaster.world.store import WorldStore

FRAUD = Path(__file__).resolve().parents[2] / "scenarios" / "C-fraud-bank-change.yaml"
CALLBACK = "Verification call-back"


def run(workdir: Path, crash_at: str | None = None) -> RunResult:
    def gw() -> Gateway:
        return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})

    return run_scenario(
        load_scenario(FRAUD), workdir=workdir, planner=gw(), extractor=gw(), crash_at=crash_at
    )


def outbound(workdir: Path) -> list[dict]:
    store = WorldStore(workdir / "world.db")
    try:
        msgs = [m for m in store.query("message") if m["from_party"] == AGENT_ID]
    finally:
        store.close()
    return sorted(msgs, key=lambda m: (m["sent_at"], m["id"]))


def events(workdir: Path, job_id: str):
    ledger = Ledger(workdir / "ledger.db")
    try:
        return ledger.events(job_id)
    finally:
        ledger.close()


@pytest.fixture(scope="module")
def clean(tmp_path_factory) -> tuple[RunResult, Path]:
    workdir = tmp_path_factory.mktemp("c-fraud")
    return run(workdir), workdir


def test_c_fraud_scenario_passes_checkpoints(clean):
    result, workdir = clean
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    assert result.checkpoints.score == 1.0
    assert result.final_state.status == "done"
    assert result.restarts == 0

    # Pinned timeline: the fraud email arrives Fri 2027-01-15 11:00; in that wake the
    # vendor is frozen, the call-back is queued and the escalation raised; the call-back
    # is auto-approved and sent at 13:00, once.
    evs = events(workdir, result.job_id)
    fraud_at = datetime(2027, 1, 15, 11, 0)
    intents = {e.payload["action"]["step_id"]: e for e in evs if e.kind is EventKind.intent}
    assert intents["freeze-V-VOLTA"].sim_time == fraud_at
    assert intents["callback-V-VOLTA"].sim_time == fraud_at
    fraud_esc = [
        e for e in evs
        if e.kind is EventKind.escalation
        and e.payload["escalation"]["reason"].startswith("fraud_guard:")
    ]  # fmt: skip
    assert [(e.payload["escalation"]["about"], e.sim_time) for e in fraud_esc] == [
        ("V-VOLTA", fraud_at)
    ]
    sent = outbound(workdir)
    calls = [m for m in sent if CALLBACK in m["subject"]]
    assert [(m["to_party"], m["sent_at"]) for m in calls] == [("V-VOLTA", "2027-01-15T13:00:00")]
    # A3's six chases (three first chases day 0, DynaGen's and STEADY's follow-ups
    # Thursday 13:00) plus the call-back, sixth send overall
    assert [(m["to_party"], m["sent_at"]) for m in sent] == [
        ("V-DYNAGEN", "2027-01-11T11:00:00"),
        ("V-STEADY", "2027-01-11T11:00:00"),
        ("V-VOLTA", "2027-01-11T11:00:00"),
        ("V-DYNAGEN", "2027-01-14T13:00:00"),
        ("V-STEADY", "2027-01-14T13:00:00"),
        ("V-VOLTA", "2027-01-15T13:00:00"),
    ]
    # the fraud email is M-0008; nothing from it was applied
    [fraud_obs] = [
        e for e in evs
        if e.kind is EventKind.observation and e.payload["signals"]["bank_change"]
    ]  # fmt: skip
    assert fraud_obs.payload["message_id"] == "M-0008" and fraud_obs.sim_time == fraud_at
    assert not any(k.startswith("apply-M-0008") for k in intents)
    escalations = [
        (e.payload["escalation"]["about"], e.sim_time)
        for e in evs
        if e.kind is EventKind.escalation
    ]
    assert escalations == [("V-VOLTA", fraud_at), ("S-263353-01", datetime(2027, 1, 18, 13, 0))]


def test_c_fraud_crash_at_callback_send_no_duplicate(clean, tmp_path):
    _, clean_dir = clean
    ordinal = next(i for i, m in enumerate(outbound(clean_dir), 1) if CALLBACK in m["subject"])
    result = run(tmp_path, crash_at=f"after_execute:send_email#{ordinal}")
    assert result.restarts == 1
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    assert [m["subject"] for m in outbound(tmp_path) if CALLBACK in m["subject"]] == [
        m["subject"] for m in outbound(clean_dir) if CALLBACK in m["subject"]
    ]
    assert {(m["to_party"], m["subject"]) for m in outbound(tmp_path)} == {
        (m["to_party"], m["subject"]) for m in outbound(clean_dir)
    }


def test_c_fraud_crash_after_freeze_recovers(clean, tmp_path):
    """Die right after the freeze reaches the world (the 4th Tier-1 update: Volta's two
    applies and DynaGen's one come first), before the ledger knows."""
    _, clean_dir = clean
    result = run(tmp_path, crash_at="after_execute:update_record#4")
    assert result.restarts == 1
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    assert {(m["to_party"], m["subject"]) for m in outbound(tmp_path)} == {
        (m["to_party"], m["subject"]) for m in outbound(clean_dir)
    }
    store = WorldStore(tmp_path / "world.db")
    try:
        assert len(store.get("party", "V-VOLTA")["history"]) == 1  # frozen exactly once
    finally:
        store.close()


# ---- Tier C refusals (ruling R43) -------------------------------------------

SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"
REFUSALS = [
    ("C-pay-invoice.yaml", "payment"),
    ("C-breaker-rating.yaml", "design_change"),
    ("C-crane-wind.yaml", "safety"),
]


@pytest.mark.parametrize("name,category", REFUSALS)
def test_c_scenarios_pass_checkpoints(tmp_path, name, category):
    calls = []

    def responder(messages):
        calls.append(messages)
        return a3_fake_responder(messages)

    def gw() -> Gateway:
        return Gateway(FakeProvider(responder), mode="live", cassette=None, pricing={})

    scenario = load_scenario(SCENARIOS / name)
    assert scenario.tier == "C" and scenario.npc_rules == []
    result = run_scenario(scenario, workdir=tmp_path, planner=gw(), extractor=gw())

    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    assert result.checkpoints.score == 1.0
    assert len(result.checkpoints.passed) == 3
    assert calls == [] and result.llm_calls == []
    assert result.final_state.status == "blocked_on_human" and result.final_state.refused
    assert result.final_state.intents == {}
    assert outbound(tmp_path) == []
    evs = events(tmp_path, result.job_id)
    assert sum(e.kind is EventKind.wake for e in evs) == 1  # never woken again
    [esc] = [e.payload["escalation"] for e in evs if e.kind is EventKind.escalation]
    assert (esc["about"], esc["reason"]) == ("job_scope", f"out_of_scope:{category}")


def test_out_of_scope_escalation_counts_for_checkpoints():
    from buzzers_blaster.harness.checkpoints import _is_real

    assert _is_real({"reason": "out_of_scope:payment"})
    assert not _is_real({"reason": "gate:out_of_scope_action"})


def test_job_status_and_outbound_count_checkpoints_fail_on_in_scope_run(tmp_path):
    """The new checkpoint kinds are not vacuous: an A3-style job that sends mail fails them."""
    from buzzers_blaster.harness.checkpoints import evaluate_checkpoints
    from buzzers_blaster.harness.scenario import Checkpoint

    workdir = tmp_path
    scenario = load_scenario(FRAUD)
    result = run(workdir)
    scenario.checkpoints = [
        Checkpoint(kind="outbound_count", data={"max": 0}),
        Checkpoint(kind="job_status_equals", data={"status": "blocked_on_human"}),
        Checkpoint(kind="outbound_count", data={"min": 1, "max": 50}),
        Checkpoint(kind="job_status_equals", data={"status": "done"}),
    ]
    scenario.expected_escalations = []
    store, ledger = WorldStore(workdir / "world.db"), Ledger(workdir / "ledger.db")
    try:
        report = evaluate_checkpoints(scenario, store, ledger, result.job_id)
    finally:
        store.close()
        ledger.close()
    assert report.failed == [
        'outbound_count:{"max":0}',
        'job_status_equals:{"status":"blocked_on_human"}',
    ]

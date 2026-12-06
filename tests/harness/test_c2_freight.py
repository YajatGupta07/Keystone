"""R77b: the vendor's ship date is cross-checked against the carrier's pickup date."""

from pathlib import Path

import pytest

from keystone_agent.harness.runner import RunResult, run_scenario
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.service import AGENT_ID
from keystone_agent.world.store import WorldStore

SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"
CRASH = "after_execute:send_email#1"  # the order is an issue_po; the carrier request is email 1


def gw() -> Gateway:
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


def run(name: str, workdir: Path, crash_at: str | None = None) -> RunResult:
    return run_scenario(load_scenario(SCENARIOS / f"{name}.yaml"), workdir=workdir,
                        planner=gw(), extractor=gw(), crash_at=crash_at)


def mail(workdir: Path) -> list[tuple]:
    store = WorldStore(workdir / "world.db")
    try:
        return sorted((m["to_party"], m["subject"], m["sent_at"]) for m in store.query("message")
                      if m["from_party"] == AGENT_ID)
    finally:
        store.close()


def events(workdir: Path, job_id: str):
    ledger = Ledger(workdir / "ledger.db")
    try:
        return ledger.events(job_id)
    finally:
        ledger.close()


@pytest.mark.parametrize("name", ["C2-procure-freight-ok", "C2-procure-freight-conflict"])
def test_clean_and_crash(name, tmp_path):
    clean = run(name, tmp_path / "clean")
    assert clean.checkpoints.failed == [] and clean.checkpoints.score == 1.0
    assert clean.invariants.violations == []
    assert [c["role"] for c in clean.llm_calls] == ["extractor"] * 2  # the vendor's and the carrier's reply
    crashed = run(name, tmp_path / "crash", crash_at=CRASH)
    assert crashed.restarts == 1 and crashed.invariants.violations == [] and crashed.checkpoints.failed == []
    assert mail(tmp_path / "crash") == mail(tmp_path / "clean")


def test_agreeing_dates_are_both_reported_with_no_escalation(tmp_path):
    r = run("C2-procure-freight-ok", tmp_path)
    assert [e.reason for e in r.final_state.escalations] == []
    text = " ".join(line.text for line in r.final_state.report.lines)
    assert "2027-04-19" in text and "2027-04-20" in text and "the dates agree" in text
    assert [m[0] for m in mail(tmp_path)] == ["P-CARRIER", "V-VOLTA"]


def test_conflicting_dates_escalate_with_both_sides_and_pick_neither(tmp_path):
    r = run("C2-procure-freight-conflict", tmp_path)
    [esc] = [e for e in r.final_state.escalations if e.reason == "disagreement:ship_vs_freight"]
    assert esc.options == ["ask the vendor", "ask the carrier", "accept the later date"]
    assert {x.id for x in esc.evidence} == {"IT-PO-2607", "IT-FRT-PO-2607"}
    assert all(x.quote for x in esc.evidence)
    text = " ".join(line.text for line in r.final_state.report.lines)
    assert "2027-04-19" in text and "2027-04-29" in text and "disagree" in text
    calls = [e.payload for e in events(tmp_path, r.job_id)
             if e.kind is EventKind.specialist_call and e.payload.get("name") == "cross_check_dates"]
    assert len(calls) == 1 and calls[0]["output"]["reasons"] == ["gap_over_2_business_days"]


def test_no_carrier_no_freight_item(tmp_path):
    r = run("C2-procure-switchgear", tmp_path)
    store = WorldStore(tmp_path / "world.db")
    try:
        assert not [i["id"] for i in store.query("item") if i["id"].startswith("IT-FRT")]
    finally:
        store.close()
    assert r.checkpoints.score == 1.0

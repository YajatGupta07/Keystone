"""Commitment strength end to end (ruling R48): A3 with Volta's promise hedged.

FakeProvider only. The fake extractor grades the commitment from the text it is given, the
engine applies the hedged date with ``promised_firm=False``, and the result is the same,
applied once, clean and under a crash right after the apply.
"""

import json
from pathlib import Path

import pytest

from keystone_agent.harness.runner import RunResult, run_scenario
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.service import AGENT_ID
from keystone_agent.world.store import WorldStore

A3 = Path(__file__).resolve().parents[2] / "scenarios" / "A3-late-submittals.yaml"
HEDGED = (
    "Hi Lee, apologies for the delay. We are targeting 2027-01-15 for S-262300-01 and "
    "S-262413-01. Regards, Ana (Volta Switchgear, synthetic)"
)


def gw() -> Gateway:
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


def run(workdir: Path, crash_at: str | None = None) -> RunResult:
    scenario = load_scenario(A3)
    volta = next(r for r in scenario.npc_rules if r.party_id == "V-VOLTA")
    volta.replies[0].body = HEDGED
    return run_scenario(scenario, workdir=workdir, planner=gw(), extractor=gw(), crash_at=crash_at)


def snapshot(workdir: Path) -> tuple[list, dict, dict]:
    store = WorldStore(workdir / "world.db")
    try:
        mail = sorted(
            (m["to_party"], m["subject"]) for m in store.query("message")
            if m["from_party"] == AGENT_ID
        )
        subs = {sid: store.get("submittal", sid) for sid in ("S-262300-01", "S-262413-01")}
    finally:
        store.close()
    ledger = Ledger(workdir / "ledger.db")
    try:
        applies = {}
        for e in ledger.events():
            if e.kind is EventKind.intent and e.payload["action"]["step_id"].startswith("apply-"):
                applies[e.payload["key"]] = e.payload["action"]["args"]["patch"]
    finally:
        ledger.close()
    return mail, subs, applies


@pytest.fixture(scope="module")
def clean(tmp_path_factory) -> tuple[RunResult, Path]:
    workdir = tmp_path_factory.mktemp("hedged")
    return run(workdir), workdir


def test_hedged_promise_applied_not_firm_and_still_at_risk(clean):
    result, workdir = clean
    assert result.invariants.violations == []
    _, subs, _ = snapshot(workdir)
    for sub in subs.values():
        assert sub["promised_date"] == "2027-01-15" and sub["promised_firm"] is False
        assert [h["patch"]["promised_firm"] for h in sub["history"]] == [False]
    assert "S-262300-01" in result.final_state.report.at_risk


def test_hedged_apply_is_crash_safe(clean, tmp_path):
    _, clean_dir = clean
    result = run(tmp_path, crash_at="after_execute:update_record#1")
    assert result.restarts >= 1
    assert result.invariants.violations == []
    assert snapshot(tmp_path)[0] == snapshot(clean_dir)[0]  # same mail
    _, subs, applies = snapshot(tmp_path)
    for sub in subs.values():
        assert sub["promised_firm"] is False and len(sub["history"]) == 1  # applied once
    assert applies == snapshot(clean_dir)[2]  # same keys and patches


def test_hedged_date_is_reported_tentative(tmp_path):
    def quiet_responder(messages):  # the planner's report names only escalated ids
        out = json.loads(a3_fake_responder(messages))
        if out.get("report"):
            out["report"]["lines"] = [x for x in out["report"]["lines"] if x["text"].endswith("escalated")]
        return json.dumps(out)

    scenario = load_scenario(A3)
    volta = next(r for r in scenario.npc_rules if r.party_id == "V-VOLTA")
    volta.replies[0].body = HEDGED
    planner = Gateway(FakeProvider(quiet_responder), mode="live", cassette=None, pricing={})
    result = run_scenario(scenario, workdir=tmp_path, planner=planner, extractor=gw())
    texts = [line.text for line in result.final_state.report.lines]
    assert any(t.startswith("S-262300-01: ") and "(tentative)" in t for t in texts)
    assert any(t.startswith("S-262300-01 is at risk: the tentative") for t in texts)

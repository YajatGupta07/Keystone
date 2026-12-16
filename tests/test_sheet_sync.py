"""Sheet write-back reads real ledger facts: a scripted A3 run, FakeProvider, no network."""
from pathlib import Path

from keystone_agent.harness.runner import run_scenario
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.sheet_sync import plan_sync, recorded_facts
from keystone_agent.story import load_run
from keystone_agent.testing.fake_policy import a3_fake_responder

SCENARIOS = Path(__file__).resolve().parents[1] / "scenarios"


def _gw() -> Gateway:
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


def test_facts_come_only_from_applied_update_records(tmp_path):
    run_scenario(load_scenario(SCENARIOS / "A3-late-submittals.yaml"), workdir=tmp_path,
                 planner=_gw(), extractor=_gw())
    facts = recorded_facts(tmp_path)
    assert facts, "the A3 run applies vendor promises"
    events = load_run(tmp_path)["events"]
    applied = {e["payload"]["key"] for e in events if e["kind"] in ("effect_executed", "effect_confirmed")}
    seqs = {e["seq"] for e in events if e["kind"] in ("effect_executed", "effect_confirmed")}
    assert applied
    for sid, fields in facts.items():
        for field, (value, seq) in fields.items():
            assert field in ("promised_date", "status") and value and seq in seqs
    sid = next(iter(facts))
    changes, _ = plan_sync([["Submittal No"], [sid]], "A1:Z", facts)
    assert {c.value for c in changes} >= {v for v, _ in facts[sid].values()}

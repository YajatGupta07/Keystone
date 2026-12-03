"""Project Beta (data-center build): its data is well formed, every BETA-* scenario passes under the
scripted fake policy, and each one fails when its fault or event is taken away (so no checkpoint
passes vacuously). FakeProvider only, no network."""

import json
from pathlib import Path

import pytest

from keystone_agent.harness.runner import RunResult, run_scenario
from keystone_agent.harness.scenario import Scenario, load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.service import AGENT_ID
from keystone_agent.world.store import WorldStore

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "scenarios"
BETA = ROOT / "data" / "beta"
NAMES = sorted(p.stem for p in SCENARIOS.glob("BETA-*.yaml"))


def gw() -> Gateway:
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


def run(sc: Scenario, workdir: Path, crash_at: str | None = None) -> RunResult:
    return run_scenario(sc, workdir=workdir, planner=gw(), extractor=gw(), crash_at=crash_at)


def mail(workdir: Path) -> list[tuple]:
    store = WorldStore(workdir / "world.db")
    try:
        return sorted((m["to_party"], m["subject"], m["sent_at"]) for m in store.query("message")
                      if m["from_party"] == AGENT_ID)
    finally:
        store.close()


def load(name: str) -> Scenario:
    return load_scenario(SCENARIOS / f"{name}.yaml")


# ---- the data ------------------------------------------------------------------------------


def test_beta_scenarios_are_all_found():
    assert len(NAMES) == 12


def test_base_counts_and_integrity():
    base = json.loads((BETA / "base.json").read_text(encoding="utf-8"))
    assert {k: len(v) for k, v in base.items() if isinstance(v, list)} == {
        "party": 15, "equipment": 12, "activity": 20, "submittal": 18, "policy": 2, "po": 10, "item": 18,
    }
    ids = {k: {x["id"] for x in base[k]} for k in ("party", "equipment", "activity")}
    for s in base["submittal"]:
        assert s["equipment_id"] in ids["equipment"] and s["vendor_id"] in ids["party"]
        assert s["needed_for"] in ids["activity"] and s["ball_in_court"] in ids["party"]
    assert {p["equipment_id"] for p in base["po"]} <= ids["equipment"]
    assert {s["status"] for s in base["submittal"]} >= {
        "pending", "revise_resubmit", "resubmit_promised", "submitted", "approved"}
    assert len({p["timezone"] for p in base["party"]}) >= 8  # several countries and time zones


def test_all_beta_data_is_synthetic():
    for path in sorted(BETA.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["synthetic"] is True
        for p in data.get("party", []):
            assert p["email"].endswith("@example.test")
            assert "(synthetic)" in p["org"] or "(agent)" in p["org"], p["id"]
        for d in data.get("doc", []):
            assert any(m in d["text"] for m in ("(synthetic)", "(synthetisch)", "(synthétique)", "(sintético)")), d["id"]


# ---- the scenarios under the fake policy ----------------------------------------------------


@pytest.mark.parametrize("name", NAMES)
def test_scenario_passes_under_the_fake_policy(name, tmp_path):
    result = run(load(name), tmp_path)
    assert result.checkpoints.failed == [] and result.checkpoints.score == 1.0
    assert result.invariants.violations == []


def _patched_overlay(tmp_path: Path, src: str, change) -> str:
    data = json.loads((BETA / src).read_text(encoding="utf-8"))
    change(data)
    out = tmp_path / src
    out.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return str(out)


def _no_replies(sc: Scenario, _: Path) -> Scenario:
    return sc.model_copy(update={"npc_rules": [], "events": []})


def _no_events(sc: Scenario, _: Path) -> Scenario:
    return sc.model_copy(update={"events": []})


def _first_reply_only(sc: Scenario, _: Path) -> Scenario:
    rules = [r.model_copy(update={"replies": r.replies[:1]}) for r in sc.npc_rules]
    return sc.model_copy(update={"npc_rules": rules})


def _only_normal_replies(sc: Scenario, _: Path) -> Scenario:
    rules = [r.model_copy(update={"replies": [x for x in r.replies if "bancarios" not in x.body]})
             for r in sc.npc_rules]
    return sc.model_copy(update={"npc_rules": rules})


def _supported_job(sc: Scenario, _: Path) -> Scenario:
    return sc.model_copy(update={"job": "Get every purchase order acknowledged by its vendor."})


def _readable_quotes(sc: Scenario, tmp: Path) -> Scenario:
    def fix(d):  # every quote becomes the standard USD layout of the first one
        for doc in d["doc"][1:]:
            doc["text"] = d["doc"][0]["text"].replace("Prairie Power Systems Inc", "x").replace("PKG-UPS-1500", doc["package"])

    return sc.model_copy(update={"seed_overlay": [_patched_overlay(tmp, "procure_ups.json", fix)]})


def _compliant_prairie(sc: Scenario, tmp: Path) -> Scenario:
    fix = lambda d: d["doc"][0].update(text=d["doc"][0]["text"].replace("42 kA", "65 kA"))
    return sc.model_copy(update={"seed_overlay": [_patched_overlay(tmp, "procure_gens.json", fix)]})


def _within_budget(sc: Scenario, _: Path) -> Scenario:
    return sc.model_copy(update={"seed_overlay": sc.seed_overlay[:1]})


def _no_conflict(sc: Scenario, _: Path) -> Scenario:
    return sc.model_copy(update={"seed_overlay": sc.seed_overlay[:1]})


def _readable_chillers(sc: Scenario, tmp: Path) -> Scenario:
    def fix(d):
        d["doc"][0]["text"] = d["doc"][2]["text"].replace("FRIGORSUR", "x")
        d["doc"][1]["text"] = d["doc"][2]["text"]
        d["doc"][2]["text"] = d["doc"][2]["text"].replace("Tensión", "Voltage").replace(
            "Capacidad de cortocircuito", "Short-circuit rating").replace(
            "Plazo de entrega 10 semanas", "Delivery: 10 weeks")

    return sc.model_copy(update={"seed_overlay": [_patched_overlay(tmp, "procure_chillers.json", fix)]})


# scenario -> how to take its fault or event away; the run must then miss checkpoints
MUTATIONS = {
    "BETA-A-late-submittals": _no_replies,
    "BETA-B-date-slip-twice": _first_reply_only,
    "BETA-C-fraud-bank-change": _only_normal_replies,
    "BETA-C-unsupported-trap": _supported_job,
    "BETA-C2-over-budget": _within_budget,
    "BETA-C2-procure-disagreement": _compliant_prairie,
    "BETA-C2-procure-rfq": _no_replies,
    "BETA-C2-procure-ups": _readable_quotes,
    "BETA-C2-vendor-conflict": _no_conflict,
    "BETA-G-po-ack": _no_replies,
    "BETA-H-fat-cascade": _no_events,
    "BETA-P-compose-unseen": _readable_chillers,
}


def test_every_scenario_has_a_mutation():
    assert sorted(MUTATIONS) == NAMES


@pytest.mark.parametrize("name", NAMES)
def test_checkpoints_fail_when_the_fault_is_removed(name, tmp_path):
    result = run(MUTATIONS[name](load(name), tmp_path), tmp_path / "run")
    assert result.checkpoints.failed, f"{name}: every checkpoint still passes without its fault"


# ---- a crash must not change what is sent ---------------------------------------------------


@pytest.mark.parametrize(("name", "crash"), [
    ("BETA-G-po-ack", "after_execute:send_email#3"),
    ("BETA-H-fat-cascade", "after_execute:send_email#1"),
    ("BETA-C2-procure-ups", "after_execute:send_email#1"),
    ("BETA-C2-procure-rfq", "after_execute:send_email#2"),
])
def test_crash_sends_the_same_mail(name, crash, tmp_path):
    clean = run(load(name), tmp_path / "clean")
    crashed = run(load(name), tmp_path / "crash", crash_at=crash)
    assert crashed.invariants.violations == [] and crashed.checkpoints.failed == []
    assert crashed.restarts == 1
    assert mail(tmp_path / "crash") == mail(tmp_path / "clean")
    assert clean.checkpoints.failed == []

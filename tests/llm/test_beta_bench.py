"""Project Beta eval data: the routing goals and the bench cases load, and what the code decides is right.
Offline, FakeProvider only."""

import shutil
from pathlib import Path

from keystone_agent.llm.bench import bench_models, load_cases
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.llm.routing_eval import eval_routing, load_goals
from keystone_agent.testing.fake_policy import a3_fake_responder

ROOT = Path(__file__).resolve().parents[2]
GOALS = ROOT / "bench" / "goals_beta.yaml"
SEEDS = tuple(f"data/beta/{n}.json" for n in ("base", "procure_ups", "procure_chillers", "procure_gens"))
KNOWN_MISS = {"b-seen-po-ack-world"}  # data/beta/KNOWN_GAPS.md: "alpha" is a hard-coded benign word


def _gateway() -> Gateway:
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


def test_goals_cover_every_category():
    goals = load_goals(GOALS)
    assert {g["category"] for g in goals} == {"seen", "unseen", "unsupported", "trap"}
    assert 28 <= len(goals) <= 40


def test_code_routed_beta_goals_route_as_expected_with_zero_model_calls():
    goals = [g for g in load_goals(GOALS) if g["route"] != "compile"]
    results = eval_routing(_gateway(), goals, ROOT, seeds=SEEDS)
    assert {r.goal["id"] for r in results if not r.passed_k} == KNOWN_MISS
    assert sum(run.calls for r in results for run in r.runs if run.route != "compile") == 0


def test_beta_goals_run_against_the_alpha_world_route_nothing_to_beta_packages():
    goals = [g for g in load_goals(GOALS) if g["id"] == "b-seen-fat-1"]
    assert all(r.passed_k for r in eval_routing(_gateway(), goals, ROOT))  # FAT routing is by words alone


def test_beta_bench_cases_load_and_the_captured_decide_cases_match_the_fake_policy(tmp_path):
    cases = load_cases(ROOT / "bench" / "prompts_beta")
    assert (sum(c["kind"] == "extract" for c in cases), sum(c["kind"] == "decide" for c in cases)) == (14, 6)
    assert {c["input"]["message"]["language"] for c in cases if c["kind"] == "extract"} >= {"de", "es", "ja", "hi", "fr"}
    decide = tmp_path / "decide"
    decide.mkdir()
    for p in (ROOT / "bench" / "prompts_beta").glob("decide-*.json"):
        shutil.copy(p, decide)
    (row,) = bench_models(["fake"], decide, "u", lambda u, m, k: FakeProvider(a3_fake_responder, model=m))
    assert row.valid_json_rate == 1.0 and row.field_accuracy == 1.0

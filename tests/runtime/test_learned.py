"""R75a: learned playbooks take params and are reused on new records. FakeProvider only, no network."""

from datetime import datetime
from pathlib import Path

import pytest
import yaml

from keystone_agent.harness.runner import run_scenario
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.explain import Explainer
from keystone_agent.runtime.jobspec import compile_card, route_job
from keystone_agent.runtime.ledger import EventKind
from keystone_agent.runtime.playbooks import Playbook, learned_playbook, load_playbooks
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.seed import load_seed
from keystone_agent.world.store import WorldStore

ROOT = Path(__file__).resolve().parents[2]
GOAL = "Check the 480 V switchgear quotes against the spec and report which comply."
STEPS = [("compare_bids", {"package": "PKG-SWGR-480"}, 0), ("spec_check", {"package": "PKG-SWGR-480"}, 0), ("report", {}, 0)]
FIXTURE = ROOT / "scenarios" / "fixtures" / "learned-check-quotes-spec.yaml"


@pytest.fixture
def store(tmp_path):
    s = WorldStore(tmp_path / "world.db")
    for f in ("base", "procure", "procure_xfmr"):
        load_seed(s, ROOT / "data" / "alpha" / f"{f}.json", datetime(2027, 1, 22, 9))
    return s


@pytest.fixture
def pbs(tmp_path, store):
    d = tmp_path / "learned"
    d.mkdir()
    (d / "x.yaml").write_text(yaml.safe_dump(learned_playbook(GOAL, STEPS, store)), encoding="utf-8")
    return load_playbooks(ROOT / "playbooks", d)


def test_learning_parameterises_the_package_and_drops_its_describing_words(store):
    d = learned_playbook(GOAL, STEPS, store)
    assert d["params"] == {"package": "package"} and d["example"] == {"package": "PKG-SWGR-480"}
    assert [s["slots"] for s in d["steps"]] == [{"package": "{package}"}] * 2 + [{}]
    assert "switchgear" not in d["nouns"] and "480" not in d["nouns"] and d["verbs"] == ["check"]
    Playbook.model_validate(d)  # the file loads


def test_learning_without_a_store_or_when_the_goal_does_not_name_the_record_keeps_slots_fixed(store):
    assert "params" not in learned_playbook(GOAL, STEPS)
    d = learned_playbook("Look at everything about the quotes please", STEPS, store)
    assert "params" not in d and d["steps"][0]["slots"] == {"package": "PKG-SWGR-480"}


def test_holder_and_ref_slots_named_in_the_goal_become_params(store):
    steps = [("chase", {"holder": "V-VOLTA", "ref": "PO-2601"}, 2), ("report", {}, 0)]
    d = learned_playbook("Chase V-VOLTA about PO-2601 and report where it stands", steps, store)
    assert d["params"] == {"holder": "holder", "ref": "ref"}
    assert d["steps"][0]["slots"] == {"holder": "{holder}", "ref": "{ref}"}
    assert "volta" not in d["nouns"] and "po-2601" not in d["nouns"]


def test_a_new_goal_of_the_same_shape_routes_by_rule_with_its_own_package(store, pbs):
    r = route_job("Check the 15 kV transformer quotes against the spec and report which comply.", store, pbs)
    assert r.route == "rule" and r.params == {"package": "PKG-XFMR-15KV"}
    assert [s.slots for s in r.spec.steps][:2] == [{"package": "PKG-XFMR-15KV"}] * 2
    same = route_job(GOAL, store, pbs)
    assert same.route == "rule" and same.params == {"package": "PKG-SWGR-480"}


@pytest.mark.parametrize("goal", [
    "Check the quotes against the spec and report which comply",  # no package named
    "Check the PKG-SWGR-480 and PKG-XFMR-15KV quotes against the spec and report",  # two packages
    "Check the PKG-NOPE-1 quotes against the spec and report which comply",  # unknown package
    "Do not check the 15 kV transformer quotes against the spec",  # negation
    "Order the 15 kV transformer quotes",  # no noun of the learned playbook
])
def test_unresolved_or_ambiguous_params_fall_through_to_compile(store, pbs, goal):
    assert route_job(goal, store, pbs).route == "compile"


def test_a_playbook_without_params_still_needs_all_its_words(store, tmp_path):
    d = tmp_path / "l"
    d.mkdir()
    (d / "x.yaml").write_text(yaml.safe_dump(learned_playbook(GOAL, STEPS)), encoding="utf-8")
    pbs = load_playbooks(ROOT / "playbooks", d)
    assert route_job("Check the switchgear quotes", store, pbs).route == "compile"


def test_compile_card_lists_learned_playbooks_with_their_params(store, pbs):
    card = compile_card(store, GOAL, pbs)
    assert "learned-check-quotes-spec-report-comply" in card and "params package" in card
    assert "learned" not in compile_card(store, GOAL, load_playbooks(ROOT / "playbooks"))


def test_params_are_only_for_learned_compose_playbooks():
    with pytest.raises(ValueError, match="params"):
        Playbook.model_validate({"id": "a", "title": "t", "verbs": ["x"], "route": "items",
                                 "primitive": "report_only", "status": "builtin", "params": {"package": "package"}})


def gw():
    calls: list = []
    g = Gateway(FakeProvider(lambda m: (calls.append(m), a3_fake_responder(m))[1]), mode="live", cassette=None, pricing={})
    return g, calls


def test_scenario_reuses_the_learned_playbook_with_no_model_call_and_explains_it(tmp_path):
    sc = load_scenario(ROOT / "scenarios" / "P-learned-reuse.yaml")
    g, calls = gw()
    r = run_scenario(sc, workdir=tmp_path, planner=g, extractor=g)
    assert r.checkpoints.failed == [] and r.invariants.violations == [] and calls == []
    from keystone_agent.harness.simulation import Simulation  # a second look at the ledger
    sim = Simulation(sc, tmp_path / "again", g, g)
    try:
        sim.start_job()
        sim.step_until()
        plan = next(e for e in sim.ledger.events(sim.job_id) if e.kind is EventKind.plan_proposed)
        assert plan.payload["routed_by"] == "learned" and plan.payload["params"] == {"package": "PKG-XFMR-15KV"}
        assert plan.payload["example"] == {"package": "PKG-SWGR-480"}
        assert sim.awaiting_approvals() == [] and not any(
            e.kind is EventKind.plan_approval_requested for e in sim.ledger.events(sim.job_id))
        note = next(n for n in Explainer(sim.ledger, sim.engine.world, sim.engine.state, sim.engine.withheld).explain(f"CAS-{plan.seq}", sim.job_id).notes
                    if n.startswith("reused learned playbook"))
        assert "learned from job JOB-fixture" in note and "approved by pm (human)" in note
        assert "different records" in note
    finally:
        sim.close()


# ---- R75 review fixes ----------------------------------------------------------------------------

@pytest.mark.parametrize("goal", [
    "Check the 15 kV transformer quotes and buy the cheapest compliant one.",
    "Check the transformer quotes and email the cheapest vendor a purchase order.",
    "Check whether we have any switchgear quotes yet and chase the vendors who have not quoted.",
    "Check the transformer quotes and delete the ones that fail.",
])
def test_a_learned_playbook_does_not_shadow_a_goal_with_extra_work(store, pbs, goal):  # review 3
    assert route_job(goal, store, pbs).route == "compile"


@pytest.mark.parametrize("goal", [
    "Check the 480 V switchgear quotes and the transformer quotes against the spec and report which comply.",
    "Check the transformer quotes, not the 480 V switchgear ones, against the spec.",
    "Check the transformer quotes and PKG-SWGR-480 against the spec and report.",
])
def test_two_packages_in_one_goal_compile(store, pbs, goal):  # review 4
    assert route_job(goal, store, pbs).route == "compile"


def test_a_builtin_procure_goal_is_never_shadowed_by_a_learned_playbook(store, pbs):  # review 3
    assert route_job("Order the 480 V switchgear package for Project Alpha.", store, pbs).route == "procure"
    assert route_job("Buy PKG-XFMR-15KV within budget.", store, pbs).route == "procure"

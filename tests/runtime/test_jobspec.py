"""R68 G2: the deterministic router, JobSpec validation and the compile step of the engine."""

import json
from pathlib import Path

import pytest
import yaml

from keystone_agent.harness.scenario import Scenario, load_scenario
from keystone_agent.harness.simulation import Simulation
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.jobspec import (
    JobSpec,
    compile_job,
    route_goal,
    validate_spec,
)
from keystone_agent.runtime.ledger import EventKind
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.seed import load_seed
from keystone_agent.world.store import WorldStore

ROOT = Path(__file__).resolve().parents[2]
T0 = __import__("datetime").datetime(2027, 1, 11, 9, 0)


@pytest.fixture
def store(tmp_path):
    s = WorldStore(tmp_path / "world.db")
    load_seed(s, ROOT / "data" / "alpha" / "base.json", T0)
    return s


def gw(responder=a3_fake_responder) -> Gateway:
    return Gateway(FakeProvider(responder), mode="live", cassette=None, pricing={})


def test_every_existing_scenario_goal_takes_the_submittal_path_or_is_refused_first():
    for path in sorted((ROOT / "scenarios").glob("*.yaml")):
        sc = load_scenario(path)
        if sc.tier == "G" or sc.id.startswith(("C2-", "P-")):  # C2: procure (R72c); P: compose (R72d)
            continue
        if route_goal(sc.job) == "compile":  # only the Tier C refusals, caught by the scope check
            assert sc.id.startswith("C-"), sc.id


@pytest.mark.parametrize("goal", ["Chase every late submittal", "RESUBMIT the breaker data"])
def test_submittal_words_route_to_the_built_in_path(goal):
    assert route_goal(goal) == "submittal"


@pytest.mark.parametrize("goal, route", [
    ("Keep an eye on the FAT of CHL-A1. If it fails, alert the project manager.", "fat"),
    ("Keep tabs on the factory acceptance test for SWGR-2A", "fat"),
    ("Confirm the FAT dates and line up witnesses", "compile"),
])
def test_fat_routes_only_when_the_goal_asks_to_watch(goal, route):
    assert route_goal(goal) == route


def test_other_goals_are_compiled():
    assert route_goal("Get every purchase order acknowledged") == "compile"


def spec(**kw) -> JobSpec:
    return JobSpec.model_validate({"primitive": "chase_confirm", "item_kind": "po_ack", **kw})


def test_validate_spec_accepts_a_real_selector(store):
    error, matched = validate_spec(spec(selector={"holder": "V-VOLTA"}), store)
    assert error is None and matched == ["IT-PO-0001", "IT-PO-0002", "IT-PO-0006"]


@pytest.mark.parametrize(
    ("bad", "fragment"),
    [
        ({"primitive": "send_wire"}, "not one of"),
        ({"selector": {"colour": "red"}}, "not item fields"),
        ({"selector": {"holder": "V-NOBODY"}}, "matches no item"),
        ({"item_kind": "closeout_doc"}, "needs item_kind"),
        ({"primitive": "report_only", "item_kind": "bogus"}, "item_kind"),
        ({"selector": {"kind": "closeout_doc"}}, "contradicts"),
    ],
)
def test_validate_spec_rejects(store, bad, fragment):
    error, matched = validate_spec(spec(**bad), store)
    assert error is not None and fragment in error and matched == []


def test_unsupported_is_valid_to_the_validator_the_engine_refuses_it(store):
    assert validate_spec(JobSpec(primitive="unsupported", reason="x"), store) == (None, [])


def scripted(*replies: dict):
    calls = []

    def responder(messages):
        calls.append(messages)
        return json.dumps(replies[min(len(calls), len(replies)) - 1])

    return responder, calls


def test_one_repair_then_a_valid_spec(store):
    bad = {"primitive": "chase_confirm", "item_kind": "po_ack", "selector": {"colour": "red"}}
    good = {"primitive": "chase_confirm", "item_kind": "po_ack", "selector": {}}
    responder, calls = scripted(bad, good)
    out = compile_job(gw(responder), store, "get the purchase orders acknowledged")
    assert out.error is None and len(out.matched) == 6 and len(calls) == 2
    assert "not item fields" in calls[1][-1]["content"]  # the repair turn names the error


@pytest.mark.parametrize("goal, kept", [
    ("Which vendor supplies GEN-2A, and what is its purchase order number?", False),
    ("When is the factory acceptance test of SWGR-2A scheduled?", False),
    ("Which closeout documents are still outstanding for UPS-2A?", True),
    ("report the status of every item for GEN-2A", True),
    ("Which submittals of GEN-2A are still outstanding?", False),
])
def test_report_only_is_kept_for_status_questions_only(store, goal, kept):
    # R80: a fact question squeezed into report_only goes to the general agent instead
    responder, _ = scripted({"primitive": "report_only", "item_kind": None, "selector": {"ref": "GEN-2A"}})
    out = compile_job(gw(responder), store, goal)
    assert out.error is None and (out.spec.primitive == "report_only") is kept
    assert kept or out.matched == []


def test_invalid_twice_is_an_error_not_a_guess(store):
    bad = {"primitive": "chase_confirm", "item_kind": "po_ack", "selector": {"colour": "red"}}
    responder, calls = scripted(bad, bad)
    out = compile_job(gw(responder), store, "x")
    assert out.error is not None and "not item fields" in out.error and len(calls) == 2


def scenario(job: str, **extra) -> Scenario:
    raw = yaml.safe_load(
        f"""
id: G-test
tier: G
seed_file: data/alpha/base.json
start: 2027-01-11T09:00:00
job: {json.dumps(job)}
approvals: {{mode: auto_after, delay_hours: 2}}
end: "day+10"
"""
    )
    return Scenario.model_validate({**raw, **extra})


def run_first_wake(tmp_path, sc, responder=a3_fake_responder):
    sim = Simulation(sc, tmp_path, gw(responder), gw(responder))
    sim.start_job()
    return sim


def test_unsupported_goal_goes_to_the_general_agent_which_gives_up_once(tmp_path):
    # R78: the compiler's "unsupported" is no longer a refusal; the general agent searches the
    # project, finds no crane slots on file and gives up, naming what it looked for
    sim = run_first_wake(tmp_path, scenario("find deliveries that clash with crane slots"))
    try:
        state = sim.engine.state(sim.job_id)
        assert state.status == "blocked_on_human" and state.refused
        (esc,) = state.escalations
        assert esc.reason == "cannot_do" and "crane" in esc.question
        events = sim.ledger.events(sim.job_id)
        (call,) = [e for e in events if e.kind is EventKind.specialist_call
                   and e.payload.get("name") == "jobspec_validate"]
        assert call.payload["verdict"] == "unsupported"
        assert not any(e.kind is EventKind.intent for e in events)
        assert sim.store.query("message") == []
        assert sim.engine.next_wake_at(sim.job_id) is None
    finally:
        sim.close()


def test_invalid_spec_escalates_jobspec_invalid_after_one_repair(tmp_path):
    bad = {"primitive": "chase_confirm", "item_kind": "po_ack", "selector": {"colour": "red"}}
    responder, calls = scripted(bad)
    sim = run_first_wake(tmp_path, scenario("sort out the purchase orders"), responder)
    try:
        state = sim.engine.state(sim.job_id)
        assert [e.reason for e in state.escalations] == ["jobspec_invalid"] and state.refused
        assert len(calls) == 2
    finally:
        sim.close()


def test_valid_goal_logs_the_plan_and_the_validation(tmp_path):
    sim = run_first_wake(tmp_path, scenario("get every purchase order acknowledged"))
    try:
        events = sim.ledger.events(sim.job_id)
        (plan,) = [e for e in events if e.kind is EventKind.plan_proposed]
        assert plan.payload["jobspec"]["primitive"] == "chase_confirm"
        assert (plan.payload["playbook"], plan.payload["routed_by"]) == ("chase_confirm_po", "rule")
        assert len(plan.payload["matched_ids"]) == 6
        (call,) = [e for e in events if e.kind is EventKind.specialist_call
                   and e.payload.get("name") == "jobspec_validate"]
        assert call.payload["verdict"] == "ok"
        assert not any(e.kind is EventKind.decision for e in events)  # no per-wake planner call
    finally:
        sim.close()


def test_report_only_lists_the_matched_items_with_cited_records_and_sends_nothing(tmp_path):
    sim = run_first_wake(tmp_path, scenario("Report the status of the closeout documents for GEN-2A"))
    try:
        state = sim.engine.state(sim.job_id)
        assert state.status == "done" and sim.store.query("message") == []
        lines = state.report.lines
        assert [ln.evidence[0].id for ln in lines] == ["IT-CO-0001", "IT-CO-0002"]
        assert all("holder V-DYNAGEN" in ln.text and ln.text.endswith(": open") for ln in lines)
        (call,) = [e for e in sim.ledger.events(sim.job_id) if e.kind is EventKind.plan_proposed]
        assert call.payload["jobspec"]["primitive"] == "report_only"
    finally:
        sim.close()


def test_ambiguous_goal_is_compiled_by_the_model_and_records_its_playbook(tmp_path):
    responder, calls = scripted(
        {"primitive": "chase_confirm", "item_kind": "po_ack", "playbook": "chase_confirm_po"}
    )
    sim = run_first_wake(tmp_path, scenario("sort out the purchase orders"), responder)
    try:
        (plan,) = [e for e in sim.ledger.events(sim.job_id) if e.kind is EventKind.plan_proposed]
        assert (plan.payload["playbook"], plan.payload["routed_by"]) == ("chase_confirm_po", "model")
        assert len(calls) == 1
    finally:
        sim.close()


@pytest.mark.parametrize("goal, route", [
    ("Which submittals are late?", "compile"),
    ("Which submittals are late and who holds them", "compile"),
    ("Who holds the breaker submittals?", "compile"),
    ("Is the breaker submittal late?", "compile"),
    ("Which submittals are late? Chase them.", "submittal"),
    ("Which submittals are late? Please email the vendors.", "submittal"),
    ("What is the status of the FAT for SWGR-2A?", "compile"),
    ("Watch the FAT for SWGR-2A", "fat"),
    ("Which submittals are late? Do not chase them.", "compile"),
    ("Chase the late submittals?", "submittal"),
])
def test_a_question_with_no_action_verb_goes_to_the_general_agent(goal, route):
    assert route_goal(goal) == route


def test_the_a3_goal_still_takes_the_submittal_path():
    assert route_goal(load_scenario(ROOT / "scenarios" / "A3-late-submittals.yaml").job) == "submittal"


def test_is_question_goal():
    from keystone_agent.runtime.jobspec import is_question_goal
    assert is_question_goal("Which submittals are still open?")
    assert not is_question_goal("Which submittals are still open? Chase them.")

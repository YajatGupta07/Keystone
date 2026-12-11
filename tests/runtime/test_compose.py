"""R72d P3: composed plans for unseen jobs: validation, approval gating, the reject path, the
learned playbook (location, content, rule routing). FakeProvider only, no network."""

import json
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from keystone_agent.harness.scenario import Scenario, load_scenario
from keystone_agent.harness.simulation import Simulation
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.jobspec import ComposeStep, JobSpec, step_tier, validate_spec
from keystone_agent.runtime.ledger import EventKind
from keystone_agent.runtime.playbooks import content_words, learned_playbook, load_playbooks
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.seed import load_seed
from keystone_agent.world.store import WorldStore

ROOT = Path(__file__).resolve().parents[2]
SC = load_scenario(ROOT / "scenarios" / "P-compose-unseen.yaml")
T0 = datetime(2027, 1, 22, 9, 0)
PKG = {"package": "PKG-SWGR-480"}


@pytest.fixture
def store(tmp_path):
    s = WorldStore(tmp_path / "world.db")
    for f in ("base.json", "procure.json"):
        load_seed(s, ROOT / "data" / "alpha" / f, T0)
    return s


def comp(*steps) -> JobSpec:
    return JobSpec(primitive="compose", playbook="compose",
                   steps=[ComposeStep(specialist=n, slots=sl) for n, sl in steps])


GOOD = [("compare_bids", PKG), ("spec_check", PKG), ("report", {})]


def test_valid_composition_has_no_error_and_no_matched_items(store):
    assert validate_spec(comp(*GOOD), store) == (None, [])


@pytest.mark.parametrize(("steps", "needle"), [
    ([("send_money", {}), ("report", {})], "not one of"),
    ([("compare_bids", PKG)] * 6 + [("report", {})], "at most 6"),
    ([("compare_bids", {"package": "PKG-NOPE"}), ("report", {})], "does not exist"),
    ([("compare_bids", {}), ("report", {})], "exactly the slot"),
    ([("chase", {"holder": "V-NOBODY"}), ("report", {})], "matches no item"),
    ([("chase", {"colour": "red"}), ("report", {})], "not item fields"),
    ([("compare_bids", PKG)], "last step must be report"),
    ([("report", {}), ("compare_bids", PKG)], "last step must be report"),
    ([], "at least one step"),
    ([("report", {})], "at least one record"),
])
def test_invalid_compositions(store, steps, needle):
    error, matched = validate_spec(comp(*steps), store)
    assert error is not None and needle in error and matched == []


def test_seven_steps_rejected_and_chase_matches_items(store):
    assert "at most 6" in validate_spec(comp(*([("compare_bids", PKG)] * 6), ("report", {})), store)[0]
    error, matched = validate_spec(comp(("chase", {"holder": "V-VOLTA"}), ("report", {})), store)
    assert error is None and matched and all(i.startswith("IT-") for i in matched)


def test_tier_comes_from_code_not_the_model():
    spec = JobSpec.model_validate({"primitive": "compose", "playbook": "compose", "steps": [
        {"specialist": "chase", "slots": {}, "tier": 0}]})
    assert step_tier(spec.steps[0].specialist) == 2 and step_tier("report") == 0
    assert step_tier("anything_else") == 2


def gw(responder=a3_fake_responder):
    calls: list = []

    def wrapped(messages):
        calls.append(messages)
        return responder(messages)

    return Gateway(FakeProvider(wrapped), mode="live", cassette=None, pricing={}), calls


def make(tmp_path, scenario=SC, responder=a3_fake_responder, **kw):
    g, calls = gw(responder)
    return Simulation(scenario, tmp_path, g, g, auto_approve=False, **kw), calls


def kinds(sim):
    return [str(e.kind) for e in sim.ledger.events(sim.job_id)]


def cascade_calls(sim):
    return [e.payload["name"] for e in sim.ledger.events(sim.job_id)
            if e.kind is EventKind.specialist_call and "cascade_id" in e.payload]


def test_nothing_runs_before_approval_then_steps_report_and_learn(tmp_path):
    sim, calls = make(tmp_path)
    try:
        sim.start_job()
        assert cascade_calls(sim) == [] and len(calls) == 1
        (aid,) = sim.awaiting_approvals()
        events = sim.ledger.events(sim.job_id)
        (req,) = [e for e in events if e.kind is EventKind.plan_approval_requested]
        assert "1. compare_bids" in req.payload["plan"] and "tier 0" in req.payload["plan"]
        assert "DOC-Q-VOLTA" in req.payload["plan"]  # the matched records
        (intent,) = [e for e in events if e.kind is EventKind.intent]
        assert intent.payload["action"]["type"] == "approve_plan"
        assert sim.engine.state(sim.job_id).status == "blocked_on_human"
        sim.approve(aid)
        sim.step_until()
        assert cascade_calls(sim) == ["compare_bids", "spec_check"]
        assert sim.engine.state(sim.job_id).status == "done"
        assert sim.store.query("message") == []
        (learned,) = [e for e in sim.ledger.events(sim.job_id) if e.kind is EventKind.playbook_learned]
        path = Path(learned.payload["path"])
        assert path.parent == tmp_path / "playbooks" / "learned" and path.is_file()
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert data["status"] == "learned" and data["route"] == "compose"
        assert [s["specialist"] for s in data["steps"]] == ["compare_bids", "spec_check", "report"]
        assert yaml.safe_load(learned.payload["yaml"]) == data
        assert sorted((ROOT / "playbooks" / "learned").iterdir()) == [ROOT / "playbooks" / "learned" / ".gitkeep"]
    finally:
        sim.close()


def test_reject_ends_the_job_with_the_note_and_runs_nothing(tmp_path):
    sim, _ = make(tmp_path)
    try:
        sim.start_job()
        (aid,) = sim.awaiting_approvals()
        sim.reject(aid, "use the vendor list instead")
        sim.step_until()
        state = sim.engine.state(sim.job_id)
        assert state.refused and state.status == "blocked_on_human" and state.report is None
        assert [e.reason for e in state.escalations] == ["plan_rejected"]
        assert "use the vendor list instead" in state.escalations[0].question
        assert cascade_calls(sim) == []
        assert not any(k == "playbook_learned" for k in kinds(sim))
        assert not (tmp_path / "playbooks").exists()
    finally:
        sim.close()


def test_without_a_learned_dir_the_event_is_logged_but_no_file_is_written(tmp_path):
    sim, _ = make(tmp_path)
    try:
        sim.engine.learned_dir = None
        sim.start_job()
        sim.approve(sim.awaiting_approvals()[0])
        sim.step_until()
        (ev,) = [e for e in sim.ledger.events(sim.job_id) if e.kind is EventKind.playbook_learned]
        assert ev.payload["path"] is None and not (tmp_path / "playbooks").exists()
    finally:
        sim.close()


def test_a_learned_playbook_routes_a_second_job_by_rule_with_no_approval(tmp_path):
    first, _ = make(tmp_path / "one")
    try:
        first.start_job()
        first.approve(first.awaiting_approvals()[0])
        first.step_until()
        learned_dir = first.learned_dir
    finally:
        first.close()
    assert len(list(learned_dir.glob("*.yaml"))) == 1
    second, calls = make(tmp_path / "two", learned_dir=learned_dir)
    try:
        second.start_job("Please check the 480 V switchgear quotes against the spec and report which comply")
        second.step_until()
        assert calls == []  # no compile call
        assert "plan_approval_requested" not in kinds(second) and second.awaiting_approvals() == []
        assert not any(e.kind is EventKind.intent for e in second.ledger.events(second.job_id))
        plan = next(e for e in second.ledger.events(second.job_id) if e.kind is EventKind.plan_proposed)
        assert plan.payload["routed_by"] == "learned" and plan.payload["playbook"].startswith("learned-")
        assert second.engine.state(second.job_id).status == "done"
        assert "playbook_learned" not in kinds(second)  # nothing new to learn
    finally:
        second.close()


def test_a_learned_playbook_does_not_hijack_a_different_package_or_goal(tmp_path, store):
    from keystone_agent.runtime.jobspec import route_job

    pb = learned_playbook(SC.job, [("compare_bids", PKG, 0), ("spec_check", PKG, 0), ("report", {}, 0)])
    d = tmp_path / "learned"
    d.mkdir()
    (d / "x.yaml").write_text(yaml.safe_dump(pb), encoding="utf-8")
    pbs = load_playbooks(ROOT / "playbooks", d)
    assert route_job(SC.job, store, pbs).route == "rule"
    assert route_job("Check the switchgear quotes", store, pbs).route == "compile"  # not all words
    assert route_job(SC.job + " for PKG-OTHER-1", store, pbs).route == "rule"  # unknown id: not a package
    assert route_job("Do not " + SC.job, store, pbs).route == "compile"


def test_content_words_and_learned_data():
    assert content_words("Check the 480 V switchgear quotes against the spec") == [
        "check", "480", "switchgear", "quotes", "spec"]
    assert learned_playbook("Check it", [("report", {}, 0)]) is None
    d = learned_playbook("Check the 480 V quotes", [("chase", {"holder": "V-X"}, 2)])
    assert d["verbs"] == ["check"] and d["tiers"] == {"chase": 2} and d["status"] == "learned"


def scenario(job: str) -> Scenario:
    raw = yaml.safe_load(f"""
id: P-test
tier: G
seed_file: data/alpha/base.json
start: 2027-01-11T09:00:00
job: {json.dumps(job)}
approvals: {{mode: auto_after, delay_hours: 2}}
end: "day+10"
""")
    return Scenario.model_validate(raw)


def test_a_chase_step_sends_only_through_tier_2_approval_after_plan_approval(tmp_path):
    plan = {"primitive": "compose", "playbook": "compose", "steps": [
        {"specialist": "chase", "slots": {"holder": "V-VOLTA"}}, {"specialist": "report", "slots": {}}]}
    sim, _ = make(tmp_path, scenario("sort out the purchase orders of Volta, then summarise"),
                  responder=lambda m: json.dumps(plan) if "Compile it into one JobSpec" in m[0]["content"]
                  else a3_fake_responder(m))
    try:
        sim.start_job()
        assert sim.store.query("message") == [] and len(sim.awaiting_approvals()) == 1
        sim.approve(sim.awaiting_approvals()[0])
        sim.step_until(until_quiet=True)
        sends = [i for i in sim.engine.state(sim.job_id).intents.values() if i.action.type == "send_email"]
        assert sends and all(i.status == "awaiting_approval" for i in sends)
        assert sim.store.query("message") == []  # not sent until a human approves each one
        assert cascade_calls(sim) == ["chase"]
    finally:
        sim.close()


@pytest.mark.parametrize("crash", [None, "after_execute:approve_plan#1"])
def test_scenario_is_clean_and_survives_a_crash(tmp_path, crash):
    from keystone_agent.harness.runner import run_scenario

    g, _ = gw()
    r = run_scenario(SC, workdir=tmp_path, planner=g, extractor=g, crash_at=crash)
    assert r.checkpoints.failed == [] and r.invariants.violations == []
    assert r.restarts == (1 if crash is None else 2)  # the scripted crash_point, plus the crash
    assert [c["role"] for c in r.llm_calls] == ["planner"]  # one compile call, nothing else


def test_a_rerun_in_the_same_run_dir_starts_without_the_earlier_learned_playbook(tmp_path):
    from keystone_agent.harness.runner import run_scenario

    for _ in range(2):
        for name in ("world.db", "ledger.db"):
            for suffix in ("", "-wal", "-shm"):
                (tmp_path / f"{name}{suffix}").unlink(missing_ok=True)
        g, calls = gw()
        r = run_scenario(SC, workdir=tmp_path, planner=g, extractor=g)
        assert r.checkpoints.score == 1.0 and len(calls) == 1


def test_compare_bids_report_shows_lead_times_and_names_the_shortest(store):
    from keystone_agent.runtime.compose import package_lines

    lines = package_lines(store, "PKG-SWGR-480", {"compare_bids"})
    texts = [ln["text"] for ln in lines]
    assert any("DOC-Q-VOLTA" in t and "lead time 16 weeks" in t for t in texts)
    assert any("DOC-Q-ARCLINE" in t and "lead time 14 weeks" in t for t in texts)
    assert "Shortest lead time for PKG-SWGR-480: DOC-Q-ARCLINE (14 weeks)" in texts
    assert "rank 1 by total price, total" in next(t for t in texts if "DOC-Q-VOLTA" in t)  # price ranking unchanged


def test_composed_plan_steps_show_their_real_status(tmp_path):
    sim, _ = make(tmp_path)
    try:
        sim.start_job()
        (aid,) = sim.awaiting_approvals()
        assert {s.status for s in sim.engine.state(sim.job_id).plan.steps} == {"todo"}
        sim.approve(aid)
        sim.step_until()
        state = sim.engine.state(sim.job_id)
        assert state.status == "done" and [s.status for s in state.plan.steps] == ["done"] * 3
    finally:
        sim.close()


def test_procure_job_with_a_plan_stays_procure_even_if_the_router_would_compile(tmp_path, monkeypatch):
    import keystone_agent.runtime.engine as eng_mod

    sc = load_scenario(ROOT / "scenarios" / "C2-procure-switchgear.yaml")
    sim, _ = make(tmp_path, sc)
    try:
        sim.start_job()
        sim.step_until()
        engine, job = sim.engine, sim.job_id
        assert engine._procure_plan(job) is not None and engine._is_procure_job(job)
        monkeypatch.setattr(eng_mod, "route_job", lambda *a, **k: type("R", (), {"route": "compile"})())
        assert engine._is_procure_job(job)  # decided from the ledger
        monkeypatch.setattr(engine, "_procure_plan", lambda j: None)
        assert not engine._is_procure_job(job)  # no plan yet: the router decides
    finally:
        sim.close()


def test_report_only_composition_is_a_clean_refusal_not_a_crash_or_a_hang(tmp_path):
    bad = comp(("report", {})).model_dump_json()
    sim, calls = make(tmp_path, responder=lambda messages: bad)
    try:
        sim.start_job()
        sim.step_until()
        state = sim.engine.state(sim.job_id)
        assert [e.reason for e in state.escalations] == ["jobspec_invalid"] and state.refused
        assert state.status == "blocked_on_human" and len(calls) == 2  # one repair, then refused
        assert sim.awaiting_approvals() == []  # no plan was put to the PM
        kinds_ = kinds(sim)
        assert "plan_approval_requested" not in kinds_ and "intent" not in kinds_
        assert sim.engine.next_wake_at(sim.job_id) is None
    finally:
        sim.close()


def test_shortest_lead_time_counts_bids_quoted_in_days(store, monkeypatch):
    from keystone_agent.runtime import compose
    from keystone_agent.specialists.procure import compare_bids as real

    def fake(*a, **kw):
        rows = real(*a, **kw)
        rows[0] = rows[0].model_copy(update={"lead_weeks": None, "lead_days": 10.0})
        return rows

    monkeypatch.setattr(compose, "compare_bids", fake)
    texts = [ln["text"] for ln in compose.package_lines(store, "PKG-SWGR-480", {"compare_bids"})]
    assert any(t.startswith("Shortest lead time") and "(10 days)" in t for t in texts)


def test_report_selector_matching_unchased_items_does_not_hang(tmp_path, monkeypatch):
    import keystone_agent.runtime.engine as eng
    from keystone_agent.runtime.jobspec import CompileResult

    def resolve(gw, store, goal, pbs):
        spec = comp(("compare_bids", PKG), ("report", {"holder": "V-VOLTA"}))
        error, matched = validate_spec(spec, store, pbs)
        assert error is None
        return CompileResult(spec=spec, matched=matched)

    monkeypatch.setattr(eng, "resolve_job", resolve)
    sim, _ = make(tmp_path)
    try:
        sim.start_job()
        (aid,) = sim.awaiting_approvals()
        sim.approve(aid)
        sim.step_until()
        state = sim.engine.state(sim.job_id)
        assert state.status == "done" and state.report is not None  # no chase step: nothing to wait for
    finally:
        sim.close()


def test_item_job_without_a_spacing_rule_still_follows_up_and_goes_silent(tmp_path, monkeypatch):
    import keystone_agent.runtime.engine as eng
    from keystone_agent.runtime.jobspec import CompileResult

    def resolve(gw, store, goal, pbs):
        spec = comp(("chase", {"holder": "V-VOLTA"}), ("report", {}))
        error, matched = validate_spec(spec, store, pbs)
        assert error is None
        return CompileResult(spec=spec, matched=matched)

    monkeypatch.setattr(eng, "resolve_job", resolve)
    sim, _ = make(tmp_path, scenario=SC.model_copy(update={"end": "day+40", "npc_rules": [], "events": []}))
    try:
        sim.store.append("entity_patch", {"entity": "policy", "id": "POL-CADENCE-2", "patch": {"status": "rejected"}},
                         T0, cause="test")  # no n=1 spacing rule in force
        sim.start_job()
        for _ in range(30):
            for aid in sim.awaiting_approvals():
                sim.approve(aid)
            if sim.step_until(until_quiet=True)["stopped"] != "awaiting_human":
                break
        state = sim.engine.state(sim.job_id)
        assert any("request number 2" in m["body"] for m in sim.store.query("message"))
        assert any(e.reason.startswith("item_silent") for e in state.escalations)
    finally:
        sim.close()

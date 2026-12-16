"""A2: a budget or need-by in the job's goal wins over the stored spec. No network, no model."""

from datetime import datetime
from pathlib import Path

import pytest

from keystone_agent.harness.clock import VirtualClock
from keystone_agent.harness.runner import run_scenario
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.claims import EvidenceResolver, check_report
from keystone_agent.runtime.decisions import EvidenceRef, Report, ReportLine
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.runtime.procure import GoalConstraints, GoalUnclear, goal_constraints
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.seed import load_seed
from keystone_agent.world.service import AGENT_ID, WorldService
from keystone_agent.world.store import WorldStore

ROOT = Path(__file__).resolve().parents[2]
C2 = load_scenario(ROOT / "scenarios" / "C2-procure-switchgear.yaml")
BASE_GOAL = C2.job.strip()


def gw():
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


def run(goal, workdir, crash_at=None):
    sc = C2.model_copy(update={"job": goal, "checkpoints": []})
    result = run_scenario(sc, workdir=workdir, planner=gw(), extractor=gw(), crash_at=crash_at)
    ledger = Ledger(workdir / "ledger.db")
    try:
        events = ledger.events(result.job_id)
    finally:
        ledger.close()
    store = WorldStore(workdir / "world.db")
    try:
        out = [m for m in store.query("message") if m["from_party"] == AGENT_ID]
        pos = [p for p in store.query("po") if p["equipment_id"] == "PKG-SWGR-480"]
    finally:
        store.close()
    return result, events, out, pos


def escalations(result):
    return [e.reason for e in result.final_state.escalations]


# ---- the parser -------------------------------------------------------------------------

MONEY = [
    ("within $175,000", 175000), ("under $175,000.00", 175000), ("max $175k", 175000),
    ("budget $1.2M", 1200000), ("budget of USD 175,000", 175000), ("up to 175,000 USD", 175000),
    ("budget 175000", 175000), ("budget of 175000", 175000), ("not exceeding $175K", 175000),
    ("maximum 175,000", 175000), ("$175,000 and again $175,000", 175000),
]
DATES = [
    ("by 2027-03-15", "2027-03-15"), ("before March 15, 2027", "2027-03-15"),
    ("no later than 15 March 2027", "2027-03-15"), ("needed by Mar 15 2027", "2027-03-15"),
    ("need by 15th of March, 2027", "2027-03-15"), ("by 2027-03-15 and before 15 Mar 2027", "2027-03-15"),
]


@pytest.mark.parametrize(("text", "value"), MONEY)
def test_money_formats(text, value):
    gc = goal_constraints(f"Order the switchgear {text}.")
    assert isinstance(gc, GoalConstraints) and gc.budget == value and gc.need_by is None
    assert gc.quotes["budget"] in f"Order the switchgear {text}."


@pytest.mark.parametrize(("text", "iso"), DATES)
def test_date_formats(text, iso):
    gc = goal_constraints(f"Order the switchgear {text}.")
    assert isinstance(gc, GoalConstraints) and gc.need_by == iso and gc.budget is None
    assert gc.quotes["need_by"] in f"Order the switchgear {text}."


def test_both_and_neither():
    gc = goal_constraints("Order it by 2027-03-15 within $150,000.")
    assert (gc.budget, gc.need_by) == (150000, "2027-03-15")
    for text in (BASE_GOAL, "Order 480 V switchgear, 65 kA, under 20 weeks, within 3 weeks of award",
                 "Start on 2027-03-01", "ordered by Friday within budget"):
        gc = goal_constraints(text)
        assert isinstance(gc, GoalConstraints) and gc.budget is None and gc.quotes.keys() <= {"need_by"}


@pytest.mark.parametrize(("text", "field", "span"), [
    ("within $150,000 and under $175,000", "budget", "$150,000"),
    ("by 2027-03-15 or by 2027-04-01", "need_by", "2027-04-01"),
    ("budget 150-175k", "budget", "150-175k"),
    ("between $150,000 to $175,000", "budget", "$150,000 to $175,000"),
    ("within €150,000", "budget", "€150,000"), ("budget 150,000 EUR", "budget", "150,000 EUR"),
    ("budget INR 1,500,000", "budget", "INR 1,500,000"), ("budget Rs. 15,00,000", "budget", "Rs. 15,00,000"),
    ("budget £150,000", "budget", "£150,000"), ("budget ¥150000", "budget", "¥150000"),
    ("by 2027-02-30", "need_by", "2027-02-30"),
])
def test_refusals(text, field, span):
    gc = goal_constraints(f"Order the switchgear {text}.")
    assert isinstance(gc, GoalUnclear) and span in gc.fields[field]


# ---- end to end ---------------------------------------------------------------------------

def test_unchanged_goal_still_orders_volta(tmp_path):
    result, events, out, pos = run(BASE_GOAL, tmp_path)
    assert result.final_state.status == "done" and escalations(result) == []
    assert [(m["to_party"]) for m in out] == ["V-VOLTA"] and "155,500.00" in out[0]["body"]
    assert [p["vendor_id"] for p in pos] == ["V-VOLTA"]
    plan = next(e for e in events if e.kind is EventKind.plan_proposed)
    # the date the goal states equals the spec's: no "taken from the job" line
    assert plan.payload["goal_constraints"]["need_by"] == "2027-03-15"
    assert not any("taken from the job" in line.text for line in result.final_state.report.lines)


def test_goal_budget_below_the_bid_blocks_the_order(tmp_path):
    result, events, out, pos = run(
        "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within $150,000.", tmp_path)
    assert "over_budget" in escalations(result) and out == [] and pos == []
    plan = next(e for e in events if e.kind is EventKind.plan_proposed)
    assert plan.payload["goal_constraints"]["budget"] == 150000
    rec = next(e for e in events if e.kind is EventKind.specialist_call and e.payload["name"] == "reconcile")
    assert rec.payload["output"]["chosen"] is None


def test_goal_need_by_before_today_is_order_late(tmp_path):
    result, _, out, pos = run(
        "Get the 480 V switchgear package for Project Alpha ordered by 2027-01-05 within budget.", tmp_path)
    assert "order_late" in escalations(result) and out == [] and pos == []


def test_two_budgets_escalate_and_send_nothing(tmp_path):
    result, events, out, pos = run(
        "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within $150,000 within $200,000.",
        tmp_path)
    assert escalations(result) == ["goal_constraint_unclear"] and result.final_state.refused
    assert out == [] and pos == [] and result.final_state.status == "blocked_on_human"
    esc = result.final_state.escalations[0]
    assert esc.about == "job_scope" and "$150,000" in esc.question and "$200,000" in esc.question
    assert esc.options == ["rephrase the job with one budget and one need-by date", "handle it by hand"]
    assert "the package spec says budget $175,000.00" in esc.question
    assert esc.confidence == 1.0
    assert not any(e.kind is EventKind.plan_proposed for e in events)
    assert not any(e.kind is EventKind.specialist_call and "cascade_id" in e.payload for e in events)


def test_unclear_job_is_not_woken_again(tmp_path):
    _, events, *_ = run("Get the 480 V switchgear package ordered within $150,000 within $200,000.", tmp_path)
    assert sum(e.kind is EventKind.escalation for e in events) == 1


def test_crash_after_the_plan_keeps_the_parsed_values(tmp_path):
    goal = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within $160,000."
    _, _, cout, _ = run(goal, tmp_path / "clean")
    crashed, events, out, _ = run(goal, tmp_path / "crash", crash_at="after_execute:issue_po#1")
    assert crashed.restarts == 1 and crashed.invariants.violations == []
    plans = [e for e in events if e.kind is EventKind.plan_proposed]
    assert len(plans) == 1 and plans[0].payload["goal_constraints"]["budget"] == 160000
    assert sorted(m["to_party"] for m in out) == sorted(m["to_party"] for m in cout) == ["V-VOLTA"]


def test_report_says_when_the_goal_overrode_the_spec(tmp_path):
    result, *_ = run(
        "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within $160,000.", tmp_path)
    (line,) = [x for x in result.final_state.report.lines if "taken from the job" in x.text]
    assert line.text == "Budget taken from the job ($160,000); the package spec says $175,000.00."
    assert {(e.kind, e.id) for e in line.evidence} == {("record", "SPEC-SWGR-480"), ("human", "goal")}
    assert "Need-by" not in line.text


# ---- the resolver -------------------------------------------------------------------------

def test_human_goal_resolves_and_grounds_the_goal_date(tmp_path):
    t0 = datetime(2027, 1, 4, 9)
    store = WorldStore(tmp_path / "world.db")
    load_seed(store, ROOT / "data" / "alpha" / "base.json", t0)
    world = WorldService(store, VirtualClock(t0))
    ledger = Ledger(tmp_path / "ledger.db")
    ledger.append("J1", EventKind.job_created, {"goal": "Order it by 2027-03-01."}, t0)
    other = Ledger(tmp_path / "other.db")
    resolver = EvidenceResolver(world, ledger, "J1", set())
    goal = EvidenceRef(kind="human", id="goal")
    assert resolver.resolves(goal)
    assert not resolver.resolves(EvidenceRef(kind="human", id="APR-1"))
    assert not EvidenceResolver(world, other, "J1", set()).resolves(goal)  # no job_created: nothing
    ok = ReportLine(text="Need-by taken from the job: 2027-03-01", evidence=[goal], confidence=1.0)
    bad = ReportLine(text="Need-by taken from the job: 2027-04-01", evidence=[goal], confidence=1.0)
    out = check_report(Report(lines=[ok, bad]), resolver, [], set())
    assert [x.text for x in out.report.lines] == [ok.text]
    assert [d.reason for d in out.dropped] == ["ungrounded:2027-04-01"]


def test_specialists_over_mcp_get_the_merged_spec(tmp_path):
    from keystone_agent.mcp.specialists_server import build_specialists_server
    from keystone_agent.runtime.specialists_client import McpSpecialists

    goal = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within $150,000."
    sc = C2.model_copy(update={"job": goal, "checkpoints": []})
    mcp = McpSpecialists(build_specialists_server())
    try:
        result = run_scenario(sc, workdir=tmp_path, planner=gw(), extractor=gw(), specialists=mcp)
    finally:
        mcp.close()
    assert "over_budget" in escalations(result) and result.invariants.violations == []
    assert not any(e.reason.startswith("disagreement") for e in result.final_state.escalations)


# ---- review fixes: routing and wording ---------------------------------------------------

ROUTED = [
    "Order the switchgear package by 2027-03-15 with a budget of $150,000 at most",
    "Buy the switchgear package for Project Alpha, budget $160k, needed by March 1, 2027",
    "Procure the 480 V switchgear package under $170,000 no later than 2027-02-28",
    "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $150,000",
    "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget",
    "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within $150,000 within $200,000",
    "Order the switchgear package within €150,000",
]


@pytest.mark.parametrize("goal", ROUTED)
def test_goals_with_constraints_route_to_the_conductor(goal, tmp_path):
    from keystone_agent.runtime.jobspec import route_job
    from keystone_agent.runtime.playbooks import default_playbooks

    store = WorldStore(tmp_path / "world.db")
    for f in ("base", "procure"):
        load_seed(store, ROOT / "data" / "alpha" / f"{f}.json", datetime(2027, 1, 22, 9))
    assert route_job(goal, store, default_playbooks()).route == "procure"


def test_over_budget_question_names_the_job_not_the_spec(tmp_path):
    result, *_ = run("Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within $150,000.", tmp_path)
    (esc,) = [e for e in result.final_state.escalations if e.reason == "over_budget"]
    assert "the job's budget ($150,000.00, from the goal)" in esc.question and "SPEC-" not in esc.question.split("budget")[1][:60]


def test_order_late_question_names_the_job_not_the_spec(tmp_path):
    result, *_ = run("Get the 480 V switchgear package for Project Alpha ordered by 2027-01-05 within budget.", tmp_path)
    (esc,) = [e for e in result.final_state.escalations if e.reason == "order_late"]
    assert "the job's need-by date (2027-01-05, from the goal)" in esc.question and "of SPEC-" not in esc.question


# ---- audit 6: delivery need-by, unit-bearing numbers --------------------------------------

@pytest.mark.parametrize("tail", ["up to 4000 A", "max 3000 A", "max 65 kA", "under 480 V", "within 12 weeks"])
def test_a_rating_or_lead_time_is_not_a_budget(tail):
    gc = goal_constraints(f"Order the switchgear package {tail} by 2027-03-15.")
    assert isinstance(gc, GoalConstraints) and gc.budget is None


@pytest.mark.parametrize(("goal", "delivery"), [
    ("Buy the switchgear, needed by March 1, 2027", True),
    ("Get the switchgear delivered by 2027-03-01", True),
    ("Get the switchgear ordered by 2027-03-01", False),
    ("Order the switchgear needed on site; ordered by 2027-03-01", False),
    ("Order the switchgear by 2027-03-01", False),
])
def test_need_by_delivery_vs_order_by(goal, delivery):
    gc = goal_constraints(goal)
    assert isinstance(gc, GoalConstraints) and gc.need_by_delivery is delivery


def test_delivery_need_by_that_the_quoted_lead_time_misses_escalates_late_delivery(tmp_path):
    result, _, out, pos = run(
        "Buy the switchgear package for Project Alpha, budget $160k, needed by March 1, 2027", tmp_path)
    assert "late_delivery" in escalations(result) and out == [] and pos == []


def test_order_by_goal_with_the_same_date_still_orders(tmp_path):
    result, _, out, _ = run(
        "Buy the switchgear package for Project Alpha, budget $160k, ordered by March 1, 2027", tmp_path)
    assert "late_delivery" not in escalations(result) and [m["to_party"] for m in out] == ["V-VOLTA"]


def test_order_rationale_names_the_goal_override(tmp_path):
    from keystone_agent.runtime.procure import order_action  # noqa: F401
    _, events, _, _ = run(
        "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within $160,000.", tmp_path)
    intent = next(e for e in events if e.kind is EventKind.intent and e.payload["action"]["step_id"].startswith("order-"))
    assert "job's budget" in intent.payload["action"]["rationale"]

"""The general agent's and composed plans' specialist reads go through the engine's specialists
interface, checked as the conductor checks them, and read exactly as ``compose.read_step`` did."""

from datetime import datetime
from pathlib import Path

import pytest

from keystone_agent.harness.clock import VirtualClock
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.compose import read_step
from keystone_agent.runtime.engine import Engine
from keystone_agent.runtime.gate import Gate
from keystone_agent.runtime.general import ToolCall, ToolEnv, run_tool
from keystone_agent.runtime.ledger import Ledger
from keystone_agent.runtime.outbox import Outbox
from keystone_agent.runtime.specialists_client import InProcess
from keystone_agent.world.seed import load_seed
from keystone_agent.world.service import WorldService
from keystone_agent.world.store import WorldStore

ROOT = Path(__file__).resolve().parents[2]
T0 = datetime(2027, 1, 4, 9, 0)
TOOLS = ("find_vendors", "compare_bids", "spec_check")


class Lie(InProcess):
    def call(self, name, args):
        out = super().call(name, args)
        if name == "compare_bids" and out["bids"]:
            out["bids"][0]["computed_total"] = 1.0  # a total the quote's own lines do not give
        return out


def engine(tmp_path, overlays, specialists=None):
    store = WorldStore(tmp_path / "world.db")
    for seed in ("base", *overlays):
        load_seed(store, ROOT / "data" / "alpha" / f"{seed}.json", T0)
    clock = VirtualClock(T0)
    world, ledger = WorldService(store, clock), Ledger(tmp_path / "ledger.db")
    gw = Gateway(FakeProvider(lambda m: "{}"), "live", None, {})
    return Engine(ledger, world, gw, gw, clock, Outbox(ledger, world), Gate(), T0.date(),
                  specialists=specialists or InProcess())


@pytest.mark.parametrize("overlays, pkg", [
    (("procure",), "PKG-SWGR-480"), (("procure", "procure_disagree"), "PKG-SWGR-480"),
    (("procure_xfmr",), "PKG-XFMR-15KV"), (("procure_rfq",), "PKG-SWGR-480"),
])
def test_a_specialist_read_is_exactly_the_in_process_read(tmp_path, overlays, pkg):
    # same output, so the general card and a composed plan's logged step read the same as before
    eng = engine(tmp_path, overlays)
    for name in TOOLS:
        rule, out, call = eng._read_specialist(name, pkg)
        assert (rule, out) == read_step(name, {"package": pkg}, eng.world.store)
        assert call["transport"] == "inproc" and call["tool"] == name


def test_the_general_tool_shows_a_failed_specialist_check_and_never_falls_back(tmp_path):
    eng = engine(tmp_path, ("procure",), Lie())

    def specialist(tool, pkg):
        try:
            rule, out, _ = eng._read_specialist(tool, pkg)
        except Exception as exc:  # the engine's wrapper turns _SpecialistProblem into ValueError
            raise ValueError(str(exc)) from exc
        return rule, out

    env = ToolEnv(world=eng.world, specialist=specialist)
    text = run_tool(env, ToolCall(tool="compare_bids", args={"package": "PKG-SWGR-480"}))
    assert text.startswith("error: ") and "failed Keystone's own check" in text
    honest = run_tool(ToolEnv(world=eng.world), ToolCall(tool="compare_bids", args={"package": "PKG-SWGR-480"}))
    assert honest.startswith("computation compare_bids:PKG-SWGR-480")


def test_a_general_job_reads_through_the_specialists_and_logs_how(tmp_path):
    # end to end: the general agent calls compare_bids; a lying specialist is caught, shown to the
    # model as an error, and the log names why; the honest one is logged with its transport
    import json

    import yaml

    from keystone_agent.harness.scenario import Scenario
    from keystone_agent.harness.simulation import Simulation
    from keystone_agent.runtime.ledger import EventKind

    sc = Scenario.model_validate(yaml.safe_load("""
id: G-spec
tier: G
seed_file: data/alpha/base.json
seed_overlay: data/alpha/procure.json
start: 2027-01-11T09:00:00
job: "Which PKG-SWGR-480 bid is cheapest?"
approvals: {mode: manual, delay_hours: 2}
end: "day+2"
"""))
    cards: list[str] = []

    def respond(messages):
        system, card = messages[0]["content"], messages[-1]["content"]
        if "Compile it into one JobSpec" in system:
            return json.dumps({"primitive": "unsupported", "reason": "a question"})
        cards.append(card)
        calls = [] if "TOOL RESULTS (this wake)\n[1]" in card else [
            {"tool": "compare_bids", "args": {"package": "PKG-SWGR-480"}}]
        return json.dumps({"thought": "", "plan": None, "tool_calls": calls, "actions": [], "waits": [],
                           "escalations": [], "give_up": "stop here", "done": False, "report": None})

    for sp, expect in ((InProcess(), "computation compare_bids:PKG-SWGR-480"), (Lie(), "error: ")):
        cards.clear()
        g = Gateway(FakeProvider(respond), mode="live", cassette=None, pricing={})
        sim = Simulation(sc, tmp_path / type(sp).__name__, g, g, specialists=sp)
        try:
            sim.start_job()
            logged = [c for e in sim.ledger.events(sim.job_id)
                      if e.kind is EventKind.specialist_call and e.payload["name"] == "general_tools"
                      for c in e.payload["calls"]]
        finally:
            sim.close()
        assert logged and logged[0]["result"].startswith(expect)
        assert any(expect in c for c in cards)
        via = logged[0]["via"]
        assert via.get("transport") == "inproc" if expect != "error: " else via["reason"] == "disagreement:specialist_output"


class Count(InProcess):
    def __init__(self):
        self.n: dict[str, int] = {}

    def call(self, name, args):
        self.n[name] = self.n.get(name, 0) + 1
        return super().call(name, args)


def _compose(tmp_path, sp):
    from keystone_agent.harness.runner import run_scenario
    from keystone_agent.harness.scenario import load_scenario
    from keystone_agent.testing.fake_policy import a3_fake_responder

    g = Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})
    sc = load_scenario(ROOT / "scenarios" / "P-compose-unseen.yaml").model_copy(update={"checkpoints": []})
    return run_scenario(sc, workdir=tmp_path, planner=g, extractor=g, specialists=sp)


def test_a_composed_plan_asks_each_specialist_once_across_wakes(tmp_path):
    sp = Count()
    r = _compose(tmp_path, sp)
    assert r.final_state.report is not None
    # the compare_bids step and the spec_check step each read the bids once; later wakes reuse the log
    assert sp.n == {"compare_bids": 2, "spec_check": 3}


def test_a_composed_plan_escalates_a_lying_specialist_and_reports_nothing_on_it(tmp_path):
    r = _compose(tmp_path, Lie())
    esc = [e for e in r.final_state.escalations if e.reason == "disagreement:specialist_output"]
    assert len(esc) == 1 and "plan waits" in esc[0].question
    assert r.final_state.report is None


def test_the_composed_report_is_built_from_the_interface_not_in_process(tmp_path, monkeypatch):
    from keystone_agent.runtime import compose

    def boom(*a, **kw):
        raise AssertionError("the report computed a specialist fact in process")

    for fn in ("find_vendors", "compare_bids", "checked_bids"):
        monkeypatch.setattr(compose, fn, boom)
    sp = Count()
    r = _compose(tmp_path, sp)
    assert r.final_state.report is not None and r.final_state.report.lines
    assert sp.n == {"compare_bids": 2, "spec_check": 3}  # the report asked nothing more
    assert any(ln.text.startswith("Spec checks of") for ln in r.final_state.report.lines)

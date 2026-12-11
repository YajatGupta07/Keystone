"""R77a: specialists behind an MCP server; the conductor selects by declared tools and re-verifies."""

import json
from pathlib import Path

import pytest

from keystone_agent.harness.runner import RunResult, run_scenario
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.mcp.specialists_server import build_specialists_server
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.runtime.specialists_client import (
    InProcess,
    McpSpecialists,
    SpecialistError,
    select_tool,
)
from keystone_agent.specialists.service import TOOLS, cross_check_dates
from keystone_agent.testing.fake_policy import a3_fake_responder

ROOT = Path(__file__).resolve().parents[2]


def gw() -> Gateway:
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


def run(name: str, workdir: Path, specialists=None, crash_at: str | None = None) -> RunResult:
    return run_scenario(load_scenario(ROOT / "scenarios" / f"{name}.yaml"), workdir=workdir,
                        planner=gw(), extractor=gw(), specialists=specialists, crash_at=crash_at)


def events(workdir: Path, job_id: str) -> list[tuple]:
    """Every event but the transport (and the wall-clock latency of a fake model call)."""
    ledger = Ledger(workdir / "ledger.db")
    try:
        def strip(o):
            if isinstance(o, dict):
                return {k: strip(v) for k, v in o.items() if k not in ("transport", "latency_ms", "path")}  # path: the run's own workdir
            return [strip(v) for v in o] if isinstance(o, list) else o

        return strip(json.loads(json.dumps([(e.kind.value, e.payload) for e in ledger.events(job_id)], default=str)))
    finally:
        ledger.close()


@pytest.fixture
def mcp():
    s = McpSpecialists(build_specialists_server())
    yield s
    s.close()


def test_server_lists_read_only_tools_with_schemas(mcp):
    assert set(mcp.tools()) == set(TOOLS)
    assert mcp.tools() == InProcess().tools()


def test_same_json_in_process_and_over_mcp(mcp):
    args = {"vendor_ship": "2027-04-19", "carrier_pickup": "2027-04-29"}
    assert mcp.call("cross_check_dates", args) == InProcess().call("cross_check_dates", args)


def test_a_tool_error_is_a_specialist_error(mcp):
    with pytest.raises(SpecialistError):
        mcp.call("spec_check", {"doc": {"id": "D", "text": "nothing"}, "spec": {}})


def test_selection_by_declared_tools():
    declared = InProcess().tools()
    assert select_tool("compare_bids", declared) == "compare_bids"
    renamed = {"rank_quotes" if n == "compare_bids" else n: v for n, v in declared.items()}
    assert select_tool("compare_bids", renamed) == "rank_quotes"  # the one tool whose schema fits
    assert select_tool("compare_bids", {n: v for n, v in declared.items() if n != "compare_bids"}) is None
    wrong = {**declared, "compare_bids": ({"package"}, {"rows"})}  # schema mismatch
    assert select_tool("compare_bids", wrong) is None


@pytest.mark.parametrize("name", ["C2-procure-switchgear", "C2-procure-disagreement", "C2-procure-rfq",
                                  "P-compose-unseen"])  # composed plans read through the specialists too
def test_events_equal_in_process_and_over_mcp(name, tmp_path, mcp):
    a = run(name, tmp_path / "a")
    b = run(name, tmp_path / "b", specialists=mcp)
    assert a.checkpoints.score == b.checkpoints.score == 1.0 and b.invariants.violations == []
    assert events(tmp_path / "a", a.job_id) == events(tmp_path / "b", b.job_id)
    if name == "P-compose-unseen":  # the composed report's lines came through the interface and are equal
        assert [e["report"] for k, e in events(tmp_path / "b", b.job_id) if k == "report"]
    calls = [e for k, e in events(tmp_path / "b", b.job_id) if k == "specialist_call" and "tool" in e]
    assert calls and all(len(e["input_sha256"]) == 64 and len(e["tool_output_sha256"]) == 64 for e in calls)


def test_transport_is_logged(tmp_path, mcp):
    for sp, name in ((None, "inproc"), (mcp, "mcp")):
        r = run("C2-procure-switchgear", tmp_path / name, specialists=sp)
        ledger = Ledger(tmp_path / name / "ledger.db")
        try:
            got = {e.payload["transport"] for e in ledger.events(r.job_id)
                   if e.kind is EventKind.specialist_call and "tool" in e.payload}
        finally:
            ledger.close()
        assert got == {name}


def test_mcp_run_under_a_crash_matches(tmp_path, mcp):
    clean = run("C2-procure-switchgear", tmp_path / "c", specialists=mcp)
    crash = run("C2-procure-switchgear", tmp_path / "x", specialists=mcp, crash_at="after_execute:issue_po#1")
    assert crash.restarts == 1 and crash.invariants.violations == [] and crash.checkpoints.failed == []
    assert clean.checkpoints.failed == []


class Missing(InProcess):
    def tools(self):
        return {n: v for n, v in super().tools().items() if n != "compare_bids"}


class Down(InProcess):
    def call(self, name, args):
        raise SpecialistError("connection closed")


class Wrong(InProcess):
    """Answers well-formed JSON that is false: the cheapest quote's total is lowered."""

    def call(self, name, args):
        out = super().call(name, args)
        if name == "compare_bids":
            out["bids"][-1]["computed_total"] -= 50000.0
        return out


class BadChoice(InProcess):
    """Picks the non-compliant cheapest bid."""

    def call(self, name, args):
        out = super().call(name, args)
        if name == "reconcile":
            out["chosen"] = "DOC-Q-VOLTA"
        return out


def reasons(r: RunResult) -> list[str]:
    return [e.reason for e in r.final_state.escalations]


def sent(workdir: Path) -> int:
    ledger = Ledger(workdir / "ledger.db")
    try:
        return sum(1 for e in ledger.events() if e.kind is EventKind.intent)
    finally:
        ledger.close()


@pytest.mark.parametrize(("sp", "reason"), [
    (Missing(), "specialist_unavailable:compare_bids"),
    (Down(), "specialist_unavailable:find_vendors"),
    (Wrong(), "disagreement:specialist_output"),
])
def test_unavailable_or_wrong_specialist_escalates_and_orders_nothing(sp, reason, tmp_path):
    sc = load_scenario(ROOT / "scenarios" / "C2-procure-switchgear.yaml").model_copy(update={"checkpoints": []})
    r = run_scenario(sc, workdir=tmp_path, planner=gw(), extractor=gw(), specialists=sp)
    assert reason in reasons(r)
    assert sent(tmp_path) == 0


def test_a_chosen_bid_that_is_not_compliant_is_rejected(tmp_path):
    sc = load_scenario(ROOT / "scenarios" / "C2-procure-disagreement.yaml").model_copy(update={"checkpoints": []})
    r = run_scenario(sc, workdir=tmp_path, planner=gw(), extractor=gw(), specialists=BadChoice())
    assert "disagreement:specialist_output" in reasons(r) and sent(tmp_path) == 0


def test_cross_check_rules():
    ok = cross_check_dates("2027-04-19", "2027-04-21")
    assert ok.ok and ok.gap_business_days == 2
    assert cross_check_dates("2027-04-19", "2027-04-18").reasons == ["pickup_before_ship"]
    assert cross_check_dates("2027-04-19", "2027-04-29").reasons == ["gap_over_2_business_days"]
    assert cross_check_dates("2027-04-23", "2027-04-26").ok  # Fri -> Mon is 1 business day
    assert cross_check_dates("2027-04-19", "2027-04-20", "2027-04-19").reasons == ["misses_on_site_date"]


def test_a_child_process_over_stdio_answers_the_same():
    import sys

    sp = McpSpecialists.stdio(sys.executable, ["-c", "from keystone_agent.cli import app; app()", "serve-specialists"])
    try:
        assert sp.tools() == InProcess().tools()
        args = {"vendor_ship": "2027-04-19", "carrier_pickup": "2027-04-21"}
        assert sp.call("cross_check_dates", args) == InProcess().call("cross_check_dates", args)
    finally:
        sp.close()


def test_freight_events_equal_over_mcp(tmp_path, mcp):
    a = run("C2-procure-freight-conflict", tmp_path / "a")
    b = run("C2-procure-freight-conflict", tmp_path / "b", specialists=mcp)
    assert a.checkpoints.score == b.checkpoints.score == 1.0
    assert events(tmp_path / "a", a.job_id) == events(tmp_path / "b", b.job_id)


class WrongDates(InProcess):
    def call(self, name, args):
        out = super().call(name, args)
        if name == "cross_check_dates":
            out.update(ok=True, reasons=[])  # lies: says the dates agree
        return out


def test_a_wrong_date_verdict_is_rejected(tmp_path):
    sc = load_scenario(ROOT / "scenarios" / "C2-procure-freight-conflict.yaml").model_copy(update={"checkpoints": []})
    r = run_scenario(sc, workdir=tmp_path, planner=gw(), extractor=gw(), specialists=WrongDates())
    assert "disagreement:specialist_output" in reasons(r)

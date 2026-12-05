"""The shared stepping loop: time-bounded steps, quiet stops, human approvals, restarts."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from keystone_agent.harness.runner import run_scenario
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.harness.simulation import Simulation
from keystone_agent.llm.gateway import FakeProvider, Gateway, LLMUnavailable
from keystone_agent.runtime.ledger import EventKind
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.service import AGENT_ID
from keystone_agent.world.store import WorldStore

A3 = Path(__file__).resolve().parents[2] / "scenarios" / "A3-late-submittals.yaml"
START = datetime(2027, 1, 11, 9, 0)


def gw() -> Gateway:
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


def sim(workdir: Path, auto_approve: bool | None = None) -> Simulation:
    return Simulation(load_scenario(A3), workdir, gw(), gw(), auto_approve=auto_approve)


def outbound(s: Simulation) -> list[dict]:
    return [m for m in s.store.query("message") if m["from_party"] == AGENT_ID]


def test_step_until_time_stops_there_and_sets_clock(tmp_path):
    s = sim(tmp_path)
    try:
        s.start_job()
        t = START + timedelta(hours=1)
        result = s.step_until(t)
        assert result == {"sim_time": t, "stopped": "until"}
        assert s.clock.now() == t
        assert outbound(s) == []  # auto-approvals fall due at 11:00, after t
        s.step_until(START + timedelta(hours=2))
        assert len(outbound(s)) == 3  # the three first chases, approved at 11:00
    finally:
        s.close()


def test_step_until_never_moves_past_scenario_end(tmp_path):
    s = sim(tmp_path)
    try:
        s.start_job()
        s.step_until(START + timedelta(days=30))
        assert s.clock.now() <= s.end
        assert s.engine.state(s.job_id).status == "done"
    finally:
        s.close()


def test_until_quiet_hands_control_to_a_human(tmp_path):
    s = sim(tmp_path, auto_approve=False)
    try:
        s.start_job()
        result = s.step_until(until_quiet=True)
        assert result["stopped"] == "awaiting_human"
        assert s.clock.now() == START  # time does not run while a human is asked
        awaiting = s.awaiting_approvals()
        assert len(awaiting) == 3
        assert outbound(s) == []

        for aid in awaiting:
            outcome = s.approve(aid)
            assert outcome is not None and outcome.status == "executed"
        assert len(outbound(s)) == 3
        approval_events = [
            e for e in s.ledger.events(s.job_id) if e.kind is EventKind.approval_granted
        ]
        assert {e.payload["by"] for e in approval_events} == {"human"}

        result = s.step_until(until_quiet=True)  # replies arrive, the 2nd chase is proposed
        assert s.clock.now() > START
        assert result["stopped"] == "awaiting_human"
    finally:
        s.close()


def test_manual_never_auto_approves_and_runs_to_end_without_a_human(tmp_path):
    s = sim(tmp_path, auto_approve=False)
    try:
        s.start_job()
        assert s.step_until()["stopped"] == "idle"  # no timers left: nobody approves
        assert outbound(s) == []
        assert len(s.awaiting_approvals()) == 3
    finally:
        s.close()


def test_reject_wakes_the_job_and_nothing_is_sent(tmp_path):
    s = sim(tmp_path, auto_approve=False)
    try:
        s.start_job()
        s.step_until(until_quiet=True)
        for aid in s.awaiting_approvals():
            s.reject(aid, "not now")
        s.step_until(START + timedelta(minutes=1))
        events = s.ledger.events(s.job_id)
        assert sum(e.kind is EventKind.approval_denied for e in events) == 3
        assert [e.payload["reason"] for e in events if e.kind is EventKind.wake][-1] == "approval"
        assert outbound(s) == []
    finally:
        s.close()


def test_restart_logs_only_restart_and_keeps_the_job(tmp_path):
    s = sim(tmp_path, auto_approve=False)
    try:
        s.start_job()
        s.step_until(until_quiet=True)
        before = s.awaiting_approvals()
        engine = s.engine
        s.restart()
        assert s.engine is not engine  # a new process
        assert s.restarts == 1
        assert s.awaiting_approvals() == before
        events = s.ledger.events(s.job_id)
        restart_idx = max(i for i, e in enumerate(events) if e.kind is EventKind.restart)
        assert events[restart_idx].payload == {}
        assert events[restart_idx + 1].kind is EventKind.wake
        assert events[restart_idx + 1].payload["reason"] == "restart"
    finally:
        s.close()


def test_step_before_start_job_is_an_error(tmp_path):
    s = sim(tmp_path)
    try:
        with pytest.raises(ValueError, match="start_job"):
            s.step_until()
    finally:
        s.close()


def test_simulation_to_end_matches_run_scenario(tmp_path):
    planner, extractor = gw(), gw()
    result = run_scenario(
        load_scenario(A3), workdir=tmp_path / "runner", planner=planner, extractor=extractor
    )
    s = sim(tmp_path / "sim")
    try:
        s.start_job()
        s.step_until()
        mine = [(m["to_party"], m["subject"], m["sent_at"]) for m in outbound(s)]
        state = s.engine.state(s.job_id)
    finally:
        s.close()
    assert state.report is not None and result.final_state.report is not None
    assert state.report.at_risk == result.final_state.report.at_risk
    store = WorldStore(tmp_path / "runner" / "world.db")
    try:
        theirs = [
            (m["to_party"], m["subject"], m["sent_at"])
            for m in store.query("message")
            if m["from_party"] == AGENT_ID
        ]
    finally:
        store.close()
    assert mine == theirs


def test_llm_outage_schedules_the_retry_wake(tmp_path):
    calls = {"n": 0}

    def flaky(messages: list[dict]) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise LLMUnavailable("model down")
        return a3_fake_responder(messages)

    def flaky_gw() -> Gateway:
        return Gateway(FakeProvider(flaky), mode="live", cassette=None, pricing={})

    s = Simulation(load_scenario(A3), tmp_path, flaky_gw(), flaky_gw())
    try:
        with pytest.raises(LLMUnavailable):
            s.start_job()
        assert s.pending_timers == 1  # the engine's 1h retry wake was scheduled
        assert s.clock.next_at() == START + timedelta(hours=1)
        assert s.step_until()["stopped"] == "finished"
        state = s.engine.state(s.job_id)
        assert state.report is not None
        assert state.report.at_risk == ["S-262300-01", "S-263213-01"]
    finally:
        s.close()


def test_step_until_stops_at_the_scenario_end(tmp_path):
    scenario = load_scenario(A3).model_copy(update={"end": "day+1"})
    s = Simulation(scenario, tmp_path, gw(), gw())
    try:
        s.start_job()
        assert s.step_until()["stopped"] == "end"  # the next timer lies beyond the end
    finally:
        s.close()


def test_failed_timer_wake_skips_the_merged_wake_but_handles_every_timer(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw())
    try:
        s.start_job()
        at = s.clock.now() + timedelta(hours=1)
        s.clock.schedule(at, {"kind": "boom"})
        s.clock.schedule(at, {"kind": "wake"})
        handled, wakes = [], []
        real = s._handle

        def handle(timer):
            handled.append(timer.payload["kind"])
            if timer.payload["kind"] == "boom":
                raise LLMUnavailable("down")
            return real(timer)

        s._handle = handle
        s._call = lambda fn: wakes.append(fn)
        with pytest.raises(LLMUnavailable):
            s.step_until(until_quiet=False)
        assert handled == ["boom", "wake"] and wakes == []  # no timer lost, no second LLM call
    finally:
        s.close()


def test_run_json_written_once_and_kept_on_restart(tmp_path):
    import json

    s = sim(tmp_path)
    try:
        meta = json.loads((tmp_path / "run.json").read_text())
        assert set(meta) == {"run_id", "scenario", "live_channels"}
        assert meta["scenario"] == "A3" and meta["live_channels"] is False
        assert len(meta["run_id"]) == 32 and s.run_id == meta["run_id"]
        s.start_job()
        s.restart()
        assert json.loads((tmp_path / "run.json").read_text()) == meta
    finally:
        s.close()
    s2 = sim(tmp_path)  # a new rehearsal over the same directory is a new run (R101)
    try:
        assert s2.run_id != meta["run_id"]
        assert json.loads((tmp_path / "run.json").read_text())["run_id"] == s2.run_id
    finally:
        s2.close()
    other = tmp_path / "other"
    s3 = sim(other)  # a new load is a new run
    try:
        assert s3.run_id != meta["run_id"]
    finally:
        s3.close()

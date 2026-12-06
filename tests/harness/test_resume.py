"""Resume a run after the process is gone (task 19): clock, timers, run id, real channels."""
import json
import signal
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from _kill_child import A3, CONFIG, START, PersistentFake, gw
from typer.testing import CliRunner

from keystone_agent.cli import app
from keystone_agent.harness.invariants import check_invariants
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.harness.simulation import Simulation
from keystone_agent.host import Host


def timers(s: Simulation) -> list:
    return sorted(
        (t.at, json.dumps(t.payload, sort_keys=True, default=str))
        for t in s.clock.timers() if t.payload["kind"] != "wake"
    )


def test_resume_restores_clock_and_timers(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(), auto_approve=True)
    s.start_job()
    s.step_until(START + timedelta(days=2))
    before = (s.clock.now(), timers(s), s.job_id, s.run_id, s.engine.next_wake_at(s.job_id))
    assert before[1]
    s.close()
    r = Simulation.resume(tmp_path, gw(), gw(), auto_approve=True)  # no router: simulated run
    try:
        assert (r.clock.now(), timers(r), r.job_id, r.run_id) == before[:4]
        assert r.restarts == 1 and not r.live
        r.step_until()
        assert r.finished()
        assert check_invariants(r.ledger, r.store).ok
    finally:
        r.close()


def test_resume_without_run_dir_errors(tmp_path):
    with pytest.raises(ValueError, match="no run to resume in"):
        Simulation.resume(tmp_path / "nope", gw(), gw())
    (tmp_path / "empty").mkdir()
    with pytest.raises(ValueError, match="no run to resume in"):
        Simulation.resume(tmp_path / "empty", gw(), gw())


def test_resume_torn_or_missing_state_names_the_file(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw())
    s.close()
    (tmp_path / "sim_state.json").write_text('{"job_id": "J-0')
    with pytest.raises(ValueError, match="sim_state.json"):
        Simulation.resume(tmp_path, gw(), gw())
    (tmp_path / "sim_state.json").unlink()
    with pytest.raises(ValueError, match="sim_state.json"):
        Simulation.resume(tmp_path, gw(), gw())


def test_resume_live_run_needs_connectors(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(),
                   connectors=(CONFIG, {"gmail": PersistentFake(tmp_path / "d.json")}))
    s.close()
    with pytest.raises(ValueError, match="live"):
        Simulation.resume(tmp_path, gw(), gw())


def test_host_and_cli_resume_without_run_error(tmp_path):
    host = Host(None, tmp_path, "live")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="no run to resume in"):
        host.resume("A3-late-submittals")
    res = CliRunner().invoke(app, ["resume", "A3-late-submittals", "--workdir", str(tmp_path / "x"),
                                   "--mode", "replay", "--profile", "groq"])
    assert res.exit_code != 0 and "no run to resume in" in res.output


def test_real_kill_mid_run_resumes_exactly_once(tmp_path):
    if not hasattr(signal, "SIGKILL"):
        pytest.skip("no SIGKILL on this platform")
    run, delivered = tmp_path / "run", tmp_path / "delivered.json"
    child = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("_kill_child.py")), str(run), str(delivered)],
        env={"PYTHONPATH": str(Path(__file__).parents[2] / "src"), "PATH": ""},
        capture_output=True, timeout=120, check=False,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr.decode()
    sent = json.loads(delivered.read_text())
    assert len(sent) == 1  # delivered for real, then the process died before recording it
    adapter = PersistentFake(delivered)
    r = Simulation.resume(run, gw(), gw(), auto_approve=False, connectors=(CONFIG, {"gmail": adapter}))
    try:
        assert r.live and r.job_id == "J-0001"
        for _ in range(20):
            for aid in r.awaiting_approvals():
                r.approve(aid)
            if r.step_until(until_quiet=True)["stopped"] != "awaiting_human":
                break
        keys = [d["key"] for d in adapter.delivered]
        assert keys[0] == sent[0]["key"] and len(keys) == len(set(keys))  # exactly once, same run id
        assert check_invariants(r.ledger, r.store).ok
    finally:
        r.close()

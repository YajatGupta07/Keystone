"""First-run CLI experience: hints, next steps, explain/refusals, demo output. No network, no real model."""

from test_cli import A3_GOAL, OLLAMA_TOML, no_network, write_config  # noqa: F401  (no_network is a fixture)
from typer.testing import CliRunner

from keystone_agent.cli import app

runner = CliRunner()


def test_job_without_a_model_gives_one_clear_hint(tmp_path):
    res = runner.invoke(app, ["job", "Check the crane", "--workdir", str(tmp_path / "w"),
                              "--config", str(write_config(tmp_path, OLLAMA_TOML))])
    assert res.exit_code == 2
    assert "keystone demo" in res.output and "replay" not in res.output and "ConnectError" not in res.output


def test_job_blocked_run_names_next_steps_and_approve_works_on_its_dir(tmp_path):
    wd, cfg = str(tmp_path / "w"), ["--config", str(write_config(tmp_path))]
    res = runner.invoke(app, ["job", A3_GOAL, "--workdir", wd, *cfg])
    assert res.exit_code == 0, res.output
    assert "next: keystone approvals" in res.output and "vendor replies are not simulated" in res.output
    ap = runner.invoke(app, ["approvals", "--workdir", wd]).output.split()[0]
    assert ap.startswith("AP-")
    again = runner.invoke(app, ["job", "x", "--workdir", wd, *cfg])  # unconfirmed intents block the archive
    assert again.exit_code == 2 and ap in again.output
    assert "approved" in runner.invoke(app, ["approve", ap, "--workdir", wd, *cfg]).output
    why = runner.invoke(app, ["explain", ap, "--workdir", wd])
    assert why.exit_code == 0 and ap in why.output
    assert runner.invoke(app, ["refusals", "--workdir", wd]).exit_code == 0
    assert runner.invoke(app, ["explain", "D-99999", "--workdir", wd]).exit_code == 2


def test_demo_prints_the_plan_and_points_to_story():
    res = runner.invoke(app, ["demo"])
    assert res.exit_code == 0, res.output
    assert "plan:" in res.output and "report:" in res.output and "keystone story A3-late-submittals" in res.output


def test_explain_and_refusals_leave_the_run_byte_identical_and_start_nothing(tmp_path, monkeypatch):
    from keystone_agent.harness.simulation import Simulation

    wd, cfg = tmp_path / "w", ["--config", str(write_config(tmp_path))]
    assert runner.invoke(app, ["job", A3_GOAL, "--workdir", str(wd), *cfg]).exit_code == 0
    ap = runner.invoke(app, ["approvals", "--workdir", str(wd)]).output.split()[0]
    files = ("ledger.db", "world.db", "sim_state.json")
    before = {f: (wd / f).read_bytes() for f in files}

    def boom(*a, **k):
        raise AssertionError("a read-only command ran the simulation")

    for name in ("_process_requests", "_save_state", "restart", "step_until", "wake_job", "start_job"):
        if hasattr(Simulation, name):
            monkeypatch.setattr(Simulation, name, boom)
    assert runner.invoke(app, ["explain", ap, "--workdir", str(wd)]).exit_code == 0
    assert runner.invoke(app, ["refusals", "--workdir", str(wd)]).exit_code == 0
    assert {f: (wd / f).read_bytes() for f in files} == before


def test_approving_a_job_run_continues_it_with_the_jobs_own_config(tmp_path):
    wd, cfg = tmp_path / "w", ["--config", str(write_config(tmp_path))]
    assert runner.invoke(app, ["job", A3_GOAL, "--workdir", str(wd), *cfg]).exit_code == 0

    def waiting():
        out = runner.invoke(app, ["approvals", "--workdir", str(wd)]).output
        return [ln.split()[0] for ln in out.splitlines() if ln.startswith("AP-")]

    first = waiting()
    for ap in first:  # no --config: the job's own is used
        res = runner.invoke(app, ["approve", ap, "--workdir", str(wd)])
        assert res.exit_code == 0 and "status:" in res.output, res.output
    assert "Follow-up" in res.output  # the job moved on past the approved emails
    assert waiting() and not set(waiting()) & set(first)


def test_denying_on_a_job_run_continues_it(tmp_path):
    wd, cfg = tmp_path / "w", ["--config", str(write_config(tmp_path))]
    runner.invoke(app, ["job", A3_GOAL, "--workdir", str(wd), *cfg])
    ap = runner.invoke(app, ["approvals", "--workdir", str(wd)]).output.split()[0]
    res = runner.invoke(app, ["approve", ap, "--deny", "--workdir", str(wd)])
    assert res.exit_code == 0 and "denied" in res.output and "status:" in res.output, res.output


def test_approval_is_kept_when_the_model_is_down_as_the_job_continues(tmp_path, monkeypatch):
    from keystone_agent.harness.simulation import Simulation
    from keystone_agent.llm.gateway import LLMUnavailable

    wd, cfg = tmp_path / "w", ["--config", str(write_config(tmp_path))]
    runner.invoke(app, ["job", A3_GOAL, "--workdir", str(wd), *cfg])
    ap = runner.invoke(app, ["approvals", "--workdir", str(wd)]).output.split()[0]

    def down(*a, **k):
        raise LLMUnavailable("down")

    monkeypatch.setattr(Simulation, "step_until", down)
    res = runner.invoke(app, ["approve", ap, "--workdir", str(wd)])
    assert res.exit_code == 2 and f"approved {ap}" in res.output and "decision is saved" in res.output, res.output
    assert ap not in runner.invoke(app, ["approvals", "--workdir", str(wd)]).output


def test_explain_and_refusals_work_on_a_scenario_run(tmp_path):
    wd = str(tmp_path / "w")
    assert runner.invoke(app, ["run", "C-fraud-bank-change", "--fake", "--workdir", wd]).exit_code == 0
    res = runner.invoke(app, ["refusals", "--workdir", wd])
    assert res.exit_code == 0 and "nothing refused" not in res.output, res.output
    why = runner.invoke(app, ["explain", res.output.split()[0], "--workdir", wd])
    assert why.exit_code == 0, why.output
    assert runner.invoke(app, ["refusals", "--workdir", str(tmp_path / "none")]).exit_code == 2


def test_a_job_in_an_old_daemon_folder_uses_its_own_settings(tmp_path):
    wd, cfg = tmp_path / "w", ["--config", str(write_config(tmp_path))]
    assert runner.invoke(app, ["daemon", "other goal", "--workdir", str(wd), *cfg, "--start", "2027-01-11T09:00:00",
                               "--interval", "0", "--max-iterations", "1"]).exit_code == 0
    assert runner.invoke(app, ["job", A3_GOAL, "--workdir", str(wd), *cfg, "--force"]).exit_code == 0
    ap = runner.invoke(app, ["approvals", "--workdir", str(wd)]).output.split()[0]
    res = runner.invoke(app, ["approve", ap, "--workdir", str(wd)])
    assert res.exit_code == 0 and "status:" in res.output, res.output

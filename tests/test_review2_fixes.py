import json
import threading

from test_cli import A3_GOAL, app, runner, write_config

from keystone_agent import daemon
from keystone_agent.export import records_for

START = ["--start", "2027-01-11T09:00:00", "--interval", "0", "--max-iterations", "1"]


def _daemon(tmp_path, *extra, goal=A3_GOAL, wd=None):
    wd = wd or tmp_path / "d"
    return wd, runner.invoke(app, ["daemon", *([goal] if goal else []), "--workdir", str(wd),
                                   "--config", str(write_config(tmp_path)), *extra])


def _pending(wd):
    out = runner.invoke(app, ["approvals", "--workdir", str(wd)]).output
    return [ln.split()[0] for ln in out.splitlines() if ln.strip() != "nothing waiting"]


def _timers(wd):
    return [t["payload"]["kind"] for t in json.loads((wd / "sim_state.json").read_text())["timers"]]


def test_approve_and_deny_save_their_wake_timer(tmp_path, monkeypatch):
    monkeypatch.setenv("KEYSTONE_APPROVER", "Priya")
    wd, _ = _daemon(tmp_path, *START)
    ids, cfg = _pending(wd), ["--config", str(write_config(tmp_path))]
    assert len(ids) > 1
    assert runner.invoke(app, ["approve", ids[0], "--workdir", str(wd), *cfg]).exit_code == 0
    assert "approval" in _timers(wd)
    assert runner.invoke(app, ["approve", ids[1], "--deny", "--workdir", str(wd), *cfg]).exit_code == 0
    assert _timers(wd).count("approval") == 2


def test_daemon_over_an_existing_run_archives_it(tmp_path):
    wd = tmp_path / "d"
    cfg = ["--config", str(write_config(tmp_path))]
    runner.invoke(app, ["job", A3_GOAL, "--workdir", str(wd), *cfg])
    old = json.loads((wd / "run.json").read_text())["run_id"]
    res = runner.invoke(app, ["daemon", "other goal", "--workdir", str(wd), *cfg, *START, "--force"])
    assert res.exit_code == 0, res.output
    assert json.loads((wd / "run.json").read_text())["run_id"] != old
    assert list((tmp_path / "archive").glob("*/d/run.json"))


def test_failed_first_start_does_not_stick(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    wd, res = _daemon(tmp_path, "--seed", str(bad), "--interval", "0", "--max-iterations", "1", goal="g")
    assert res.exit_code != 0
    wd, res = _daemon(tmp_path, *START, goal="g", wd=wd)  # a corrected retry starts fresh
    assert res.exit_code == 0 and (wd / "sim_state.json").is_file(), res.output


def test_start_with_a_timezone_is_stored_naive_utc(tmp_path):
    wd, res = _daemon(tmp_path, "--start", "2027-01-11T09:00:00Z", "--interval", "0", "--max-iterations", "1")
    assert res.exit_code == 0, res.output
    meta = json.loads((wd / "daemon.json").read_text())
    assert meta["start"] == "2027-01-11T09:00:00"


def test_approve_does_not_log_a_restart(tmp_path):
    wd, _ = _daemon(tmp_path, *START)

    def restarts():
        return sum(r["kind"] == "restart" for r in records_for(wd) if r["record"] == "ledger_event")

    before = restarts()
    runner.invoke(app, ["approve", _pending(wd)[0], "--workdir", str(wd), "--config", str(write_config(tmp_path))])
    assert restarts() == before


def test_backoff_does_not_overflow(monkeypatch):
    waits = []
    monkeypatch.setattr(daemon, "_wait", lambda stop, s: waits.append(s))
    n = 1100

    def boom():
        raise RuntimeError("x")

    daemon.run_loop(boom, 10.0, threading.Event(), max_iterations=n)
    assert len(waits) == n - 1 and waits[-1] == daemon.MAX_BACKOFF_S


def test_crash_at_a_point_that_never_fires_fails_the_run(tmp_path):
    res = runner.invoke(app, ["run", "A3", "--mode", "live", "--crash-at", "after_execute:place_order#1",
                              "--workdir", str(tmp_path / "w"), "--config", str(write_config(tmp_path))])
    assert res.exit_code == 1 and "never reached" in res.output

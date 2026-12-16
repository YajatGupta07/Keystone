import httpx
from typer.testing import CliRunner

from keystone_agent import cli
from keystone_agent.cli import app
from keystone_agent.connectors import auth, config
from tests.connectors.test_slack_approvals import ALICE, FakeSlack
from tests.test_cli import A3_GOAL, write_config

runner = CliRunner()


def setup_slack(monkeypatch, approvers=f'["{ALICE}"]'):
    config.DEFAULT_DIR.mkdir(parents=True, exist_ok=True)
    (config.DEFAULT_DIR / "connectors.toml").write_text(
        f'slack_jobs_channel = "CJOBS"\nslack_approvers = {approvers}\n', encoding="utf-8")
    auth.slack_save("xoxb-test")
    fake = FakeSlack()
    monkeypatch.setattr(cli, "_slack_client", lambda: httpx.Client(transport=httpx.MockTransport(fake)))
    return fake


def tick(tmp_path):
    return runner.invoke(app, ["daemon", A3_GOAL, "--workdir", str(tmp_path / "d"),
                               "--config", str(write_config(tmp_path)), "--interval", "0",
                               "--max-iterations", "2", "--start", "2027-01-11T09:00:00"])


def test_daemon_posts_each_waiting_approval_once_then_approves_on_reaction(tmp_path, monkeypatch):
    fake = setup_slack(monkeypatch)
    assert tick(tmp_path).exit_code == 0
    posted = fake.top()
    assert posted and len({p["text"] for p in posted}) == len(posted)  # two ticks, no repeats
    waiting = runner.invoke(app, ["approvals", "--workdir", str(tmp_path / "d")]).output
    assert all(p["text"].split("`")[1] in waiting for p in posted)
    fake.reactions[posted[0]["ts"]] = [("white_check_mark", [ALICE])]
    res = runner.invoke(app, ["slack-approvals", "--workdir", str(tmp_path / "d"),
                              "--config", str(write_config(tmp_path))])
    assert res.exit_code == 0 and "1 decision" in res.output, res.output
    assert posted[0]["text"].split("`")[1] not in runner.invoke(
        app, ["approvals", "--workdir", str(tmp_path / "d")]).output
    from keystone_agent.export import records_for

    granted = [r for r in records_for(tmp_path / "d") if r["record"] == "approval" and r["decision"] == "granted"]
    assert granted[0]["approver"] == f"slack:{ALICE}"


def test_slack_down_does_not_fail_the_tick(tmp_path, monkeypatch):
    setup_slack(monkeypatch)

    def boom(req):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(cli, "_slack_client", lambda: httpx.Client(transport=httpx.MockTransport(boom)))
    assert tick(tmp_path).exit_code == 0


def test_command_explains_when_approvals_are_off(tmp_path):
    res = runner.invoke(app, ["slack-approvals", "--workdir", str(tmp_path)])
    assert res.exit_code == 2 and "slack_approvers" in res.output


def test_shadow_run_posts_nothing_to_slack(tmp_path, monkeypatch):
    fake = setup_slack(monkeypatch)
    res = runner.invoke(app, ["daemon", A3_GOAL, "--workdir", str(tmp_path / "d"), "--shadow",
                              "--config", str(write_config(tmp_path)), "--interval", "0",
                              "--max-iterations", "2", "--start", "2027-01-11T09:00:00"])
    assert res.exit_code == 0, res.output
    assert fake.posts == []


def test_daemon_shadow_on_an_existing_normal_run_is_refused(tmp_path):
    base = ["daemon", "--workdir", str(tmp_path / "d"), "--config", str(write_config(tmp_path)),
            "--interval", "0", "--max-iterations", "1"]
    assert runner.invoke(app, [base[0], A3_GOAL, *base[1:], "--start", "2027-01-11T09:00:00"]).exit_code == 0
    res = runner.invoke(app, [*base, "--shadow"])
    assert res.exit_code != 0 and "not a shadow run" in res.output
    assert "SHADOW" not in res.output.replace("not a shadow run", "")

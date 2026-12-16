import hashlib
import hmac
import json

import httpx
from typer.testing import CliRunner

from keystone_agent import cli
from keystone_agent.cli import app
from keystone_agent.connectors import auth, config
from tests.test_cli import write_config

runner = CliRunner()
SECRET = "cli-secret-123"
GOAL = "Summarise the factory test of SWGR-2A"


def setup_hooks(tmp_path, monkeypatch, statuses=None):
    (config.DEFAULT_DIR).mkdir(parents=True, exist_ok=True)
    (config.DEFAULT_DIR / "connectors.toml").write_text(
        '[webhooks]\nurl = "https://hooks.example.test/in"\n', encoding="utf-8")
    auth.webhook_save(SECRET)
    got = []

    def handler(req):
        signed = (req.headers["x-keystone-timestamp"] + ".").encode() + req.content
        want = "sha256=" + hmac.new(SECRET.encode(), signed, hashlib.sha256).hexdigest()
        assert req.headers["x-keystone-signature"] == want
        got.append(json.loads(req.content))
        return httpx.Response((statuses or [204]).pop(0) if statuses else 204)

    monkeypatch.setattr(cli, "_webhook_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    return got


def test_job_pushes_its_events(tmp_path, monkeypatch):
    got = setup_hooks(tmp_path, monkeypatch)
    res = runner.invoke(app, ["job", GOAL, "--workdir", str(tmp_path / "w"), "--config", str(write_config(tmp_path))])
    assert res.exit_code == 0, res.output
    assert "report_ready" in {g["event"] for g in got} and "job_finished" in {g["event"] for g in got}


def test_webhooks_test_prints_status_and_never_the_secret(tmp_path, monkeypatch):
    got = setup_hooks(tmp_path, monkeypatch)
    res = runner.invoke(app, ["webhooks", "test"])
    assert res.exit_code == 0 and "204" in res.output and SECRET not in res.output
    assert got[0]["event"] == "ping"


def test_webhooks_test_without_config_or_secret_says_so(tmp_path, monkeypatch):
    res = runner.invoke(app, ["webhooks", "test"])
    assert res.exit_code == 2 and "webhooks" in res.output
    setup_hooks(tmp_path, monkeypatch)
    (config.DEFAULT_DIR / "webhook_secret").unlink()
    res = runner.invoke(app, ["webhooks", "test"])
    assert res.exit_code == 2 and "connect webhook" in res.output


def test_a_dead_receiver_does_not_fail_the_job(tmp_path, monkeypatch):
    setup_hooks(tmp_path, monkeypatch)

    def boom(req):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(cli, "_webhook_client", lambda: httpx.Client(transport=httpx.MockTransport(boom)))
    res = runner.invoke(app, ["job", GOAL, "--workdir", str(tmp_path / "w"), "--config", str(write_config(tmp_path))])
    assert res.exit_code == 0, res.output


def test_daemon_tick_pushes(tmp_path, monkeypatch):
    got = setup_hooks(tmp_path, monkeypatch)
    res = runner.invoke(app, ["daemon", GOAL, "--workdir", str(tmp_path / "d"), "--config", str(write_config(tmp_path)),
                              "--interval", "0", "--max-iterations", "1", "--start", "2027-01-11T09:00:00"])
    assert res.exit_code == 0, res.output
    assert got


def test_connectors_status_hides_url_userinfo(tmp_path):
    (config.DEFAULT_DIR).mkdir(parents=True, exist_ok=True)
    (config.DEFAULT_DIR / "connectors.toml").write_text(
        '[webhooks]\nurl = "https://user:tok3n@hooks.example.test:8443/in"\n', encoding="utf-8")
    out = runner.invoke(app, ["connectors", "status"]).output
    assert "hooks.example.test" in out and "tok3n" not in out and "user" not in out.replace("hooks", "")

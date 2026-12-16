"""Approver identity in the ledger, and the bearer token on the HTTP transport."""

import pytest
from mcp import Client
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient
from typer.testing import CliRunner

from keystone_agent.cli import app
from keystone_agent.host import Host
from keystone_agent.httpauth import BearerAuth
from keystone_agent.mcp.keystone_server import build_keystone_server
from tests.mcp.test_servers import REPO, call, fake_config


@pytest.fixture
def host(tmp_path):
    h = Host(fake_config(tmp_path), tmp_path / "runs", mode="live", repo_root=REPO)
    yield h
    h.close()


def _granted_by(host):
    return [e["payload"]["by"] for e in host.trail() if e["kind"] == "approval_granted"]


def _pending(host):
    host.load_scenario("A3")
    host.start_job()
    return host.advance(until_quiet=True)["awaiting_approvals"]


@pytest.mark.anyio
async def test_mcp_approver_arg_is_recorded(host):
    ids = _pending(host)
    async with Client(build_keystone_server(host)) as c:
        await call(c, "approve", {"approval_id": ids[0], "approver": "  Priya  Shah "})
    assert _granted_by(host) == ["Priya Shah"]


def test_default_is_unidentified_then_env(host, monkeypatch):
    ids = _pending(host)
    host.approve(ids[0])
    assert _granted_by(host) == ["unidentified"]
    monkeypatch.setenv("KEYSTONE_APPROVER", "Sam")
    assert host.approver == "Sam"
    ids = host.approvals()
    if ids:
        host.approve(ids[0]["approval_id"])
        assert _granted_by(host)[-1] == "Sam"


def test_host_approver_beats_env(host, monkeypatch):
    monkeypatch.setenv("KEYSTONE_APPROVER", "Sam")
    host._approver = "Ana"
    assert host.approver == "Ana"


def _guarded():
    inner = Starlette(routes=[Route("/", lambda r: PlainTextResponse("ok"))])
    inner.add_middleware(BearerAuth, token="s3cret")
    return TestClient(inner)


def test_bearer_token_required():
    c = _guarded()
    assert c.get("/").status_code == 401
    assert c.get("/", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.get("/", headers={"Authorization": "Basic s3cret"}).status_code == 401
    assert c.get("/", headers={"Authorization": "Bearer s3cret"}).text == "ok"


def test_serve_http_refuses_without_token():
    r = CliRunner().invoke(app, ["serve", "--http", "--mode", "replay"])
    assert r.exit_code == 2
    assert "KEYSTONE_HTTP_TOKEN" in r.output


def test_server_approver_wins_and_claim_is_kept_apart(host):
    host._approver = "Ana"
    ids = _pending(host)
    host.approve(ids[0], by="Mallory")
    ev = next(e["payload"] for e in host.trail() if e["kind"] == "approval_granted")
    assert ev["by"] == "Ana" and ev["claimed_by"] == "Mallory"


def test_live_channels_refused_when_fake_and_status_says_fake(host):
    assert host.fake
    with pytest.raises(ValueError, match="fake"):
        host.load_scenario("A3", live_channels=True)
    host.load_scenario("A3")
    assert host.status()["fake"] is True

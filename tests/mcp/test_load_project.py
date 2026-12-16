"""Another agent hands Keystone its own project, not a built-in scenario."""

import os
import subprocess
import sys

import pytest
from mcp import Client

from keystone_agent.host import Host
from keystone_agent.mcp.keystone_server import build_keystone_server
from tests.mcp.test_servers import REPO, call, fake_config, host  # noqa: F401

LOG = (REPO / "examples" / "submittal_log.csv").read_text(encoding="utf-8")
ARGS = {"project": LOG, "goal": "Chase every late submittal.", "start": "2027-01-11T09:00:00"}


@pytest.mark.anyio
async def test_own_log_runs_and_survives_a_dead_server(host, tmp_path):  # noqa: F811
    async with Client(build_keystone_server(host)) as c:
        r = await call(c, "load_project", ARGS)
        assert r["ignored"] == "" and r["records"]["submittal"] == 4 and r["columns"]["id"] == "Submittal No."
        await call(c, "start_job")
        before = [a["approval_id"] for a in (await call(c, "list_approvals"))["approvals"]]
        assert len(before) == 2  # the two late ones; not the closed one, not the one due in March
    host.close()
    again = Host(fake_config(tmp_path), tmp_path / "runs", mode="live", repo_root=REPO)
    try:
        again.resume("project")
        assert [a["approval_id"] for a in again.approvals()] == before
        assert again.receipt()["ok"]
    finally:
        again.close()


@pytest.mark.anyio
async def test_bad_input_is_explained_and_an_open_run_is_not_lost(host):  # noqa: F811
    async with Client(build_keystone_server(host)) as c:
        bad = await c.call_tool("load_project", {**ARGS, "project": "a,b\n1,2\n"})
        assert bad.is_error and "cannot tell which column holds" in bad.content[0].text
        assert (await c.call_tool("load_project", {**ARGS, "days": 0})).is_error
        await call(c, "load_project", ARGS)
        await call(c, "start_job")
        assert len((await call(c, "list_approvals"))["approvals"]) == 2
        await c.call_tool("load_project", {**ARGS, "project": "a,b\n1,2\n"})  # refused: the run stays loaded
        assert len((await call(c, "list_approvals"))["approvals"]) == 2


def test_the_example_client_runs_a_job_from_start_to_receipt(tmp_path):
    out = subprocess.run(
        [sys.executable, str(REPO / "examples" / "amber_client.py"), "--fake"], input="y\n" * 20, text=True,
        capture_output=True, timeout=120, encoding="utf-8", check=False,
        env={**os.environ, "KEYSTONE_HOME": str(tmp_path), "PYTHONUTF8": "1"})
    assert out.returncode == 0, out.stderr[-800:]
    assert "The job is completed." in out.stdout and "every check passed" in out.stdout
    assert out.stdout.count("Approve this send_email") == 4

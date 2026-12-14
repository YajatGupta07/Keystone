"""Keystone jobs as MCP Tasks: another agent starts a job, polls it and answers for a person."""

import json
from typing import Any

import pytest
from mcp import Client
from mcp.client.extension import advertise
from mcp.shared.exceptions import MCPError
from mcp_types import CallToolRequestParams, Request, RequestParams
from pydantic import TypeAdapter

from keystone_agent.host import Host
from keystone_agent.mcp.keystone_server import build_keystone_server
from keystone_agent.mcp.tasks import TASKS_EXTENSION
from tests.mcp.test_servers import REPO, call, fake_config, host  # noqa: F401

ANY = TypeAdapter(dict[str, Any])


def client(h: Host, tasks: bool = True) -> Client:
    return Client(build_keystone_server(h), extensions=[advertise(TASKS_EXTENSION)] if tasks else None)


async def send(c: Client, method: str, **params) -> dict:
    kind = CallToolRequestParams if method == "tools/call" else RequestParams.__class__("P", (RequestParams,), {
        "model_config": {"extra": "allow"}})
    return await c.session.send_request(Request[Any, Any](method=method, params=kind(**params)), ANY)


async def start(c: Client) -> dict:
    await call(c, "sim_load_scenario", {"scenario_id": "A3"})
    return await send(c, "tools/call", name="start_job", arguments={})


async def poll(c: Client, task_id: str, *until: str) -> dict:
    for _ in range(300):
        t = await send(c, "tasks/get", taskId=task_id)
        if t["status"] in until:
            return t
        assert t["status"] == "working", t
    raise AssertionError("the task never got there")


def yes(task: dict) -> dict:
    return {k: {"action": "accept", "content": {"decision": "approve", "approver": "Lee"}} for k in task["inputRequests"]}


@pytest.mark.anyio
async def test_a_job_runs_as_a_task_from_start_to_report(host):  # noqa: F811
    async with client(host) as c:
        assert TASKS_EXTENSION in c.server_capabilities.extensions
        task = await start(c)
        assert task["resultType"] == "task" and task["status"] == "working" and task["pollIntervalMs"] > 0
        tid, asked = task["taskId"], 0
        while (t := await poll(c, tid, "input_required", "completed"))["status"] == "input_required":
            form = next(iter(t["inputRequests"].values()))
            assert form["method"] == "elicitation/create" and "Approve this send_email" in form["params"]["message"]
            asked += len(t["inputRequests"])
            await send(c, "tasks/update", taskId=tid, inputResponses=yes(t))
        assert t["resultType"] == "complete" and not t["result"].get("isError")
        assert json.loads(t["result"]["content"][0]["text"])["report"]["lines"] and asked
    granted = [e["payload"]["by"] for e in host.trail() if e["kind"] == "approval_granted"]
    assert granted == ["Lee"] * asked


@pytest.mark.anyio
async def test_without_the_extension_nothing_changes(host):  # noqa: F811
    async with client(host, tasks=False) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        assert (await call(c, "start_job"))["job_id"]
        with pytest.raises(MCPError) as err:
            await send(c, "tasks/get", taskId="x")
        assert err.value.error.code == -32021


@pytest.mark.anyio
async def test_the_task_outlives_the_server(host, tmp_path):  # noqa: F811
    async with client(host) as c:
        tid = (await start(c))["taskId"]
        before = await poll(c, tid, "input_required")
    host.close()  # the process is gone; only the files are left
    again = Host(fake_config(tmp_path), tmp_path / "runs", mode="live", repo_root=REPO)
    try:
        async with client(again) as c:
            after = await send(c, "tasks/get", taskId=tid)
            assert after["inputRequests"].keys() == before["inputRequests"].keys()
    finally:
        again.close()


@pytest.mark.anyio
async def test_only_a_clear_answer_to_the_exact_text_counts(host):  # noqa: F811
    async with client(host) as c:
        tid = (await start(c))["taskId"]
        t = await poll(c, tid, "input_required")
        key = next(iter(t["inputRequests"]))
        for bad in ({"AP-none:x": yes(t)[key]}, {key + "0": yes(t)[key]}, {key: {"action": "cancel"}},
                    {key: {"action": "accept", "content": {"decision": "maybe"}}}):
            await send(c, "tasks/update", taskId=tid, inputResponses=bad)
        assert (await send(c, "tasks/get", taskId=tid))["inputRequests"].keys() == t["inputRequests"].keys()
        await send(c, "tasks/update", taskId=tid, inputResponses={key: {"action": "decline"}})
        assert key not in (await send(c, "tasks/get", taskId=tid)).get("inputRequests", {})


@pytest.mark.anyio
async def test_cancel_sends_nothing_more(host):  # noqa: F811
    async with client(host) as c:
        tid = (await start(c))["taskId"]
        await poll(c, tid, "input_required")
        await send(c, "tasks/cancel", taskId=tid)
        assert (await send(c, "tasks/get", taskId=tid))["status"] == "cancelled"
        assert (await call(c, "job_status"))["status"] == "cancelled"
        host.advance()
        assert not [m for m in host.sim.store.query("message") if m["from_party"] == "KEYSTONE"]


@pytest.mark.anyio
async def test_an_unknown_task_is_invalid_params(host):  # noqa: F811
    async with client(host) as c:
        with pytest.raises(MCPError) as err:
            await send(c, "tasks/get", taskId="nope")
        assert err.value.error.code == -32602

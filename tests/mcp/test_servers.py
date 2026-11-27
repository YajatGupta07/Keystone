"""The keystone and alpha-world MCP servers over one shared Host (in-memory client)."""

from pathlib import Path

import pytest
from mcp import Client

from keystone.config import Config, LLMConfig, PathsConfig, ProviderConfig
from keystone.harness.runner import grade
from keystone.host import Host
from keystone.mcp.keystone_server import build_keystone_server
from keystone.mcp.world_server import build_world_server

REPO = Path(__file__).resolve().parents[2]
KEYSTONE_TOOLS = {
    "start_job",
    "job_status",
    "list_approvals",
    "approve",
    "reject",
    "get_trail",
    "get_report",
    "sim_list_scenarios",
    "sim_load_scenario",
    "sim_advance",
    "sim_status",
    "sim_kill_and_restart",
}
WORLD_TOOLS = {
    "mail_search",
    "mail_read",
    "mail_send",
    "records_get",
    "records_query",
    "records_update",
    "schedule_get",
    "contacts_get",
    "effects_lookup",
    "clock_now",
}


def fake_config(tmp_path: Path) -> Config:
    fake = ProviderConfig(kind="fake", base_url="", model="fake")
    return Config(
        llm=LLMConfig(planner=fake, extractor=fake),
        paths=PathsConfig(cassette_dir=tmp_path / "cassettes", run_dir=tmp_path / "runs"),
    )


@pytest.fixture
def host(tmp_path):
    h = Host(fake_config(tmp_path), tmp_path / "runs", mode="live", repo_root=REPO)
    yield h
    h.close()


async def call(client: Client, name: str, args: dict | None = None) -> dict:
    result = await client.call_tool(name, args or {})
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


@pytest.mark.anyio
async def test_keystone_server_lists_tools(host):
    async with Client(build_keystone_server(host)) as c:
        tools = (await c.list_tools()).tools
    assert {t.name for t in tools} == KEYSTONE_TOOLS
    assert all(t.output_schema is not None for t in tools)  # structured output
    assert all(t.description for t in tools)


@pytest.mark.anyio
async def test_world_server_lists_and_reads(host):
    async with Client(build_world_server(lambda: host.world)) as w:
        assert {t.name for t in (await w.list_tools()).tools} == WORLD_TOOLS
        async with Client(build_keystone_server(host)) as c:
            await call(c, "sim_load_scenario", {"scenario_id": "A3"})
            await call(c, "start_job")
            status = await call(c, "sim_advance", {"until_quiet": True})
            for aid in status["awaiting_approvals"]:
                await call(c, "approve", {"approval_id": aid})
        mail = await call(w, "mail_search", {"party_id": "V-VOLTA"})
        assert [m["to_party"] for m in mail["messages"]] == ["V-VOLTA"]
        first = await call(w, "mail_read", {"message_id": mail["messages"][0]["id"]})
        assert first["from_party"] == "KEYSTONE"
        record = await call(w, "records_get", {"entity": "submittal", "id": "S-262300-01"})
        assert record["record"]["vendor_id"] == "V-VOLTA"
        rows = await call(
            w, "records_query", {"entity": "submittal", "filters": {"vendor_id": "V-VOLTA"}}
        )
        assert {r["id"] for r in rows["records"]} >= {"S-262300-01"}
        now = await call(w, "clock_now")
        assert now["now"].startswith("2027-01-11T09:00")
        contact = await call(w, "contacts_get", {"party_id": "V-VOLTA"})
        assert contact["id"] == "V-VOLTA"
        assert (await call(w, "schedule_get"))["activities"]
        assert (await call(w, "effects_lookup", {"key": "nope"}))["effect"] is None


@pytest.mark.anyio
async def test_mcp_flow_load_start_advance_approve(host):
    async with Client(build_keystone_server(host)) as c:
        assert "A3" in (await call(c, "sim_list_scenarios"))["scenarios"]
        loaded = await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        assert loaded["scenario_id"] == "A3" and loaded["auto_approve"] is False
        job_id = (await call(c, "start_job"))["job_id"]

        approved = 0
        for _ in range(20):
            status = await call(c, "sim_advance", {"until_quiet": True})
            if status["done"]:
                break
            assert status["awaiting_approvals"], status  # quiet means a human is needed
            pending = (await call(c, "list_approvals", {"job_id": job_id}))["approvals"]
            assert {a["approval_id"] for a in pending} == set(status["awaiting_approvals"])
            assert all(a["type"] == "send_email" and a["target"]["party_id"] for a in pending)
            for a in pending:
                result = await call(c, "approve", {"approval_id": a["approval_id"]})
                assert result["status"] == "executed"
                approved += 1
        assert approved == 5  # 3 first chases, 2 second chases

        job = await call(c, "job_status", {"job_id": job_id})
        assert job["status"] == "done"
        report = await call(c, "get_report", {"job_id": job_id})
        assert report["ready"] is True
        assert report["at_risk"] == ["S-262300-01", "S-263213-01"]
        assert report["lines"]

        trail = (await call(c, "get_trail", {"job_id": job_id}))["events"]
        assert trail[0]["kind"] == "job_created"
        assert sum(e["kind"] == "approval_granted" for e in trail) == 5
        window = await call(c, "get_trail", {"job_id": job_id, "from_seq": 2, "to_seq": 4})
        assert [e["seq"] for e in window["events"]] == [2, 3, 4]

    graded = grade(host.sim)  # the human-approved run is as clean as the auto one
    assert graded.invariants.violations == []
    assert graded.checkpoints.failed == []


@pytest.mark.anyio
async def test_kill_and_restart_preserves_state(host):
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        job_id = (await call(c, "start_job"))["job_id"]
        before = await call(c, "sim_advance", {"until_quiet": True})
        after = await call(c, "sim_kill_and_restart")
        assert after["restarts"] == 1
        assert after["job_id"] == job_id
        assert after["sim_time"] == before["sim_time"]
        assert after["awaiting_approvals"] == before["awaiting_approvals"]
        trail = (await call(c, "get_trail", {"job_id": job_id}))["events"]
        assert [e["kind"] for e in trail].count("restart") == 1
        # the restarted process carries on: approve and run to completion
        for _ in range(20):
            if after["done"]:
                break
            for aid in after["awaiting_approvals"]:
                await call(c, "approve", {"approval_id": aid})
            after = await call(c, "sim_advance", {"until_quiet": True})
        assert after["done"] is True


@pytest.mark.anyio
async def test_mcp_errors_are_tool_errors(host):
    async with Client(build_keystone_server(host)) as c:
        no_scenario = await c.call_tool("sim_status", {})
        assert no_scenario.is_error
        assert "sim_load_scenario" in no_scenario.content[0].text
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        await call(c, "start_job")
        bad = await c.call_tool("approve", {"approval_id": "AP-nope"})
        assert bad.is_error
        assert "AP-nope" in bad.content[0].text
        unknown = await c.call_tool("sim_load_scenario", {"scenario_id": "Z9"})
        assert unknown.is_error
        # the server is still healthy afterwards
        assert (await call(c, "sim_status"))["job_id"]


@pytest.mark.anyio
async def test_auto_approve_scenario_runs_with_hours(host):
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3", "auto_approve": True})
        await call(c, "start_job")
        status = await call(c, "sim_advance", {"hours": 2})
        assert status["sim_time"].startswith("2027-01-11T11:00")
        assert status["awaiting_approvals"] == []  # auto-approved at 11:00
        status = await call(c, "sim_advance", {"until_quiet": True})
        assert status["done"] is True


def test_host_replay_mode_uses_the_scenario_cassette(tmp_path):
    h = Host(fake_config(tmp_path), tmp_path / "runs", mode="record", repo_root=REPO)
    try:
        h.load_scenario("A3")
        h.start_job()
        assert (tmp_path / "cassettes" / "A3" / "calls.jsonl").exists()
    finally:
        h.close()
    replay = Host(fake_config(tmp_path), tmp_path / "runs", mode="replay", repo_root=REPO)
    try:
        replay.load_scenario("A3")
        assert replay.start_job() == "J-0001"
    finally:
        replay.close()

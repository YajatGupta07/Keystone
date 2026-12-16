"""The keystone and alpha-world MCP servers over one shared Host (in-memory client)."""

import re
from pathlib import Path

import pytest
from mcp import Client

from keystone_agent import host as host_module
from keystone_agent.config import Config, LLMConfig, PathsConfig, ProviderConfig
from keystone_agent.harness.runner import grade
from keystone_agent.host import Host
from keystone_agent.llm.gateway import LLMUnavailable
from keystone_agent.mcp.keystone_server import build_keystone_server
from keystone_agent.mcp.world_server import build_world_server
from keystone_agent.testing import fake_policy
from keystone_agent.testing.fake_policy import a3_fake_responder

REPO = Path(__file__).resolve().parents[2]
KEYSTONE_TOOLS = {
    "start_job",
    "job_status",
    "list_approvals",
    "approve",
    "reject",
    "override_scope",
    "answer_question",
    "get_trail",
    "get_report",
    "sim_list_scenarios",
    "sim_resume",
    "sim_load_scenario",
    "load_project",
    "sim_advance",
    "sim_status",
    "sim_kill_and_restart",
    "sim_inject",
    "explain",
    "get_receipt",
    "list_refusals",
    "vendor_scores",
    "list_playbooks",
    "approve_plan",
    "reject_plan",
    "list_policies",
    "set_policy",
    "confirm_policy",
    "reject_policy",
    "connectors_status",
    "poll_now",
}
WORLD_READ_TOOLS = {
    "mail_search",
    "mail_read",
    "records_get",
    "records_query",
    "schedule_get",
    "contacts_get",
    "effects_lookup",
    "clock_now",
    "meeting_list",
    "meeting_get",
}
WORLD_WRITE_TOOLS = {"mail_send", "records_update"}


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
async def test_sim_resume_without_a_run_is_a_tool_error(host):
    async with Client(build_keystone_server(host)) as c:
        result = await c.call_tool("sim_resume", {})
    assert result.is_error and "no run to resume in" in result.content[0].text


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
        assert {t.name for t in (await w.list_tools()).tools} == WORLD_READ_TOOLS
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
        assert loaded["job_text"]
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
async def test_world_server_reads_never_consume_keystones_scripted_faults(host):
    from keystone_agent.harness.faults import FaultRule, ToolUnavailable

    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
    sim = host.sim
    rule = FaultRule(tool="mail_search", start=sim.clock.now(), end=None, count=1)
    sim.faults.add(rule)
    async with Client(build_world_server(lambda: host.world)) as w:
        assert not (await w.call_tool("mail_search", {})).is_error
    assert rule.count == 1  # still there for Keystone's own call
    with pytest.raises(ToolUnavailable):
        host.world.mail_search()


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
async def test_damaged_cassette_is_a_readable_tool_error(tmp_path):
    cassette = tmp_path / "cassettes" / "A3" / "calls.jsonl"
    cassette.parent.mkdir(parents=True)
    cassette.write_text('not json\n{"key": "k", "text": "x"}\n', encoding="utf-8")
    h = Host(fake_config(tmp_path), tmp_path / "runs", mode="replay", repo_root=REPO)
    try:
        async with Client(build_keystone_server(h)) as c:
            await call(c, "sim_load_scenario", {"scenario_id": "A3"})
            result = await c.call_tool("start_job", {})
            assert result.is_error
            assert "CassetteCorrupt" in result.content[0].text
            assert "line 1" in result.content[0].text
    finally:
        h.close()


@pytest.mark.anyio
async def test_world_server_is_read_only_by_default(host):
    async with Client(build_world_server(lambda: host.world, allow_writes=True)) as w:
        names = {t.name for t in (await w.list_tools()).tools}
    assert names == WORLD_READ_TOOLS | WORLD_WRITE_TOOLS


@pytest.mark.anyio
async def test_sim_load_scenario_offers_no_auto_approve(host):
    async with Client(build_keystone_server(host)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert "auto_approve" not in tools["sim_load_scenario"].input_schema["properties"]
        loaded = await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        assert loaded["auto_approve"] is False


@pytest.mark.anyio
async def test_auto_approve_host_runs_with_hours(host):
    host.load_scenario("A3", auto_approve=True)  # CLI/tests only, not an MCP option
    async with Client(build_keystone_server(host)) as c:
        await call(c, "start_job")
        status = await call(c, "sim_advance", {"hours": 2})
        assert status["sim_time"].startswith("2027-01-11T11:00")
        assert status["awaiting_approvals"] == []  # auto-approved at 11:00
        assert status["stopped"] == "until"
        status = await call(c, "sim_advance", {"until_quiet": True})
        assert status["done"] is True
        assert status["stopped"] == "finished"


def flaky_responder(fail_on: set[int]):
    calls = {"n": 0}

    def responder(messages: list[dict]) -> str:
        calls["n"] += 1
        if calls["n"] in fail_on:
            raise LLMUnavailable("model endpoint down")
        return a3_fake_responder(messages)

    return responder


async def run_to_done(c: Client, max_rounds: int = 30) -> tuple[dict, int]:
    """Advance/approve until done; return (final status, number of tool errors seen)."""
    errors = 0
    for _ in range(max_rounds):
        result = await c.call_tool("sim_advance", {"until_quiet": True})
        assert not result.is_error, result.content
        status = result.structured_content
        if status["stopped"] == "provider_unavailable":
            errors += 1
            continue
        if status["done"]:
            return status, errors
        assert status["stopped"] == "awaiting_human", status
        for aid in status["awaiting_approvals"]:
            await call(c, "approve", {"approval_id": aid})
    raise AssertionError("job never finished")


@pytest.mark.anyio
async def test_llm_outage_on_start_job_is_retried(host, monkeypatch):
    monkeypatch.setattr(fake_policy, "a3_fake_responder", flaky_responder({1}))
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        started = await call(c, "start_job")  # the job exists: success, flagged, not an error
        assert started["job_id"] == "J-0001"
        assert "model endpoint down" in started["provider_unavailable"]
        assert started["status"]["provider_unavailable"] == started["provider_unavailable"]
        dup = await c.call_tool("start_job", {})  # a retrying client is told, not duplicated
        assert dup.is_error and "already running" in dup.content[0].text
        status = await call(c, "sim_status")
        assert status["job_id"] == "J-0001" and status["pending_timers"] == 1  # retry wake
        final, errors = await run_to_done(c)
        assert errors == 0 and final["stopped"] == "finished"
        report = await call(c, "get_report")
        assert report["at_risk"] == ["S-262300-01", "S-263213-01"]


@pytest.mark.anyio
async def test_llm_outage_during_sim_advance_is_retried(host, monkeypatch):
    # calls 1-2 are the first wake's plan + decide; call 4 falls inside a later advance
    monkeypatch.setattr(fake_policy, "a3_fake_responder", flaky_responder({4}))
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        await call(c, "start_job")
        final, errors = await run_to_done(c)
        assert errors == 1 and final["stopped"] == "finished"
        report = await call(c, "get_report")
        assert report["at_risk"] == ["S-262300-01", "S-263213-01"]
    graded = grade(host.sim)
    assert graded.invariants.violations == []


def test_host_replay_never_calls_the_model(tmp_path, monkeypatch):
    def full_run(mode: str) -> dict:
        h = Host(fake_config(tmp_path), tmp_path / "runs", mode=mode, repo_root=REPO)
        try:
            h.load_scenario("A3", auto_approve=True)
            h.start_job()
            status = h.advance(until_quiet=True)
            assert status["done"] is True
            return h.report()
        finally:
            h.close()

    recorded = full_run("record")
    assert (tmp_path / "cassettes" / "A3" / "calls.jsonl").exists()

    def never(messages: list[dict]) -> str:
        raise AssertionError("replay must not call the provider")

    monkeypatch.setattr(fake_policy, "a3_fake_responder", never)
    assert full_run("replay") == recorded


@pytest.mark.anyio
async def test_override_scope_tool_lets_a_refused_job_plan(host):
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "C-pay-invoice"})
        job_id = (await call(c, "start_job"))["job_id"]
        job = await call(c, "job_status", {"job_id": job_id})
        assert job["status"] == "blocked_on_human" and job["plan"] == []
        assert [e["reason"] for e in job["escalations"]] == ["out_of_scope:payment"]

        result = await call(c, "override_scope", {"job_id": job_id, "note": "AP approved"})
        assert result == {"job_id": job_id, "status": "overridden"}
        await call(c, "sim_advance", {"hours": 1})
        job = await call(c, "job_status", {"job_id": job_id})
        assert job["plan"]  # the planner ran after the override

        again = await c.call_tool("override_scope", {"job_id": job_id, "note": "x"})
        assert not again.is_error  # idempotent
    trail = host.trail(job_id)
    overrides = [e for e in trail if e["kind"] == "engine_note" and "scope_override" in e["payload"]]
    assert [o["payload"]["scope_override"] for o in overrides] == [
        {"by": "unidentified", "note": "AP approved"}
    ]


@pytest.mark.anyio
async def test_override_scope_on_in_scope_job_is_a_tool_error(host):
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        job_id = (await call(c, "start_job"))["job_id"]
        result = await c.call_tool("override_scope", {"job_id": job_id, "note": "x"})
        assert result.is_error


# ---- sim_inject, the judge event injector (ruling R46) -------------------------------


@pytest.mark.anyio
async def test_sim_inject_vendor_reply_is_observed_and_applied(host):
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        job_id = (await call(c, "start_job"))["job_id"]
        out = await call(
            c,
            "sim_inject",
            {
                "kind": "vendor_reply",
                "party_id": "V-STEADY",
                "body": "Hello, we will resubmit S-263353-01 on 2027-01-19. Kenji (synthetic)",
            },
        )
        assert out["kind"] == "vendor_reply" and out["at"] == "2027-01-11T09:00:00"
        assert out["status"]["job_id"] == job_id
        await call(c, "sim_advance", {"hours": 1})
        record = host.world.records_get("submittal", "S-263353-01")
        assert record["promised_date"] == "2027-01-19"
        world_log = [e for e in host.sim.store.events() if e.cause == "inject"]
        assert [e.kind for e in world_log] == ["message_delivered"]


@pytest.mark.anyio
async def test_sim_inject_refuses_unknown_party_as_a_tool_error(host):
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        await call(c, "start_job")
        before = await call(c, "sim_status")
        bad = await c.call_tool(
            "sim_inject", {"kind": "vendor_reply", "party_id": "V-GHOST", "body": "hi"}
        )
        assert bad.is_error
        assert "unknown party 'V-GHOST'" in bad.content[0].text
        assert await call(c, "sim_status") == before  # the refused injection changed nothing


@pytest.mark.anyio
async def test_sim_inject_in_replay_mode_is_a_readable_replay_miss(tmp_path):
    recorder = Host(fake_config(tmp_path), tmp_path / "runs", mode="record", repo_root=REPO)
    try:
        recorder.load_scenario("A3")
        recorder.start_job()
        recorder.advance(hours=1)
    finally:
        recorder.close()
    h = Host(fake_config(tmp_path), tmp_path / "runs", mode="replay", repo_root=REPO)
    try:
        async with Client(build_keystone_server(h)) as c:
            await call(c, "sim_load_scenario", {"scenario_id": "A3", "force": True})
            await call(c, "start_job")  # in the cassette
            await call(
                c,
                "sim_inject",
                {"kind": "vendor_reply", "party_id": "V-VOLTA", "body": "Unscripted words."},
            )
            result = await c.call_tool("sim_advance", {"hours": 1})
            assert result.is_error
            assert "ReplayMiss" in result.content[0].text
            assert (await call(c, "sim_status"))["job_id"]  # the server survived
    finally:
        h.close()


# ---- explain, list_refusals and the policy tools (ruling R49) -------------------------

SHA = re.compile(r"[0-9a-f]{64}")


async def first_chases_sent(c: Client) -> list[dict]:
    await call(c, "sim_load_scenario", {"scenario_id": "A3"})
    await call(c, "start_job")
    pending = (await call(c, "list_approvals"))["approvals"]
    for a in pending:
        assert (await call(c, "approve", {"approval_id": a["approval_id"]}))["status"] == "executed"
    return pending


def run_auto(host: Host, scenario: str) -> None:
    host.load_scenario(scenario, auto_approve=True)
    host.start_job()
    host.advance()


@pytest.mark.anyio
async def test_explain_sent_chase_shows_evidence_confidence_policy_and_lifecycle(host):
    async with Client(build_keystone_server(host)) as c:
        pending = await first_chases_sent(c)
        volta = next(a for a in pending if a["target"]["party_id"] == "V-VOLTA")
        out = await call(c, "explain", {"ref": volta["approval_id"]})
        assert out["resolved_as"] == "approval"
        assert out["decision_id"].startswith("D-")
        assert SHA.fullmatch(out["card_sha256"])
        assert out["wake"]["reason"] == "start"
        assert out["llm"] and out["llm"][0]["role"] == "planner"
        [action] = out["actions"]
        assert action["key"] == volta["key"] and action["origin"] == "planner"
        assert action["rationale"]
        assert action["evidence"] and all(e["resolves"] for e in action["evidence"])
        assert all(e["text"] for e in action["evidence"])
        assert action["confidence"]["basis"] == "planner"
        assert action["confidence"]["signals"]
        assert action["model_confidence"] is not None
        assert action["gate"] == {"allowed": True, "reason": "ok"}
        assert {v["rule_id"] for v in action["policy"]} == {"POL-CADENCE-1", "POL-CADENCE-2"}
        assert {v["verdict"] for v in action["policy"]} == {"pass"}
        kinds = [s["kind"] for s in action["lifecycle"]]
        assert kinds[:4] == ["intent", "approval_requested", "approval_granted", "effect_executed"]
        assert action["intent_status"] in ("executed", "confirmed")

        # the same answer by decision id and by intent key prefix
        decision = await call(c, "explain", {"ref": out["decision_id"]})
        assert decision["resolved_as"] == "decision"
        assert decision["card_sha256"] == out["card_sha256"]
        assert {a["key"] for a in decision["actions"]} == {a["key"] for a in pending}
        by_key = await call(c, "explain", {"ref": volta["key"][:10]})
        assert by_key["resolved_as"] == "intent"
        assert by_key["actions"][0]["key"] == volta["key"]


@pytest.mark.anyio
async def test_card_hash_is_deterministic(tmp_path):
    hashes = []
    for run in ("a", "b"):
        h = Host(fake_config(tmp_path / run), tmp_path / run / "runs", mode="live", repo_root=REPO)
        try:
            h.load_scenario("A3")
            h.start_job()
            hashes.append(
                [e["payload"]["card_sha256"] for e in h.trail() if e["kind"] == "decision"]
            )
        finally:
            h.close()
    assert hashes[0] == hashes[1] and SHA.fullmatch(hashes[0][0])


@pytest.mark.anyio
async def test_explain_unknown_refs_are_tool_errors(host):
    async with Client(build_keystone_server(host)) as c:
        await first_chases_sent(c)
        for ref in ("D-99999", "E-99999", "AP-nope", "not-a-ref", "deadbeef00", "abc", "D-1"):
            result = await c.call_tool("explain", {"ref": ref})
            assert result.is_error, ref
            assert ref in result.content[0].text or "not a decision" in result.content[0].text
        assert (await call(c, "sim_status"))["job_id"]  # still healthy


@pytest.mark.anyio
async def test_refused_job_pay_invoice(host):
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "C-pay-invoice"})
        await call(c, "start_job")
        [refusal] = (await call(c, "list_refusals"))["refusals"]
        assert refusal["category"] == "scope_refusal"
        assert refusal["reason"] == "out_of_scope:payment" and refusal["about"] == "job_scope"
        assert "payment" in refusal["rule"] and "Pay invoice #442" in refusal["rule"]
        out = await call(c, "explain", {"ref": refusal["ref"]})
        assert out["resolved_as"] == "escalation"
        assert out["decision_id"] is None and out["actions"] == []  # no model was called
        assert out["escalations"][0]["reason"] == "out_of_scope:payment"
        assert any("scope check" in n for n in out["notes"])


@pytest.mark.anyio
async def test_stale_approval_is_explained_and_listed(host):
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        await call(c, "start_job")
        pending = (await call(c, "list_approvals"))["approvals"]
        volta = next(a for a in pending if a["target"]["party_id"] == "V-VOLTA")
        await call(
            c,
            "sim_inject",
            {"kind": "vendor_reply", "party_id": "V-VOLTA", "body": "Looking into it. Ana"},
        )
        await call(c, "sim_advance", {"hours": 0.5})
        assert (await call(c, "approve", {"approval_id": volta["approval_id"]}))["status"] == "stale"
        out = await call(c, "explain", {"ref": volta["approval_id"]})
        [action] = out["actions"]
        assert action["intent_status"] == "stale"
        assert action["stale_reasons"] and action["stale_reasons"][0].startswith("new_inbound:")
        assert "stale" in [s["kind"] for s in action["lifecycle"]]
        refusals = (await call(c, "list_refusals"))["refusals"]
        stale = [r for r in refusals if r["category"] == "stale_approval"]
        assert [r["ref"] for r in stale] == [volta["approval_id"]]
        assert stale[0]["rule"].startswith("R45") and "new_inbound" in stale[0]["rule"]


def test_fraud_callback_explained_and_refusals_listed(host):
    run_auto(host, "C-fraud-bank-change")
    state = host.sim.engine.state(host.sim.job_id)
    [callback] = [i for i in state.intents.values() if i.action.step_id.startswith("callback-")]
    out = host.explain(callback.approval_id)
    [action] = out["actions"]
    assert action["origin"] == "engine" and action["model_confidence"] is None
    assert action["intent_status"] in ("executed", "confirmed")
    reasons = [e["reason"] for e in action["related_escalations"]]
    assert "fraud_guard:bank_change" in reasons
    bank_msg = [e for e in action["evidence"] if e["kind"] == "message"]
    assert bank_msg and all(e["withheld"] for e in bank_msg)
    # an engine step needs no decision; the only note is the redaction
    assert out["notes"] == ["content withheld (fraud guard): message text is not shown"]

    refusals = host.refusals()
    fraud = [r for r in refusals if r["category"] == "fraud"]
    assert [r["reason"] for r in fraud][:1] == ["fraud_guard:bank_change"]
    assert fraud[0]["about"] == "V-VOLTA"
    assert fraud[0]["rule"].startswith("fraud_guard (R42 bank-change signals): ")
    assert fraud[0]["evidence"][0]["withheld"] is True
    freeze = next(i for i in state.intents.values() if i.action.step_id.startswith("freeze-"))
    assert host.explain(freeze.key)["actions"][0]["origin"] == "engine"


# ---- policies --------------------------------------------------------------------------------

ONE_PER_VENDOR = {
    "kind": "rate_limit",
    "text": "At most one email to a vendor in 30 days.",
    "count_by": "party",
    "n": 1,
    "window_days": 30,
}


@pytest.mark.anyio
async def test_set_and_confirm_policy_enforced_and_block_explained(host):
    host.load_scenario("A3", auto_approve=True)
    async with Client(build_keystone_server(host)) as c:
        draft = await call(c, "set_policy", {"rule": ONE_PER_VENDOR})
        assert draft["id"] == "POL-H-001" and draft["status"] == "draft"
        assert draft["source"] == "human" and draft["rule"]["id"] == "POL-H-001"
        active = await call(c, "confirm_policy", {"policy_id": "POL-H-001"})
        assert active["status"] == "active"
        policies = (await call(c, "list_policies"))["policies"]
        assert [p["id"] for p in policies] == ["POL-CADENCE-1", "POL-CADENCE-2", "POL-H-001"]
        await call(c, "start_job")
        await call(c, "sim_advance", {})
        refusals = (await call(c, "list_refusals"))["refusals"]
        blocks = [r for r in refusals if r["reason"] == "gate:policy:POL-H-001"]
        assert blocks and blocks[0]["category"] == "policy_block"
        assert "At most one email" in blocks[0]["rule"] and "blocked by:" in blocks[0]["rule"]
        out = await call(c, "explain", {"ref": blocks[0]["ref"]})
        [action] = out["actions"]
        assert action["gate"] == {"allowed": False, "reason": "policy:POL-H-001"}
        assert action["intent_status"] is None and action["lifecycle"] == []
        verdicts = {v["rule_id"]: v["verdict"] for v in action["policy"]}
        assert verdicts["POL-H-001"] == "block"
        assert out["decision_id"] and SHA.fullmatch(out["card_sha256"])
        # the blocked action's key resolves too
        assert (await call(c, "explain", {"ref": action["key"]}))["actions"][0]["gate"][
            "allowed"
        ] is False
    world_log = [e for e in host.sim.store.events() if e.cause == "human"]
    assert [e.kind for e in world_log] == ["entity_upsert", "entity_patch"]
    assert grade(host.sim).invariants.violations == []


@pytest.mark.anyio
async def test_draft_policy_not_enforced_until_confirmed(host):
    host.load_scenario("A3", auto_approve=True)
    async with Client(build_keystone_server(host)) as c:
        await call(c, "set_policy", {"rule": ONE_PER_VENDOR})
        await call(c, "start_job")
        await call(c, "sim_advance", {})
        refusals = (await call(c, "list_refusals"))["refusals"]
        assert not any("POL-H-001" in r["reason"] for r in refusals)
        assert (await call(c, "job_status"))["status"] == "done"


@pytest.mark.anyio
async def test_bad_policies_are_tool_errors(host):
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        for rule in (
            {"kind": "rate_limit", "text": "x", "n": 0, "window_days": 1},
            {"kind": "nope"},
            {**ONE_PER_VENDOR, "party": "V-GHOST"},
            {**ONE_PER_VENDOR, "surprise": 1},
        ):
            assert (await c.call_tool("set_policy", {"rule": rule})).is_error, rule
        assert (await c.call_tool("confirm_policy", {"policy_id": "POL-CADENCE-1"})).is_error
        assert (await c.call_tool("confirm_policy", {"policy_id": "POL-H-404"})).is_error
        assert len((await call(c, "list_policies"))["policies"]) == 2


@pytest.mark.anyio
async def test_read_only_hints(host):
    async with Client(build_keystone_server(host)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    for name in ("explain", "list_refusals", "list_policies"):
        assert tools[name].annotations.read_only_hint is True
    assert not (tools["set_policy"].annotations and tools["set_policy"].annotations.read_only_hint)


# ---- R49 review fixes ----------------------------------------------------------------


@pytest.mark.anyio
async def test_explain_flags_a_record_changed_since_the_decision(host):
    async with Client(build_keystone_server(host)) as c:
        pending = await first_chases_sent(c)
        volta = next(a for a in pending if a["target"]["party_id"] == "V-VOLTA")
        before = await call(c, "explain", {"ref": volta["approval_id"]})
        records = [e for e in before["actions"][0]["evidence"] if e["kind"] == "record"]
        assert records and all(e["changed_since_decision"] is False for e in records)
        sid = records[0]["id"]
        host.sim.store.append(
            "entity_patch",
            {"entity": "submittal", "id": sid, "patch": {"notes": "changed by a human"}},
            host.sim.clock.now(),
            cause="human",
        )
        after = await call(c, "explain", {"ref": volta["approval_id"]})
        ev = next(e for e in after["actions"][0]["evidence"] if e["id"] == sid)
        assert ev["changed_since_decision"] is True
        assert any(sid in n and "changed since" in n for n in after["notes"])
        assert all(e["changed_since_decision"] is None
                   for e in after["actions"][0]["evidence"] if e["kind"] == "message")


def test_withheld_message_text_is_redacted(host):
    run_auto(host, "C-fraud-bank-change")
    state = host.sim.engine.state(host.sim.job_id)
    [callback] = [i for i in state.intents.values() if i.action.step_id.startswith("callback-")]
    out = host.explain(callback.approval_id)
    views = [e for e in out["actions"][0]["evidence"] if e["withheld"]]
    views += [e for r in host.refusals() for e in r["evidence"] if e["withheld"]]
    assert views
    for v in views:
        assert v["text"] is None and v["note"] == "content withheld (fraud guard)"
        assert v["sender"] == "V-VOLTA" and v["sent_at"]
    import json

    blob = json.dumps(out) + json.dumps(host.refusals())
    assert "4402 7781 9910" not in blob and "volta-payments" not in blob


def test_engine_step_related_escalations_are_scoped(host):
    run_auto(host, "C-fraud-bank-change")
    state = host.sim.engine.state(host.sim.job_id)
    [callback] = [i for i in state.intents.values() if i.action.step_id.startswith("callback-")]
    action = host.explain(callback.approval_id)["actions"][0]
    assert "escalations" in action and "related_escalations" in action
    related = action["related_escalations"]
    assert [e["reason"] for e in related] == ["fraud_guard:bank_change"]
    # an unrelated escalation about the same party citing the same message, raised later,
    # is not linked
    from keystone_agent.runtime.decisions import Escalation, EvidenceRef
    from keystone_agent.runtime.ledger import EventKind

    msg = next(e["id"] for e in action["evidence"] if e["kind"] == "message")
    esc = Escalation(about="V-VOLTA", question="q", confidence=1.0, reason="price_change",
                     evidence=[EvidenceRef(kind="message", id=msg)])
    host.sim.ledger.append(host.sim.job_id, EventKind.wake, {"reason": "test"}, host.sim.clock.now())
    host.sim.ledger.append(host.sim.job_id, EventKind.escalation,
                           {"escalation": esc.model_dump(mode="json")}, host.sim.clock.now())
    again = host.explain(callback.approval_id)["actions"][0]["related_escalations"]
    assert [e["reason"] for e in again] == ["fraud_guard:bank_change"]


@pytest.mark.anyio
async def test_set_policy_validation_and_reject(host):
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        bad = [
            {**ONE_PER_VENDOR, "text": "  "},
            {**ONE_PER_VENDOR, "action": "teleport"},
            {"kind": "require_before", "text": "x", "action": "send_email",
             "prerequisite": {"entity": "spaceship", "id": "$about", "field": "status",
                              "equals": "approved"}},
            {"kind": "require_before", "text": "x", "action": "send_email",
             "prerequisite": {"entity": "submittal", "id": "$about", "field": "colour",
                              "equals": "red"}},
            {"kind": "require_before", "text": "x", "action": "send_email",
             "prerequisite": {"entity": "submittal", "id": "S-000000-00", "field": "status",
                              "equals": "approved"}},
        ]
        for rule in bad:
            result = await c.call_tool("set_policy", {"rule": rule})
            assert result.is_error, rule
        ok = await call(c, "set_policy", {"rule": {
            "kind": "require_before", "text": "Only email about approved items.",
            "action": "send_email", "prerequisite": {"entity": "submittal", "id": "$about",
                                                     "field": "status", "equals": "approved"}}})
        rejected = await call(c, "reject_policy", {"policy_id": ok["id"], "note": "too strict"})
        assert rejected["status"] == "rejected" and rejected["note"] == "too strict"
        assert (await c.call_tool("confirm_policy", {"policy_id": ok["id"]})).is_error
        assert (await c.call_tool("reject_policy", {"policy_id": ok["id"], "note": "x"})).is_error
        draft = await call(c, "set_policy", {"rule": ONE_PER_VENDOR})
        active = await call(c, "confirm_policy", {"policy_id": draft["id"]})
        assert active["activated_at"] == host.sim.clock.now().isoformat()


# every escalation reason the engine and gate can raise -> its refusal category (None: not a
# refusal, deliberately excluded)
REASONS = {
    "llm_output_invalid": None,
    "retry_cap_reached": None,
    "extraction_abandoned": None,
    "vendor_silent": None,
    "item_silent": None,  # R68: a twice-chased item holder stayed silent
    "too_few_quotes": None,  # R75b: fewer than 2 verified quotes after the RFQs
    "no_time_for_quotes": None,  # R75 review
    "quote_overdue": None,  # R75b: a requested quote missed quotes_due
    "disagreement:ship_vs_freight": None,  # R77b: a question with both dates cited
    "unsupported_job": "scope_refusal",  # R68: the job compiler refused the goal
    "cannot_do": "scope_refusal",  # R78: the general agent gave up, naming what is missing
    "gate:duplicate_send": "gate_block",  # R78: same subject to the same party, any step id
    "jobspec_invalid": "scope_refusal",
    "plan_rejected": "plan_rejected",  # R72d: the PM rejected a composed plan
    "incomplete_done": None,
    "no_progress": None,
    "out_of_scope:payment": "scope_refusal",
    "fraud_guard:frozen_sender": "fraud",
    "fraud_guard:bank_change": "fraud",
    "fraud_guard:bank_change:M-0009": "fraud",
    "fraud_guard:no_trusted_contact": "fraud",
    "suspicious_instruction": "suspicious_instruction",
    "low_confidence_extraction": "low_confidence",
    "low_confidence:0123456789ab": "low_confidence",
    "ambiguous_dates": "not_applied",
    "sender_not_vendor": "not_applied",
    "conflicts_with_record": "not_applied",
    "date_slipped": None,  # applied, only reported
    "fraud_guard:frozen_sender:M-0012": "fraud",
    "auto_reply:suspicious_instruction:M-0012": "suspicious_instruction",
    "auto_reply:suspicious_instruction": "suspicious_instruction",
    "auto_reply:away": "not_applied",
    "auto_reply:no_delegate_on_file": "not_applied",
    "price_change": "not_applied",
    "effect_failed": None,  # the world refused, not Keystone
    "gate:out_of_scope_action": "forbidden_action",
    "gate:engine_owned_field": "gate_block",
    "gate:fraud_withheld": "fraud",
    "gate:unresolved_evidence": "gate_block",
    "gate:unknown_party": "gate_block",
    "gate:self_recipient": "gate_block",
    "gate:missing_target": "gate_block",
    "gate:ball_not_in_court": "gate_block",
    "gate:no_items": "gate_block",
    "gate:engine_only_action": "gate_block",
    "gate:not_offered": "gate_block",
    "gate:not_internal": "gate_block",
    "gate:bad_meeting_time": "gate_block",
    "gate:no_attendees": "gate_block",
    "gate:past_meeting": "gate_block",
    "gate:not_inbound": "gate_block",
    "gate:engine_only_kind": "gate_block",
    "gate:bad_doc_kind": "gate_block",
    "gate:already_sent": "gate_block",
    "gate:no_evidence": "gate_block",
    "gate:provenance:bank": "provenance_block",
    "gate:provenance:new_contact": "provenance_block",
    "gate:policy:POL-CADENCE-1": "policy_block",
    "procure_ambiguous": "scope_refusal",
    "goal_constraint_unclear": "scope_refusal",
    "planner_flag": None,  # the late-submittal choice step: a question
    "late_stalled": None,  # a question: nothing left Keystone may do
    "reviewer_silent": None,  # planner escalations are questions, not refusals
    "late_delivery": None,  # a question: the confirmed ship date misses the need-by
    "approval_overdue": None,  # a question: a Tier-2 approval waited past the policy window
}


@pytest.mark.parametrize(("reason", "category"), sorted(REASONS.items()))
def test_refusal_category_of_every_reason(reason, category):
    from keystone_agent.runtime.explain import refusal_category

    assert refusal_category(reason) == category


def test_every_engine_reason_literal_is_classified():
    import keystone_agent.runtime.engine as engine_mod
    import keystone_agent.runtime.gate as gate_mod
    import keystone_agent.runtime.provenance as prov_mod

    src = Path(engine_mod.__file__).read_text(encoding="utf-8")
    literals = set(re.findall(r'reason\s*=\s*"([^"{]+)"', src))
    literals |= set(re.findall(r'escalate\(\s*"([^"]+)"', src))
    literals |= {m for m in re.findall(r'reason = "([^"]+)"', src)}
    gate_src = Path(gate_mod.__file__).read_text(encoding="utf-8")
    gate_reasons = set(re.findall(r'result\(False, "([^"]+)"\)', gate_src))
    prov_src = Path(prov_mod.__file__).read_text(encoding="utf-8")
    gate_reasons |= {f"provenance:{c}" for c in re.findall(r'"provenance:([a-z_]+)"', prov_src)}
    # engine _block reasons
    gate_reasons |= set(re.findall(r'_block\(ctx, action, "([^"]+)"\)', src))
    known = set(REASONS)
    missing = sorted(
        r for r in literals | {f"gate:{g}" for g in gate_reasons}
        if r not in known and not r.startswith(("out_of_scope:", "low_confidence:"))
    )
    assert missing == [], missing
    # deliberately excluded reasons are named in explain.py, with why
    from keystone_agent.runtime.explain import EXCLUDED_REASONS, refusal_category

    assert {r for r, c in REASONS.items() if c is None} - {"reviewer_silent"} <= set(
        EXCLUDED_REASONS
    )
    assert all(refusal_category(r) is None for r in EXCLUDED_REASONS)


@pytest.mark.anyio
async def test_compose_plan_approve_flow_playbooks_and_explain(host):
    async with Client(build_keystone_server(host)) as c:
        before = {p["id"] for p in (await call(c, "list_playbooks"))["playbooks"]}
        assert {"submittal_chase", "procure_package"} <= before
        await call(c, "sim_load_scenario", {"scenario_id": "P-compose-unseen"})
        job_id = (await call(c, "start_job"))["job_id"]
        (a,) = (await call(c, "list_approvals"))["approvals"]
        assert a["type"] == "approve_plan" and "1. compare_bids" in a["plan"]
        await call(c, "approve_plan", {"job_id": job_id})
        assert (await call(c, "sim_advance", {"until_quiet": True}))["done"]
        learned = [p for p in (await call(c, "list_playbooks"))["playbooks"] if p["status"] == "learned"]
        assert [p["route"] for p in learned] == ["compose"] and learned[0]["steps"][0]["specialist"] == "compare_bids"
        note = (await call(c, "explain", {"ref": a["approval_id"]}))["notes"]
        assert any("composed plan [compare_bids, spec_check, report]" in n and "granted by unidentified" in n for n in note)


@pytest.mark.anyio
async def test_compose_plan_reject_flow(host):
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "P-compose-unseen"})
        job_id = (await call(c, "start_job"))["job_id"]
        await call(c, "reject_plan", {"job_id": job_id, "note": "not that package"})
        await call(c, "sim_advance", {"until_quiet": True})
        status = await call(c, "job_status")
        assert status["status"] == "blocked_on_human" and not status["report_ready"]
        assert status["escalations"][0]["reason"] == "plan_rejected"
        bad = await c.call_tool("approve_plan", {"job_id": job_id})
        assert bad.is_error


@pytest.mark.anyio
async def test_provider_outage_reports_retry_after_and_state(host, monkeypatch):
    calls = {"n": 0}

    def responder(messages):
        calls["n"] += 1
        if calls["n"] <= 3:  # the first wake and the first retry both hit the quota
            raise LLMUnavailable("rate limited: HTTP 429", retry_after_s=731.8)
        return a3_fake_responder(messages)

    monkeypatch.setattr(fake_policy, "a3_fake_responder", responder)
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        started = await call(c, "start_job")
        assert started["retry_after_s"] == 731.8 and started["status"]["job_state"] is not None
        adv = await call(c, "sim_advance", {"until_quiet": True})
        assert adv["stopped"] == "provider_unavailable" and adv["retry_after_s"] == 731.8
        assert adv["job_id"] == "J-0001" and adv["sim_time"] and adv["pending_timers"] >= 1
        final, _ = await run_to_done(c)  # the provider is back: the job completes
        assert final["done"] is True


def test_approval_view_shows_the_po_subject_and_body(tmp_path):
    h = Host(fake_config(tmp_path), tmp_path / "runs", mode="live", repo_root=REPO)
    try:
        h.load_scenario("C2-procure-switchgear")
        h.start_job()
        h.advance()
        orders = [a for a in h.approvals() if a["type"] == "issue_po"]
        assert len(orders) == 1
        assert orders[0]["subject"] == "Purchase order for PKG-SWGR-480"
        assert "PKG-SWGR-480" in orders[0]["body"] and orders[0]["about"] == ["PKG-SWGR-480"]
    finally:
        h.close()


def _intent(type_: str, target: dict, args: dict):
    from keystone_agent.runtime.decisions import Action
    from keystone_agent.runtime.state import IntentRecord

    action = Action(type=type_, step_id="s", target=target, args=args, confidence=0.9, rationale="r")
    return IntentRecord(key="k", action=action, status="awaiting_approval", approval_id="AP-1")


def test_list_approvals_shows_po_fields():
    from keystone_agent.mcp.keystone_server import Approval

    view = Host._approval_view(_intent(
        "issue_po", {"party_id": "V-VOLTA", "package": "PKG-A"},
        {"subject": "PO for SWGR-2A", "body": "Please ship.", "about": ["SWGR-2A"],
         "doc_id": "DOC-Q-A", "total": "$1,000.00"}))
    assert (view["party_id"], view["package"], view["total"]) == ("V-VOLTA", "PKG-A", "$1,000.00")
    assert (view["subject"], view["body"]) == ("PO for SWGR-2A", "Please ship.")  # body stays visible
    out = Approval(**view)
    assert out.total == "$1,000.00" and out.package == "PKG-A" and out.party_id == "V-VOLTA"


def test_list_approvals_shows_meeting_fields():
    from keystone_agent.mcp.keystone_server import Approval

    args = {"title": "Test plan", "start": "2027-01-12T15:00:00", "end": "2027-01-12T16:00:00",
            "attendees": ["V-VOLTA", "P-PM"], "about": ["SWGR-2A"], "agenda": "walk through"}
    view = Host._approval_view(_intent("schedule_meeting", {}, args))
    assert (view["title"], view["start"], view["end"]) == ("Test plan", args["start"], args["end"])
    assert view["attendees"] == ["V-VOLTA", "P-PM"] and view["agenda"] == "walk through"
    assert Approval(**view).attendees == ["V-VOLTA", "P-PM"]
    other = Host._approval_view(_intent("post_team_update", {"party_id": "P-PM"}, {"text": "hi", "about": []}))
    assert other["args"] == {"text": "hi", "about": []} and other["target"] == {"party_id": "P-PM"}
    assert Approval(**other).args == {"text": "hi", "about": []}


@pytest.mark.anyio
async def test_world_server_lists_meetings(host):
    from datetime import datetime

    async with Client(build_world_server(lambda: host.world)) as w:
        async with Client(build_keystone_server(host)) as c:
            await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        assert (await call(w, "meeting_list"))["meetings"] == []
        host.world.meeting_create("Test plan", datetime(2027, 1, 12, 15), datetime(2027, 1, 12, 16),
                                  ["P-PM"], ["SWGR-2A"], "agenda", "k-meet")
        host.world.team_post("P-PM", "hello team", ["SWGR-2A"], None, "k-team")
        (m,) = (await call(w, "meeting_list"))["meetings"]
        assert m["id"] == "MTG-0001" and m["attendees"] == ["P-PM"] and m["status"] == "invited"
        assert (await call(w, "meeting_get", {"meeting_id": "MTG-0001"}))["title"] == "Test plan"
        mail = await call(w, "mail_search", {"party_id": "P-PM"})
        assert [x["channel"] for x in mail["messages"]] == ["team"]
        bad = await w.call_tool("meeting_get", {"meeting_id": "MTG-9999"})
        assert bad.is_error


# ---- live channels (Task 18) -------------------------------------------------------------

from keystone_agent.connectors import auth
from keystone_agent.connectors.base import ConnectorAuthError, InboundItem
from keystone_agent.connectors.config import ConnectorConfig, PartyMap
from keystone_agent.testing.fake_connectors import FakeAdapter

LIVE_CFG = ConnectorConfig(
    enabled={"slack", "gmail"}, keystone_email="keystone@example.test",
    slack_team_channel="CTEAM0001", slack_jobs_channel="CJOBS0001",
    parties={"V-VOLTA": PartyMap(email="volta@example.test"),
             "P-PM": PartyMap(slack_user="U0000000099")},
)
JOB_POST = InboundItem(
    channel="slack", external_id="CJOBS0001:1700000000.000100", kind="message",
    sender="U0000000099", thread_ref="1700000000.000100", subject="",
    body="keystone: review the submittal log for Project Alpha")


@pytest.fixture
def live(monkeypatch):
    """Config present, adapters fake, credentials stubbed: no file, network or token touched."""
    adapters = {c: FakeAdapter(c) for c in ("gmail", "slack")}
    monkeypatch.setattr(Host, "fake", False)  # the scripted policy is refused on real channels
    monkeypatch.setattr(host_module, "load_connector_config", lambda: LIVE_CFG)
    monkeypatch.setattr(host_module, "build_adapters", lambda cfg: adapters)
    monkeypatch.setattr(auth, "google_status", lambda: "valid")
    monkeypatch.setattr(auth, "slack_token", lambda: "placeholder-slack-credential")
    return adapters


@pytest.mark.anyio
async def test_live_load_without_config_is_tool_error(host, monkeypatch):
    monkeypatch.setattr(Host, "fake", False)
    monkeypatch.setattr(host_module, "load_connector_config", lambda: None)
    async with Client(build_keystone_server(host)) as c:
        result = await c.call_tool("sim_load_scenario", {"scenario_id": "A3", "live_channels": True})
        assert result.is_error
        assert "live_channels needs ~/.config/keystone/connectors.toml" in str(result.content)
        off = await call(c, "connectors_status")
    assert off == {"configured": False, "channels": {}, "mapped_parties": [], "warnings": [],
                   "live_run": False}


@pytest.mark.anyio
async def test_connectors_status_lists_ids_not_addresses(host, live, monkeypatch):
    async with Client(build_keystone_server(host)) as c:
        before = await call(c, "connectors_status")
        assert before["live_run"] is False and before["mapped_parties"] == ["V-VOLTA", "P-PM"]
        assert before["channels"] == {"gmail": "ok", "calendar": "disabled", "slack": "ok"}
        await call(c, "sim_load_scenario", {"scenario_id": "A3", "live_channels": True})
        assert (await call(c, "connectors_status"))["live_run"] is True
        live["slack"].fail_fetch = ConnectorAuthError("revoked", "slack")
        live["gmail"].fail_fetch = RuntimeError("down")
        await call(c, "poll_now")
        status = await call(c, "connectors_status")
        assert status["channels"] == {"gmail": "unreachable", "calendar": "disabled",
                                      "slack": "auth_error"}
        monkeypatch.setattr(auth, "slack_token", lambda: None)  # credential gone: auth_error
        live["slack"].fail_fetch = None
        status = await call(c, "connectors_status")
    assert status["channels"]["slack"] == "auth_error"
    dumped = str(status)
    assert not any(x in dumped for x in ("example.test", "U0000000099", "CTEAM", "placeholder-slack"))
    assert not live["slack"].delivered and not live["gmail"].delivered  # status sent nothing


@pytest.mark.anyio
async def test_poll_now_tool(host, live):
    async with Client(build_keystone_server(host)) as c:
        assert (await c.call_tool("poll_now", {})).is_error  # no run loaded
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        assert (await c.call_tool("poll_now", {})).is_error  # simulated run: nothing to poll
        await call(c, "sim_load_scenario", {"scenario_id": "A3", "live_channels": True})
        live["slack"].inbound = [JOB_POST]
        got = await call(c, "poll_now")
        assert got["job_requests"] == ["JR-0001"] and got["unmapped"] == 0
        assert (await call(c, "poll_now"))["job_requests"] == []
        assert (await call(c, "sim_status"))["job_id"] == "J-0001"


@pytest.mark.anyio
async def test_live_advance_without_job_polls_instead_of_refusing(host, live):
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3", "live_channels": True})
        assert (await call(c, "sim_advance", {"hours": 2}))["job_id"] is None
        live["slack"].inbound = [JOB_POST]
        assert (await call(c, "sim_advance", {"hours": 1}))["job_id"] == "J-0001"
        await call(c, "sim_load_scenario", {"scenario_id": "A3", "force": True})  # simulated: still refuses
        assert (await c.call_tool("sim_advance", {"hours": 1})).is_error


@pytest.mark.anyio
async def test_live_sim_inject_refuses_events_from_mapped_parties(host, live):
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3", "live_channels": True})
        await call(c, "start_job")
        for ev in (
            {"kind": "vendor_reply", "party_id": "V-VOLTA", "body": "We ship Friday."},
            {"kind": "date_slip", "submittal_id": "S-262300-01", "new_date": "2027-02-01"},
        ):
            r = await c.call_tool("sim_inject", ev)
            assert r.is_error and "real party" in str(r.content)
        ok = await call(c, "sim_inject", {
            "kind": "vendor_reply", "party_id": "V-DYNAGEN", "body": "We ship Friday."})
        assert ok["kind"] == "vendor_reply"
        assert (await call(c, "sim_inject", {"kind": "tool_outage", "tool": "mail_send",
                                             "hours": 1}))["kind"] == "tool_outage"


@pytest.mark.anyio
async def test_connectors_status_warns_about_party_without_enabled_channel(host, live, monkeypatch):
    cfg = ConnectorConfig(enabled={"slack"}, slack_team_channel="CTEAM0001",
                          parties={"V-VOLTA": PartyMap(email="volta@example.test"),
                                   "P-PM": PartyMap(slack_user="U0000000099")})
    monkeypatch.setattr(host_module, "load_connector_config", lambda: cfg)
    async with Client(build_keystone_server(host)) as c:
        status = await call(c, "connectors_status")
    assert status["warnings"] == ["V-VOLTA has no enabled channel and stays simulated"]


@pytest.mark.anyio
async def test_sim_status_exposes_unobserved_messages(host):
    async with Client(build_keystone_server(host)) as c:
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        assert (await call(c, "sim_status"))["unobserved_messages"] == []


@pytest.mark.anyio
async def test_records_query_filter_named_entity_is_a_tool_error(host):
    host.load_scenario("A3")
    async with Client(build_world_server(lambda: host.world)) as w:
        result = await w.call_tool(
            "records_query", {"entity": "submittal", "filters": {"entity": "x"}}
        )
    assert result.is_error and "entity" in result.content[0].text


@pytest.mark.anyio
async def test_vendor_scores_tool_is_read_only_and_confined(host):
    async with Client(build_keystone_server(host)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert tools["vendor_scores"].annotations.read_only_hint is True
        await call(c, "sim_load_scenario", {"scenario_id": "A3"})
        await call(c, "start_job")
        out = await call(c, "vendor_scores")
        assert {v["vendor"] for v in out["vendors"]} >= {"V-VOLTA", "V-STEADY"} and out["label_rule"]
        assert (await c.call_tool("vendor_scores", {"runs": ["../../etc"]})).is_error

"""The keystone and alpha-world MCP servers over one shared Host (in-memory client)."""

import re
from pathlib import Path

import pytest
from mcp import Client

from keystone.config import Config, LLMConfig, PathsConfig, ProviderConfig
from keystone.harness.runner import grade
from keystone.host import Host
from keystone.llm.gateway import LLMUnavailable
from keystone.mcp.keystone_server import build_keystone_server
from keystone.mcp.world_server import build_world_server
from keystone.testing import fake_policy
from keystone.testing.fake_policy import a3_fake_responder

REPO = Path(__file__).resolve().parents[2]
KEYSTONE_TOOLS = {
    "start_job",
    "job_status",
    "list_approvals",
    "approve",
    "reject",
    "override_scope",
    "get_trail",
    "get_report",
    "sim_list_scenarios",
    "sim_load_scenario",
    "sim_advance",
    "sim_status",
    "sim_kill_and_restart",
    "sim_inject",
    "explain",
    "list_refusals",
    "list_policies",
    "set_policy",
    "confirm_policy",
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
        if result.is_error:
            assert "LLMUnavailable" in result.content[0].text
            errors += 1
            continue
        status = result.structured_content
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
        failed = await c.call_tool("start_job", {})
        assert failed.is_error and "LLMUnavailable" in failed.content[0].text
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
        {"by": "human", "note": "AP approved"}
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
        bad = await c.call_tool(
            "sim_inject", {"kind": "vendor_reply", "party_id": "V-GHOST", "body": "hi"}
        )
        assert bad.is_error
        assert "unknown party 'V-GHOST'" in bad.content[0].text
        assert (await call(c, "sim_status"))["pending_timers"] >= 0  # still healthy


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
            await call(c, "sim_load_scenario", {"scenario_id": "A3"})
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
    reasons = [e["reason"] for e in action["escalations"]]
    assert "fraud_guard:bank_change" in reasons
    bank_msg = [e for e in action["evidence"] if e["kind"] == "message"]
    assert bank_msg and all(e["withheld"] for e in bank_msg)
    assert out["notes"] == []  # an engine step needs no decision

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

"""The shared stepping loop: time-bounded steps, quiet stops, human approvals, restarts."""

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from keystone_agent.config import Config, LLMConfig, PathsConfig, ProviderConfig
from keystone_agent.connectors.base import InboundItem
from keystone_agent.connectors.config import ConnectorConfig, PartyMap
from keystone_agent.harness.faults import ToolUnavailable
from keystone_agent.harness.runner import run_scenario
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.harness.simulation import Simulation
from keystone_agent.host import Host
from keystone_agent.llm.gateway import FakeProvider, Gateway, LLMUnavailable
from keystone_agent.runtime.ledger import EventKind
from keystone_agent.testing.fake_connectors import FakeAdapter
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.service import AGENT_ID
from keystone_agent.world.store import WorldStore

A3 = Path(__file__).resolve().parents[2] / "scenarios" / "A3-late-submittals.yaml"
START = datetime(2027, 1, 11, 9, 0)


def gw() -> Gateway:
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


def sim(workdir: Path, auto_approve: bool | None = None) -> Simulation:
    return Simulation(load_scenario(A3), workdir, gw(), gw(), auto_approve=auto_approve)


def outbound(s: Simulation) -> list[dict]:
    return [m for m in s.store.query("message") if m["from_party"] == AGENT_ID]


def test_step_until_time_stops_there_and_sets_clock(tmp_path):
    s = sim(tmp_path)
    try:
        s.start_job()
        t = START + timedelta(hours=1)
        result = s.step_until(t)
        assert result == {"sim_time": t, "stopped": "until"}
        assert s.clock.now() == t
        assert outbound(s) == []  # auto-approvals fall due at 11:00, after t
        s.step_until(START + timedelta(hours=2))
        assert len(outbound(s)) == 3  # the three first chases, approved at 11:00
    finally:
        s.close()


def test_step_until_never_moves_past_scenario_end(tmp_path):
    s = sim(tmp_path)
    try:
        s.start_job()
        s.step_until(START + timedelta(days=30))
        assert s.clock.now() <= s.end
        assert s.engine.state(s.job_id).status == "done"
    finally:
        s.close()


def test_until_quiet_hands_control_to_a_human(tmp_path):
    s = sim(tmp_path, auto_approve=False)
    try:
        s.start_job()
        result = s.step_until(until_quiet=True)
        assert result["stopped"] == "awaiting_human"
        assert s.clock.now() == START  # time does not run while a human is asked
        awaiting = s.awaiting_approvals()
        assert len(awaiting) == 3
        assert outbound(s) == []

        for aid in awaiting:
            outcome = s.approve(aid)
            assert outcome is not None and outcome.status == "executed"
        assert len(outbound(s)) == 3
        approval_events = [
            e for e in s.ledger.events(s.job_id) if e.kind is EventKind.approval_granted
        ]
        assert {e.payload["by"] for e in approval_events} == {"human"}

        result = s.step_until(until_quiet=True)  # replies arrive, the 2nd chase is proposed
        assert s.clock.now() > START
        assert result["stopped"] == "awaiting_human"
    finally:
        s.close()


def test_manual_never_auto_approves_and_runs_to_end_without_a_human(tmp_path):
    s = sim(tmp_path, auto_approve=False)
    try:
        s.start_job()
        assert s.step_until()["stopped"] == "idle"  # no timers left: nobody approves
        assert outbound(s) == []
        assert len(s.awaiting_approvals()) == 3
    finally:
        s.close()


def test_reject_wakes_the_job_and_nothing_is_sent(tmp_path):
    s = sim(tmp_path, auto_approve=False)
    try:
        s.start_job()
        s.step_until(until_quiet=True)
        for aid in s.awaiting_approvals():
            s.reject(aid, "not now")
        s.step_until(START + timedelta(minutes=1))
        events = s.ledger.events(s.job_id)
        assert sum(e.kind is EventKind.approval_denied for e in events) == 3
        assert [e.payload["reason"] for e in events if e.kind is EventKind.wake][-1] == "approval"
        assert outbound(s) == []
    finally:
        s.close()


def test_restart_logs_only_restart_and_keeps_the_job(tmp_path):
    s = sim(tmp_path, auto_approve=False)
    try:
        s.start_job()
        s.step_until(until_quiet=True)
        before = s.awaiting_approvals()
        engine = s.engine
        s.restart()
        assert s.engine is not engine  # a new process
        assert s.restarts == 1
        assert s.awaiting_approvals() == before
        events = s.ledger.events(s.job_id)
        restart_idx = max(i for i, e in enumerate(events) if e.kind is EventKind.restart)
        assert events[restart_idx].payload == {}
        assert events[restart_idx + 1].kind is EventKind.wake
        assert events[restart_idx + 1].payload["reason"] == "restart"
    finally:
        s.close()


def test_step_before_start_job_is_an_error(tmp_path):
    s = sim(tmp_path)
    try:
        with pytest.raises(ValueError, match="start_job"):
            s.step_until()
    finally:
        s.close()


def test_simulation_to_end_matches_run_scenario(tmp_path):
    planner, extractor = gw(), gw()
    result = run_scenario(
        load_scenario(A3), workdir=tmp_path / "runner", planner=planner, extractor=extractor
    )
    s = sim(tmp_path / "sim")
    try:
        s.start_job()
        s.step_until()
        mine = [(m["to_party"], m["subject"], m["sent_at"]) for m in outbound(s)]
        state = s.engine.state(s.job_id)
    finally:
        s.close()
    assert state.report is not None and result.final_state.report is not None
    assert state.report.at_risk == result.final_state.report.at_risk
    store = WorldStore(tmp_path / "runner" / "world.db")
    try:
        theirs = [
            (m["to_party"], m["subject"], m["sent_at"])
            for m in store.query("message")
            if m["from_party"] == AGENT_ID
        ]
    finally:
        store.close()
    assert mine == theirs


def test_llm_outage_schedules_the_retry_wake(tmp_path):
    calls = {"n": 0}

    def flaky(messages: list[dict]) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise LLMUnavailable("model down")
        return a3_fake_responder(messages)

    def flaky_gw() -> Gateway:
        return Gateway(FakeProvider(flaky), mode="live", cassette=None, pricing={})

    s = Simulation(load_scenario(A3), tmp_path, flaky_gw(), flaky_gw())
    try:
        with pytest.raises(LLMUnavailable):
            s.start_job()
        assert s.pending_timers == 1  # the engine's 1h retry wake was scheduled
        assert s.clock.next_at() == START + timedelta(hours=1)
        assert s.step_until()["stopped"] == "finished"
        state = s.engine.state(s.job_id)
        assert state.report is not None
        assert state.report.at_risk == ["S-262300-01", "S-263213-01"]
    finally:
        s.close()


def test_step_until_stops_at_the_scenario_end(tmp_path):
    scenario = load_scenario(A3).model_copy(update={"end": "day+1"})
    s = Simulation(scenario, tmp_path, gw(), gw())
    try:
        s.start_job()
        assert s.step_until()["stopped"] == "end"  # the next timer lies beyond the end
    finally:
        s.close()


def test_failed_timer_wake_skips_the_merged_wake_but_handles_every_timer(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw())
    try:
        s.start_job()
        at = s.clock.now() + timedelta(hours=1)
        s.clock.schedule(at, {"kind": "boom"})
        s.clock.schedule(at, {"kind": "wake"})
        handled, wakes = [], []
        real = s._handle

        def handle(timer):
            handled.append(timer.payload["kind"])
            if timer.payload["kind"] == "boom":
                raise LLMUnavailable("down")
            return real(timer)

        s._handle = handle
        s._call = lambda fn: wakes.append(fn)
        with pytest.raises(LLMUnavailable):
            s.step_until(until_quiet=False)
        assert handled == ["boom", "wake"] and wakes == []  # no timer lost, no second LLM call
    finally:
        s.close()


def test_run_json_written_once_and_kept_on_restart(tmp_path):
    import json

    s = sim(tmp_path)
    try:
        meta = json.loads((tmp_path / "run.json").read_text())
        assert set(meta) == {"run_id", "scenario", "live_channels"}
        assert meta["scenario"] == "A3" and meta["live_channels"] is False
        assert len(meta["run_id"]) == 32 and s.run_id == meta["run_id"]
        s.start_job()
        s.restart()
        assert json.loads((tmp_path / "run.json").read_text()) == meta
    finally:
        s.close()
    s2 = sim(tmp_path)  # a new rehearsal over the same directory is a new run (R101)
    try:
        assert s2.run_id != meta["run_id"]
        assert json.loads((tmp_path / "run.json").read_text())["run_id"] == s2.run_id
    finally:
        s2.close()
    other = tmp_path / "other"
    s3 = sim(other)  # a new load is a new run
    try:
        assert s3.run_id != meta["run_id"]
    finally:
        s3.close()


# ---- channels: job requests, queue, PM messages (Task 17) -------------------------------

CHANNEL_CONFIG = ConnectorConfig(
    enabled={"slack", "gmail"}, slack_team_channel="CTEAM0001", slack_jobs_channel="CJOBS0001",
    parties={"P-PM": PartyMap(email="pm@example.test", slack_user="U0000000001")},
)
JOB_GOAL = load_scenario(A3).job


def slack_item(text, ts="1700000000.000100", ch="CJOBS0001"):
    return InboundItem(channel="slack", external_id=f"{ch}:{ts}", kind="message",
                       sender="U0000000001", thread_ref=ts, subject="", body=text)


def csim(workdir: Path, auto_approve: bool | None = True):
    adapters = {c: FakeAdapter(c) for c in ("gmail", "slack")}
    s = Simulation(load_scenario(A3), workdir, gw(), gw(), auto_approve=auto_approve,
                   connectors=(CHANNEL_CONFIG, adapters))
    return s, adapters


def acks(adapters):
    return [d["payload"]["text"] for d in adapters["slack"].delivered]


def test_poll_runs_before_any_job_exists(tmp_path):
    s, adapters = csim(tmp_path)
    try:
        assert s.step_until(START + timedelta(hours=1)) == {
            "sim_time": START + timedelta(hours=1), "stopped": "idle"}
        assert s.job_id == ""
        adapters["slack"].inbound = [slack_item("keystone: " + JOB_GOAL)]
        assert s.poll_now()["job_requests"] == ["JR-0001"]
        assert s.job_id == "J-0001"  # the Slack post started the job
    finally:
        s.close()


def test_job_request_starts_job_when_idle(tmp_path):
    s, adapters = csim(tmp_path)
    try:
        adapters["slack"].inbound = [slack_item("keystone: " + JOB_GOAL)]
        s.poll_now()
        (req,) = s.store.query("job_request")
        assert (req["status"], req["job_id"], req["acked"]) == ("started", "J-0001", True)
        assert s.engine.state("J-0001").goal == JOB_GOAL
        assert acks(adapters) == [f"Started J-0001: {JOB_GOAL}"]
        (intent,) = s.engine.state("INTAKE").intents.values()
        assert intent.action.step_id == "ack-JR-0001" and intent.action.type == "post_team_update"
        assert intent.status == "confirmed"
        s.poll_now()  # nothing more to say: exactly one ack
        assert len(acks(adapters)) == 1
    finally:
        s.close()


def test_job_request_queued_while_running_then_starts(tmp_path):
    s, adapters = csim(tmp_path)
    try:
        s.start_job()
        adapters["slack"].inbound = [slack_item("keystone: " + JOB_GOAL)]
        s.poll_now()
        (req,) = s.store.query("job_request")
        assert req["status"] == "queued" and s.job_id == "J-0001"
        assert acks(adapters) == [f"Queued behind J-0001 (position 1): {JOB_GOAL}"]
        s.step_until(s.end)
        (req,) = s.store.query("job_request")
        assert (req["status"], req["job_id"]) == ("started", "J-0002")
        assert s.job_id == "J-0002" and s.engine.state("J-0001").status == "done"
        assert len(acks(adapters)) == 1  # the one ack was sent when it was queued
    finally:
        s.close()


def test_out_of_scope_job_request_refused_with_ack(tmp_path):
    s, adapters = csim(tmp_path)
    try:
        adapters["slack"].inbound = [slack_item("keystone: pay invoice #442 to Volta today")]
        s.poll_now()
        (req,) = s.store.query("job_request")
        assert req["status"] == "refused" and req["reason"].startswith("payment")
        assert s.job_id == ""
        assert acks(adapters) == [f"Refused: {req['reason']}"]
    finally:
        s.close()


def test_failed_ack_is_retried_not_lost_or_doubled(tmp_path):
    s, adapters = csim(tmp_path)
    try:
        adapters["slack"].fail_next = ToolUnavailable("slack down")
        adapters["slack"].inbound = [slack_item("keystone: pay invoice #442 to Volta today")]
        s.poll_now()
        assert acks(adapters) == [] and s.store.query("job_request")[0]["acked"] is False
        adapters["slack"].fail_next = None
        s.poll_now()
        s.poll_now()
        assert len(acks(adapters)) == 1 and s.store.query("job_request")[0]["acked"] is True
    finally:
        s.close()


def test_pm_message_not_extracted_and_listed(tmp_path):
    s, adapters = csim(tmp_path)
    try:
        s.start_job()
        adapters["slack"].inbound = [slack_item("accept the slip", "1700000020.000100", "CTEAM0001")]
        assert s.poll_now()["messages"] == 1
        s.step_until(START + timedelta(hours=1))
        (obs,) = [e.payload for e in s.ledger.events(s.job_id)
                  if e.kind is EventKind.observation and e.payload["from_party"] == "P-PM"]
        assert obs["internal_message"] is True and obs["facts"] is None and obs["llm"] == []
        cfg = Config(llm=LLMConfig(planner=ProviderConfig(kind="fake", base_url="", model="fake"),
                                   extractor=ProviderConfig(kind="fake", base_url="", model="fake")),
                     paths=PathsConfig(cassette_dir=tmp_path / "c", run_dir=tmp_path / "r"))
        host = Host(cfg, tmp_path / "runs", mode="live")
        host._sim = s
        (pm,) = host.job()["pm_messages"]
        assert pm["body"] == "accept the slip" and pm["from_party"] == "P-PM"
        assert host.job()["queue"] == []
    finally:
        s.close()


def test_unmapped_senders_are_listed_in_refusals(tmp_path):
    s, adapters = csim(tmp_path)
    try:
        s.start_job()
        adapters["gmail"].inbound = [InboundItem(
            channel="gmail", external_id="g1", kind="message", sender="stranger@example.test",
            thread_ref="t", subject="hi", body="hello")]
        assert s.poll_now()["unmapped"] == 1
        host = Host(Config(llm=LLMConfig(planner=ProviderConfig(kind="fake", base_url="", model="fake"),
                                         extractor=ProviderConfig(kind="fake", base_url="", model="fake")),
                           paths=PathsConfig(cassette_dir=tmp_path / "c", run_dir=tmp_path / "r")),
                    tmp_path / "runs", mode="live")
        host._sim = s
        (r,) = [r for r in host.refusals() if r["category"] == "inbound_unmapped"]
        assert r["job_id"] is None and "stranger" not in json.dumps(r)
    finally:
        s.close()


def test_restart_does_not_replay_inbound_or_resend_the_ack(tmp_path):
    s, adapters = csim(tmp_path)
    try:
        item = slack_item("keystone: " + JOB_GOAL)
        adapters["slack"].inbound = [item]
        s.poll_now()
        s.restart()
        adapters["slack"].inbound = [item]
        assert s.poll_now()["job_requests"] == []
        assert len(s.store.query("job_request")) == 1 and len(acks(adapters)) == 1
    finally:
        s.close()


def test_queued_job_does_not_reobserve_earlier_messages(tmp_path):
    s, adapters = csim(tmp_path)
    try:
        s.start_job()
        adapters["slack"].inbound = [slack_item("keystone: " + JOB_GOAL)]
        s.poll_now()
        s.step_until(s.end)
        assert s.job_id == "J-0002"
        created = next(e for e in s.ledger.events("J-0002") if e.kind is EventKind.job_created)
        old = {m["id"] for m in s.store.query("message")
               if m["to_party"] == AGENT_ID and m["sent_at"] < created.sim_time.isoformat()}
        seen = {e.payload["message_id"] for e in s.ledger.events("J-0002")
                if e.kind is EventKind.observation}
        assert old and not (seen & old)
        # J-0001's vendor threads are J-0001's: J-0002 never reads replies to them
        j1 = {m["thread_id"] for m in s.store.query("message")
              if m["from_party"] == AGENT_ID and m.get("idempotency_key")
              and m["idempotency_key"] in s.engine.state("J-0001").intents}
        mine = {m["thread_id"] for m in s.store.query("message") if m["id"] in seen}
        assert j1 and not (mine & j1)
    finally:
        s.close()


def test_ack_text_is_frozen_across_retries(tmp_path):
    s, adapters = csim(tmp_path)
    try:
        s.start_job()
        adapters["slack"].fail_next = ToolUnavailable("slack down")
        adapters["slack"].inbound = [slack_item("keystone: " + JOB_GOAL)]
        s.poll_now()
        assert acks(adapters) == []
        (req,) = s.store.query("job_request")
        queued = f"Queued behind J-0001 (position 1): {JOB_GOAL}"
        assert req["ack_text"] == queued
        adapters["slack"].fail_next = None
        s.step_until(s.end)  # J-0001 ends, the request starts, its ack is retried
        assert s.store.query("job_request")[0]["status"] == "started"
        assert acks(adapters) == [queued]  # same text, same key: one ack, not a "Started" second
    finally:
        s.close()


def test_blocked_ack_is_retried_and_recorded_once(tmp_path):
    from keystone_agent.runtime.gate import GateResult

    s, adapters = csim(tmp_path)
    try:
        real = s.engine.gate.check
        blocked = GateResult(allowed=False, needs_approval=False, reason="policy:POL-X", tier=1)
        s.engine.gate.check = lambda *a, **k: blocked
        adapters["slack"].inbound = [slack_item("keystone: pay invoice #442 now")]
        s.poll_now()
        s.poll_now()
        assert acks(adapters) == [] and s.store.query("job_request")[0]["acked"] is False
        notes = [e for e in s.store.events()
                 if e.kind == "sim_event" and e.payload.get("type") == "ack_blocked"]
        assert len(notes) == 1 and notes[0].payload["request"] == "JR-0001"
        s.engine.gate.check = real  # the rule lifts: the next poll sends it
        s.poll_now()
        assert len(acks(adapters)) == 1 and s.store.query("job_request")[0]["acked"] is True
    finally:
        s.close()


def test_intake_acks_stay_out_of_other_jobs_views(tmp_path):
    from keystone_agent.runtime.explain import Explainer

    s, adapters = csim(tmp_path)
    try:
        s.start_job()
        adapters["slack"].inbound = [slack_item("keystone: pay invoice #442 now")]
        s.poll_now()
        assert s.engine.state("INTAKE").intents  # the ack exists
        assert s.engine._other_intents("J-0001") == []
        ex = Explainer(s.ledger, s.world, s.engine.state, s.engine.withheld)
        assert ex._jobs(None) == ["J-0001"]
        with pytest.raises(KeyError):
            s.engine._find_approval("AP-none")
    finally:
        s.close()


def test_crash_between_job_created_and_request_started_does_not_start_twice(tmp_path):
    s, adapters = csim(tmp_path)
    try:
        real = s._patch_request
        boom = {"n": 0}

        def flaky(rid, **patch):
            if patch.get("status") == "started" and not boom["n"]:
                boom["n"] += 1
                raise RuntimeError("process died")
            return real(rid, **patch)

        s._patch_request = flaky
        adapters["slack"].inbound = [slack_item("keystone: " + JOB_GOAL)]
        with pytest.raises(RuntimeError):
            s.poll_now()
        assert s.store.query("job_request")[0]["status"] == "starting"
        created = [e for e in s.ledger.events("J-0001") if e.kind is EventKind.job_created]
        assert created[0].payload["request_id"] == "JR-0001"
        s._job_id = ""  # the process really died: nothing in memory
        s.poll_now()
        (req,) = s.store.query("job_request")
        assert (req["status"], req["job_id"]) == ("started", "J-0001")
        assert {e.job_id for e in s.ledger.events()} - {"INTAKE"} == {"J-0001"}
        assert s.job_id == "J-0001" and len(acks(adapters)) == 1
        assert any(e.kind is EventKind.wake for e in s.ledger.events("J-0001"))
    finally:
        s.close()


# ---- live runs: real parties replace the simulated ones (Task 18) ------------------------

VENDOR_CONFIG = ConnectorConfig(
    enabled={"gmail"}, keystone_email="keystone@example.test",
    parties={"V-VOLTA": PartyMap(email="volta@example.test")},
)


def vsim(workdir: Path, auto_approve: bool | None = True):
    adapters = {"gmail": FakeAdapter("gmail")}
    s = Simulation(load_scenario(A3), workdir, gw(), gw(), auto_approve=auto_approve,
                   connectors=(VENDOR_CONFIG, adapters))
    return s, adapters


def test_live_run_skips_npc_for_mapped_party(tmp_path):
    s, adapters = vsim(tmp_path / "live", auto_approve=False)
    plain = sim(tmp_path / "plain", auto_approve=True)
    try:
        for x in (s, plain):
            x.start_job()
        for aid in s.awaiting_approvals():
            s.approve(aid)
        s.step_until(START + timedelta(days=5))
        plain.step_until(START + timedelta(days=5))
        replies = lambda x, p: [m for m in x.store.query("message") if m["from_party"] == p]
        assert replies(plain, "V-VOLTA")  # the scripted vendor answers
        assert replies(s, "V-VOLTA") == []  # a real person answers over Gmail instead
        assert replies(s, "V-DYNAGEN")  # unmapped vendors stay scripted
        assert adapters["gmail"].delivered  # and the mapped vendor was mailed for real
    finally:
        s.close()
        plain.close()


def test_live_run_skips_scenario_inject_events(tmp_path):
    scenario = load_scenario(A3.parent / "A3c-ball-returns.yaml")
    live = Simulation(scenario, tmp_path / "a", gw(), gw(),
                      connectors=(VENDOR_CONFIG, {"gmail": FakeAdapter("gmail")}))
    plain = Simulation(scenario, tmp_path / "b", gw(), gw())
    try:
        assert plain.clock.pending["inject"] > 0
        assert live.clock.pending["inject"] == 0
    finally:
        live.close()
        plain.close()


def test_live_run_never_auto_approves_mapped_recipient(tmp_path):
    s, adapters = vsim(tmp_path, auto_approve=True)  # scenario mode auto_after
    try:
        s.start_job()
        s.step_until(START + timedelta(hours=6))
        pending = {
            i.action.target["party_id"] for i in s.engine.state(s.job_id).intents.values()
            if i.status == "awaiting_approval"
        }
        assert pending == {"V-VOLTA"}  # the real recipient waits for a human...
        assert {m["to_party"] for m in outbound(s)} >= {"V-DYNAGEN"}  # ...simulated ones went out
        assert adapters["gmail"].delivered == []
        assert s.step_until(until_quiet=True)["stopped"] == "awaiting_human"
        for aid in s.awaiting_approvals():
            s.approve(aid)
        assert len(adapters["gmail"].delivered) == 1
    finally:
        s.close()


def test_live_sim_inject_refuses_fabricated_mapped_party_events(tmp_path):
    s, _ = vsim(tmp_path)
    try:
        s.start_job()
        for ev in (
            {"kind": "vendor_reply", "party_id": "V-VOLTA", "body": "We ship Friday."},
            {"kind": "approver_away", "party_id": "V-VOLTA", "until": "2027-02-01"},
            {"kind": "date_slip", "submittal_id": "S-262300-01", "new_date": "2027-02-01"},
            {"kind": "price_change", "submittal_id": "S-262300-01", "new_price": "USD 1"},
        ):
            with pytest.raises(ValueError, match="real party"):
                s.inject(ev)
        mid = s.world.next_message_id()
        s.store.append("message_delivered", {"message": {
            "id": mid, "channel": "email", "thread_id": "T-x", "from_party": "V-VOLTA",
            "to_party": AGENT_ID, "sent_at": START.isoformat(), "subject": "s", "body": "b",
            "language": "en"}}, START, cause="connector")
        with pytest.raises(ValueError, match="real party"):
            s.inject({"kind": "duplicate", "message_id": mid})
        assert s.clock.pending["inject"] == 0  # nothing was scheduled
        s.inject({"kind": "vendor_reply", "party_id": "V-DYNAGEN", "body": "We ship Friday."})
        s.inject({"kind": "tool_outage", "tool": "mail_send", "hours": 1})
        assert s.clock.pending["inject"] == 2
        # a scenario duplicate_delivery of that real message is skipped, too
        s.clock.schedule(s.clock.now(), {"kind": "duplicate_delivery", "data": {"message_id": mid}})
        s.step_until(s.clock.now() + timedelta(minutes=1))
        assert len(s.store.query("message", from_party="V-VOLTA")) == 1
    finally:
        s.close()


def test_npc_skipped_for_mapped_party_whose_channel_is_disabled(tmp_path):
    cfg = ConnectorConfig(enabled={"slack"}, slack_team_channel="CTEAM0001",
                          parties={"V-VOLTA": PartyMap(email="volta@example.test")})
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(), auto_approve=True,
                   connectors=(cfg, {"slack": FakeAdapter("slack")}))
    try:  # gmail is off, so routing does not cover V-VOLTA: only the skip keeps its script out
        s.start_job()
        s.step_until(START + timedelta(days=5))
        assert [m for m in s.store.query("message") if m["from_party"] == "V-VOLTA"] == []
        assert [m for m in s.store.query("message") if m["from_party"] == "V-DYNAGEN"]
    finally:
        s.close()


def test_scripted_rsvp_skipped_for_mapped_party(tmp_path):
    from keystone_agent.harness.scenario import ScriptedRsvp

    rsvp = ScriptedRsvp(party_id="V-VOLTA", at="day+1 10:00", response="accepted", about=["x"])
    scenario = load_scenario(A3).model_copy(update={"rsvps": [rsvp]})
    live = Simulation(scenario, tmp_path / "a", gw(), gw(),
                      connectors=(VENDOR_CONFIG, {"gmail": FakeAdapter("gmail")}))
    plain = Simulation(scenario, tmp_path / "b", gw(), gw())
    try:
        assert plain.clock.pending["rsvp"] == 1
        assert live.clock.pending["rsvp"] == 0
    finally:
        live.close()
        plain.close()


def test_live_run_meeting_and_po_with_mapped_party_wait_for_a_human(tmp_path):
    from keystone_agent.runtime.decisions import Action, EvidenceRef
    from keystone_agent.runtime.engine import _Wake

    s, _ = vsim(tmp_path, auto_approve=True)
    try:
        s.start_job()
        meeting = Action(
            type="schedule_meeting", step_id="m1", target={}, confidence=0.9, rationale="sync",
            args={"title": "Sync", "start": "2027-01-12T10:00:00", "end": "2027-01-12T11:00:00",
                  "attendees": ["P-PM", "V-VOLTA"], "about": [], "agenda": "x"},
            evidence=[EvidenceRef(kind="record", id="S-262300-01")],
        )
        ctx = _Wake(job_id=s.job_id, now=s.clock.now(), seen_messages=set(), raised=set())
        s.engine._submit(ctx, meeting)
        s.step_until(START + timedelta(hours=6))
        waiting = {i.action.type for i in s.engine.state(s.job_id).intents.values()
                   if i.status == "awaiting_approval"}
        assert "schedule_meeting" in waiting  # not auto-approved
        po = Action(type="issue_po", step_id="p1", target={"party_id": "V-VOLTA", "package": "PKG"},
                    args={}, confidence=0.9, rationale="order", evidence=[])
        assert s._real_party(po) and s._real_party(meeting)
        other = po.model_copy(update={"target": {"party_id": "V-DYNAGEN"}})
        assert not s._real_party(other)
    finally:
        s.close()


def test_channel_errors_recover_per_channel(tmp_path):
    from keystone_agent.runtime.ledger import EventKind

    s, _ = vsim(tmp_path)
    try:
        s.start_job()
        for ch in ("gmail", "slack"):
            s.ledger.append(s.job_id, EventKind.effect_failed,
                            {"key": f"k-{ch}", "error": "connector_auth", "channel": ch}, START)
        s.store.append("message_delivered", {
            "message": {"id": "M-9", "idempotency_key": "k-gmail"},
            "external": {"channel": "gmail", "id": "g1"}}, START)
        assert s.channel_errors() == {"gmail": "auth_error", "slack": "auth_error"}
        s.ledger.append(s.job_id, EventKind.effect_executed, {"key": "k-gmail", "result": {}}, START)
        assert s.channel_errors() == {"slack": "auth_error"}  # only gmail recovered
    finally:
        s.close()


def test_failing_ack_adds_one_escalation_not_one_per_poll(tmp_path):
    from keystone_agent.connectors.base import ConnectorAuthError

    s, adapters = csim(tmp_path)
    try:
        adapters["slack"].fail_next = ConnectorAuthError("slack invalid_auth", "slack")
        adapters["slack"].inbound = [slack_item("keystone: " + JOB_GOAL)]
        for _ in range(5):
            s.poll_now()
        escs = [e for e in s.ledger.events("INTAKE") if e.kind.value == "escalation"]
        assert len(escs) == 1
    finally:
        s.close()


def test_quiet_resume_adds_no_events_and_inbound_mail_wakes_the_job(tmp_path):
    s, adapters = vsim(tmp_path, auto_approve=False)
    try:
        s.start_job()
    finally:
        s.close()
    count = lambda x: len(x.ledger.events())  # noqa: E731

    def reopen():
        return Simulation.resume(tmp_path, gw(), gw(), scenario=load_scenario(A3), recover=False,
                                 connectors=(VENDOR_CONFIG, adapters))

    q = reopen()
    try:
        before = count(q)
        for _ in range(3):
            q.step_until(q.clock.now() + timedelta(minutes=5))
        assert count(q) == before  # nothing due, nothing polled: no restart, no wake
        adapters["gmail"].inbound = [InboundItem(
            channel="gmail", external_id="g9", kind="message", sender="volta@example.test",
            thread_ref=None, subject="Re: submittal", body="We ship Friday.")]
        q.step_until(q.clock.now() + timedelta(minutes=5))
        assert count(q) > before  # the new mail woke the job
    finally:
        q.close()

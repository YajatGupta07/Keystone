"""Resume a run after the process is gone (task 19): clock, timers, run id, real channels."""
import json
import signal
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from _kill_child import A3, CONFIG, START, PersistentFake, gw
from typer.testing import CliRunner

from keystone_agent.cli import app
from keystone_agent.harness.faults import FaultRule
from keystone_agent.harness.invariants import check_invariants
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.harness.simulation import CrashHook, Simulation
from keystone_agent.host import Host
from keystone_agent.runtime.ledger import EventKind


def timers(s: Simulation) -> list:
    return sorted(
        (t.at, json.dumps(t.payload, sort_keys=True, default=str))
        for t in s.clock.timers() if t.payload["kind"] != "wake"
    )


def test_resume_restores_clock_and_timers(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(), auto_approve=True)
    s.start_job()
    s.step_until(START + timedelta(days=2))
    before = (s.clock.now(), timers(s), s.job_id, s.run_id, s.engine.next_wake_at(s.job_id))
    assert before[1]
    s.close()
    r = Simulation.resume(tmp_path, gw(), gw(), auto_approve=True)  # no router: simulated run
    try:
        assert (r.clock.now(), timers(r), r.job_id, r.run_id) == before[:4]
        assert r.restarts == 1 and not r.live
        r.step_until()
        assert r.finished()
        assert check_invariants(r.ledger, r.store).ok
    finally:
        r.close()


def test_resume_without_run_dir_errors(tmp_path):
    with pytest.raises(ValueError, match="no run to resume in"):
        Simulation.resume(tmp_path / "nope", gw(), gw())
    (tmp_path / "empty").mkdir()
    with pytest.raises(ValueError, match="no run to resume in"):
        Simulation.resume(tmp_path / "empty", gw(), gw())


def test_resume_torn_or_missing_state_names_the_file(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw())
    s.close()
    (tmp_path / "sim_state.json").write_text('{"job_id": "J-0')
    with pytest.raises(ValueError, match="sim_state.json"):
        Simulation.resume(tmp_path, gw(), gw())
    (tmp_path / "sim_state.json").unlink()
    with pytest.raises(ValueError, match="sim_state.json"):
        Simulation.resume(tmp_path, gw(), gw())


def test_resume_live_run_needs_connectors(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(),
                   connectors=(CONFIG, {"gmail": PersistentFake(tmp_path / "d.json")}))
    s.close()
    with pytest.raises(ValueError, match="live"):
        Simulation.resume(tmp_path, gw(), gw())


def test_host_and_cli_resume_without_run_error(tmp_path):
    host = Host(None, tmp_path, "live")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="no run to resume in"):
        host.resume("A3-late-submittals")
    res = CliRunner().invoke(app, ["resume", "A3-late-submittals", "--workdir", str(tmp_path / "x"),
                                   "--mode", "replay", "--profile", "groq"])
    assert res.exit_code != 0 and "no run to resume in" in res.output


def test_real_kill_mid_run_resumes_exactly_once(tmp_path):
    if not hasattr(signal, "SIGKILL"):
        pytest.skip("no SIGKILL on this platform")
    run, delivered = tmp_path / "run", tmp_path / "delivered.json"
    child = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("_kill_child.py")), str(run), str(delivered)],
        env={"PYTHONPATH": str(Path(__file__).parents[2] / "src"), "PATH": ""},
        capture_output=True, timeout=120, check=False,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr.decode()
    sent = json.loads(delivered.read_text())
    assert len(sent) == 1  # delivered for real, then the process died before recording it
    adapter = PersistentFake(delivered)
    run_id = json.loads((run / "run.json").read_text())["run_id"]
    r = Simulation.resume(run, gw(), gw(), auto_approve=False, connectors=(CONFIG, {"gmail": adapter}))
    try:
        assert r.live and r.job_id == "J-0001"
        assert r.run_id == run_id  # never a fresh id: the keys must match the dead process's
        for _ in range(20):
            for aid in r.awaiting_approvals():
                r.approve(aid)
            if r.step_until(until_quiet=True)["stopped"] != "awaiting_human":
                break
        keys = [d["key"] for d in adapter.delivered]
        assert keys[0] == sent[0]["key"] and len(keys) == len(set(keys))  # exactly once, same run id
        assert check_invariants(r.ledger, r.store).ok
        # one delivery per intent: the external ids behind confirmed ledger effects are exactly
        # the adapter's deliveries (a duplicate send under another key would add one)
        by_message = {
            e.payload["message"]["id"]: e.payload["external"]["id"] for e in r.store.events()
            if e.kind == "message_delivered" and e.payload.get("external", {}).get("id")
        }
        confirmed = [
            by_message[e.payload["result"]["message_id"]] for e in r.ledger.events()
            if e.kind is EventKind.effect_executed
            and e.payload["result"].get("message_id") in by_message
        ]
        assert sorted(confirmed) == sorted(d["id"] for d in adapter.delivered)
    finally:
        r.close()


class Killed(BaseException):
    """A hard kill stand-in: nothing in the process catches it."""


def _kill_in_approve(monkeypatch, s):
    """Run A3 (auto-approve) to the first pending approve timer; kill inside its handler."""
    s.start_job()
    for _ in range(200):
        appr = [t for t in s.clock.timers() if t.payload["kind"] == "approve"]
        if appr:
            break
        s.step_until(s.clock.next_at())
    at = appr[0].at

    def hook(self, point):
        if point.startswith("after_execute:"):
            raise Killed(point)

    with monkeypatch.context() as m:
        m.setattr(CrashHook, "__call__", hook)
        with pytest.raises(Killed):
            s.step_until(at)
    return at


def test_kill_inside_one_of_several_due_timers_loses_none(tmp_path, monkeypatch):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(), auto_approve=True)
    _kill_in_approve(monkeypatch, s)
    s.close()
    r = Simulation.resume(tmp_path, gw(), gw(), auto_approve=True)
    try:
        r.step_until()
        assert r.finished() and r.engine.state(r.job_id).status == "done"
        assert check_invariants(r.ledger, r.store).ok
    finally:
        r.close()


def test_kill_keeps_a_co_due_world_patch(tmp_path, monkeypatch):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(), auto_approve=True)
    s.start_job()
    for _ in range(200):
        appr = [t for t in s.clock.timers() if t.payload["kind"] == "approve"]
        if appr:
            break
        s.step_until(s.clock.next_at())
    sub = s.store.query("submittal")[0]["id"]
    s.clock.schedule(appr[0].at, {"kind": "world_patch", "data": {
        "entity": "submittal", "id": sub, "patch": {"notes": "PROBE"}}})
    with monkeypatch.context() as m:
        m.setattr(CrashHook, "__call__", lambda self, point: (_ for _ in ()).throw(Killed(point))
                  if point.startswith("after_execute:") else None)
        with pytest.raises(Killed):
            s.step_until(appr[0].at)
    s.close()
    r = Simulation.resume(tmp_path, gw(), gw(), auto_approve=True)
    try:
        r.step_until()
        assert r.store.get("submittal", sub)["notes"] == "PROBE"
    finally:
        r.close()


def test_resume_restores_fault_rules(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(), auto_approve=True)
    s.start_job()
    s.faults.add(FaultRule("mail_send", START, START + timedelta(days=30), 7))  # an injected outage
    s.step_until(START + timedelta(days=1))
    before = s.faults.snapshot()
    assert any(r["tool"] == "mail_send" for r in before)
    s.close()
    r = Simulation.resume(tmp_path, gw(), gw(), auto_approve=True)
    try:
        assert r.faults.snapshot() == before
    finally:
        r.close()


def test_host_resume_rejects_a_path_as_scenario_id(tmp_path):
    host = Host(None, tmp_path, "live")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown scenario"):
        host.resume("../x")


def _first_timer(s: Simulation, kind: str):
    return next(t for t in s.clock.timers() if t.payload["kind"] == kind)


def test_replayed_npc_reply_handler_delivers_once(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(), auto_approve=True)
    try:
        s.start_job()
        for _ in range(50):
            if any(t.payload["kind"] == "npc_reply" for t in s.clock.timers()):
                break
            s.step_until(s.clock.next_at())
        timer = _first_timer(s, "npc_reply")
        s.clock.advance_to(max(s.clock.now(), timer.at))
        s._handle(timer)
        n = len(s.store.query("message", from_party=timer.payload["party_id"]))
        s._handle(timer)  # the dead process handled it too; the restored timer fires again
        assert len(s.store.query("message", from_party=timer.payload["party_id"])) == n
    finally:
        s.close()


def test_replayed_kill_restart_handler_restarts_once(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(), auto_approve=True)
    try:
        s.start_job()
        s.inject({"kind": "kill_restart"})
        timer = _first_timer(s, "inject")
        count = lambda: sum(e.kind is EventKind.restart for e in s.ledger.events())
        before = count()
        s._handle(timer)
        s._handle(timer)
        assert count() == before + 1
    finally:
        s.close()


def test_replayed_tool_outage_adds_one_fault_rule(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(), auto_approve=True)
    try:
        s.start_job()
        s.inject({"kind": "tool_outage", "tool": "mail_send", "hours": 1})
        timer = _first_timer(s, "inject")
        n = len(s.faults.snapshot())
        s._handle(timer)
        s._handle(timer)
        assert len(s.faults.snapshot()) == n + 1
    finally:
        s.close()


def test_cli_resume_reports_a_model_outage_cleanly(tmp_path, monkeypatch):
    from keystone_agent import cli
    from keystone_agent.llm.gateway import FakeProvider, Gateway, LLMUnavailable

    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(), auto_approve=True)
    s.start_job()
    s.close()

    def down(messages):
        raise LLMUnavailable("model is down")

    dead = Gateway(FakeProvider(down), mode="live", cassette=None, pricing={})
    monkeypatch.setattr(cli, "build_gateways", lambda *a, **k: (dead, dead))
    res = CliRunner().invoke(app, ["resume", "A3-late-submittals", "--workdir", str(tmp_path),
                                   "--mode", "replay", "--profile", "groq"])
    assert res.exit_code != 0
    assert isinstance(res.exception, SystemExit), repr(res.exception)  # no traceback
    assert "model" in res.output


class _Kill(BaseException):
    pass


def test_kill_after_outage_write_resumes_with_the_rule_and_no_uid_reuse(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(), auto_approve=True)
    s.start_job()
    s.inject({"kind": "tool_outage", "tool": "mail_send", "hours": 1})
    orig = s.store.append

    def append(kind, payload, *a, **k):
        r = orig(kind, payload, *a, **k)
        if kind == "sim_event" and "inject" in payload:
            raise _Kill()  # dies right after the world write, before _save_state
        return r

    s.store.append = append
    with pytest.raises(_Kill):
        s.step_until(s.clock.now())
    s.close()
    r = Simulation.resume(tmp_path, gw(), gw(), auto_approve=True)
    try:
        r.step_until(r.clock.now())
        assert len([x for x in r.faults.snapshot() if x["uid"]]) == 1
        written = [e for e in r.store.events() if e.kind == "sim_event" and "inject" in e.payload]
        assert len(written) == 1  # the replayed timer did not log the outage twice
        for tool in ("records_get", "records_query", "schedule_get", "contacts_get"):
            r.inject({"kind": "tool_outage", "tool": tool, "hours": 1})
            r.step_until(r.clock.now())
        assert len([x for x in r.faults.snapshot() if x["uid"]]) == 5
    finally:
        r.close()


def test_resume_never_reuses_an_applied_outages_uid(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(), auto_approve=True)
    s.start_job()
    s.inject({"kind": "tool_outage", "tool": "mail_send", "hours": 1})
    s.step_until(s.clock.now())
    first = {x["uid"] for x in s.faults.snapshot() if x["uid"]}
    assert len(first) == 1
    s.close()
    r = Simulation.resume(tmp_path, gw(), gw(), auto_approve=True)
    try:
        r.inject({"kind": "tool_outage", "tool": "records_get", "hours": 1})
        r.step_until(r.clock.now())
        assert len({x["uid"] for x in r.faults.snapshot() if x["uid"]}) == 2
    finally:
        r.close()


def test_resume_does_not_replay_real_meetings_to_the_npcs(tmp_path, monkeypatch):
    from keystone_agent.world.models import Meeting
    from keystone_agent.world.npc import NpcEngine

    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(), auto_approve=True)
    s.start_job()
    for n, ext in ((1, "cal-ext-1"), (2, None)):
        m = Meeting(id=f"MTG-90{n}", title="t", start=START, end=START + timedelta(hours=1),
                    attendees=["V-VOLTA"], external_id=ext)
        s.store.append("entity_upsert", {"entity": "meeting", "id": m.id,
                                         "data": m.model_dump(mode="json")}, START, cause="engine")
    s.close()
    seen: list[str] = []
    monkeypatch.setattr(NpcEngine, "on_meeting", lambda self, m: seen.append(m["id"]))
    Simulation.resume(tmp_path, gw(), gw(), auto_approve=True).close()
    assert seen == ["MTG-902"]  # the real one (external id) is never fed to a scripted NPC


def test_approve_timer_skips_an_intent_that_turned_real_since_it_was_scheduled(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(), auto_approve=False)
    try:
        s.start_job()
        s.step_until(START + timedelta(hours=6))
        aid = s.awaiting_approvals()[0]
        intent = next(i for i in s.engine.state(s.job_id).intents.values()
                      if i.approval_id == aid)
        s._mapped = {intent.action.target["party_id"]}  # the recipient is a real person now
        timer = type("T", (), {"payload": {"kind": "approve", "approval_id": aid, "uid": "ux"},
                               "at": s.clock.now()})()
        assert s._handle(timer) is None
        assert aid in s.awaiting_approvals()
    finally:
        s.close()

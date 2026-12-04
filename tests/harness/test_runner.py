"""End-to-end scenario runs on the virtual clock (FakeProvider, no network)."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from keystone_agent.harness.runner import RunResult, run_scenario
from keystone_agent.harness.scenario import TimedEvent, load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.service import AGENT_ID
from keystone_agent.world.store import WorldStore

A3 = Path(__file__).resolve().parents[2] / "scenarios" / "A3-late-submittals.yaml"


def gateways() -> tuple[Gateway, Gateway]:
    def gw() -> Gateway:
        return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})

    return gw(), gw()


def run(workdir: Path, crash_at: str | None = None, scenario=None) -> RunResult:
    planner, extractor = gateways()
    return run_scenario(
        scenario or load_scenario(A3),
        workdir=workdir,
        planner=planner,
        extractor=extractor,
        crash_at=crash_at,
    )


def outbound(workdir: Path) -> list[dict]:
    store = WorldStore(workdir / "world.db")
    try:
        return [m for m in store.query("message") if m["from_party"] == AGENT_ID]
    finally:
        store.close()


def ledger_events(workdir: Path, job_id: str):
    ledger = Ledger(workdir / "ledger.db")
    try:
        return ledger.events(job_id)
    finally:
        ledger.close()


@pytest.fixture(scope="module")
def clean(tmp_path_factory) -> tuple[RunResult, Path]:
    workdir = tmp_path_factory.mktemp("clean")
    return run(workdir), workdir


def test_a3_clean_run_passes_checkpoints(clean):
    result, workdir = clean
    assert result.checkpoints.failed == []
    assert result.checkpoints.score == 1.0
    assert "expected_escalation:S-263353-01" in result.checkpoints.passed
    assert result.final_state.status == "done"
    assert result.final_state.report is not None
    assert result.final_state.report.at_risk == ["S-262300-01", "S-263213-01"]
    assert result.restarts == 0
    assert result.llm_calls and all(c["provider"] == "fake" for c in result.llm_calls)

    # The expected timeline: first chases sent day 0 11:00, STEADY's second chase Thursday
    # 13:00, STEADY escalated by Monday 2027-01-18 (well inside day+8).
    steady = sorted(
        (m for m in outbound(workdir) if m["to_party"] == "V-STEADY"), key=lambda m: m["sent_at"]
    )
    assert [m["sent_at"] for m in steady] == ["2027-01-11T11:00:00", "2027-01-14T13:00:00"]
    escalations = [
        e for e in ledger_events(workdir, result.job_id) if e.kind is EventKind.escalation
    ]
    assert [e.payload["escalation"]["about"] for e in escalations] == ["S-263353-01"]
    assert escalations[0].sim_time == datetime(2027, 1, 18, 13, 0)


def test_a3_default_policies_allow_the_cadence(clean):
    """R44: with POL-CADENCE-1/-2 active, every A3 chase passes. STEADY's second chase is
    decided Thu 2027-01-14 11:00, exactly Mon 11:00 + 3 business days, so it is allowed."""
    result, workdir = clean
    evals = [e for e in ledger_events(workdir, result.job_id) if e.kind is EventKind.policy_eval]
    assert {e.payload["step_id"] for e in evals} == {
        "chase-V-DYNAGEN", "chase-V-STEADY", "chase-V-VOLTA",
        "chase-V-DYNAGEN-2", "chase-V-STEADY-2",
    }  # fmt: skip
    assert all(
        v["verdict"] == "pass" and v["rule_id"] in ("POL-CADENCE-1", "POL-CADENCE-2")
        for e in evals
        for v in e.payload["verdicts"]
    )
    second = next(e for e in evals if e.payload["step_id"] == "chase-V-STEADY-2")
    assert second.sim_time == datetime(2027, 1, 14, 11, 0)
    assert not any(e.reason.startswith("gate:policy:") for e in result.final_state.escalations)


def test_a3_crash_after_second_steady_intent_not_blocked_by_policy(clean, tmp_path):
    """Die right after the 5th chase intent (STEADY's second) is recorded. The restart
    resubmits it; the policy is not re-evaluated against the intent itself."""
    _, clean_dir = clean
    result = run(tmp_path, crash_at="after_intent:send_email#5")
    assert result.restarts == 1
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    assert {(m["to_party"], m["subject"]) for m in outbound(tmp_path)} == {
        (m["to_party"], m["subject"]) for m in outbound(clean_dir)
    }
    assert not any(e.reason.startswith("gate:policy:") for e in result.final_state.escalations)


def test_a3_invariants_clean(clean):
    result, workdir = clean
    assert result.invariants.violations == []
    # every outbound send went through an approval first
    events = ledger_events(workdir, result.job_id)
    assert sum(e.kind is EventKind.approval_granted for e in events) == len(outbound(workdir))


def test_a3_crash_mid_send_same_outbound_as_clean_run(clean, tmp_path):
    _, clean_dir = clean
    result = run(tmp_path, crash_at="after_execute:send_email#2")
    assert result.restarts == 1
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    sent = [(m["to_party"], m["subject"]) for m in outbound(tmp_path)]
    assert len(sent) == len(set(sent))  # nothing sent twice
    assert set(sent) == {(m["to_party"], m["subject"]) for m in outbound(clean_dir)}
    kinds = [e.kind for e in ledger_events(tmp_path, result.job_id)]
    assert kinds.count(EventKind.restart) == 1
    assert EventKind.reconcile in kinds  # the dead send was confirmed, not resent


def test_a3_crash_after_intent(clean, tmp_path):
    """Die right after the engine records its first Tier-1 apply intent (Volta's reply)."""
    _, clean_dir = clean
    result = run(tmp_path, crash_at="after_intent:update_record#1")
    assert result.restarts == 1
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    assert {(m["to_party"], m["subject"]) for m in outbound(tmp_path)} == {
        (m["to_party"], m["subject"]) for m in outbound(clean_dir)
    }
    store = WorldStore(tmp_path / "world.db")
    try:
        history = store.get("submittal", "S-262300-01")["history"]
    finally:
        store.close()
    assert len(history) == 1  # applied exactly once after the restart


def test_a3_crash_after_intent_send_email(clean, tmp_path):
    """Die right after the 2nd chase intent is recorded, before its approval is requested.
    The restart wake must finish it (ruling R22): the same mail goes out, once."""
    _, clean_dir = clean
    result = run(tmp_path, crash_at="after_intent:send_email#2")
    assert result.restarts == 1
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    assert {(m["to_party"], m["subject"]) for m in outbound(tmp_path)} == {
        (m["to_party"], m["subject"]) for m in outbound(clean_dir)
    }


def test_crash_point_event_restarts_from_disk(clean, tmp_path):
    _, clean_dir = clean
    scenario = load_scenario(A3).model_copy(
        update={"events": [TimedEvent(at="day+2 10:00", kind="crash_point")]}
    )
    result = run(tmp_path, scenario=scenario)
    assert result.restarts == 1
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    assert sorted((m["to_party"], m["subject"]) for m in outbound(tmp_path)) == sorted(
        (m["to_party"], m["subject"]) for m in outbound(clean_dir)
    )


def test_mail_outage_is_retried_without_duplicates(tmp_path):
    scenario = load_scenario(A3).model_copy(
        update={
            "events": [
                TimedEvent(at="day+0 11:00", kind="fault", data={"tool": "mail_send", "count": 1})
            ]
        }
    )
    result = run(tmp_path, scenario=scenario)
    events = ledger_events(tmp_path, result.job_id)
    assert [e.payload["error"] for e in events if e.kind is EventKind.effect_failed] == [
        "tool_unavailable"
    ]
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    sent = [(m["to_party"], m["subject"]) for m in outbound(tmp_path)]
    assert len(sent) == len(set(sent)) == 5


def test_duplicate_delivery_event_no_double_update(tmp_path):
    scenario = load_scenario(A3)
    # M-0004 is Volta's reply (day+2 10:00), after the three first chases M-0001..M-0003.
    scenario = scenario.model_copy(
        update={
            "events": [
                TimedEvent(
                    at="day+2 12:00", kind="duplicate_delivery", data={"message_id": "M-0004"}
                )
            ]
        }
    )
    result = run(tmp_path, scenario=scenario)

    store = WorldStore(tmp_path / "world.db")
    try:
        reply = store.get("message", "M-0004")
        deliveries = [
            e
            for e in store.events()
            if e.kind == "message_delivered" and e.payload["message"]["id"] == "M-0004"
        ]
        histories = {
            sid: store.get("submittal", sid)["history"] for sid in ("S-262300-01", "S-262413-01")
        }
    finally:
        store.close()
    assert reply["from_party"] == "V-VOLTA"
    assert len(deliveries) == 2  # the duplicate really was delivered
    assert all(len(h) == 1 for h in histories.values())  # ...but applied once
    observations = [
        e
        for e in ledger_events(tmp_path, result.job_id)
        if e.kind is EventKind.observation and e.payload["message_id"] == "M-0004"
    ]
    assert len(observations) == 1
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []


def quiet_responder(messages: list[dict]) -> str:
    """The fake planner, but its report lines name only escalated ids (as the live Groq run
    did), so the engine's own lines are what state the verified dates."""
    out = json.loads(a3_fake_responder(messages))
    if out.get("report"):
        out["report"]["lines"] = [x for x in out["report"]["lines"] if x["text"].endswith("escalated")]
    return json.dumps(out)


def quiet_gateways() -> tuple[Gateway, Gateway]:
    def gw(fn) -> Gateway:
        return Gateway(FakeProvider(fn), mode="live", cassette=None, pricing={})

    return gw(quiet_responder), gw(a3_fake_responder)


def test_a3_report_states_every_promised_date_and_risk(tmp_path):
    """A4: the engine adds a promised-date line per verified promise and a line per at-risk id."""
    planner, extractor = quiet_gateways()
    result = run_scenario(load_scenario(A3), workdir=tmp_path, planner=planner, extractor=extractor)
    assert result.checkpoints.failed == []
    lines = result.final_state.report.lines
    texts = [line.text for line in lines]
    assert texts[0] == "S-263353-01: escalated"  # planner lines first
    for sid, org, d in [
        ("S-262300-01", "Volta", "2027-01-15"), ("S-262413-01", "Volta", "2027-01-15"),
        ("S-263213-01", "DynaGen", "2027-01-20"),
    ]:
        line = next(t for t in texts if t.startswith(f"{sid}: ") and "promised" in t)
        assert org in line and d in line and "(firm)" in line
    for sid in ("S-262300-01", "S-263213-01"):
        assert any(t.startswith(f"{sid} is at risk: the firm vendor date puts it on site 20") and "days late)" in t for t in texts)
    for line in lines:
        assert line.evidence
        if " promised 2027" in line.text:
            assert [e.kind for e in line.evidence] == ["record", "message"] and line.evidence[1].quote
        if "is at risk" in line.text:
            assert line.evidence[0].kind == "computation"
    assert result.final_state.report.at_risk == ["S-262300-01", "S-263213-01"]
    ledger = Ledger(tmp_path / "ledger.db")
    try:
        rep = next(e for e in ledger.events(result.job_id) if e.kind is EventKind.report)
    finally:
        ledger.close()
    assert rep.payload["claims_dropped"] == []


def test_a3_stock_planner_lines_do_not_suppress_engine_facts(clean):
    """A4: "S-...: status resubmit_promised" states no date and no risk, so both are added."""
    result, _ = clean
    texts = [line.text for line in result.final_state.report.lines]
    assert texts[:4] == [f"{s}: status resubmit_promised" for s in ("S-262300-01", "S-262413-01", "S-263213-01")] + ["S-263353-01: escalated"]
    assert sum(" promised 2027" in t for t in texts) == 3
    assert [t.split(" is at risk")[0] for t in texts if "is at risk" in t] == ["S-262300-01", "S-263213-01"]


def test_a3_unknown_risk_items_state_their_deadline(tmp_path):
    """A4: items with no vendor date get "schedule risk unknown ... must start by <date>"."""
    planner, extractor = quiet_gateways()
    result = run_scenario(load_scenario(A3), workdir=tmp_path, planner=planner, extractor=extractor)
    texts = [line.text for line in result.final_state.report.lines]
    # the fake plan names S-263353-01 only; S-236426-01 (outside its plan) shows in the demo replay
    for sid in ("S-263353-01",):
        line = next(t for t in texts if t.startswith(f"{sid}: schedule risk unknown, no vendor date yet; A"))
        assert " must start by 20" in line
    ledger = Ledger(tmp_path / "ledger.db")
    try:
        rep = next(e for e in ledger.events(result.job_id) if e.kind is EventKind.report)
    finally:
        ledger.close()
    assert rep.payload["claims_dropped"] == []



def waiting_responder(messages: list[dict]) -> str:
    """The fake planner, but where it would report done it keeps waiting (as the live model did)."""
    out = json.loads(a3_fake_responder(messages))
    if out.get("done"):
        out.update(done=False, report=None, waits=[{"what": "vendor dates", "until": "2027-02-01T09:00:00"}])
    return json.dumps(out)


def test_a3_engine_closes_when_the_planner_only_waits(tmp_path):
    """A13: all items resolved and two waiting decisions in a row -> the engine reports and closes."""
    def gw(fn) -> Gateway:
        return Gateway(FakeProvider(fn), mode="live", cassette=None, pricing={})

    result = run_scenario(
        load_scenario(A3), workdir=tmp_path, planner=gw(waiting_responder), extractor=gw(a3_fake_responder)
    )
    assert result.final_state.status == "done"
    assert result.final_state.report.at_risk == ["S-262300-01", "S-263213-01"]
    texts = [line.text for line in result.final_state.report.lines]
    assert sum(" promised 2027" in t for t in texts) == 3
    assert [t.split(" is at risk")[0] for t in texts if "is at risk" in t] == ["S-262300-01", "S-263213-01"]
    assert any("schedule risk unknown" in t for t in texts)
    events = ledger_events(tmp_path, result.job_id)
    [rep] = [e for e in events if e.kind is EventKind.report]
    assert rep.payload["claims_dropped"] == []
    [done_note] = [e for e in events if e.kind is EventKind.engine_note and "engine_done" in e.payload]
    assert done_note.payload["engine_done"]["why"] == "all items resolved; planner only waited twice"
    # it closed at the second waiting decision: nothing after the report but the note
    decisions = [e for e in events if e.kind is EventKind.decision]
    assert decisions[-1].seq < rep.seq
    assert not any(e.kind is EventKind.decision and e.seq > rep.seq for e in events)
    assert result.checkpoints.failed == []
    assert result.invariants.violations == []


def blocked_chase_responder(messages: list[dict]) -> str:
    """The waiting planner, but at the silence wake (01-18) it proposes a third chase to each
    escalated vendor's late item; POL-CADENCE-1 blocks it (as the live Groq run did)."""
    out = json.loads(waiting_responder(messages))
    user = messages[-1]["content"]
    if out.get("waits") and "## NOW\n2027-01-18" in user:
        for vendor, sid in (("V-STEADY", "S-263353-01"),):
            out.setdefault("actions", []).append({
                "type": "send_email", "step_id": f"chase-{vendor}-3", "target": {"party_id": vendor},
                "args": {"subject": f"Third chase {sid}", "body": "Please confirm.", "about": [sid]},
                "evidence": [{"kind": "record", "id": sid}], "confidence": 0.9, "rationale": "r",
            })
    return json.dumps(out)


def test_a3_blocked_chase_at_the_silence_wake_counts_as_waiting(tmp_path):
    """A13 amendment + A14: the blocked third chase is a logged no-op, so the engine still closes."""
    def gw(fn) -> Gateway:
        return Gateway(FakeProvider(fn), mode="live", cassette=None, pricing={})

    result = run_scenario(
        load_scenario(A3), workdir=tmp_path, planner=gw(blocked_chase_responder),
        extractor=gw(a3_fake_responder),
    )
    events = ledger_events(tmp_path, result.job_id)
    notes = [e.payload["redundant_proposal"] for e in events
             if e.kind is EventKind.engine_note and "redundant_proposal" in e.payload]
    assert [n["reason"] for n in notes] == ["policy:POL-CADENCE-1"] and notes[0]["prior"].startswith("E-")
    assert not [e for e in events if e.kind is EventKind.escalation
                and e.payload["escalation"]["reason"].startswith("gate:")]
    assert result.final_state.status == "done"
    assert any(e.kind is EventKind.engine_note and "engine_done" in e.payload for e in events)
    assert result.checkpoints.failed == [] and result.invariants.violations == []

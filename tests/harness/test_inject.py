"""The judge event injector (ruling R46): one validated event into a running simulation."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from buzzers_blaster.harness.inject import parse_event
from buzzers_blaster.harness.invariants import check_invariants
from buzzers_blaster.harness.scenario import load_scenario
from buzzers_blaster.harness.simulation import Simulation
from buzzers_blaster.llm.gateway import FakeProvider, Gateway
from buzzers_blaster.runtime.ledger import EventKind
from buzzers_blaster.testing.fake_policy import a3_fake_responder
from buzzers_blaster.world.service import AGENT_ID
from buzzers_blaster.world.store import WorldStore

A3 = Path(__file__).resolve().parents[2] / "scenarios" / "A3-late-submittals.yaml"
START = datetime(2027, 1, 11, 9, 0)
DAY1 = START + timedelta(days=1)  # Tue 2027-01-12 09:00: the three first chases are out


def gw() -> Gateway:
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


def started(workdir: Path) -> Simulation:
    s = Simulation(load_scenario(A3), workdir, gw(), gw())
    s.start_job()
    s.step_until(DAY1)
    return s


def injected(s: Simulation) -> list:
    return [e for e in s.store.events() if e.cause == "inject"]


def test_vendor_reply_goes_through_the_normal_inbound_path(tmp_path):
    s = started(tmp_path)
    try:
        out = s.inject(
            {
                "kind": "vendor_reply",
                "party_id": "V-STEADY",
                "body": "Hello, we will resubmit S-263353-01 on 2027-01-19. Kenji (synthetic)",
            }
        )
        assert out == {"kind": "vendor_reply", "at": DAY1.isoformat(), "note": None}
        s.step_until(DAY1 + timedelta(hours=1))
        [ev] = injected(s)
        msg = ev.payload["message"]
        assert ev.kind == "message_delivered" and msg["from_party"] == "V-STEADY"
        assert msg["to_party"] == AGENT_ID and msg["subject"].startswith("Re: ")
        [obs] = [
            e
            for e in s.ledger.events(s.job_id)
            if e.kind is EventKind.observation and e.payload["message_id"] == msg["id"]
        ]
        assert obs.payload["llm"]  # the extractor read it, like any reply
        sub = s.store.get("submittal", "S-263353-01")
        assert (sub["status"], sub["promised_date"]) == ("resubmit_promised", "2027-01-19")
        assert check_invariants(s.ledger, s.store).violations == []
    finally:
        s.close()


@pytest.mark.parametrize(
    "event,message",
    [
        ({"kind": "vendor_reply", "party_id": "V-NOBODY", "body": "hi"}, "unknown party"),
        ({"kind": "vendor_reply", "party_id": "BUZZERS_BLASTER", "body": "hi"}, "unknown party"),
        (
            {"kind": "vendor_reply", "party_id": "V-VOLTA", "body": "mail ana@volta.com"},
            "synthetic data only",
        ),
        (
            {"kind": "vendor_reply", "party_id": "V-VOLTA", "body": "see https://volta.com/x"},
            "synthetic data only",
        ),
        ({"kind": "date_slip", "submittal_id": "S-000000-00", "new_date": "2027-02-01"}, "unknown submittal"),
        ({"kind": "price_change", "submittal_id": "S-262300-01", "new_price": "a lot"}, "not an amount"),
        ({"kind": "approver_away", "party_id": "P-PM", "until": "2027-01-20", "delegate_id": "X-1"}, "unknown delegate"),
        ({"kind": "duplicate", "message_id": "M-9999"}, "unknown message"),
        ({"kind": "tool_outage", "tool": "launch_missiles", "hours": 2}, "tool"),
        ({"kind": "tool_outage", "tool": "mail_send", "hours": 0}, "hours"),
        ({"kind": "kill_restart", "surprise": 1}, "surprise"),
        ({"kind": "meteor"}, "kind"),
        ({"kind": "kill_restart", "at": "day+0 08:00"}, "before now"),
        ({"kind": "kill_restart", "at": "day+30"}, "after the scenario end"),
    ],
)
def test_bad_events_are_refused_and_nothing_is_scheduled(tmp_path, event, message):
    s = started(tmp_path)
    try:
        pending = s.pending_timers
        with pytest.raises(ValueError, match=message):
            s.inject(event)
        assert s.pending_timers == pending
    finally:
        s.close()


def test_inject_before_start_job_is_an_error(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw())
    try:
        with pytest.raises(ValueError, match="start_job"):
            s.inject({"kind": "kill_restart"})
    finally:
        s.close()


def test_date_slip_is_a_templated_vendor_email_at_the_given_offset(tmp_path):
    s = started(tmp_path)
    try:
        out = s.inject(
            {"kind": "date_slip", "submittal_id": "S-263353-01", "new_date": "2027-01-29",
             "at": "day+1 15:00"}
        )  # fmt: skip
        assert out["at"] == "2027-01-12T15:00:00"
        s.step_until(DAY1 + timedelta(hours=5))
        assert injected(s) == []  # not yet
        s.step_until(DAY1 + timedelta(hours=7))
        [ev] = injected(s)
        msg = ev.payload["message"]
        assert msg["from_party"] == "V-STEADY" and msg["sent_at"] == "2027-01-12T15:00:00"
        assert "S-263353-01 on 2027-01-29" in msg["body"]
        assert s.store.get("submittal", "S-263353-01")["promised_date"] == "2027-01-29"
    finally:
        s.close()


def test_tool_outage_fails_the_tool_for_its_hours_then_recovers(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw())
    try:
        s.start_job()  # three chases await approval (auto-approved at 11:00)
        s.inject({"kind": "tool_outage", "tool": "mail_send", "hours": 3})
        s.step_until(START + timedelta(days=1))
        [ev] = injected(s)
        assert ev.kind == "sim_event" and ev.payload["inject"]["tool"] == "mail_send"
        failed = [e for e in s.ledger.events(s.job_id) if e.kind is EventKind.effect_failed]
        assert failed and all(e.payload["error"] == "tool_unavailable" for e in failed)
        sent = [m for m in s.store.query("message") if m["from_party"] == AGENT_ID]
        assert len(sent) == 3 and all(m["sent_at"] >= "2027-01-11T12:00:00" for m in sent)
        assert check_invariants(s.ledger, s.store).violations == []
    finally:
        s.close()


def test_duplicate_redelivers_and_is_observed_once(tmp_path):
    s = started(tmp_path)
    try:
        s.inject({"kind": "vendor_reply", "party_id": "V-STEADY",
                  "body": "We will resubmit S-263353-01 on 2027-01-19."})  # fmt: skip
        s.step_until(DAY1 + timedelta(hours=1))
        mid = injected(s)[0].payload["message"]["id"]
        s.inject({"kind": "duplicate", "message_id": mid})
        s.step_until(DAY1 + timedelta(hours=2))
        assert [e.payload["message"]["id"] for e in injected(s)] == [mid, mid]
        obs = [
            e for e in s.ledger.events(s.job_id)
            if e.kind is EventKind.observation and e.payload["message_id"] == mid
        ]  # fmt: skip
        assert len(obs) == 1
        assert len(s.store.get("submittal", "S-263353-01")["history"]) == 1
    finally:
        s.close()


def test_kill_restart_restarts_from_disk(tmp_path):
    s = started(tmp_path)
    try:
        s.inject({"kind": "kill_restart"})
        s.step_until(DAY1 + timedelta(hours=1))
        assert s.restarts == 1
        assert [e.kind for e in injected(s)] == ["sim_event"]
        kinds = [e.kind for e in s.ledger.events(s.job_id)]
        assert EventKind.restart in kinds
        s.step_until()
        assert check_invariants(s.ledger, s.store).violations == []
    finally:
        s.close()


def test_same_calls_give_the_same_world(tmp_path):
    def run(workdir: Path) -> list[tuple]:
        s = started(workdir)
        try:
            s.inject({"kind": "vendor_reply", "party_id": "V-STEADY",
                      "body": "We will resubmit S-263353-01 on 2027-01-19."})  # fmt: skip
            s.inject({"kind": "tool_outage", "tool": "mail_send", "hours": 2, "at": "day+3"})
            s.inject({"kind": "kill_restart", "at": "day+4 10:00"})
            s.step_until()
            return [(e.seq, e.kind, e.cause, e.payload) for e in s.store.events()]
        finally:
            s.close()

    assert run(tmp_path / "a") == run(tmp_path / "b")


def test_injected_vendor_reply_survives_a_crash_in_its_wake(tmp_path):
    # the injected reply is applied by an update_record; die right after the effect
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw(), crash_at="after_execute:update_record#1")
    try:
        s.start_job()
        s.step_until(DAY1)
        s.inject({"kind": "vendor_reply", "party_id": "V-STEADY",
                  "body": "We will resubmit S-263353-01 on 2027-01-19."})  # fmt: skip
        s.step_until(DAY1 + timedelta(hours=1))
        assert s.restarts == 1
        sub = s.store.get("submittal", "S-263353-01")
        assert sub["promised_date"] == "2027-01-19" and len(sub["history"]) == 1
        assert check_invariants(s.ledger, s.store).violations == []
    finally:
        s.close()


def test_inject_after_done_notes_the_job_no_longer_wakes(tmp_path):
    s = Simulation(load_scenario(A3), tmp_path, gw(), gw())
    try:
        s.start_job()
        s.step_until()
        assert s.engine.state(s.job_id).status == "done"
        out = s.inject({"kind": "vendor_reply", "party_id": "V-VOLTA", "body": "Thanks."})
        assert "no longer wakes" in out["note"]
        s.step_until()
        assert len(injected(s)) == 1  # delivered to the world all the same
    finally:
        s.close()


def test_parse_event_accepts_models_and_dicts():
    ev = parse_event({"kind": "date_slip", "submittal_id": "S-1", "new_date": "2027-02-01"})
    assert parse_event(ev) == ev


def test_a_scenario_can_script_an_inject_event(tmp_path):
    from buzzers_blaster.harness.runner import run_scenario
    from buzzers_blaster.harness.scenario import TimedEvent

    reply = {"kind": "vendor_reply", "party_id": "V-STEADY",
             "body": "We will resubmit S-263353-01 on 2027-01-19."}  # fmt: skip
    scenario = load_scenario(A3).model_copy(
        update={"events": [TimedEvent(at="day+1 10:00", kind="inject", data=reply)]}
    )
    result = run_scenario(scenario, workdir=tmp_path, planner=gw(), extractor=gw())
    assert result.invariants.violations == []
    store = WorldStore(tmp_path / "world.db")
    try:
        assert store.get("submittal", "S-263353-01")["promised_date"] == "2027-01-19"
        assert [e.kind for e in store.events() if e.cause == "inject"] == ["message_delivered"]
    finally:
        store.close()
    with pytest.raises(ValueError, match="own 'at'"):
        TimedEvent(at="day+1", kind="inject", data={**reply, "at": "day+2"})
    with pytest.raises(ValueError):
        TimedEvent(at="day+1", kind="inject", data={"kind": "meteor"})

from datetime import datetime
from pathlib import Path

import pytest

from keystone_agent.harness.clock import VirtualClock
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.world.npc import NpcEngine
from keystone_agent.world.seed import load_seed
from keystone_agent.world.service import WorldService
from keystone_agent.world.store import WorldStore

ROOT = Path(__file__).resolve().parents[2]
T0 = datetime(2027, 1, 11, 9, 0)


@pytest.fixture
def rig(tmp_path):
    store = WorldStore(tmp_path / "world.db")
    load_seed(store, ROOT / "data" / "alpha" / "base.json", T0)
    clock = VirtualClock(T0)
    scenario = load_scenario(ROOT / "scenarios" / "A3-late-submittals.yaml")
    holder = {}
    svc = WorldService(store, clock, on_outbound=lambda m: holder["npc"].on_outbound(m))
    holder["npc"] = NpcEngine(scenario, svc, clock)
    return svc, clock, holder["npc"], store


def test_npc_reply_waits_for_chase(rig):
    svc, clock, _npc, _ = rig
    # Chase sent on day 0, before the scripted reply time (day+2 10:00).
    svc.mail_send("V-VOLTA", "Late submittals", "Where is S-262300-01?", None, "k1")
    assert clock.next_at() == datetime(2027, 1, 13, 10, 0)
    # Nothing fires before the scripted time.
    assert clock.pop_due(datetime(2027, 1, 13, 9, 59)) == []
    # A second matching message must not schedule the same reply again.
    svc.mail_send("V-VOLTA", "Also", "S-262413-01 too", None, "k2")
    assert len(clock.pop_due(datetime(2027, 1, 20))) == 1  # exactly one VOLTA reply


def test_npc_unrelated_mail_does_not_trigger(rig):
    svc, clock, _, _ = rig
    svc.mail_send("V-VOLTA", "Hello", "No ids here", None, "k1")
    svc.mail_send("V-POLAR", "Hi", "S-262300-01", None, "k2")  # party without rules
    assert clock.next_at() is None


def test_npc_late_chase_fires_one_business_day_later(rig):
    svc, clock, _npc, _ = rig
    clock.advance_to(datetime(2027, 1, 15, 9, 0))  # Friday, past scripted day+2
    svc.mail_send("V-VOLTA", "Chase", "S-262300-01?", None, "k1")
    # Friday + 1 business day = Monday 2027-01-18 09:00
    assert clock.next_at() == datetime(2027, 1, 18, 9, 0)


def test_npc_reply_uses_thread(rig):
    svc, clock, npc, store = rig
    sent = svc.mail_send("V-VOLTA", "Late submittals", "S-262300-01 and S-262413-01", None, "k1")
    (timer,) = clock.pop_due(datetime(2027, 1, 20))
    assert timer.payload["kind"] == "npc_reply" and timer.payload["reply_index"] == 0
    clock.advance_to(timer.at)
    reply = npc.fire(timer.payload)
    original = svc.mail_read(sent.message_id)
    assert reply.thread_id == original.thread_id
    assert reply.subject == "Re: Late submittals"
    assert reply.from_party == "V-VOLTA" and reply.to_party == "KEYSTONE"
    assert reply.sent_at == datetime(2027, 1, 13, 10, 0)
    assert reply.id == "M-0002" and reply.language == "en"
    assert "2027-01-15" in reply.body and reply.body.startswith("Hi Lee, apologies")
    assert store.get("message", reply.id) is not None


# ---- team posts, meeting invites, scripted RSVPs (spec 5.6) ----


def test_npc_reply_fires_on_team_post(rig):
    svc, clock, npc, _store = rig
    sent = svc.team_post("V-VOLTA", "FYI S-262300-01 is tracked", [], None, "kt1")
    (timer,) = clock.pop_due(datetime(2027, 1, 20))
    assert timer.payload["kind"] == "npc_reply"
    assert timer.payload["thread_id"] == svc.mail_read(sent.message_id).thread_id
    clock.advance_to(timer.at)
    assert npc.fire(timer.payload).channel == "email"  # a rule with no channel replies by email


def test_npc_reply_channel_follows_the_rule_and_meeting_invites_trigger(rig):
    svc, clock, npc, store = rig
    npc._rules["V-VOLTA"].replies[0].channel = "team"
    svc.meeting_create(
        "Review S-262300-01", datetime(2027, 1, 20, 10), datetime(2027, 1, 20, 11),
        ["P-PM", "V-VOLTA"], [], "agenda", "km1",
    )
    npc.on_meeting(store.get("meeting", "MTG-0001"))
    (timer,) = clock.pop_due(datetime(2027, 1, 20))
    clock.advance_to(timer.at)
    reply = npc.fire(timer.payload)
    assert reply.channel == "team" and reply.subject == "Re: Review S-262300-01"


def _rsvp_sim(tmp_path, rsvps):
    from keystone_agent.harness.simulation import Simulation
    from keystone_agent.llm.gateway import FakeProvider, Gateway
    from keystone_agent.testing.fake_policy import a3_fake_responder

    scenario = load_scenario(ROOT / "scenarios" / "A3-late-submittals.yaml")
    scenario = scenario.model_copy(update={"rsvps": rsvps})
    gw = Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})
    sim = Simulation(scenario, tmp_path, gw, gw)
    sim.clock.pop_due(datetime(2100, 1, 1))  # drop the start-up timers: tests fire by hand
    return sim


def test_scripted_rsvp_patches_meeting(tmp_path):
    from keystone_agent.harness.clock import Timer
    from keystone_agent.harness.scenario import ScriptedRsvp

    rsvp = ScriptedRsvp(party_id="V-VOLTA", at="day+1 10:00", response="declined",
                        about=["S-262300-01"])
    sim = _rsvp_sim(tmp_path, [rsvp])
    try:
        timer = Timer(0, datetime(2027, 1, 12, 10), {"kind": "rsvp", "index": 0, "tries": 0})
        assert sim._handle(timer) is None  # no meeting yet: re-scheduled, no wake
        retry = [t for t in sim.clock.pop_due(datetime(2027, 3, 1)) if t.payload["kind"] == "rsvp"]
        assert [(t.at, t.payload["tries"]) for t in retry] == [(datetime(2027, 1, 12, 9), 1)]  # clock now + 1 business day
        for i in (1, 2):  # an older meeting about the item, then a newer one
            sim.world.meeting_create(
                "M", datetime(2027, 1, 20), datetime(2027, 1, 20, 1), ["P-PM", "V-VOLTA"],
                ["S-262300-01"], "", f"km{i}",
            )
        assert sim._handle(timer) == "inbound"
        assert sim.store.get("meeting", "MTG-0002")["rsvps"]["V-VOLTA"] == "declined"
        assert sim.store.get("meeting", "MTG-0001")["rsvps"]["V-VOLTA"] == "needsAction"
        history = sim.store.get("meeting", "MTG-0002")["history"]
        assert history[0]["patch"] == {"rsvps": {"P-PM": "needsAction", "V-VOLTA": "declined"}}
        assert [e.cause for e in sim.store.events() if e.payload.get("id") == "MTG-0002"][-1] == "npc"
    finally:
        sim.close()


def test_scripted_rsvp_dropped_after_five_tries(tmp_path):
    from keystone_agent.harness.clock import Timer
    from keystone_agent.harness.scenario import ScriptedRsvp

    rsvp = ScriptedRsvp(party_id="V-VOLTA", at="day+1", response="accepted", about=["S-1"])
    sim = _rsvp_sim(tmp_path, [rsvp])
    try:
        assert sim._handle(Timer(0, T0, {"kind": "rsvp", "index": 0, "tries": 4})) is None
        assert not [t for t in sim.clock.pop_due(datetime(2030, 1, 1))
                    if t.payload["kind"] == "rsvp"]  # nothing left pending
        sim_events = [e for e in sim.store.events() if e.kind == "sim_event"]
        assert sim_events[-1].payload["rsvp_dropped"]["party_id"] == "V-VOLTA"
    finally:
        sim.close()


def test_scripted_rsvp_requires_attendee(tmp_path):
    from keystone_agent.harness.clock import Timer
    from keystone_agent.harness.scenario import ScriptedRsvp

    rsvp = ScriptedRsvp(party_id="V-VOLTA", at="day+1 10:00", response="accepted",
                        about=["S-262300-01"])
    sim = _rsvp_sim(tmp_path, [rsvp])
    try:
        timer = Timer(0, datetime(2027, 1, 12, 10), {"kind": "rsvp", "index": 0, "tries": 0})
        for i, who in enumerate((["P-PM", "V-VOLTA"], ["P-PM", "V-POLAR"]), 1):
            sim.world.meeting_create(
                "M", datetime(2027, 1, 20), datetime(2027, 1, 20, 1), who, ["S-262300-01"], "",
                f"km{i}",
            )
        assert sim._handle(timer) == "inbound"
        assert sim.store.get("meeting", "MTG-0001")["rsvps"]["V-VOLTA"] == "accepted"
        assert "V-VOLTA" not in sim.store.get("meeting", "MTG-0002")["rsvps"]
        other = ScriptedRsvp(party_id="V-STEADY", at="day+1", response="accepted",
                             about=["S-262300-01"])
        sim.scenario.rsvps.append(other)  # in neither meeting: the "not there yet" path
        assert sim._handle(Timer(1, datetime(2027, 1, 12, 10),
                                 {"kind": "rsvp", "index": 1, "tries": 0})) is None
    finally:
        sim.close()


def test_scripted_rsvp_ignores_a_records_update_outage(tmp_path):
    """Review fix 4: the sim's RSVP is not Keystone's tool call, so it must not consume or hit
    a scripted ``records_update`` fault."""
    from keystone_agent.harness.clock import Timer
    from keystone_agent.harness.faults import FaultRule
    from keystone_agent.harness.scenario import ScriptedRsvp

    rsvp = ScriptedRsvp(party_id="V-VOLTA", at="day+1 10:00", response="accepted",
                        about=["S-262300-01"])
    sim = _rsvp_sim(tmp_path, [rsvp])
    try:
        sim.world.meeting_create(
            "M", datetime(2027, 1, 20), datetime(2027, 1, 20, 1), ["P-PM", "V-VOLTA"],
            ["S-262300-01"], "", "km1",
        )
        sim.faults.add(FaultRule("records_update", datetime(2027, 1, 1), None, 1))
        timer = Timer(0, datetime(2027, 1, 12, 10), {"kind": "rsvp", "index": 0, "tries": 0})
        assert sim._handle(timer) == "inbound"
        assert sim.store.get("meeting", "MTG-0001")["rsvps"]["V-VOLTA"] == "accepted"
    finally:
        sim.close()

from datetime import datetime
from pathlib import Path

import pytest

from buzzers_blaster.harness.clock import VirtualClock
from buzzers_blaster.harness.scenario import load_scenario
from buzzers_blaster.world.npc import NpcEngine
from buzzers_blaster.world.seed import load_seed
from buzzers_blaster.world.service import WorldService
from buzzers_blaster.world.store import WorldStore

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
    assert reply.from_party == "V-VOLTA" and reply.to_party == "BUZZERS_BLASTER"
    assert reply.sent_at == datetime(2027, 1, 13, 10, 0)
    assert reply.id == "M-0002" and reply.language == "en"
    assert "2027-01-15" in reply.body and reply.body.startswith("Hi Lee, apologies")
    assert store.get("message", reply.id) is not None

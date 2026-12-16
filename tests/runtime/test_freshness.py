"""Approval freshness guard (ruling R45): an approval is bound to the world it was asked about."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from keystone_agent.harness.clock import VirtualClock
from keystone_agent.harness.faults import SimulatedCrash
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.harness.simulation import Simulation
from keystone_agent.host import Host
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.decisions import Action, EvidenceRef
from keystone_agent.runtime.freshness import action_digest, snapshot, stale_reasons
from keystone_agent.runtime.gate import Gate
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.runtime.outbox import Outbox
from keystone_agent.runtime.state import JobState, fold
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.models import Message
from keystone_agent.world.seed import load_seed
from keystone_agent.world.service import AGENT_ID, WorldService
from keystone_agent.world.store import WorldStore

ROOT = Path(__file__).resolve().parents[2]
A3 = ROOT / "scenarios" / "A3-late-submittals.yaml"
SEED = ROOT / "data" / "alpha" / "base.json"
START = datetime(2027, 1, 11, 9, 0)
JOB = "J1"
VOLTA_SUBS = ("S-262300-01", "S-262413-01")
PROMISE = "We will resubmit S-262300-01 and S-262413-01 on 2027-01-15. Ana (Volta, synthetic)"


# ---- helpers ------------------------------------------------------------------------


def gw() -> Gateway:
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


def sim(workdir: Path, crash_at: str | None = None) -> Simulation:
    return Simulation(load_scenario(A3), workdir, gw(), gw(), crash_at=crash_at, auto_approve=False)


def deliver(store: WorldStore, service: WorldService, party: str, body: str, at: datetime) -> str:
    """An inbound message from ``party`` lands in the world (as an NPC reply would)."""
    mid = service.next_message_id()
    msg = Message(
        id=mid, channel="email", thread_id=f"T-{mid}", from_party=party, to_party=AGENT_ID,
        sent_at=at, subject="Re: submittals", body=body, language="en",
    )
    store.append("message_delivered", {"message": msg.model_dump(mode="json")}, at, cause="npc")
    return mid


def to_party(s: Simulation, party: str) -> list[dict]:
    return [
        m for m in s.store.query("message")
        if m["from_party"] == AGENT_ID and m["to_party"] == party
    ]  # fmt: skip


def approval_for(s: Simulation, party: str) -> str:
    [aid] = [
        i.approval_id
        for i in s.engine.state(s.job_id).intents.values()
        if i.status == "awaiting_approval" and i.action.target.get("party_id") == party
    ]
    return aid


def intent_of(s: Simulation, approval_id: str):
    return next(
        i for i in s.engine.state(s.job_id).intents.values() if i.approval_id == approval_id
    )


def started(tmp_path: Path, crash_at: str | None = None) -> Simulation:
    s = sim(tmp_path, crash_at)
    s.start_job()
    assert s.step_until(until_quiet=True)["stopped"] == "awaiting_human"
    assert len(s.awaiting_approvals()) == 3  # the three first chases, Mon 09:00
    return s


# ---- the demo: Volta replies while its chase awaits approval -------------------------


def test_vendor_reply_while_awaiting_approval_voids_chase(tmp_path):
    s = started(tmp_path)
    try:
        volta = approval_for(s, "V-VOLTA")
        s.clock.advance_to(START + timedelta(minutes=30))
        mid = deliver(s.store, s.world, "V-VOLTA", PROMISE, s.clock.now())

        outcome = s.approve(volta)
        assert outcome is not None and outcome.status == "stale"
        assert outcome.error == "approval_stale"
        assert to_party(s, "V-VOLTA") == []  # no pointless chase
        record = intent_of(s, volta)
        assert record.status == "stale"
        evs = s.ledger.events(s.job_id)
        [failed] = [e for e in evs if e.kind is EventKind.effect_failed]
        assert failed.payload["key"] == record.key
        assert failed.payload["error"] == "approval_stale"
        assert f"new_inbound:V-VOLTA:{mid}" in failed.payload["stale"]
        closes = [
            e.payload for e in evs
            if e.kind is EventKind.engine_note and e.payload.get("key") == record.key
        ]  # fmt: skip
        assert closes == [{"key": record.key, "outcome": "approval_stale"}]
        assert not any(e.kind is EventKind.escalation for e in evs)  # nothing escalated

        # the other two chases are untouched by Volta's reply
        for party in ("V-DYNAGEN", "V-STEADY"):
            done = s.approve(approval_for(s, party))
            assert done is not None and done.status == "executed"

        # the next wake re-plans: it observes the reply, applies the promised date, and
        # the new decision proposes no chase to Volta
        decisions_before = sum(e.kind is EventKind.decision for e in evs)
        s.step_until(START + timedelta(minutes=31))
        evs = s.ledger.events(s.job_id)
        assert [e.payload["reason"] for e in evs if e.kind is EventKind.wake][-1] == "approval"
        assert any(
            e.kind is EventKind.observation and e.payload["message_id"] == mid for e in evs
        )
        assert sum(e.kind is EventKind.decision for e in evs) > decisions_before
        for sid in VOLTA_SUBS:
            sub = s.store.get("submittal", sid)
            assert sub["status"] == "resubmit_promised"
            assert sub["promised_date"] == "2027-01-15"
        state = s.engine.state(s.job_id)
        assert not any(
            i.action.target.get("party_id") == "V-VOLTA" and i.status != "stale"
            for i in state.intents.values()
        )
        # a stale intent is settled: never a reason to retry
        assert s.engine.next_wake_at(s.job_id) != s.clock.now() + timedelta(hours=1)
        s.step_until()
        assert to_party(s, "V-VOLTA") == []
        assert s.engine.state(s.job_id).intents[record.key].status == "stale"
    finally:
        s.close()


def test_unchanged_world_executes_normally(tmp_path):
    s = started(tmp_path)
    try:
        for aid in s.awaiting_approvals():
            digest = intent_of(s, aid).digest
            assert digest == action_digest(intent_of(s, aid).action)
            outcome = s.approve(aid, digest=digest)
            assert outcome is not None and outcome.status == "executed"
        assert len(to_party(s, "V-VOLTA")) == 1
        assert not any(
            e.kind is EventKind.effect_failed for e in s.ledger.events(s.job_id)
        )
    finally:
        s.close()


def test_unrelated_record_change_does_not_void(tmp_path):
    s = started(tmp_path)
    try:
        volta = approval_for(s, "V-VOLTA")
        # another submittal's engine fields change, and Volta's own submittals get notes
        s.store.append(
            "entity_patch",
            {"entity": "submittal", "id": "S-236426-01", "patch": {"status": "submitted"}},
            s.clock.now(),
            cause="scenario",
        )
        for sid in VOLTA_SUBS:
            s.store.append(
                "entity_patch",
                {"entity": "submittal", "id": sid, "patch": {"notes": "chased by phone"}},
                s.clock.now(),
                cause="scenario",
            )
        # a message from another party does not matter either
        deliver(s.store, s.world, "V-POLAR", "Unrelated note (synthetic)", s.clock.now())
        outcome = s.approve(volta)
        assert outcome is not None and outcome.status == "executed"
        assert len(to_party(s, "V-VOLTA")) == 1
    finally:
        s.close()


def test_engine_apply_on_named_record_voids(tmp_path):
    """A status/date change on a record the chase names (an engine apply) matters."""
    s = started(tmp_path)
    try:
        volta = approval_for(s, "V-VOLTA")
        s.store.append(
            "entity_patch",
            {"entity": "submittal", "id": VOLTA_SUBS[0], "patch": {"status": "submitted"}},
            s.clock.now(),
            cause="scenario",
        )
        outcome = s.approve(volta)
        assert outcome is not None and outcome.status == "stale"
        [failed] = [e for e in s.ledger.events(s.job_id) if e.kind is EventKind.effect_failed]
        assert f"record_changed:{VOLTA_SUBS[0]}" in failed.payload["stale"]
        assert to_party(s, "V-VOLTA") == []
    finally:
        s.close()


def test_reproposal_after_stale_gets_a_new_key_and_is_sent_once_approved(tmp_path):
    """A reply that changes nothing (no date) still voids the chase; the re-plan proposes the
    chase again under a fresh key, which a human can approve and which is sent once."""
    s = started(tmp_path)
    try:
        volta = approval_for(s, "V-VOLTA")
        old_key = intent_of(s, volta).key
        deliver(s.store, s.world, "V-VOLTA", "Thanks, looking into it. (synthetic)", s.clock.now())
        assert s.approve(volta).status == "stale"
        for party in ("V-DYNAGEN", "V-STEADY"):
            s.approve(approval_for(s, party))
        s.step_until(START + timedelta(minutes=1))
        fresh = approval_for(s, "V-VOLTA")
        record = intent_of(s, fresh)
        assert record.key != old_key and record.action.step_id.endswith("~r1")
        assert s.engine.state(s.job_id).intents[old_key].status == "stale"
        assert s.approve(fresh).status == "executed"
        assert len(to_party(s, "V-VOLTA")) == 1
        s.step_until(START + timedelta(minutes=2))  # re-proposing again collapses onto ~r1
        assert len(to_party(s, "V-VOLTA")) == 1
        assert sum(
            e.kind is EventKind.intent and e.payload["action"]["target"].get("party_id")
            == "V-VOLTA"
            for e in s.ledger.events(s.job_id)
        ) == 2
    finally:
        s.close()


# ---- crash safety --------------------------------------------------------------------


def test_crash_between_approval_and_execute_still_sends_once(tmp_path):
    s = started(tmp_path)
    try:
        volta = approval_for(s, "V-VOLTA")
        # the grant reaches the ledger, then the process dies before executing it
        s.ledger.append(
            s.job_id, EventKind.approval_granted, {"approval_id": volta, "by": "human"},
            s.clock.now(),
        )
        s.restart()  # the restart's wake finishes the approved intent
        assert len(to_party(s, "V-VOLTA")) == 1
        assert intent_of(s, volta).status == "confirmed"
        s.restart()
        assert len(to_party(s, "V-VOLTA")) == 1
    finally:
        s.close()


def test_crash_between_approval_and_execute_with_reply_voids_on_restart(tmp_path):
    s = started(tmp_path)
    try:
        volta = approval_for(s, "V-VOLTA")
        s.ledger.append(
            s.job_id, EventKind.approval_granted, {"approval_id": volta, "by": "human"},
            s.clock.now(),
        )
        deliver(s.store, s.world, "V-VOLTA", PROMISE, s.clock.now())
        s.restart()
        assert to_party(s, "V-VOLTA") == []
        assert intent_of(s, volta).status == "stale"
        key = intent_of(s, volta).key
        notes = [
            e for e in s.ledger.events(s.job_id)
            if e.kind is EventKind.engine_note and e.payload.get("key") == key
        ]  # fmt: skip
        assert [n.payload["outcome"] for n in notes] == ["approval_stale"]
    finally:
        s.close()


def test_crash_between_stale_check_and_close_out(tmp_path):
    s = started(tmp_path, crash_at="after_stale:send_email")
    try:
        volta = approval_for(s, "V-VOLTA")
        key = intent_of(s, volta).key
        deliver(s.store, s.world, "V-VOLTA", PROMISE, s.clock.now())
        assert s.approve(volta) is None  # crashed and restarted
        assert s.restarts == 1
        assert to_party(s, "V-VOLTA") == []
        evs = s.ledger.events(s.job_id)
        assert sum(e.kind is EventKind.effect_failed for e in evs) == 1
        closes = [
            e for e in evs if e.kind is EventKind.engine_note and e.payload.get("key") == key
        ]
        assert [c.payload["outcome"] for c in closes] == ["approval_stale"]
        s.step_until()
        assert to_party(s, "V-VOLTA") == []
    finally:
        s.close()


def _outbox(tmp_path: Path, hook=None):
    store = WorldStore(tmp_path / "world.db")
    world = WorldService(store, VirtualClock(START))
    ledger = Ledger(tmp_path / "ledger.db")
    return (Outbox(ledger, world, hook) if hook else Outbox(ledger, world)), ledger, world, store


def _chase() -> Action:
    return Action(
        type="send_email", step_id="chase-volta", target={"party_id": "V-VOLTA"},
        args={"subject": "S-262300-01 status", "body": "Please confirm.", "about": ["S-262300-01"]},
        evidence=[EvidenceRef(kind="record", id="S-262300-01")], confidence=0.9, rationale="r",
    )


def test_crash_after_send_before_confirm_is_confirmed_not_stale(tmp_path):
    """The email went out, then the process died and the vendor replied: the world has the
    key, so the action was sent; it is confirmed, never voided, and never sent again."""
    store = WorldStore(tmp_path / "world.db")
    load_seed(store, SEED, START)
    store.close()

    def crash(point: str) -> None:
        if point == "after_execute:send_email":
            raise SimulatedCrash(point)

    ob, ledger, world, store = _outbox(tmp_path, crash)
    a = _chase()
    out = ob.submit(JOB, a, Gate().check(a, JobState(job_id=JOB), world), START)
    ledger.append(JOB, EventKind.approval_granted, {"approval_id": out.approval_id, "by": "pm"}, START)
    with pytest.raises(SimulatedCrash):
        ob.execute_approved(JOB, out.key, START)
    deliver(store, world, "V-VOLTA", PROMISE, START + timedelta(hours=1))
    ledger.close()
    store.close()

    # without reconcile: resuming the approved intent finds the effect and confirms it
    ob2, ledger2, _world2, store2 = _outbox(tmp_path)
    try:
        assert ob2.execute_approved(JOB, out.key, START).status == "executed"
        assert fold(ledger2.events(JOB)).intents[out.key].status == "confirmed"
        assert not any(e.kind is EventKind.effect_failed for e in ledger2.events(JOB))
        assert len([m for m in store2.query("message") if m["from_party"] == AGENT_ID]) == 1
    finally:
        ledger2.close()
        store2.close()


def test_crash_after_send_reconcile_confirms_not_stale(tmp_path):
    store = WorldStore(tmp_path / "world.db")
    load_seed(store, SEED, START)
    store.close()

    def crash(point: str) -> None:
        if point == "after_execute:send_email":
            raise SimulatedCrash(point)

    ob, ledger, world, store = _outbox(tmp_path, crash)
    a = _chase()
    out = ob.submit(JOB, a, Gate().check(a, JobState(job_id=JOB), world), START)
    ledger.append(JOB, EventKind.approval_granted, {"approval_id": out.approval_id, "by": "pm"}, START)
    with pytest.raises(SimulatedCrash):
        ob.execute_approved(JOB, out.key, START)
    deliver(store, world, "V-VOLTA", PROMISE, START + timedelta(hours=1))
    ledger.close()
    store.close()

    ob2, ledger2, world2, store2 = _outbox(tmp_path)
    try:
        assert ob2.reconcile(JOB, START) == [out.key]
        assert fold(ledger2.events(JOB)).intents[out.key].status == "confirmed"
        assert ob2.submit(JOB, a, Gate().check(a, JobState(job_id=JOB), world2), START).status == (
            "duplicate"
        )
        assert len([m for m in store2.query("message") if m["from_party"] == AGENT_ID]) == 1
    finally:
        ledger2.close()
        store2.close()


def test_stale_key_resubmitted_is_passive(tmp_path):
    store = WorldStore(tmp_path / "world.db")
    load_seed(store, SEED, START)
    store.close()
    ob, ledger, world, store = _outbox(tmp_path)
    try:
        a = _chase()
        out = ob.submit(JOB, a, Gate().check(a, JobState(job_id=JOB), world), START)
        assert ledger.events(JOB)[-1].payload["fresh"]["digest"] == action_digest(a)
        deliver(store, world, "V-VOLTA", PROMISE, START)
        ledger.append(
            JOB, EventKind.approval_granted, {"approval_id": out.approval_id, "by": "pm"}, START
        )
        assert ob.execute_approved(JOB, out.key, START).status == "stale"
        n = len(ledger.events(JOB))
        assert ob.submit(JOB, a, Gate().check(a, fold(ledger.events(JOB)), world), START).status == (
            "stale"
        )
        assert ob.execute_approved(JOB, out.key, START).status == "stale"
        assert ob.reconcile(JOB, START) == []
        assert len(ledger.events(JOB)) == n
        assert [m for m in store.query("message") if m["from_party"] == AGENT_ID] == []
    finally:
        ledger.close()
        store.close()


# ---- the rule, unit level ---------------------------------------------------------------


def test_stale_reasons_rule(tmp_path):
    store = WorldStore(tmp_path / "world.db")
    try:
        load_seed(store, SEED, START)
        world = WorldService(store, VirtualClock(START))
        a = _chase()
        fresh = snapshot(a, store)
        assert set(fresh["versions"]) == {"record:S-262300-01", "inbound:V-VOLTA"}
        assert stale_reasons(fresh, a, store) == []
        store.append(
            "entity_patch",
            {"entity": "submittal", "id": "S-262300-01", "patch": {"notes": "n"}},
            START,
        )
        assert stale_reasons(fresh, a, store) == []  # notes never matter
        store.append(
            "entity_patch",
            {"entity": "submittal", "id": "S-262300-01", "patch": {"promised_date": "2027-01-15"}},
            START,
        )
        assert stale_reasons(fresh, a, store) == ["record_changed:S-262300-01"]
        altered = a.model_copy(update={"args": {**a.args, "body": "changed"}})
        assert "digest_mismatch" in stale_reasons(fresh, altered, store)
        # the engine's fraud call-back is exempt: it answers the vendor's own email
        callback = a.model_copy(update={"step_id": "callback-V-VOLTA"})
        cb_fresh = snapshot(callback, store)
        deliver(store, world, "V-VOLTA", "more mail (synthetic)", START)
        assert stale_reasons(cb_fresh, callback, store) == []
    finally:
        store.close()


def test_list_approvals_shows_digest_and_approve_refuses_mismatch(tmp_path):
    s = started(tmp_path)
    try:
        host = Host.__new__(Host)
        host._sim, host.mode = s, "live"  # only the approval views are exercised
        views = host.approvals()
        assert len(views) == 3 and all(len(v["digest"]) == 64 for v in views)
        aid = views[0]["approval_id"]
        with pytest.raises(ValueError, match="digest mismatch"):
            host.approve(aid, digest="0" * 64)
        assert intent_of(s, aid).status == "awaiting_approval"  # nothing granted
        assert host.approve(aid, digest=views[0]["digest"])["status"] == "executed"
    finally:
        s.close()


# ---- review fixes (R45 review) ------------------------------------------------------------


def _torn_send(tmp_path: Path):
    """The world appended the chase's ``message_delivered`` (with its key) and the process
    died before ``effect_recorded``; then the vendor replied. Returns the reopened outbox."""
    store = WorldStore(tmp_path / "world.db")
    load_seed(store, SEED, START)
    store.close()
    ob, ledger, world, store = _outbox(tmp_path)
    a = _chase()
    out = ob.submit(JOB, a, Gate().check(a, JobState(job_id=JOB), world), START)
    ledger.append(JOB, EventKind.approval_granted, {"approval_id": out.approval_id, "by": "pm"}, START)
    sent = Message(
        id=world.next_message_id(), channel="email", thread_id="T-X", from_party=AGENT_ID,
        to_party="V-VOLTA", sent_at=START, subject=a.args["subject"], body=a.args["body"],
        idempotency_key=out.key, about=["S-262300-01"],
    )
    store.append("message_delivered", {"message": sent.model_dump(mode="json")}, START)
    assert store.effect(out.key) is None  # torn: the effect record never landed
    deliver(store, world, "V-VOLTA", PROMISE, START + timedelta(hours=1))
    ledger.close()
    store.close()
    ob2, ledger2, world2, store2 = _outbox(tmp_path)
    return ob2, ledger2, world2, store2, out.key


def test_half_sent_mail_then_reply_is_confirmed_not_voided(tmp_path):
    ob, ledger, _world, store, key = _torn_send(tmp_path)
    try:
        assert ob.execute_approved(JOB, key, START).status == "executed"
        assert fold(ledger.events(JOB)).intents[key].status == "confirmed"
        assert not any(e.kind is EventKind.effect_failed for e in ledger.events(JOB))
        assert len([m for m in store.query("message") if m["from_party"] == AGENT_ID]) == 1
    finally:
        ledger.close()
        store.close()


def test_half_sent_mail_reconcile_confirms(tmp_path):
    ob, ledger, _world, store, key = _torn_send(tmp_path)
    try:
        assert ob.reconcile(JOB, START) == [key]
        assert fold(ledger.events(JOB)).intents[key].status == "confirmed"
        assert len([m for m in store.query("message") if m["from_party"] == AGENT_ID]) == 1
    finally:
        ledger.close()
        store.close()


def test_digest_mismatch_refusal_leaves_a_ledger_trace(tmp_path):
    s = started(tmp_path)
    try:
        aid = s.awaiting_approvals()[0]
        with pytest.raises(ValueError, match="digest mismatch"):
            s.engine.approve(aid, digest="0" * 64)
        notes = [
            e.payload for e in s.ledger.events(s.job_id)
            if e.kind is EventKind.engine_note and "approval_refused" in e.payload
        ]  # fmt: skip
        assert notes == [{"approval_refused": {"approval_id": aid, "reason": "digest_mismatch"}}]
        assert intent_of(s, aid).status == "awaiting_approval"
    finally:
        s.close()


def test_latest_inbound_orders_by_time_not_text(tmp_path):
    from keystone_agent.runtime.freshness import _latest_inbound

    store = WorldStore(tmp_path / "world.db")
    try:
        for mid, at in (("M-A", "2027-01-11T10:00:00+02:00"), ("M-B", "2027-01-11T09:00:00+00:00")):
            store.append(
                "message_delivered",
                {"message": {"id": mid, "channel": "email", "thread_id": "T", "from_party": "V",
                             "to_party": AGENT_ID, "sent_at": at, "subject": "s", "body": "b"}},
                START,
            )  # fmt: skip
        # 10:00+02:00 is 08:00Z, before 09:00Z: M-B is the latest, though "10" > "09" as text
        assert _latest_inbound(store, "V") == "M-B"
    finally:
        store.close()


def test_replayed_post_reply_decision_rekeys_its_reproposal(tmp_path, monkeypatch):
    """A crash between the post-reply decision and its ``~r1`` intent: the replay of that
    decision on restart re-keys the re-proposal (the stale intent predates the decision)."""
    from keystone_agent.runtime.engine import Engine

    s = started(tmp_path)
    try:
        volta = approval_for(s, "V-VOLTA")
        old_key = intent_of(s, volta).key
        deliver(s.store, s.world, "V-VOLTA", "Thanks, looking into it. (synthetic)", s.clock.now())
        assert s.approve(volta).status == "stale"
        for party in ("V-DYNAGEN", "V-STEADY"):
            s.approve(approval_for(s, party))

        real = Engine._submit_proposed
        crashed = []

        def crash_once(self, ctx, action, **kw):
            if not crashed and action.target.get("party_id") == "V-VOLTA":
                crashed.append(action.step_id)
                raise SimulatedCrash("before ~r1 intent")
            return real(self, ctx, action, **kw)

        monkeypatch.setattr(Engine, "_submit_proposed", crash_once)
        s.step_until(START + timedelta(minutes=1))
        assert crashed and s.restarts == 1
        evs = s.ledger.events(s.job_id)
        [intent] = [
            e for e in evs
            if e.kind is EventKind.intent and e.payload["action"]["step_id"].endswith("~r1")
        ]  # fmt: skip
        decisions = [e.seq for e in evs if e.kind is EventKind.decision]
        restart_wake = max(e.seq for e in evs if e.kind is EventKind.wake and e.seq < intent.seq)
        # created by the replay, before the restart wake's own new decision (if any)
        assert not any(restart_wake < d < intent.seq for d in decisions)
        assert intent.payload["key"] != old_key
    finally:
        s.close()


def test_replayed_pre_reply_decision_is_not_rekeyed(tmp_path, monkeypatch):
    """A decision made while the chase still awaited approval (before the reply) re-proposed
    it under the same key; the chase went stale only after that decision. Replaying that
    decision must not resurrect the chase under ``~r1``."""
    from keystone_agent.runtime.engine import Engine, _Wake

    s = started(tmp_path)
    try:
        volta = approval_for(s, "V-VOLTA")
        key = intent_of(s, volta).key
        first = next(e for e in s.ledger.events(s.job_id) if e.kind is EventKind.decision)
        # a second decision, still before any reply, re-proposes the same actions (same keys)
        s.ledger.append(s.job_id, EventKind.wake, {"reason": "timer"}, s.clock.now())
        s.ledger.append(s.job_id, EventKind.decision, first.payload, s.clock.now())
        evs = s.ledger.events(s.job_id)
        latest = [e for e in evs if e.kind is EventKind.decision][-1]
        intent_seq = next(e.seq for e in evs if e.kind is EventKind.intent and e.payload["key"] == key)
        assert intent_seq < latest.seq
        assert any(
            a["target"].get("party_id") == "V-VOLTA"
            for a in latest.payload["decision"]["actions"]
        )
        deliver(s.store, s.world, "V-VOLTA", PROMISE, s.clock.now())
        assert s.approve(volta).status == "stale"
        # pretend that decision's wake died, so it is replayed
        monkeypatch.setattr(Engine, "_last_finished_wake_end", staticmethod(lambda events: 0))
        ctx = _Wake(job_id=s.job_id, now=s.clock.now(), seen_messages=set(), raised=set())
        s.engine._resubmit_latest_decision(ctx)
        assert not any(
            i.action.step_id.endswith("~r1") for i in s.engine.state(s.job_id).intents.values()
        )
    finally:
        s.close()


def test_a_spec_or_package_change_voids_an_order_approval(tmp_path):
    """Audit: approvals went stale only for submittal, party and equipment records."""
    store = WorldStore(tmp_path / "w.db")
    load_seed(store, ROOT / "data" / "alpha" / "procure.json", START)
    pkg = store.query("package")[0]
    spec = store.get("spec", pkg["spec_id"])
    order = Action(
        type="send_email", step_id="order-x", target={"party_id": "V-VOLTA"},
        args={"subject": "PO", "body": "b", "about": [pkg["id"]]},
        evidence=[EvidenceRef(kind="record", id=spec["id"]), EvidenceRef(kind="record", id=pkg["id"])],
        confidence=1, rationale="r",
    )
    fresh = snapshot(order, store)
    assert stale_reasons(fresh, order, store) == []
    store.append("entity_patch", {"entity": "spec", "id": spec["id"], "patch": {"budget": 1}}, START)
    assert f"record_changed:{spec['id']}" in stale_reasons(fresh, order, store)
    store.close()

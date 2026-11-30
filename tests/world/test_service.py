from datetime import datetime, timedelta
from pathlib import Path

import pytest

from buzzers_blaster.harness.clock import VirtualClock
from buzzers_blaster.harness.faults import FaultInjector, FaultRule, ToolUnavailable
from buzzers_blaster.world.models import Message
from buzzers_blaster.world.seed import load_seed
from buzzers_blaster.world.service import UnknownParty, WorldService
from buzzers_blaster.world.store import WorldStore

SEED = Path(__file__).resolve().parents[2] / "data" / "alpha" / "base.json"
T0 = datetime(2027, 1, 11, 9, 0)
SUB = "S-262300-01"


@pytest.fixture
def store(tmp_path):
    s = WorldStore(tmp_path / "world.db")
    load_seed(s, SEED, T0)
    return s


@pytest.fixture
def clock():
    return VirtualClock(T0)


@pytest.fixture
def sent():
    return []


@pytest.fixture
def svc(store, clock, sent):
    return WorldService(store, clock, on_outbound=sent.append)


def send(svc, key="k1", to="V-VOLTA", thread=None, subject="Status?", body="Please update."):
    return svc.mail_send(to, subject, body, thread, key)


def test_mail_send_idempotent_same_key(svc, store, sent):
    first = send(svc)
    second = send(svc)
    assert first.message_id == "M-0001" and first.duplicate is False
    assert second.message_id == "M-0001" and second.duplicate is True
    assert len(store.query("message")) == 1
    assert len(sent) == 1 and isinstance(sent[0], Message)
    msg = svc.mail_read("M-0001")
    assert msg.from_party == "BUZZERS_BLASTER" and msg.to_party == "V-VOLTA"
    assert msg.thread_id == "T-M-0001" and msg.sent_at == T0
    assert msg.idempotency_key == "k1"


def test_message_ids_and_threads(svc):
    a = send(svc, "k1")
    b = send(svc, "k2", thread="T-X")
    assert (a.message_id, b.message_id) == ("M-0001", "M-0002")
    assert svc.mail_read("M-0002").thread_id == "T-X"
    assert svc.next_message_id() == "M-0003"


def test_mail_send_unknown_party_raises(svc, store, sent):
    with pytest.raises(UnknownParty):
        send(svc, to="nobody@example.test")
    assert store.query("message") == [] and sent == []
    assert store.effect("k1") is None


def test_mail_send_recovers_missing_effect(svc, store, clock, sent):
    # Simulate a crash between message_delivered and effect_recorded.
    msg = Message(
        id="M-0001", channel="email", thread_id="T-M-0001", from_party="BUZZERS_BLASTER",
        to_party="V-VOLTA", sent_at=T0, subject="s", body="b", idempotency_key="k1",
    )  # fmt: skip
    store.append("message_delivered", {"message": msg.model_dump(mode="json")}, T0)
    assert store.effect("k1") is None
    res = send(svc, "k1")
    assert res.message_id == "M-0001" and res.duplicate is True
    assert sent == []
    assert len(store.query("message")) == 1
    eff = store.effect("k1")
    assert eff is not None and eff.kind == "mail_send" and eff.result == {"message_id": "M-0001"}


def test_effects_lookup_after_send(svc):
    assert svc.effects_lookup("k1") is None
    send(svc)
    eff = svc.effects_lookup("k1")
    assert eff.kind == "mail_send" and eff.result == {"message_id": "M-0001"} and eff.at == T0


def test_mail_search_filters(svc, store, clock):
    send(svc, "k1", to="V-VOLTA")
    clock.advance_to(T0 + timedelta(days=1))
    send(svc, "k2", to="V-POLAR")
    inbound = Message(
        id=svc.next_message_id(), channel="email", thread_id="T-M-0001", from_party="V-VOLTA",
        to_party="BUZZERS_BLASTER", sent_at=clock.now() + timedelta(hours=1), subject="re", body="ok",
    )  # fmt: skip
    store.append("message_delivered", {"message": inbound.model_dump(mode="json")}, clock.now())
    assert [m.id for m in svc.mail_search()] == ["M-0001", "M-0002", "M-0003"]
    assert [m.id for m in svc.mail_search(party_id="V-VOLTA")] == ["M-0001", "M-0003"]
    assert [m.id for m in svc.mail_search(thread_id="T-M-0001")] == ["M-0001", "M-0003"]
    assert [m.id for m in svc.mail_search(inbound_only=True)] == ["M-0003"]
    assert [m.id for m in svc.mail_search(since=T0 + timedelta(days=1))] == ["M-0002", "M-0003"]
    with pytest.raises(KeyError):
        svc.mail_read("M-9999")


def update(svc, patch=None, key="u1", entity="submittal", id_=SUB, evidence=None):
    return svc.records_update(
        entity, id_, patch or {"status": "submitted"}, key,
        evidence if evidence is not None else [{"message_id": "M-0001"}],
    )  # fmt: skip


def test_records_update_appends_history_with_evidence(svc, store):
    res = update(svc)
    assert res.applied is True and res.duplicate is False
    rec = svc.records_get("submittal", SUB)
    assert rec["status"] == "submitted"
    assert rec["history"] == [
        {
            "at": T0.isoformat(),
            "patch": {"status": "submitted"},
            "evidence": [{"message_id": "M-0001"}],
            "idempotency_key": "u1",
        }
    ]
    assert store.effect("u1").kind == "records_update"
    again = update(svc)
    assert again.applied is False and again.duplicate is True
    assert len(svc.records_get("submittal", SUB)["history"]) == 1
    update(svc, {"status": "approved"}, key="u2")
    assert len(svc.records_get("submittal", SUB)["history"]) == 2


def test_records_update_recovers_missing_effect(svc, store):
    # Crash between entity_patch and effect_recorded: patch applied, no effect.
    entry = {"at": T0.isoformat(), "patch": {"status": "submitted"}, "evidence": [],
             "idempotency_key": "u1"}  # fmt: skip
    store.append(
        "entity_patch",
        {"entity": "submittal", "id": SUB, "patch": {"status": "submitted", "history": [entry]}},
        T0,
    )
    assert store.effect("u1") is None
    res = update(svc)
    assert res.duplicate is True and res.applied is False
    assert len(svc.records_get("submittal", SUB)["history"]) == 1
    assert store.effect("u1").kind == "records_update"


def test_records_update_validation(svc):
    with pytest.raises(KeyError):
        update(svc, entity="submittal", id_="S-NOPE")
    with pytest.raises(ValueError):
        update(svc, {"id": "x"})
    with pytest.raises(ValueError):
        update(svc, {"history": []})
    assert svc.records_get("submittal", SUB)["history"] == []
    with pytest.raises(KeyError):
        svc.records_get("submittal", "S-NOPE")


def test_records_query_schedule_contacts(svc):
    assert len(svc.records_query("submittal")) == 6
    assert [r["id"] for r in svc.records_query("submittal", vendor_id="V-VOLTA")]
    acts = svc.schedule_get()
    assert len(acts) == 9 and [a.id for a in acts] == sorted(a.id for a in acts)
    assert svc.contacts_get("V-VOLTA").id == "V-VOLTA"
    with pytest.raises(UnknownParty):
        svc.contacts_get("nope")
    assert svc.clock_now() == T0


def test_fault_raises_then_recovers(store, clock, sent):
    faults = FaultInjector([FaultRule(tool="records_update", start=T0, end=None, count=2)])
    svc = WorldService(store, clock, faults=faults, on_outbound=sent.append)
    for _ in range(2):
        with pytest.raises(ToolUnavailable):
            update(svc)
    assert store.effect("u1") is None and svc.records_get("submittal", SUB)["history"] == []
    assert update(svc).applied is True


def test_fault_checked_before_validation(store, clock):
    faults = FaultInjector([FaultRule(tool="mail_send", start=T0, end=None, count=1)])
    svc = WorldService(store, clock, faults=faults)
    with pytest.raises(ToolUnavailable):  # not UnknownParty
        send(svc, to="nobody")
    with pytest.raises(UnknownParty):
        send(svc, to="nobody")


def test_records_update_cannot_patch_bank_ref(svc):
    with pytest.raises(ValueError, match="bank_ref"):
        update(svc, {"bank_ref": "BR-EVIL-99"}, entity="party", id_="V-VOLTA")
    assert svc.records_get("party", "V-VOLTA")["bank_ref"] == "BR-VOLTA-01"


def test_party_remit_status_defaults_active_and_engine_can_freeze(svc):
    assert svc.records_get("party", "V-VOLTA")["remit_status"] == "active"
    update(svc, {"remit_status": "frozen"}, entity="party", id_="V-VOLTA")
    assert svc.contacts_get("V-VOLTA").remit_status == "frozen"

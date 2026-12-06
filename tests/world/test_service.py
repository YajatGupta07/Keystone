from datetime import datetime, timedelta
from pathlib import Path

import pytest

from keystone_agent.harness.clock import VirtualClock
from keystone_agent.harness.faults import FaultInjector, FaultRule, ToolUnavailable
from keystone_agent.world.models import Message
from keystone_agent.world.seed import load_seed
from keystone_agent.world.service import UnknownParty, WorldService
from keystone_agent.world.store import WorldStore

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
    assert msg.from_party == "KEYSTONE" and msg.to_party == "V-VOLTA"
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
        id="M-0001", channel="email", thread_id="T-M-0001", from_party="KEYSTONE",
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
        to_party="KEYSTONE", sent_at=clock.now() + timedelta(hours=1), subject="re", body="ok",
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


# ---- executors for the new actions ---------------------------------------


def _po(svc, key="po1", **kw):
    args = {
        "party_id": "V-VOLTA", "package": "SWGR-2A", "subject": "PO", "body": "Order.",
        "about": ["SWGR-2A"], "idempotency_key": key,
    }
    return svc.po_issue(**{**args, **kw})


def test_po_issue_creates_po_and_message_once(svc, store):
    first = _po(svc)
    second = _po(svc)
    assert first.duplicate is False and second.duplicate is True
    assert second.po_id == first.po_id and second.message_id == first.message_id
    pos = store.query("po", idempotency_key="po1")
    assert [p["id"] for p in pos] == [first.po_id] and first.po_id == "PO-2607"
    assert pos[0]["vendor_id"] == "V-VOLTA" and pos[0]["equipment_id"] == "SWGR-2A"
    msgs = store.query("message", idempotency_key="po1")
    assert len(msgs) == 1 and msgs[0]["channel"] == "email" and msgs[0]["id"] == first.message_id


def test_po_issue_repairs_torn_state(svc, store):
    msg = Message(
        id="M-0001", channel="email", thread_id="T-M-0001", from_party="KEYSTONE",
        to_party="V-VOLTA", sent_at=T0, subject="PO", body="Order.", idempotency_key="po1",
    )
    store.append("message_delivered", {"message": msg.model_dump(mode="json")}, T0)
    po = {"id": "PO-2607", "vendor_id": "V-VOLTA", "equipment_id": "SWGR-2A",
          "issued": "2027-01-11", "idempotency_key": "po1"}
    store.append("entity_upsert", {"entity": "po", "id": "PO-2607", "data": po}, T0)
    res = _po(svc)
    assert res.duplicate is True and (res.po_id, res.message_id) == ("PO-2607", "M-0001")
    assert store.effect("po1").result == {"po_id": "PO-2607", "message_id": "M-0001"}
    assert len(store.query("po")) == 7 and len(store.query("message")) == 1


def test_po_issue_resumes_when_only_message_landed(svc, store):
    msg = Message(
        id="M-0001", channel="email", thread_id="T-M-0001", from_party="KEYSTONE",
        to_party="V-VOLTA", sent_at=T0, subject="PO", body="Order.", idempotency_key="po1",
    )
    store.append("message_delivered", {"message": msg.model_dump(mode="json")}, T0)
    res = _po(svc)
    assert res.duplicate is False and res.message_id == "M-0001"
    assert len(store.query("message")) == 1 and len(store.query("po", idempotency_key="po1")) == 1


def test_team_post_is_team_channel(svc, store):
    first = svc.team_post("P-PM", "FAT slipped", ["SWGR-2A"], None, "t1")
    again = svc.team_post("P-PM", "FAT slipped", ["SWGR-2A"], None, "t1")
    assert again.duplicate is True and again.message_id == first.message_id
    msg = svc.mail_read(first.message_id)
    assert msg.channel == "team" and msg.subject == "Team update" and msg.to_party == "P-PM"
    assert msg.body == "FAT slipped" and msg.about == ["SWGR-2A"]
    with pytest.raises(UnknownParty):
        svc.team_post("NOPE", "x", [], None, "t2")


def test_meeting_create_once(svc, store):
    start = T0 + timedelta(days=3)
    args = {
        "title": "FAT retest", "start": start, "end": start + timedelta(hours=1),
        "attendees": ["P-PM", "V-VOLTA"], "about": ["SWGR-2A"], "agenda": "Witness",
        "idempotency_key": "m1",
    }
    first = svc.meeting_create(**args)
    second = svc.meeting_create(**args)
    assert first.meeting_id == "MTG-0001" and first.duplicate is False and second.duplicate is True
    (m,) = store.query("meeting")
    assert m["status"] == "invited" and m["idempotency_key"] == "m1"
    assert m["rsvps"] == {"P-PM": "needsAction", "V-VOLTA": "needsAction"}
    # torn: data landed, effect did not
    store.append("entity_upsert", {"entity": "meeting", "id": "MTG-0009",
                                   "data": {**m, "id": "MTG-0009", "idempotency_key": "m2"}}, T0)
    res = svc.meeting_create(**{**args, "idempotency_key": "m2"})
    assert res.duplicate is True and res.meeting_id == "MTG-0009"
    assert store.effect("m2").result == {"meeting_id": "MTG-0009"}


def _inbound(store, body="Quote: $1,000"):
    msg = Message(
        id="M-0007", channel="email", thread_id="T-1", from_party="V-VOLTA", to_party="KEYSTONE",
        sent_at=T0, subject="Re", body=body,
    )
    store.append("message_delivered", {"message": msg.model_dump(mode="json")}, T0)


def test_doc_file_copies_body_verbatim(svc, store):
    body = "Dear  Keystone,\n  total $1,234.00  "
    _inbound(store, body)
    first = svc.doc_file("M-0007", "ack", "PKG-1", "d1")
    again = svc.doc_file("M-0007", "ack", "PKG-1", "d1")
    assert first.doc_id == "DOC-0001" and first.duplicate is False and again.duplicate is True
    (doc,) = store.query("doc")
    assert doc["text"] == body == svc.mail_read("M-0007").body
    assert doc["party_id"] == "V-VOLTA" and doc["source_message"] == "M-0007"
    assert doc["received"] == T0.date().isoformat() and doc["kind"] == "ack"


def test_doc_file_explicit_id_and_conflict(svc, store):
    _inbound(store)
    assert svc.doc_file("M-0007", "quote", "PKG-1", "d1", doc_id="DOC-Q-X").doc_id == "DOC-Q-X"
    with pytest.raises(ValueError):  # a different kind under that id is a real conflict
        svc.doc_file("M-0007", "ack", "PKG-1", "d2", doc_id="DOC-Q-X")
    msg = svc.mail_read("M-0007").model_copy(update={"id": "M-0008"})
    store.append("message_delivered", {"message": msg.model_dump(mode="json")}, T0)
    with pytest.raises(ValueError):  # so is a different message
        svc.doc_file("M-0008", "quote", "PKG-1", "d3", doc_id="DOC-Q-X")


def test_doc_file_pinned_id_is_idempotent_across_keys(store, svc):
    """Review ruling (R99): the same message and kind under an id that exists with another
    key (a re-keyed filing) returns that doc and records the new key's effect."""
    _inbound(store)
    svc.doc_file("M-0007", "quote", "PKG-1", "d1", doc_id="DOC-Q-X")
    again = svc.doc_file("M-0007", "quote", "PKG-1", "d2", doc_id="DOC-Q-X")
    assert again.doc_id == "DOC-Q-X" and again.duplicate is True
    assert store.effect("d2").result == {"doc_id": "DOC-Q-X"}
    assert len(store.query("doc")) == 1


def test_doc_file_unpinned_refiling_of_the_same_message_and_kind_is_one_doc(store, svc):
    """A general-agent filing and a cascade filing (different keys) of one FAT message."""
    _inbound(store)
    first = svc.doc_file("M-0007", "ack", "PKG-1", "d1")
    again = svc.doc_file("M-0007", "ack", "PKG-1", "d2")
    assert again.doc_id == first.doc_id and again.duplicate is True
    assert store.effect("d2").result == {"doc_id": first.doc_id}
    assert len(store.query("doc")) == 1


def test_doc_file_pinned_id_not_held_yet_still_dedupes_on_message_and_kind(store, svc):
    _inbound(store)
    first = svc.doc_file("M-0007", "quote", "PKG-1", "d1")
    again = svc.doc_file("M-0007", "quote", "PKG-1", "d2", doc_id="DOC-Q-NEW")
    assert again.doc_id == first.doc_id and again.duplicate is True
    assert store.get("doc", "DOC-Q-NEW") is None and len(store.query("doc")) == 1


def test_doc_file_rejects_unknown_message(svc):
    with pytest.raises(KeyError):
        svc.doc_file("M-9999", "ack", None, "d1")


def test_meeting_create_on_meeting_fires_once_incl_torn_repair(store, clock):
    seen = []
    svc = WorldService(store, clock, on_meeting=seen.append)
    start = T0 + timedelta(days=3)
    args = {
        "title": "FAT", "start": start, "end": start + timedelta(hours=1),
        "attendees": ["P-PM", "V-VOLTA"], "about": [], "agenda": "", "idempotency_key": "m1",
    }
    svc.meeting_create(**args)
    svc.meeting_create(**args)  # effect already recorded: no callback
    assert [m["id"] for m in seen] == ["MTG-0001"]
    (m,) = store.query("meeting")
    store.append("entity_upsert", {"entity": "meeting", "id": "MTG-0009",
                                   "data": {**m, "id": "MTG-0009", "idempotency_key": "m2"}}, T0)
    svc.meeting_create(**{**args, "idempotency_key": "m2"})  # torn repair: fires once
    svc.meeting_create(**{**args, "idempotency_key": "m2"})
    assert [m["id"] for m in seen] == ["MTG-0001", "MTG-0009"]

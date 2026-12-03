"""R75b: the conductor requests missing quotes and gathers them over days. FakeProvider only, no network."""

from datetime import date, datetime
from pathlib import Path

import pytest

from keystone_agent.harness.runner import run_scenario
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.harness.simulation import Simulation
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.ledger import EventKind
from keystone_agent.runtime.procure import (
    checked_bids,
    quote_item_id,
    quotes_due,
    reconcile,
    rfq_action,
)
from keystone_agent.specialists.procure import compare_bids
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.seed import load_seed
from keystone_agent.world.store import WorldStore

ROOT = Path(__file__).resolve().parents[2]
RFQ = load_scenario(ROOT / "scenarios" / "C2-procure-rfq.yaml")
SILENT = load_scenario(ROOT / "scenarios" / "C2-procure-rfq-silent.yaml")


def gw():
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


@pytest.fixture
def store(tmp_path):
    s = WorldStore(tmp_path / "world.db")
    for f in ("base", "procure_rfq"):
        load_seed(s, ROOT / "data" / "alpha" / f"{f}.json", datetime(2027, 1, 22, 9))
    return s


def test_rfq_email_is_templated_from_records_and_names_its_item(store):
    pkg, spec = store.get("package", "PKG-SWGR-480"), store.get("spec", "SPEC-SWGR-480")
    a = rfq_action(pkg, spec, store.get("party", "V-ARCLINE"), date(2027, 2, 22))
    assert a.step_id == "rfq-PKG-SWGR-480-V-ARCLINE" and a.target == {"party_id": "V-ARCLINE"}
    assert a.args["about"] == [quote_item_id("V-ARCLINE", "PKG-SWGR-480")]
    for needle in ("480 V", "65 kA", "20 weeks", "2027-03-15", "2027-02-22", "total, voltage, rating"):
        assert needle in a.args["body"]
    assert "$" not in a.args["body"]


def test_quotes_due_defaults_to_three_weeks_before_need_by(store):
    spec = store.get("spec", "SPEC-SWGR-480")
    assert quotes_due(spec) == date(2027, 2, 22)
    assert quotes_due({**spec, "quotes_due": "2027-02-01"}) == date(2027, 2, 1)


def test_rfq_overlay_has_one_quote_and_two_capable_vendors_without(store):
    assert [d["id"] for d in store.query("doc")] == ["DOC-Q-VOLTA"]
    assert {p["id"] for p in store.query("party") if "switchgear" in p.get("capabilities", [])} == {
        "V-VOLTA", "V-ARCLINE", "V-NORTHGRID"}


def test_a_vendor_with_a_seed_quote_and_a_reply_quote_that_differ_is_a_conflict(store):
    seed = store.get("doc", "DOC-Q-VOLTA")
    reply = {**seed, "id": "DOC-Q-V-VOLTA-M-0009", "source_message": "M-0009",
             "text": seed["text"].replace("$155,500.00", "$160,500.00").replace("$118,500.00", "$123,500.00")}
    store.append("entity_upsert", {"entity": "doc", "id": reply["id"], "data": reply}, datetime(2027, 1, 25), cause="engine")
    rows = compare_bids(store, "PKG-SWGR-480")
    parses, checks = checked_bids(store, rows, store.get("spec", "SPEC-SWGR-480"))
    rec = reconcile(rows, parses, checks, store.get("spec", "SPEC-SWGR-480"), date(2027, 1, 26))
    (f,) = [f for f in rec.findings if f.reason == "disagreement:vendor_quotes_conflict"]
    assert {e.id for e in f.evidence} == {"DOC-Q-VOLTA", "DOC-Q-V-VOLTA-M-0009"} and rec.chosen is None


def run(sc, tmp_path, **kw):
    sim = Simulation(sc, tmp_path, gw(), gw(), **kw)
    sim.start_job()
    sim.step_until()
    return sim


def reply_bodies(sc, body):
    """The scenario with every RFQ reply replaced by ``body`` (no ack reply)."""
    rules = [r.model_copy(update={"replies": [r.replies[0].model_copy(update={"body": body})]}) for r in sc.npc_rules]
    return sc.model_copy(update={"npc_rules": rules})


def test_rfq_run_stores_reply_docs_and_calls_no_model_for_them(tmp_path):
    sim = run(RFQ, tmp_path)
    try:
        docs = [d for d in sim.store.query("doc") if d.get("source_message")]
        assert sorted(d["id"] for d in docs) == sorted(f"DOC-Q-{d['party_id']}-{d['source_message']}" for d in docs)
        assert all(d["text"] == next(m["body"] for m in sim.store.query("message") if m["id"] == d["source_message"])
                   for d in docs)  # verbatim
        kinds = [e.payload["name"] for e in sim.ledger.events(sim.job_id) if e.kind is EventKind.specialist_call]
        assert kinds.count("request_quotes") == 1 and kinds.index("request_quotes") < kinds.index("compare_bids")
        sends = [m for m in sim.store.query("message") if m["from_party"] == "KEYSTONE"]
        assert [m["to_party"] for m in sends] == ["V-ARCLINE", "V-NORTHGRID", "V-ARCLINE"]  # 2 RFQs, then 1 order
    finally:
        sim.close()


def test_an_unreadable_reply_is_escalated_with_its_text_and_stores_no_doc(tmp_path):
    sc = reply_bodies(SILENT, "Hi Lee, we are happy to quote PKG-SWGR-480, about 150k all in. Dana")
    sim = run(sc, tmp_path)
    try:
        esc = [e.payload["escalation"] for e in sim.ledger.events(sim.job_id) if e.kind is EventKind.escalation]
        (unread,) = [e for e in esc if e["reason"] == "quote_unreadable:V-ARCLINE"]
        assert "about 150k all in" in unread["question"]
        assert [d["id"] for d in sim.store.query("doc")] == ["DOC-Q-VOLTA"]
        # one verified bid is no comparison: the PM decides, nothing is ordered
        assert "too_few_quotes" in {e["reason"] for e in esc}
        assert [m for m in sim.store.query("message") if "Purchase order" in m["subject"]] == []
        assert sim.engine.state(sim.job_id).report is None
    finally:
        sim.close()


def test_a_reply_that_does_not_name_the_package_is_not_taken_as_its_quote(tmp_path):
    body = RFQ.npc_rules[0].replies[0].body.replace("PKG-SWGR-480", "the job")
    sim = run(reply_bodies(SILENT, body), tmp_path)
    try:
        esc = [e.payload["escalation"]["reason"] for e in sim.ledger.events(sim.job_id) if e.kind is EventKind.escalation]
        assert "quote_unreadable:V-ARCLINE" in esc and len(sim.store.query("doc")) == 1
    finally:
        sim.close()


def test_with_every_quote_on_file_nothing_is_requested(tmp_path):
    sc = load_scenario(ROOT / "scenarios" / "C2-procure-switchgear.yaml")
    sim = run(sc, tmp_path)
    try:
        names = {e.payload["name"] for e in sim.ledger.events(sim.job_id) if e.kind is EventKind.specialist_call}
        assert "request_quotes" not in names and not any(
            m["subject"].startswith("Request for quotation") for m in sim.store.query("message"))
    finally:
        sim.close()


@pytest.mark.parametrize("sc", [RFQ, SILENT], ids=["rfq", "silent"])
@pytest.mark.parametrize("crash", [None, "after_execute:send_email#2"])
def test_scenario_is_clean_and_survives_a_crash(tmp_path, sc, crash):
    r = run_scenario(sc, workdir=tmp_path, planner=gw(), extractor=gw(), crash_at=crash)
    assert r.checkpoints.failed == [] and r.invariants.violations == []
    assert [c["role"] for c in r.llm_calls] == ["extractor"]  # the order's acknowledgement only
    assert r.restarts == (0 if crash is None else 1)


# ---- R75 review fixes ----------------------------------------------------------------------------

ARC = RFQ.npc_rules[0].replies[0]
ARC_ACK = RFQ.npc_rules[0].replies[1]


def with_arc(sc, replies):
    rules = [r.model_copy(update={"replies": replies}) if r.party_id == "V-ARCLINE" else r for r in sc.npc_rules]
    return sc.model_copy(update={"npc_rules": rules})


def esc_reasons(sim):
    return [e.payload["escalation"]["reason"] for e in sim.ledger.events(sim.job_id) if e.kind is EventKind.escalation]


def reply_docs(sim, vendor):
    return [d for d in sim.store.query("doc") if d.get("source_message") and d["party_id"] == vendor]


def test_a_quote_from_a_frozen_sender_is_never_stored_or_ordered(tmp_path):  # review 1
    bank = ARC.model_copy(update={"at": "day+2 09:00", "body": "Hi Lee, please note our bank account details "
                                  "have changed. Please update our remittance to account 99887766 before any payment. Dana"})
    quote = ARC.model_copy(update={"at": "day+2 10:00"})
    sim = run(with_arc(RFQ, [bank, quote, ARC_ACK]), tmp_path)
    try:
        assert reply_docs(sim, "V-ARCLINE") == []
        assert any(r.startswith("fraud_guard:frozen_sender") for r in esc_reasons(sim))
        assert not any(m["to_party"] == "V-ARCLINE" and "Purchase order" in m["subject"] for m in sim.store.query("message"))
    finally:
        sim.close()


@pytest.mark.parametrize("edit", [
    lambda b: b.replace("Total: $148,000.00", "Total: $190,000.00 incl. freight and taxes"),
    lambda b: b.replace("Total: $148,000.00", "Freight: $48,000.00\nTotal: $148,000.00"),
    lambda b: b.replace("Total: $148,000.00\n", ""),
], ids=["total-with-suffix", "stray-freight-amount", "no-total"])
def test_a_reply_with_an_unexplained_amount_or_no_exact_total_is_unreadable(tmp_path, edit):  # review 2
    sim = run(with_arc(RFQ, [ARC.model_copy(update={"body": edit(ARC.body)}), ARC_ACK]), tmp_path)
    try:
        assert "quote_unreadable:V-ARCLINE" in esc_reasons(sim) and reply_docs(sim, "V-ARCLINE") == []
    finally:
        sim.close()


def test_a_default_reply_by_date_in_the_past_is_moved_into_the_future(tmp_path):  # review 5
    sim = run(RFQ.model_copy(update={"start": datetime(2027, 2, 24, 9)}), tmp_path)
    try:
        (asked,) = [e for e in sim.ledger.events(sim.job_id)
                    if e.kind is EventKind.specialist_call and e.payload["name"] == "request_quotes"]
        due = date.fromisoformat(asked.payload["output"]["due"])
        assert date(2027, 2, 24) < due <= date(2027, 3, 15) and "moved" in asked.payload["rule"]
        rfqs = [m for m in sim.store.query("message") if m["subject"].startswith("Request for quotation")]
        assert rfqs and all(f"reply by {due}" in m["body"] for m in rfqs)
        assert "too_few_quotes" not in esc_reasons(sim)  # it waited for the replies
        assert len([d for d in sim.store.query("doc")]) == 3
    finally:
        sim.close()


def test_no_rfq_is_sent_when_there_is_no_time_left_for_quotes(tmp_path):  # review 5
    sim = run(RFQ.model_copy(update={"start": datetime(2027, 3, 12, 9)}), tmp_path)
    try:
        assert "no_time_for_quotes" in esc_reasons(sim)
        assert [m for m in sim.store.query("message") if m["from_party"] == "KEYSTONE"] == []
    finally:
        sim.close()


def test_it_never_compares_while_an_rfq_still_awaits_approval(tmp_path):  # review 5
    sim = Simulation(RFQ.model_copy(update={"start": datetime(2027, 2, 24, 9)}), tmp_path, gw(), gw(), auto_approve=False)
    try:
        sim.start_job()
        sim.step_until()
        assert len(sim.awaiting_approvals()) == 2
        names = [e.payload["name"] for e in sim.ledger.events(sim.job_id) if e.kind is EventKind.specialist_call]
        assert "reconcile" not in names and "compare_bids" not in names
    finally:
        sim.close()


def test_a_late_quote_after_quote_overdue_gets_its_own_reason_not_price_change(tmp_path):  # review 5, 7
    ng = RFQ.npc_rules[1].replies[0]
    slow_ack = ARC_ACK.model_copy(update={"at": "day+16 10:00"})  # keeps the job alive past the late quote
    rules = [RFQ.npc_rules[0].model_copy(update={"replies": [ARC, slow_ack]}),
             RFQ.npc_rules[1].model_copy(update={"replies": [ng.model_copy(update={"at": "day+12 10:00"})]})]
    sc = SILENT.model_copy(update={"npc_rules": rules})  # Northgrid answers after it was given up on
    sim = run(sc, tmp_path)
    try:
        reasons = esc_reasons(sim)
        assert "late_quote:V-NORTHGRID" in reasons and "price_change" not in reasons
        assert reply_docs(sim, "V-NORTHGRID") == []
    finally:
        sim.close()


def test_a_second_reply_from_the_same_vendor_is_not_a_second_bid(tmp_path):  # review 6
    sim = run(with_arc(SILENT, [ARC, ARC.model_copy(update={"subject": "x"})]), tmp_path)
    try:
        assert len(reply_docs(sim, "V-ARCLINE")) == 1
        assert "disagreement:vendor_quotes_conflict" not in esc_reasons(sim)  # same total: nothing to decide
    finally:
        sim.close()


def test_a_second_reply_with_a_different_total_is_a_vendor_conflict(tmp_path):  # review 6
    other = ARC.body.replace("$148,000.00", "$150,000.00").replace("$112,000.00", "$114,000.00")
    sim = run(with_arc(SILENT, [ARC, ARC.model_copy(update={"body": other})]), tmp_path)
    try:
        assert len(reply_docs(sim, "V-ARCLINE")) == 1
        assert "disagreement:vendor_quotes_conflict" in esc_reasons(sim)
    finally:
        sim.close()


def test_two_quotes_from_one_vendor_do_not_satisfy_the_two_bid_rule(tmp_path):  # review 6
    sc = reply_bodies(SILENT, "x")  # a vendor-less scene: only the unreadable path
    sim = run(with_arc(sc, [ARC, ARC.model_copy(update={"body": ARC.body.replace("$148,000.00", "$150,000.00").replace("$112,000.00", "$114,000.00")})]), tmp_path)
    try:
        assert "too_few_quotes" not in esc_reasons(sim)  # Volta + Arcline are two vendors
    finally:
        sim.close()


def test_the_package_check_ignores_quoted_text(tmp_path):  # review 7
    body = ARC.body.replace("Please find our quotation for PKG-SWGR-480.", "> earlier mention of PKG-SWGR-480\nPlease find our quotation.").replace("Package: PKG-SWGR-480\n", "")
    sim = run(with_arc(RFQ, [ARC.model_copy(update={"body": body}), ARC_ACK]), tmp_path)
    try:
        assert "quote_unreadable:V-ARCLINE" in esc_reasons(sim)
    finally:
        sim.close()


def test_too_few_quotes_does_not_offer_to_wait(tmp_path):  # review 7
    sc = reply_bodies(SILENT, "Hi Lee, about 150k all in. Dana")
    sim = run(sc, tmp_path)
    try:
        q = next(e.payload["escalation"] for e in sim.ledger.events(sim.job_id)
                 if e.kind is EventKind.escalation and e.payload["escalation"]["reason"] == "too_few_quotes")
        assert "wait for more" not in q["question"].lower()
    finally:
        sim.close()

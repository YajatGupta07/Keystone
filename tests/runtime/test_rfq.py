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
    a = rfq_action(pkg, spec, store.get("party", "V-ARCLINE"))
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

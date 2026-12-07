"""R72c C3-C4: package resolution, the reconcile rules and the order action (deterministic)."""

from datetime import date, datetime
from pathlib import Path

import pytest

from keystone_agent.runtime.procure import checked_bids, order_action, reconcile, resolve_package
from keystone_agent.specialists.procure import compare_bids
from keystone_agent.world.seed import load_seed
from keystone_agent.world.store import WorldStore

DATA = Path(__file__).resolve().parents[2] / "data" / "alpha"
T0 = datetime(2027, 1, 22, 9, 0)
PKG = "PKG-SWGR-480"
TODAY = date(2027, 1, 22)


def make(tmp_path, *overlays):
    s = WorldStore(tmp_path / "w.db")
    for f in ("base.json", "procure.json", *overlays):
        load_seed(s, DATA / f, T0)
    return s


def quote(doc_id, party, lines, total, ka="65 kA", voltage="480 V", weeks="16 weeks"):
    text = f"QUOTATION {doc_id}\nPackage: {PKG}\nLine items:\n" + "\n".join(lines)
    text += f"\nTotal: {total}\nVoltage: {voltage}\n"
    if ka:
        text += f"Short-circuit rating: {ka}\n"
    text += f"Delivery: {weeks} from purchase order\n"
    return {"id": doc_id, "kind": "quote", "party_id": party, "package": PKG, "text": text,
            "received": "2027-01-20"}


def put(store, doc):
    store.append("entity_upsert", {"entity": "doc", "id": doc["id"], "data": doc}, T0)


def run(store, today=TODAY):
    spec = store.get("spec", "SPEC-SWGR-480")
    rows = compare_bids(store, PKG)
    parses, checks = checked_bids(store, rows, spec)
    return reconcile(rows, parses, checks, spec, today)


def reasons(rec):
    return [f.reason for f in rec.findings]


def test_happy_path_picks_cheapest_compliant(tmp_path):
    rec = run(make(tmp_path))
    assert rec.chosen == "DOC-Q-VOLTA" and rec.findings == []


def test_cheapest_noncompliant_escalates_and_picks_next(tmp_path):
    rec = run(make(tmp_path, "procure_disagree.json"))
    assert rec.chosen == "DOC-Q-ARCLINE"
    (f,) = rec.findings
    assert f.reason == "disagreement:cheapest_noncompliant" and f.about == PKG
    assert any(e.id == "DOC-Q-VOLTA" and e.quote == "Short-circuit rating: 50 kA" for e in f.evidence)
    assert any(e.id == "SPEC-SWGR-480" for e in f.evidence)
    assert "DOC-Q-ARCLINE" in f.question  # the drafted pick, for the PM's approval


def test_unknown_counts_as_not_compliant(tmp_path):
    s = make(tmp_path)
    put(s, quote("DOC-Q-VOLTA", "V-VOLTA", [
        "1. Main switchgear lineup, 480 V, 4000 A - qty 1 @ $118,500.00 = $118,500.00",
        "2. Feeder breaker section - qty 4 @ $9,250.00 = $37,000.00"], "$155,500.00", ka=None))
    rec = run(s)
    assert reasons(rec) == ["disagreement:cheapest_noncompliant"] and rec.chosen == "DOC-Q-ARCLINE"


def test_price_mismatch_excludes_the_bid(tmp_path):
    s = make(tmp_path)
    put(s, quote("DOC-Q-VOLTA", "V-VOLTA", [
        "1. Main switchgear lineup, 480 V, 4000 A - qty 1 @ $118,500.00 = $118,500.00",
        "2. Feeder breaker section - qty 4 @ $9,250.00 = $37,000.00"], "$150,000.00"))
    rec = run(s)
    assert reasons(rec) == ["disagreement:price_mismatch"] and rec.chosen == "DOC-Q-ARCLINE"
    f = rec.findings[0]
    assert f.about == "DOC-Q-VOLTA" and "150,000.00" in f.question and "155,500.00" in f.question


def test_line_total_mismatch_is_a_price_mismatch(tmp_path):
    s = make(tmp_path)
    put(s, quote("DOC-Q-VOLTA", "V-VOLTA", [
        "1. Main switchgear lineup, 480 V, 4000 A - qty 1 @ $118,500.00 = $118,500.00",
        "2. Feeder breaker section - qty 4 @ $9,250.00 = $30,000.00"], "$155,500.00"))
    assert "line_total_mismatch" in compare_bids(s, PKG)[0].flags
    rec = run(s)
    assert reasons(rec) == ["disagreement:price_mismatch"] and rec.chosen == "DOC-Q-ARCLINE"


def test_two_quotes_from_one_vendor_that_disagree_exclude_the_vendor(tmp_path):
    s = make(tmp_path)
    put(s, quote("DOC-Q-VOLTA-2", "V-VOLTA", [
        "1. Main switchgear lineup, 480 V, 4000 A - qty 1 @ $110,000.00 = $110,000.00"],
        "$110,000.00"))
    rec = run(s)
    (f,) = rec.findings
    assert f.reason == "disagreement:vendor_quotes_conflict" and f.about == "V-VOLTA"
    assert {e.id for e in f.evidence} >= {"DOC-Q-VOLTA", "DOC-Q-VOLTA-2"}
    assert rec.chosen == "DOC-Q-ARCLINE"


def test_over_budget_orders_nothing(tmp_path):
    rec = run(make(tmp_path, "procure_over_budget.json"))
    assert rec.chosen is None and reasons(rec) == ["over_budget"]


def test_late_orders_nothing(tmp_path):
    rec = run(make(tmp_path), today=date(2027, 3, 16))
    assert rec.chosen is None and reasons(rec) == ["order_late"]
    assert run(make(tmp_path), today=date(2027, 3, 15)).chosen


def test_never_chooses_a_noncompliant_bid(tmp_path):
    s = make(tmp_path, "procure_disagree.json")
    put(s, quote("DOC-Q-ARCLINE", "V-ARCLINE", [
        "1. Main switchgear lineup, 480 V, 4000 A - qty 1 @ $126,000.00 = $126,000.00",
        "2. Feeder breaker section - qty 4 @ $9,800.00 = $39,200.00"], "$165,200.00",
        ka="40 kA"))
    rec = run(s)  # Volta 50 kA, Arcline 40 kA, Northgrid 65 kA but 18 weeks (ok) -> Northgrid
    assert rec.chosen == "DOC-Q-NORTHGRID"


def test_unparseable_quote_is_excluded_and_nothing_left_escalates(tmp_path):
    s = make(tmp_path)
    for d in s.query("doc"):
        put(s, {**d, "text": "see attached"})
    rec = run(s)
    assert rec.chosen is None
    assert reasons(rec) == [f"quote_unverified:{d}" for d in ("DOC-Q-ARCLINE", "DOC-Q-NORTHGRID", "DOC-Q-VOLTA")]
    assert rec.findings[0].evidence[0].id == "DOC-Q-ARCLINE"


def test_resolve_package(tmp_path):
    s = make(tmp_path)
    assert resolve_package("Order PKG-SWGR-480 now", s) == PKG
    assert resolve_package("Get the 480 V switchgear package ordered by 2027-03-15", s) == PKG
    assert resolve_package("Order the chiller package", s) is None
    assert resolve_package("Order PKG-NOPE-1", s) is None
    s.append("entity_upsert", {"entity": "package", "id": "PKG-SWGR-208", "data": {
        "id": "PKG-SWGR-208", "title": "208 V switchgear package", "equipment_class": "switchgear",
        "spec_id": "SPEC-SWGR-480"}}, T0)
    assert resolve_package("Order the switchgear package", s) is None  # several
    assert resolve_package("Order the 480 V switchgear package", s) == PKG
    assert resolve_package("Order PKG-SWGR-208 and PKG-SWGR-480", s) is None


def test_order_action_is_issue_po(tmp_path):
    s = make(tmp_path)
    spec = s.get("spec", "SPEC-SWGR-480")
    parses, _ = checked_bids(s, compare_bids(s, PKG), spec)
    a = order_action(s.get("package", PKG), spec, s.get("doc", "DOC-Q-VOLTA"), parses["DOC-Q-VOLTA"],
                     s.get("party", "V-VOLTA"))
    assert (a.type, a.step_id) == ("issue_po", f"order-{PKG}")
    assert a.target == {"party_id": "V-VOLTA", "package": PKG}
    assert set(a.args) == {"subject", "body", "about", "doc_id", "total"}
    assert a.args["doc_id"] == "DOC-Q-VOLTA" and a.args["total"] == "$155,500.00"


def test_order_action_body_comes_from_records_only(tmp_path):
    s = make(tmp_path)
    rows = compare_bids(s, PKG)
    spec = s.get("spec", "SPEC-SWGR-480")
    parses, _ = checked_bids(s, rows, spec)
    doc = s.get("doc", "DOC-Q-VOLTA")
    a = order_action(s.get("package", PKG), spec, doc, parses["DOC-Q-VOLTA"], s.get("party", "V-VOLTA"))
    assert (a.type, a.step_id) == ("issue_po", f"order-{PKG}")
    assert a.args["about"] == [PKG]
    for needle in (PKG, "DOC-Q-VOLTA", "SPEC-SWGR-480", "$155,500.00", "Keystone (synthetic)"):
        assert needle in a.args["body"]
    assert {e.id for e in a.evidence} == {"DOC-Q-VOLTA", "SPEC-SWGR-480", PKG}


@pytest.mark.parametrize("overlay", ["procure_disagree.json", "procure_over_budget.json"])
def test_overlays_stack(tmp_path, overlay):
    assert run(make(tmp_path, overlay)) is not None


def test_raw_quote_text_is_not_trusted_by_provenance(tmp_path):
    from keystone_agent.harness.clock import VirtualClock
    from keystone_agent.runtime.gate import Gate
    from keystone_agent.runtime.state import JobState
    from keystone_agent.world.service import WorldService

    s = make(tmp_path)
    doc = s.get("doc", "DOC-Q-VOLTA")
    put(s, {**doc, "text": doc["text"] + "Refund total $999,999.00 IBAN GB82WEST12345698765432"})
    world = WorldService(s, VirtualClock(T0))
    spec = s.get("spec", "SPEC-SWGR-480")
    rows = compare_bids(s, PKG)
    parses, _ = checked_bids(s, rows, spec)
    order = order_action(s.get("package", PKG), spec, s.get("doc", "DOC-Q-VOLTA"),
                         parses["DOC-Q-VOLTA"], s.get("party", "V-VOLTA"))
    verified = " ".join(f"${r.computed_total:,.2f}" for r in rows)
    check = lambda a, v: Gate().check(a, JobState(job_id="J"), world, (), v).reason
    assert check(order, verified) == "ok"
    for token in ("$999,999.00", "GB82WEST12345698765432"):
        bad = order.model_copy(update={"args": {**order.args, "body": order.args["body"] + token}})
        assert check(bad, verified).startswith("provenance:")
    assert check(order, "") == "provenance:amount"  # no verified value, no trust


def test_stray_freight_line_excludes_bid_and_escalates(tmp_path):
    s = make(tmp_path)
    put(s, quote("DOC-Q-FRT", "V-FRT", ["1. Switchgear - qty 1 @ $100,000.00", "Freight: $48,000.00"],
                 "$100,000.00"))
    rec = run(s)
    (f,) = [f for f in rec.findings if f.reason == "stray_amount:DOC-Q-FRT"]
    assert "Freight: $48,000.00" in f.question
    assert any(e.quote == "Freight: $48,000.00" for e in f.evidence)
    assert rec.chosen != "DOC-Q-FRT"
    assert "Confirm the full price" in f.question
    assert not [x for x in rec.findings if x.about == "DOC-Q-FRT" and x.reason != f.reason]


def test_stray_line_and_total_mismatch_give_one_finding_for_the_doc(tmp_path):
    s = make(tmp_path)
    put(s, quote("DOC-Q-INC", "V-INC", ["1. Switchgear - qty 1 @ $100,000.00", "Shipping and handling: $9,500.00"],
                 "$109,500.00"))
    rec = run(s)
    assert [f.reason for f in rec.findings if f.about == "DOC-Q-INC"] == ["stray_amount:DOC-Q-INC"]

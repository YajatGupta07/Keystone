"""R72b: procurement specialists (deterministic, quote-verified) and the procurement overlays."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from keystone_agent.specialists.procure import (
    compare_bids,
    find_vendors,
    parse_quote,
    spec_check,
    verify_parse,
)
from keystone_agent.world.seed import load_seed
from keystone_agent.world.store import WorldStore

DATA = Path(__file__).resolve().parents[2] / "data" / "alpha"
T0 = datetime(2027, 1, 11, 9, 0)
PKG = "PKG-SWGR-480"


def make(tmp_path, *overlays):
    s = WorldStore(tmp_path / "w.db")
    for f in ("base.json", "procure.json", *overlays):
        load_seed(s, DATA / f, T0)
    return s


@pytest.fixture
def store(tmp_path):
    return make(tmp_path)


def spec_of(store):
    return store.get("spec", "SPEC-SWGR-480")


def test_overlay_adds_records_and_base_is_unchanged(store):
    base = json.loads((DATA / "base.json").read_text(encoding="utf-8"))
    assert "doc" not in base and "spec" not in base
    assert all("capabilities" not in p for p in base["party"])
    assert len(store.query("doc")) == 3
    assert all(p["email"].endswith("@example.test") for p in store.query("party"))


def test_find_vendors_sorted_with_party_evidence(store):
    hits = find_vendors(store, "switchgear")
    assert [h.vendor_id for h in hits] == ["V-ARCLINE", "V-NORTHGRID", "V-VOLTA"]
    assert all(h.evidence.kind == "record" and h.evidence.id == h.vendor_id for h in hits)
    assert find_vendors(store, "chiller") == []


def test_parse_quote_items_totals_and_facts(store):
    q = parse_quote(store.get("doc", "DOC-Q-VOLTA"))
    assert [(i.qty, i.unit_price) for i in q.items] == [(1, 118500.0), (4, 9250.0)]
    assert q.computed_total == 155500.0 and q.stated_total.value == 155500.0
    assert (q.voltage.value, q.ka.value, q.weeks.value) == (480, 65, 16)
    assert q.items[1].line_total_stated == 37000.0


def test_every_snippet_is_verbatim_and_carries_its_number(store):
    doc = store.get("doc", "DOC-Q-VOLTA")
    q = parse_quote(doc)
    assert verify_parse(q, doc["text"]) == []
    bad = q.model_copy(update={"ka": q.ka.model_copy(update={"quote": "Short-circuit rating: 99 kA"})})
    assert verify_parse(bad, doc["text"])  # snippet not in the text
    off = q.model_copy(update={"weeks": q.weeks.model_copy(update={"value": 7})})
    assert verify_parse(off, doc["text"])  # snippet is real but the number is not in it


def test_parse_rejects_a_doc_with_no_line_items():
    with pytest.raises(ValueError):
        parse_quote({"id": "D", "party_id": "V", "text": "Hello, we will quote soon."})


def test_stated_total_mismatch_is_flagged(tmp_path):
    s = make(tmp_path)
    doc = s.get("doc", "DOC-Q-ARCLINE")
    doc["text"] = doc["text"].replace("Total: $165,200.00", "Total: $160,000.00")
    s.append("entity_upsert", {"entity": "doc", "id": doc["id"], "data": doc}, T0)
    rows = {r.doc_id: r for r in compare_bids(s, PKG)}
    assert rows["DOC-Q-ARCLINE"].flags == ["stated_total_mismatch"]
    assert rows["DOC-Q-ARCLINE"].computed_total == 165200.0
    assert rows["DOC-Q-VOLTA"].flags == []


def test_compare_bids_ranks_cheapest_computed_total_first_with_citations(store):
    rows = compare_bids(store, PKG)
    assert [(r.rank, r.party_id, r.computed_total) for r in rows] == [
        (1, "V-VOLTA", 155500.0), (2, "V-ARCLINE", 165200.0), (3, "V-NORTHGRID", 171400.0)]
    assert rows[0].citations[0].ref == "doc:DOC-Q-VOLTA"
    assert any("Total: $155,500.00" in c.quote for c in rows[0].citations)


def test_spec_check_pass_fail_unknown(store):
    spec = spec_of(store)
    q = parse_quote(store.get("doc", "DOC-Q-VOLTA"))
    got = {c.requirement: c for c in spec_check(q, spec)}
    assert {c.verdict for c in got.values()} == {"pass"}
    assert got["min_ka"].quote == "Short-circuit rating: 65 kA" and got["min_ka"].spec_field == "min_ka"
    low = q.model_copy(update={"ka": q.ka.model_copy(update={"value": 50})})
    slow = q.model_copy(update={"weeks": q.weeks.model_copy(update={"value": 24})})
    assert {c.requirement: c.verdict for c in spec_check(low, spec)}["min_ka"] == "fail"
    assert {c.requirement: c.verdict for c in spec_check(slow, spec)}["max_weeks"] == "fail"
    silent = q.model_copy(update={"voltage": None})
    unk = {c.requirement: c for c in spec_check(silent, spec)}["voltage"]
    assert unk.verdict == "unknown" and unk.quote is None


def test_happy_overlay_cheapest_is_compliant(store):
    best = compare_bids(store, PKG)[0]
    checks = spec_check(parse_quote(store.get("doc", best.doc_id)), spec_of(store))
    assert all(c.verdict == "pass" for c in checks)
    assert best.computed_total <= spec_of(store)["budget"]


def test_disagree_overlay_cheapest_fails_spec(tmp_path):
    s = make(tmp_path, "procure_disagree.json")
    best = compare_bids(s, PKG)[0]
    assert best.party_id == "V-VOLTA"
    v = {c.requirement: c.verdict for c in spec_check(parse_quote(s.get("doc", best.doc_id)), spec_of(s))}
    assert v["min_ka"] == "fail"
    nxt = compare_bids(s, PKG)[1]
    assert all(c.verdict == "pass" for c in spec_check(parse_quote(s.get("doc", nxt.doc_id)), spec_of(s)))


def test_over_budget_overlay_all_bids_exceed_budget(tmp_path):
    s = make(tmp_path, "procure_over_budget.json")
    assert all(r.computed_total > spec_of(s)["budget"] for r in compare_bids(s, PKG))


@pytest.mark.parametrize("line", ["Delivery: 12-14 weeks ARO",
                                  "Delivery: 2 weeks after drawing approval, then 16 weeks fabrication"])
def test_ambiguous_delivery_line_is_not_stated_and_spec_check_unknown(store, line):
    doc = dict(store.get("doc", "DOC-Q-VOLTA"))
    doc["text"] = doc["text"].replace("Delivery: 16 weeks from purchase order", line)
    q = parse_quote(doc)
    assert q.weeks is None
    assert next(c for c in spec_check(q, {"voltage": 480, "min_ka": 65, "max_weeks": 20}) if c.spec_field == "max_weeks").verdict == "unknown"


@pytest.mark.parametrize("old,new", [
    ("Short-circuit rating: 65 kA", "Short-circuit rating: 100 kA at 240 V, 42 kA at 480 V"),
    ("Voltage: 480 V", "Voltage: 208 V / 480 V"),
])
def test_multi_number_ka_or_voltage_line_is_not_stated(store, old, new):
    doc = dict(store.get("doc", "DOC-Q-VOLTA"))
    doc["text"] = doc["text"].replace(old, new)
    q = parse_quote(doc)
    assert (q.ka if "kA" in old else q.voltage) is None
    verdicts = {c.spec_field: c.verdict for c in spec_check(q, {"voltage": 208, "min_ka": 100, "max_weeks": 20})}
    assert verdicts["min_ka" if "kA" in old else "voltage"] == "unknown"


def test_second_different_total_is_flagged_and_bid_excluded(tmp_path):
    from datetime import date

    from keystone_agent.runtime.procure import checked_bids, reconcile

    s = make(tmp_path)
    doc = s.get("doc", "DOC-Q-ARCLINE")
    doc["text"] = doc["text"].replace("Total: $165,200.00", "Total: $165,200.00\nTotal: $148,000.00")
    s.append("entity_upsert", {"entity": "doc", "id": doc["id"], "data": doc}, T0)
    rows = compare_bids(s, PKG)
    assert "multiple_totals" in {r.doc_id: r for r in rows}["DOC-Q-ARCLINE"].flags
    parses, checks = checked_bids(s, rows, spec_of(s))
    out = reconcile(rows, parses, checks, spec_of(s), date(2027, 1, 12))
    assert any(f.about == "DOC-Q-ARCLINE" for f in out.findings)
    assert out.chosen != "DOC-Q-ARCLINE"

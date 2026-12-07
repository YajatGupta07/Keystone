"""Money and currency in quotes: explicit currency per amount, locale number formats, extra line
layouts, and "other currency -> flagged, excluded, escalated, never converted". Pure code."""

import pytest

from keystone_agent.runtime.procure import reconcile
from keystone_agent.specialists.procure import (
    compare_bids,
    looks_like_quote,
    parse_quote,
    spec_check,
    stray_amounts,
)
from keystone_agent.specialists.readers import find_money, parse_number
from keystone_agent.specialists.service import _Records

TAIL = "Voltage: 480 V\nShort-circuit rating: 65 kA\nDelivery: 20 weeks from purchase order\n"
SPEC = {"id": "SPEC-X", "package": "PKG-X", "voltage": 480, "min_ka": 50, "max_weeks": 26, "budget": 5_000_000.0, "need_by": "2027-06-01"}


def doc(body: str, doc_id="D1", party="V-A") -> dict:
    return {"id": doc_id, "kind": "quote", "party_id": party, "package": "PKG-X", "received": "2027-01-01",
            "text": "QUOTATION\nPackage: PKG-X\n" + body + TAIL}


def one(cur_unit: str, cur_line: str, cur_total: str, extra="") -> str:
    return f"{extra}Line items:\n1. Frame - qty 2 @ {cur_unit} = {cur_line}\nTotal: {cur_total}\n"


@pytest.mark.parametrize(("text", "money"), [
    ("1,234,567.89", 1234567.89), ("1.234.567,89", 1234567.89), ("1 234 567,89", 1234567.89),
    ("12,34,567.00", 1234567.0), ("1,200,000", 1200000.0), ("18,000", 18000.0), ("12,5", 12.5),
])
def test_number_formats(text, money):
    assert float(parse_number(text, money=True)) == money


@pytest.mark.parametrize("text", ["1,2,3", "1.234,567", "12,345,67", "1,23,4567"])
def test_malformed_grouping_is_unknown(text):
    assert parse_number(text, money=True) is None


def test_non_money_lone_separator_before_three_digits_is_ambiguous():
    assert parse_number("1,234") is None and parse_number("0.480") is not None


@pytest.mark.parametrize(("token", "code"), [
    ("$5.00", "USD"), ("US$5.00", "USD"), ("€5,00", "EUR"), ("£5.00", "GBP"), ("¥500", "JPY"), ("₹5.00", "INR"),
    ("Rs 5,00,000.00", "INR"), ("MXN 5.00", "MXN"), ("CAD 5.00", "CAD"), ("5,00 EUR", "EUR"),
    ("5 000,00 €", "EUR"),
])
def test_currency_from_symbol_or_code(token, code):
    assert [m.code for m in find_money(token)] == [code]


@pytest.mark.parametrize(("unit", "line", "total", "cur", "value"), [
    ("$1,000.00", "$2,000.00", "$2,000.00", "USD", 2000.0),
    ("€1.000,50", "€2.001,00", "€2.001,00", "EUR", 2001.0),
    ("EUR 1 000,50", "EUR 2 001,00", "EUR 2 001,00", "EUR", 2001.0),
    ("¥118,000", "¥236,000", "¥236,000", "JPY", 236000.0),
    ("Rs 9,85,000.00", "Rs 19,70,000.00", "Rs 19,70,000.00 (INR, ex-GST)", "INR", 1970000.0),
    ("£1,000.00", "£2,000.00", "£2,000.00", "GBP", 2000.0),
])
def test_each_quote_keeps_its_currency_and_total(unit, line, total, cur, value):
    q = parse_quote(doc(one(unit, line, total)))
    assert (q.currency, q.computed_total, q.mixed_currency) == (cur, value, False)
    assert q.stated_total.value == value


def test_dollar_labelled_mxn_or_cad_is_that_currency_not_usd():
    for code in ("MXN", "CAD"):
        q = parse_quote(doc(one("$1,000.00", "$2,000.00", "$2,000.00", extra=f"Currency: {code}\n")))
        assert q.currency == code and not q.mixed_currency


def test_declared_currency_that_no_amount_can_mean_is_mixed():
    q = parse_quote(doc(one("$1,000.00", "$2,000.00", "$2,000.00", extra="Currency: EUR\n")))
    assert q.mixed_currency


def test_mixed_currencies_in_one_quote_are_flagged():
    q = parse_quote(doc(one("$1,000.00", "$2,000.00", "2.000,00 EUR")))
    assert q.mixed_currency
    rows = compare_bids(_Records(doc=[doc(one("$1,000.00", "$2,000.00", "2.000,00 EUR"))]), "PKG-X")
    assert "mixed_currency" in rows[0].flags


def test_a_yen_fraction_is_unreadable_not_rounded():
    with pytest.raises(ValueError, match="not readable"):
        parse_quote(doc(one("¥118,000.50", "¥236,001.00", "¥236,001.00")))


def test_table_rows_and_dot_leader_lines():
    table = "| Item | Qty | Unit | Amount |\n|---|---|---|---|\n| Frame | 2 | $1,000.00 | $2,000.00 |\n"
    table += "| Cabinet | 1 | ea | $500.00 | $500.00 |\nTotal: $2,500.00\n"
    q = parse_quote(doc(table))
    assert [(i.qty, i.computed_total) for i in q.items] == [(2, 2000.0), (1, 500.0)] and q.computed_total == 2500.0
    dots = "Frame ........ $2,000.00\nStartup ...... $18,000\nTotal ...... $20,000.00\n"
    q = parse_quote(doc(dots))
    assert q.computed_total == 20000.0 and q.stated_total.value == 20000.0


def test_arithmetic_stays_strict_on_every_layout():
    rows = compare_bids(_Records(doc=[
        doc("| Frame | 2 | $1,000.00 | $2,500.00 |\nTotal: $2,500.00\n", "D1"),
        doc("Frame ...... $2,000.00\nTotal ...... $2,100.00\n", "D2")]), "PKG-X")
    assert {r.doc_id: r.flags for r in rows} == {"D1": ["stated_total_mismatch", "line_total_mismatch"], "D2": ["stated_total_mismatch"]}


def test_surcharge_on_a_leader_line_is_stray_not_a_line_item():
    text = "Frame ...... $2,000.00\nFreight ...... $48,000.00\nTotal ...... $2,000.00\n"
    assert stray_amounts(text) == ["Freight ...... $48,000.00"]
    assert looks_like_quote(text)


def test_stray_amounts_see_yen_rupees_and_codes():
    assert stray_amounts("Freight: ¥1,200,000\nTotal: Rs 5,00,000\nFee: 40 CHF\nHandling: 5,00 €") == [
        "Freight: ¥1,200,000", "Fee: 40 CHF", "Handling: 5,00 €"]


def _reconcile(docs, spec):
    store = _Records(doc=docs)
    cur = spec.get("currency", "USD")
    rows = compare_bids(store, "PKG-X", cur)
    parses = {r.doc_id: parse_quote(d) for r in rows for d in docs if d["id"] == r.doc_id and "unverified" not in r.flags}
    checks = {d: spec_check(q, spec) for d, q in parses.items()}
    from datetime import date
    return rows, reconcile(rows, parses, checks, spec, date(2027, 1, 2))


def test_other_currency_bid_is_excluded_flagged_and_escalated_not_ranked():
    usd = doc(one("$1,000.00", "$2,000.00", "$2,000.00"), "D-USD", "V-A")
    mxn = doc(one("$10.00", "$20.00", "$20.00", extra="Currency: MXN\n"), "D-MXN", "V-B")  # numerically cheaper
    rows, rec = _reconcile([mxn, usd], SPEC)
    assert [r.doc_id for r in rows] == ["D-USD", "D-MXN"] and "currency_mismatch" in rows[1].flags
    assert rec.chosen == "D-USD"
    assert [f.reason for f in rec.findings] == ["currency_mismatch:D-MXN"]
    assert "never converts" in rec.findings[0].question


def test_a_non_usd_spec_ranks_only_its_own_currency():
    eur = doc(one("€1.000,00", "€2.000,00", "€2.000,00"), "D-EUR", "V-A")
    usd = doc(one("$1,000.00", "$1,000.00", "$1,000.00").replace("qty 2", "qty 1"), "D-USD", "V-B")
    _rows, rec = _reconcile([eur, usd], SPEC | {"currency": "EUR"})
    assert rec.chosen == "D-EUR" and [f.reason for f in rec.findings] == ["currency_mismatch:D-USD"]


def test_only_a_foreign_bid_means_no_order_and_a_human():
    mxn = doc(one("$10.00", "$20.00", "$20.00", extra="Currency: MXN\n"), "D-MXN")
    _, rec = _reconcile([mxn], SPEC)
    assert rec.chosen is None and rec.findings[0].reason == "currency_mismatch:D-MXN"


def test_currency_defaults_to_usd_when_the_spec_has_none():
    from keystone_agent.specialists.procure import spec_currency
    assert spec_currency({}) == "USD" and spec_currency({}, {"currency": "eur"}) == "EUR"
    assert spec_currency({"currency": "CAD"}, {"currency": "EUR"}) == "CAD"


def _pq(text):
    return parse_quote({"id": "D", "party_id": "P", "text": text})


def test_a_trailing_iso_code_names_the_currency_of_a_dollar_amount():
    q = _pq("1. Breaker - qty 1 @ $1,000.00 MXN\nTotal: $1,000.00 MXN")
    assert (q.currency, q.mixed_currency) == ("MXN", False)


@pytest.mark.parametrize("text", [
    "All prices are in MXN (Mexican pesos).\n1. Breaker - qty 1 @ $1,000.00",
    "Currency - CAD\n1. Breaker - qty 1 @ $1,000.00"])
def test_a_loose_symbol_with_another_code_elsewhere_is_mixed(text):
    assert _pq(text).mixed_currency


@pytest.mark.parametrize("s", ["Freight: C$500.00", "Freight: R$ 500,00", "Freight: A$500", "Freight: HK$500",
                               "Freight: USD48,000.00", "Freight: usd 4,800.00"])
def test_glued_currency_amounts_are_stray(s):
    assert stray_amounts(s) == [s]


def test_rebate_lines_are_not_items_but_stray_and_elevator_is_not_a_tax():
    q = _pq("Breaker ..... $3,000.00\nRebate ..... $500.00")
    assert q.computed_total == 3000.0
    assert stray_amounts("Rebate ..... $500.00") == ["Rebate ..... $500.00"]
    assert stray_amounts("Elevator interface ..... $500.00") == []


def test_package_currency_applies_when_the_spec_has_none(tmp_path):
    import datetime as dt
    import json

    from keystone_agent.specialists.procure import spec_currency
    from keystone_agent.world.seed import load_seed
    from keystone_agent.world.store import WorldStore

    def load(pkg_cur, spec_cur):
        seed = {"package": [{"id": "PKG-1", "title": "t", "equipment_class": "c", "spec_id": "SPEC-1",
                             **({"currency": pkg_cur} if pkg_cur else {})}],
                "spec": [{"id": "SPEC-1", "package": "PKG-1", "voltage": 480, "min_ka": 50, "max_weeks": 26,
                          "need_by": "2027-06-01", "budget": 1.0, **({"currency": spec_cur} if spec_cur else {})}]}
        path = tmp_path / f"{pkg_cur}{spec_cur}.json"
        path.write_text(json.dumps(seed), encoding="utf-8")
        st = WorldStore(tmp_path / f"{pkg_cur}{spec_cur}.db")
        load_seed(st, path, dt.datetime(2027, 1, 1))
        out = spec_currency(st.get("spec", "SPEC-1"), st.get("package", "PKG-1"))
        st.close()
        return out

    assert (load("MXN", None), load("MXN", "CAD"), load(None, None)) == ("MXN", "CAD", "USD")

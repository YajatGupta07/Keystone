"""Second review round: ambiguity -> unknown / human, never a confident wrong value."""

import pytest

from keystone_agent.specialists.procure import compare_bids, parse_quote, spec_check, stray_amounts
from keystone_agent.specialists.readers import parse_lead_time, parse_number

ITEM = "1. Switchgear - qty 1 @ $100,000.00\n"
HEAD = ITEM + "Total: $100,000.00\n"
SPEC = {"voltage": 480, "min_ka": 50, "max_weeks": 26}


def _doc(text):
    return {"id": "D", "party_id": "V", "package": "P", "kind": "quote", "text": text}


def _flags(text):
    class S:
        def query(self, table, **kw):
            return [_doc(text)]

    return compare_bids(S(), "P")[0].flags


def test_money_off_item_lines_flags_seed_docs():
    assert "stray_amount" in _flags(ITEM + "Freight: $48,000.00\n")
    assert "stray_amount" not in _flags(HEAD)


def test_total_with_exclusion_note_is_not_a_total():
    t = ITEM + "Total: $100,000.00 (excl. freight and taxes)\n"
    assert "stray_amount" in _flags(t)
    assert parse_quote(_doc(t)).stated_total is None


@pytest.mark.parametrize("ln", ["Fr. 1'234.50", "50.000 kr", "₩1,000", "kr 500"])
def test_more_currency_forms_are_stray(ln):
    assert stray_amounts(ln)


@pytest.mark.parametrize("t", [
    "6+ weeks", "more than 6 weeks", "at least 6 weeks", "minimum 6 weeks", "over 6 weeks",
    "6 weeks or more", "mindestens 6 Wochen", "más de 6 semanas", "plus de 6 semaines", "6週間以上",
    "up to 6 weeks", "within 6 weeks", "bis zu 6 Wochen",
])
def test_bounds_are_unknown(t):
    assert parse_lead_time(t) == (None, "weeks", "bound")


@pytest.mark.parametrize("t", ["32nd week", "32. Woche", "week 32", "semana 32", "第32週", "0 weeks", "14日", "納期 14日"])
def test_calendar_week_zero_and_bare_nichi_are_unknown(t):
    assert parse_lead_time(t).value is None


def test_non_exact_spec_labels_make_the_field_unknown():
    q = parse_quote(_doc(HEAD + "Short-circuit rating: 65 kA\nShort-circuit rating at 480 V: 25 kA\n"
                         "Voltage (secondary): 208 V\n"))
    assert q.ka is None and q.voltage is None
    got = {c.requirement: c.verdict for c in spec_check(q, SPEC)}
    assert got["min_ka"] == got["voltage"] == "unknown"
    q = parse_quote(_doc(HEAD + "Short-circuit rating: 65 kA\nVoltage: 480 V\n"))
    assert (q.ka.value, q.voltage.value) == (65, 480)


def test_currency_named_in_words_is_not_usd():
    assert parse_quote(_doc("All prices in Canadian dollars.\n" + HEAD)).mixed_currency
    assert not parse_quote(_doc(HEAD)).mixed_currency


@pytest.mark.parametrize(("s", "cur", "want"), [
    ("1.125", "USD", None), ("1,234", "EUR", None), ("1,125", "USD", 1125), ("1.234", "EUR", 1234),
    ("1,234.50", "USD", 1234.5), ("12,5", "EUR", 12.5),
])
def test_lone_separator_before_three_digits_needs_the_currencys_own(s, cur, want):
    n = parse_number(s, money=True, currency=cur)
    assert (None if n is None else float(n)) == want


def test_leader_line_with_ambiguous_group_is_unverified():
    with pytest.raises(ValueError):
        parse_quote(_doc("Cable 4/0 ..... $1.125\nTotal: $1.125\n"))


@pytest.mark.parametrize("s", [
    "We cannot make March 15.", "We can't make 2027-03-15.", "We are unable to ship on 2027-03-15.",
    "We will not ship on 2027-03-15.", "We won't deliver on 2027-03-15.", "No longer possible on 2027-03-15.",
    "No podemos entregar el 15 de marzo.", "Wir können nicht am 15.03.2027 liefern.",
    "Nous ne pouvons pas livrer le 15 mars.",
])
def test_negated_date_is_not_a_firm_promise(s):
    from keystone_agent.specialists.extract import commitment_hedges

    assert commitment_hedges(s)[0] == "conditional"


def test_currencyless_table_row_is_stray():
    assert stray_amounts("| Breakers | 10 | 1,200.00 | 12,000.00 |")
    assert not stray_amounts("| Item | Qty | Price | Total |")


@pytest.mark.parametrize(
    "t", ["approx. 8 weeks", "about 8 weeks", "8 weeks (estimated)", "8 semanas aprox", "~8 weeks"]
)
def test_hedged_lead_time_not_exact(t):
    assert parse_lead_time(t).value is None


@pytest.mark.parametrize("t", ["1 week", "1 Woche", "1 semana"])
def test_plain_week_is_a_duration(t):
    assert parse_lead_time(t).value == 1


@pytest.mark.parametrize("row", ["| Breakers | 10 | 8 weeks |", "| 26 24 13 | Switchboard |", "| Item | 2027-03-01 |"])
def test_table_row_without_money_is_not_stray(row):
    assert stray_amounts(row) == []


@pytest.mark.parametrize("row", [
    "| Bus rating | 3,000 A |", "| Bus rating | 3,000A |", "| Weight | 4,500 lb |", "| Interrupting | 65,000 AIC |",
    "| Cooling | 1,234,000 BTU/h |", "| Output | 12.50 kW |",
])
def test_table_row_with_a_technical_number_is_not_stray(row):
    assert stray_amounts(row) == []


@pytest.mark.parametrize("row", [
    "| Freight | 4,500 |", "| Freight | 4,500", "| Freight | 1,200.00 each |", "| Freight 3,000 A gear | 4,500 |",
    "| Credit | (1,200.00) |", "| Freight | 1,200.00 in total |", "| Net | 4,500 A/R |",
    "| Labor | 1,000 W/ install |",
])
def test_table_row_with_unmarked_money_stays_stray(row):
    assert stray_amounts(row) == [row]

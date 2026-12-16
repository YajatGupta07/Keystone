"""Unit normalisation (exact SI prefixes only). Ambiguous or inexact -> unknown."""

import pytest

from keystone_agent.specialists.procure import parse_quote, spec_check
from keystone_agent.specialists.readers import to_base_unit

SPEC = {"voltage": 480, "min_ka": 50, "max_weeks": 26, "min_kw": 3000}


def quote(extra_lines: str, delivery="Delivery: 20 weeks") -> dict:
    text = f"Package: P\n1. Unit - qty 1 @ $10.00 = $10.00\nTotal: $10.00\n{extra_lines}\n{delivery}\n"
    return {"id": "D", "party_id": "V", "package": "P", "kind": "quote", "text": text}


@pytest.mark.parametrize(("n", "u", "dim", "target", "want"), [
    ("65000", "A", "A", "kA", 65), ("65", "kA", "A", "kA", 65), ("0.48", "kV", "V", "V", 480),
    ("480", "V", "V", "V", 480), ("3", "MW", "W", "kW", 3000), ("3000", "kWe", "W", "kW", 3000),
    ("1,5", "kV", "V", "V", 1500),
])
def test_exact_si_conversions(n, u, dim, target, want):
    assert to_base_unit(n, u, dim, target) == want


@pytest.mark.parametrize(("n", "u", "dim", "target"), [
    ("1200", "TR", "W", "kW"), ("1200", "tons", "W", "kW"), ("65", "kA", "V", "V"), ("1,234", "kW", "W", "kW"),
    ("1.2.3", "kW", "W", "kW"),
])
def test_inexact_wrong_dimension_or_ambiguous_is_unknown(n, u, dim, target):
    assert to_base_unit(n, u, dim, target) is None


def test_quote_reads_kw_from_mw_and_checks_it():
    q = parse_quote(quote("Voltage: 480 V\nShort-circuit rating: 65000 A\nCapacity: 3.2 MW"))
    assert (q.voltage.value, q.ka.value, q.kw.value) == (480, 65, 3200)
    assert [c.verdict for c in spec_check(q, SPEC)] == ["pass"] * 4


def test_tons_of_refrigeration_are_never_compared_to_kw():
    q = parse_quote(quote("Capacity: 1200 TR"))
    assert q.kw is None and q.unread["min_kw"] == "Capacity: 1200 TR"
    check = spec_check(q, SPEC)[-1]
    assert (check.requirement, check.verdict, check.quote) == ("min_kw", "unknown", "Capacity: 1200 TR")


def test_min_kw_is_only_checked_when_the_spec_has_it():
    q = parse_quote(quote("Capacity: 3 MW"))
    assert len(spec_check(q, {k: v for k, v in SPEC.items() if k != "min_kw"})) == 3


def test_line_with_two_numbers_or_conflicting_lines_stays_unknown():
    q = parse_quote(quote("Voltage: 480 V, 3-phase\nShort-circuit rating: 65 kA\nShort-circuit rating: 42 kA"))
    assert q.voltage is None and q.ka is None and set(q.unread) == {"voltage", "min_ka"}

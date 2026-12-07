"""Lead-time phrasing in eight languages. Ranges, months and noise -> unknown, with the text kept."""

import pytest

from keystone_agent.specialists.procure import parse_quote, spec_check
from keystone_agent.specialists.readers import parse_lead_time

SPEC = {"voltage": 480, "min_ka": 50, "max_weeks": 26, "min_kw": 3000}


def quote(extra_lines: str, delivery="Delivery: 20 weeks") -> dict:
    text = f"Package: P\n1. Unit - qty 1 @ $10.00 = $10.00\nTotal: $10.00\n{extra_lines}\n{delivery}\n"
    return {"id": "D", "party_id": "V", "package": "P", "kind": "quote", "text": text}


@pytest.mark.parametrize(("text", "value", "unit"), [
    ("12 weeks", 12, "weeks"), ("12 Wochen ab Bestellung", 12, "weeks"), ("14 Tage", 2, "weeks"),
    ("10 semanas", 10, "weeks"), ("70 días", 10, "weeks"), ("16 semaines", 16, "weeks"),
    ("30 jours", 30, "days"), ("10 semanas desde la orden", 10, "weeks"), ("12 settimane", 12, "weeks"),
    ("14週間", 14, "weeks"), ("14日間", 2, "weeks"), ("10 सप्ताह", 10, "weeks"), ("6 हफ्ते", 6, "weeks"),
    ("100 days", 100, "days"), ("45 dias", 45, "days"),
])
def test_lead_time_languages(text, value, unit):
    assert parse_lead_time(text)[:2] == (value, unit)


@pytest.mark.parametrize(("text", "note"), [
    ("8-10 weeks", "range"), ("8 bis 10 Wochen", "range"), ("8 a 10 semanas", "range"), ("8〜10週間", "range"),
    ("3 months", "months"), ("3 Monate", "months"), ("3か月", "months"), ("2 mois", "months"),
    ("20 weeks from PO 4711", "ambiguous"), ("soon", "no number"),
])
def test_lead_time_ranges_months_and_noise_are_unknown(text, note):
    assert parse_lead_time(text) == (None, "weeks", note)


def test_lead_line_in_another_language_and_range_text_reaches_the_human():
    assert parse_quote(quote("", "Lieferzeit: 12 Wochen ab Bestellung")).weeks.value == 12
    q = parse_quote(quote("", "Lieferzeit: 8 bis 10 Wochen"))
    assert q.weeks is None and spec_check(q, SPEC)[2].quote == "Lieferzeit: 8 bis 10 Wochen"
    assert spec_check(q, SPEC)[2].verdict == "unknown"


def test_days_not_a_multiple_of_seven_stay_days_and_compare_exactly():
    q = parse_quote(quote("", "Delivery: 180 days"))
    assert (q.weeks.value, q.weeks.unit) == (180, "days")
    assert spec_check(q, SPEC)[2].verdict == "pass"  # 180 <= 26 x 7 = 182
    assert spec_check(parse_quote(quote("", "Delivery: 183 days")), SPEC)[2].verdict == "fail"
    assert parse_quote(quote("", "Delivery: 140 days")).weeks.value == 20


def test_months_make_the_lead_check_unknown_never_a_pass():
    q = parse_quote(quote("", "Delivery: 3 months"))
    assert spec_check(q, SPEC)[2].verdict == "unknown"


@pytest.mark.parametrize("t", ["35 business days", "35 working days", "35 días hábiles", "35営業日"])
def test_business_days_are_not_calendar_weeks(t):
    lt = parse_lead_time(t)
    assert lt.value is None and lt.note == "business days"

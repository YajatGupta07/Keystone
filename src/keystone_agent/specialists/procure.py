"""Procurement specialists (R72b): deterministic code over seed records, no model.

``parse_quote`` reads a quote letter with regexes; every value it extracts carries the verbatim
snippet it came from, and ``verify_parse`` checks (like ``extract.verify_quotes``) that each
snippet is a substring of the document and contains the number. Totals are computed here from
qty x unit price, never trusted from the letter. Prices live only in seed documents.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel

from keystone_agent.runtime.decisions import EvidenceRef

__all__ = [
    "BidRow",
    "Check",
    "Citation",
    "Fact",
    "LineItem",
    "QuoteParse",
    "VendorHit",
    "compare_bids",
    "find_vendors",
    "looks_like_quote",
    "parse_quote",
    "spec_check",
    "stray_amounts",
    "verify_parse",
]

_MONEY = r"\$(?P<{}>[\d,]+\.\d\d)"
_LINE = re.compile(
    r"^\s*\d+\.\s*(?P<desc>.+?)\s+-\s+qty\s+(?P<qty>\d+)\s*@\s*" + _MONEY.format("unit")
    + r"(?:\s*=\s*" + _MONEY.format("line") + r")?\s*$",
    re.MULTILINE,
)
_TOTAL = re.compile(r"^Total:\s*" + _MONEY.format("v") + r"\s*$", re.MULTILINE)
_VOLTAGE = re.compile(r"^Voltage:\s*(?P<v>\d+)\s*V\b.*$", re.MULTILINE)
_KA = re.compile(r"^Short-circuit rating:\s*(?P<v>\d+)\s*kA\b.*$", re.MULTILINE)
_WEEKS = re.compile(r"^Delivery:\s*(?P<v>\d+)\s*weeks?\b.*$", re.MULTILINE)
_NUM = re.compile(r"\d[\d,]*\.?\d*")


class Fact(BaseModel):
    value: float
    quote: str  # verbatim snippet of the document


class LineItem(BaseModel):
    description: str
    qty: int
    unit_price: float
    line_total_stated: float | None
    computed_total: float
    quote: str


class QuoteParse(BaseModel):
    doc_id: str
    party_id: str
    items: list[LineItem]
    stated_total: Fact | None
    computed_total: float
    voltage: Fact | None
    ka: Fact | None
    weeks: Fact | None
    other_totals: list[Fact] = []  # every further ``Total:`` line (a second figure is never ignored)


class Citation(BaseModel):
    ref: str  # "doc:<id>"
    quote: str


class BidRow(BaseModel):
    rank: int
    doc_id: str
    party_id: str
    computed_total: float | None
    stated_total: float | None
    flags: list[str]
    citations: list[Citation]
    lead_weeks: float | None = None  # the quote's own "Delivery: N weeks" line; None = not stated
    lead_quote: str | None = None


class Check(BaseModel):
    requirement: str  # voltage | min_ka | max_weeks
    verdict: Literal["pass", "fail", "unknown"]
    quote: str | None  # the quote's snippet; None when the quote does not state it
    spec_field: str
    spec_value: float


class VendorHit(BaseModel):
    vendor_id: str
    evidence: EvidenceRef


def _num(s: str) -> float:
    return float(s.replace(",", ""))


def _fact(rx: re.Pattern, text: str) -> Fact | None:
    m = rx.search(text)
    return Fact(value=_num(m.group("v")), quote=m.group(0).strip()) if m else None


def _single_fact(rx: re.Pattern, text: str) -> Fact | None:
    """The line's value, or None when a line holds more than one number (a range, phases,
    "100 kA at 240 V, 42 kA at 480 V") or the document has two lines that differ: a guessed
    value could pass the spec, so it is reported as not stated."""
    found = [(m.group(0).strip(), _num(m.group("v"))) for m in rx.finditer(text)]
    if len({v for _, v in found}) != 1 or any(len(re.findall(r"\d+", q)) != 1 for q, _ in found):
        return None
    return Fact(value=found[0][1], quote=found[0][0])


def _weeks_fact(text: str) -> Fact | None:
    return _single_fact(_WEEKS, text)


def find_vendors(store, equipment_class: str) -> list[VendorHit]:
    ids = sorted(p["id"] for p in store.query("party") if equipment_class in p.get("capabilities", []))
    return [VendorHit(vendor_id=i, evidence=EvidenceRef(kind="record", id=i)) for i in ids]


def parse_quote(doc: dict) -> QuoteParse:
    """Parse one quote document; raises ValueError if it has no line items or fails verification."""
    text = doc["text"]
    items = [
        LineItem(
            description=m.group("desc"), qty=int(m.group("qty")), unit_price=_num(m.group("unit")),
            line_total_stated=_num(m.group("line")) if m.group("line") else None,
            computed_total=round(int(m.group("qty")) * _num(m.group("unit")), 2),
            quote=m.group(0).strip(),
        )
        for m in _LINE.finditer(text)
    ]
    if not items:
        raise ValueError(f"{doc['id']}: no line items found")
    parse = QuoteParse(
        doc_id=doc["id"], party_id=doc["party_id"], items=items,
        stated_total=_fact(_TOTAL, text), computed_total=round(sum(i.computed_total for i in items), 2),
        voltage=_single_fact(_VOLTAGE, text), ka=_single_fact(_KA, text), weeks=_weeks_fact(text),
        other_totals=[Fact(value=_num(m.group('v')), quote=m.group(0).strip()) for m in _TOTAL.finditer(text)][1:],
    )
    problems = verify_parse(parse, text)
    if problems:
        raise ValueError(f"{doc['id']}: {'; '.join(problems)}")
    return parse


_MONEY_ANY = re.compile(r"[$€£]\s?\d|\b(?:USD|EUR|GBP|INR)\s?\d", re.IGNORECASE)


def looks_like_quote(text: str) -> bool:
    """A body with a line item or a ``Total:`` line (a second or late reply is read as a quote)."""
    return bool(_LINE.search(text) or _TOTAL.search(text))


def stray_amounts(text: str) -> list[str]:
    """Lines that state money but are neither a parsed line item nor the exact ``Total:`` line
    ("Freight: $48,000.00"): money the parser would otherwise drop silently (R75 review)."""
    return [
        ln.strip() for ln in text.splitlines()
        if _MONEY_ANY.search(ln) and not (_LINE.fullmatch(ln) or _TOTAL.fullmatch(ln))
    ]


def verify_parse(parse: QuoteParse, text: str) -> list[str]:
    """Every snippet must be verbatim in ``text`` and contain its number(s); returns the problems."""
    problems: list[str] = []

    def check(label: str, quote: str, values: list[float]) -> None:
        if quote not in text:
            problems.append(f"{label}: snippet not in the document")
            return
        found = {_num(n.rstrip(".,")) for n in _NUM.findall(quote)}
        problems.extend(f"{label}: {v} not in its snippet" for v in values if v not in found)

    for n, i in enumerate(parse.items, 1):
        stated = [] if i.line_total_stated is None else [i.line_total_stated]
        check(f"line {n}", i.quote, [i.qty, i.unit_price, *stated])
    for label in ("stated_total", "voltage", "ka", "weeks"):
        fact = getattr(parse, label)
        if fact is not None:
            check(label, fact.quote, [fact.value])
    for fact in parse.other_totals:
        check("other_total", fact.quote, [fact.value])
    return problems


def compare_bids(store, package: str) -> list[BidRow]:
    """Ranked table of the package's quotes, cheapest computed total first. A quote that fails
    parsing or verification is ranked last, flagged ``unverified``, with no total."""
    rows: list[BidRow] = []
    for doc in store.query("doc", package=package, kind="quote"):
        try:
            q = parse_quote(doc)
        except ValueError:
            rows.append(BidRow(rank=0, doc_id=doc["id"], party_id=doc["party_id"], computed_total=None,
                               stated_total=None, flags=["unverified"], citations=[]))
            continue
        flags = []
        if q.stated_total is not None and abs(q.stated_total.value - q.computed_total) >= 0.005:
            flags.append("stated_total_mismatch")
        if any(abs(t.value - (q.stated_total.value if q.stated_total else 0)) >= 0.005 for t in q.other_totals):
            flags.append("multiple_totals")
        if any(i.line_total_stated is not None and abs(i.line_total_stated - i.computed_total) >= 0.005
               for i in q.items):
            flags.append("line_total_mismatch")
        cites = [Citation(ref=f"doc:{doc['id']}", quote=i.quote) for i in q.items]
        if q.stated_total is not None:
            cites.append(Citation(ref=f"doc:{doc['id']}", quote=q.stated_total.quote))
        cites += [Citation(ref=f"doc:{doc['id']}", quote=t.quote) for t in q.other_totals]
        rows.append(BidRow(
            rank=0, doc_id=doc["id"], party_id=doc["party_id"], computed_total=q.computed_total,
            stated_total=q.stated_total.value if q.stated_total else None, flags=flags, citations=cites,
            lead_weeks=q.weeks.value if q.weeks else None, lead_quote=q.weeks.quote if q.weeks else None,
        ))
    rows.sort(key=lambda r: (r.computed_total is None, r.computed_total or 0.0, r.doc_id))
    return [r.model_copy(update={"rank": n}) for n, r in enumerate(rows, 1)]


def spec_check(quote: QuoteParse, spec: dict) -> list[Check]:
    """Pass/fail per requirement; a value the quote does not state is ``unknown``, never a pass."""
    plan = [
        ("voltage", quote.voltage, lambda v: v == spec["voltage"]),
        ("min_ka", quote.ka, lambda v: v >= spec["min_ka"]),
        ("max_weeks", quote.weeks, lambda v: v <= spec["max_weeks"]),
    ]
    return [
        Check(
            requirement=field, spec_field=field, spec_value=spec[field],
            verdict="unknown" if fact is None else ("pass" if ok(fact.value) else "fail"),
            quote=None if fact is None else fact.quote,
        )
        for field, fact, ok in plan
    ]

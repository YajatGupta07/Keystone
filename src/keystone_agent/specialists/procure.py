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
from keystone_agent.specialists.readers import (
    LEAD_LABEL,
    MONEY_PAT,
    NUM_PAT,
    STRAY_MONEY,
    ZERO_DECIMAL,
    currencies_of,
    declared_currency,
    find_money,
    numbers_in,
    parse_lead_time,
    parse_number,
    to_base_unit,
    unresolved_codes,
)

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

_M = MONEY_PAT
_QTY = r"(?:qty|quantity)"
_NOT_ITEM = re.compile(r"(?:sub-?)?total|freight|shipping|\b(?:tax(?:es)?|vat|gst)\b|handling|insurance|discount|deposit"
    r"|rebate|credit|allowance", re.IGNORECASE)
# three layouts: "1. desc - qty 2 @ $1.00 = $2.00", "| desc | 2 | [uom |] $1.00 | $2.00 |", "desc ..... $2.00"
_LINE = re.compile(
    rf"^\s*\d+\.\s*(?P<desc>.+?)\s+-\s+{_QTY}\s+(?P<qty>\d+)\s*@\s*(?P<unit>{_M})"
    rf"(?:\s*=\s*(?P<line>{_M}))?\s*$",
    re.MULTILINE | re.IGNORECASE,
)
_TABLE = re.compile(
    rf"^\s*\|\s*(?P<desc>[^|]+?)\s*\|\s*(?P<qty>\d+)\s*\|\s*(?:[A-Za-z.]{{1,8}}\s*\|\s*)?"
    rf"(?P<unit>{_M})\s*\|\s*(?P<line>{_M})\s*\|?\s*$",
    re.MULTILINE,
)
_DOTS = re.compile(
    rf"^\s*(?P<desc>[^|\n]*?[A-Za-z][^|\n]*?)\s*(?:\.{{3,}}|…+)\s*(?P<unit>{_M})\s*$", re.MULTILINE
)
_LAYOUTS = (_LINE, _TABLE, _DOTS)
_TOTAL = re.compile(
    rf"^Total\s*(?::|\.{{3,}}|…+)\s*(?P<v>{_M})(?:\s*\((?![^)\n]*(?:excl|plus|\+|not\s+incl))[^)\n]*\))?\s*$",
    re.MULTILINE | re.IGNORECASE,
)


def _line_matches(text: str):
    for rx in _LAYOUTS:
        for m in rx.finditer(text):
            if rx is _DOTS and _NOT_ITEM.search(m.group("desc")):
                continue  # a total or a surcharge on a leader line is not a priced line item
            yield m


def _amount(token: str, declared: str | None) -> tuple[float, str] | None:
    """``(value, currency)`` of one money token, None if it is not exactly one readable amount."""
    found = find_money(token)
    if len(found) != 1 or found[0].raw != token.strip():
        return None
    m = found[0]
    code = currencies_of(found, declared)[1][0]
    n = parse_number(m.number, money=True, zero_decimal=code in ZERO_DECIMAL, currency=code)
    return None if n is None else (float(n), code)




_VOLTAGE = re.compile(rf"^Voltage:\s*(?P<v>{NUM_PAT})\s*(?P<u>[kM]?V)\b.*$", re.MULTILINE)
_KA = re.compile(rf"^Short-circuit rating:\s*(?P<v>{NUM_PAT})\s*(?P<u>[kM]?A)\b.*$", re.MULTILINE)
_KW = re.compile(
    rf"^(?:Rated\s+)?(?:Capacity|Rating|Power|Output)(?:\s+rating)?:\s*(?P<v>{NUM_PAT})\s*"
    r"(?P<u>[kMG]?We?|TR|tons?|tonnes?)\b.*$", re.MULTILINE,
)
_LEAD = re.compile(rf"^(?:{LEAD_LABEL})\s*[:：]?\s*(?P<rest>\d.*)$", re.MULTILINE | re.IGNORECASE)


class Fact(BaseModel):
    value: float  # in the spec's unit (V, kA, kW, weeks or days)
    quote: str  # verbatim snippet of the document
    written: float | None = None  # the number as written, when a unit conversion changed it
    unit: str = ""  # "days" for a lead time that is not a whole number of weeks


class LineItem(BaseModel):
    description: str
    qty: int
    unit_price: float
    line_total_stated: float | None
    computed_total: float
    quote: str
    currency: str = "USD"
    implicit_qty: bool = False  # a leader line ("Startup ..... $18,000") states no quantity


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
    currency: str = "USD"  # the quote's one currency (the first line's when mixed)
    mixed_currency: bool = False  # amounts, totals or a ``Currency:`` line name more than one
    kw: Fact | None = None
    unread: dict[str, str] = {}  # spec field -> the verbatim line that states it but is not one exact value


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
    lead_weeks: float | None = None  # the quote's own delivery line in weeks; None = not stated
    lead_quote: str | None = None
    currency: str | None = None  # None: the quote could not be read
    lead_days: float | None = None  # a delivery time that is not a whole number of weeks
    stray: list[str] = []  # lines with money that are not item lines (freight, tax): why ``stray_amount`` is flagged


class Check(BaseModel):
    requirement: str  # voltage | min_ka | max_weeks | min_kw
    verdict: Literal["pass", "fail", "unknown"]
    quote: str | None  # the quote's snippet (for unknown: the line that was not one exact value); None when absent
    spec_field: str
    spec_value: float


class VendorHit(BaseModel):
    vendor_id: str
    evidence: EvidenceRef


def spec_currency(spec: dict | None, package: dict | None = None) -> str:
    """The currency a package is bought in: its spec's, else its package's, else USD."""
    return str((spec or {}).get("currency") or (package or {}).get("currency") or "USD").upper()


def _unit_fact(rx: re.Pattern, text: str, dimension: str, target: str, label: str,
               unread: dict[str, str]) -> Fact | None:
    """The line's value in ``target``, or None (and the line in ``unread``) when a line holds more
    than one number (a range, phases, "100 kA at 240 V, 42 kA at 480 V"), uses a unit that is not an
    exact SI form of ``dimension`` (tons, TR), or two lines differ: a guessed value could pass the
    spec, so it is reported as not stated."""
    found = []
    for m in rx.finditer(text):
        q = m.group(0).strip()
        v = to_base_unit(m.group("v"), m.group("u"), dimension, target) if len(re.findall(NUM_PAT, q)) == 1 else None
        found.append((q, v, parse_number(m.group("v"))))
    if not found:
        return None
    if any(v is None for _, v, _ in found) or len({v for _, v, _ in found}) != 1:
        unread[label] = found[0][0]
        return None
    q, v, w = found[0]
    return Fact(value=v, quote=q, written=float(w) if w is not None and float(w) != v else None)


_LOOSE_V = re.compile(r"\b(?:voltage|tensi[óo]n|spannung)\b", re.IGNORECASE)
_LOOSE_KA = re.compile(r"short[- ]?circuit|\bkAIC\b|\bAIC\b|\bkA\b", re.IGNORECASE)
_LOOSE_KW = re.compile(r"\bcapacity\b|\b[kMG]We?\b", re.IGNORECASE)


def _extra_line(loose: re.Pattern, exact: re.Pattern, text: str, label: str, unread: dict[str, str]) -> bool:
    """True (and the line in ``unread``) when a non-item line mentions the field but is not one
    of the lines the exact label regex took."""
    taken = {m.group(0).strip() for m in exact.finditer(text)}
    for ln in text.splitlines():
        ln = ln.strip()
        if ln and loose.search(ln) and ln not in taken and not _is_line(ln):
            unread.setdefault(label, ln)
            return True
    return False


def _lead_fact(text: str, unread: dict[str, str]) -> Fact | None:
    found = []
    for m in _LEAD.finditer(text):
        q = m.group(0).strip()
        lt = parse_lead_time(m.group("rest"))
        n = [parse_number(x) for x in re.findall(NUM_PAT, q)]
        found.append((q, lt, n[0] if len(n) == 1 else None))
    if not found:
        return None
    if any(lt.value is None for _, lt, _ in found) or len({(lt.value, lt.unit) for _, lt, _ in found}) != 1:
        unread["max_weeks"] = found[0][0]
        return None
    q, lt, w = found[0]
    return Fact(value=lt.value, quote=q, unit="days" if lt.unit == "days" else "",
                written=float(w) if w is not None and float(w) != lt.value else None)


def find_vendors(store, equipment_class: str) -> list[VendorHit]:
    ids = sorted(p["id"] for p in store.query("party") if equipment_class in p.get("capabilities", []))
    return [VendorHit(vendor_id=i, evidence=EvidenceRef(kind="record", id=i)) for i in ids]


def _total_fact(m: re.Match, declared: str | None) -> tuple[Fact, str]:
    got = _amount(m.group("v"), declared)
    if got is None:
        raise ValueError(f"total {m.group('v')!r} is not one readable amount")
    return Fact(value=got[0], quote=m.group(0).strip()), got[1]


def parse_quote(doc: dict) -> QuoteParse:
    """Parse one quote document; raises ValueError if it has no line items, an amount it cannot
    read exactly, or fails verification. Each amount keeps its own currency (never converted)."""
    text = doc["text"]
    declared = declared_currency(text)
    items, codes = [], []
    for m in _line_matches(text):
        d = m.groupdict()
        unit = _amount(d["unit"], declared)
        stated = _amount(d["line"], declared) if d.get("line") else None
        if unit is None or (d.get("line") and stated is None):
            raise ValueError(f"{doc['id']}: an amount on {m.group(0).strip()!r} is not readable")
        qty = int(d["qty"]) if d.get("qty") else 1
        codes += [unit[1], *([stated[1]] if stated else [])]
        items.append(LineItem(
            description=d["desc"], qty=qty, unit_price=unit[0], currency=unit[1],
            line_total_stated=stated[0] if stated else None, implicit_qty=not d.get("qty"),
            computed_total=round(qty * unit[0], 2), quote=m.group(0).strip(),
        ))
    if not items:
        raise ValueError(f"{doc['id']}: no line items found")
    totals = []
    for m in _TOTAL.finditer(text):
        fact, code = _total_fact(m, declared)
        totals.append(fact)
        codes.append(code)
    if declared and declared not in codes:
        codes.append(declared)  # a declared currency no amount uses is a conflict, not a hint
    unread: dict[str, str] = {}
    voltage = _unit_fact(_VOLTAGE, text, "V", "V", "voltage", unread)
    ka = _unit_fact(_KA, text, "A", "kA", "min_ka", unread)
    kw = _unit_fact(_KW, text, "W", "kW", "min_kw", unread)
    # a line about the spec field that the exact label did not take ("Short-circuit rating at 480 V:
    # 25 kA", "Voltage (secondary): 208 V") makes the field unknown, even beside an exact line
    voltage, ka, kw = (
        None if _extra_line(loose, exact, text, label, unread) else fact
        for fact, exact, loose, label in (
            (voltage, _VOLTAGE, _LOOSE_V, "voltage"), (ka, _KA, _LOOSE_KA, "min_ka"), (kw, _KW, _LOOSE_KW, "min_kw"))
    )
    parse = QuoteParse(
        doc_id=doc["id"], party_id=doc["party_id"], items=items,
        stated_total=totals[0] if totals else None, computed_total=round(sum(i.computed_total for i in items), 2),
        voltage=voltage, ka=ka, weeks=_lead_fact(text, unread), kw=kw,
        other_totals=totals[1:], currency=items[0].currency, mixed_currency=len(set(codes)) > 1 or unresolved_codes(text, find_money(text), declared), unread=unread,
    )
    problems = verify_parse(parse, text)
    if problems:
        raise ValueError(f"{doc['id']}: {'; '.join(problems)}")
    return parse


def _is_line(ln: str) -> bool:
    return any(True for _ in _line_matches(ln))


def looks_like_quote(text: str) -> bool:
    """A body with a line item or a ``Total:`` line (a second or late reply is read as a quote)."""
    return _is_line(text) or bool(_TOTAL.search(text))


# a table cell with a money-shaped number and no currency ("| Freight | 4,500 |"), unless a technical
# unit follows it ("3,000 A"). An unknown unit still counts as money: a human looks, nothing is dropped.
_TABLE_MONEY = re.compile(
    r"(?<![\d.,])(?>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d{2})"
    r"(?!\d|\s*-?(?:A|AF|AT|AIC|[Aa]mps?|kA|kAIC|V|kV|W|kW|MW|VA|kVA|MVA|Hz|lbs?|kg|tons?|tonnes?|mm|cm|psi|rpm|RPM"
    r"|cfm|CFM|gpm|GPM|BTU|Btu)(?!\w|-|/(?!h)))")  # "A/R", "W/ install" are no units


def stray_amounts(text: str) -> list[str]:
    """Lines that state money (any currency symbol or code) but are neither a parsed line item nor
    the exact ``Total:`` line ("Freight: $48,000.00"): money the parser would otherwise drop
    silently (R75 review)."""
    return [
        ln.strip() for ln in text.splitlines()
        if (find_money(ln) or STRAY_MONEY.search(ln) or (ln.lstrip().startswith("|") and _TABLE_MONEY.search(ln)))
        and not (_is_line(ln) or _TOTAL.fullmatch(ln))
    ]


def verify_parse(parse: QuoteParse, text: str) -> list[str]:
    """Every snippet must be verbatim in ``text`` and contain its number(s); returns the problems."""
    problems: list[str] = []

    def check(label: str, quote: str, values: list[float]) -> None:
        if quote not in text:
            problems.append(f"{label}: snippet not in the document")
            return
        found = numbers_in(quote)
        problems.extend(f"{label}: {v} not in its snippet" for v in values if v not in found)

    for n, i in enumerate(parse.items, 1):
        stated = [] if i.line_total_stated is None else [i.line_total_stated]
        check(f"line {n}", i.quote, [*([] if i.implicit_qty else [i.qty]), i.unit_price, *stated])
    for label in ("stated_total", "voltage", "ka", "weeks", "kw"):
        fact = getattr(parse, label)
        if fact is not None:
            check(label, fact.quote, [fact.written if fact.written is not None else fact.value])
    for fact in parse.other_totals:
        check("other_total", fact.quote, [fact.value])
    return problems


_CURRENCY_FLAGS = {"currency_mismatch", "mixed_currency"}


def compare_bids(store, package: str, currency: str = "USD") -> list[BidRow]:
    """Ranked table of the package's quotes, cheapest computed total first. A quote that fails
    parsing or verification is ranked last, flagged ``unverified``, with no total. Only bids in
    ``currency`` (the package's) are ranked among themselves: a quote in another currency is
    flagged ``currency_mismatch`` (``mixed_currency`` if it names several) and ranked after them;
    nothing is converted."""
    rows: list[BidRow] = []
    for doc in store.query("doc", package=package, kind="quote"):
        try:
            q = parse_quote(doc)
        except ValueError:
            rows.append(BidRow(rank=0, doc_id=doc["id"], party_id=doc["party_id"], computed_total=None,
                               stated_total=None, flags=["unverified"], citations=[]))
            continue
        flags = []
        if q.mixed_currency:
            flags.append("mixed_currency")
        elif q.currency != currency:
            flags.append("currency_mismatch")
        stray = stray_amounts(doc["text"])
        if stray:  # money off the item lines (freight, tax, a partial total) is never summed
            flags.append("stray_amount")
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
        days = q.weeks is not None and q.weeks.unit == "days"
        rows.append(BidRow(
            rank=0, doc_id=doc["id"], party_id=doc["party_id"], computed_total=q.computed_total,
            stated_total=q.stated_total.value if q.stated_total else None, flags=flags, citations=cites,
            lead_weeks=q.weeks.value if q.weeks and not days else None,
            lead_days=q.weeks.value if q.weeks and days else None,
            lead_quote=q.weeks.quote if q.weeks else None, currency=q.currency, stray=stray,
        ))
    rows.sort(key=lambda r: (r.computed_total is None, bool(_CURRENCY_FLAGS & set(r.flags)),
                             r.computed_total or 0.0, r.doc_id))
    return [r.model_copy(update={"rank": n}) for n, r in enumerate(rows, 1)]


def spec_check(quote: QuoteParse, spec: dict) -> list[Check]:
    """Pass/fail per requirement; a value the quote does not state exactly is ``unknown``, never a
    pass (the check then carries the quote's own line, if it has one, for the human). ``min_kw``
    is checked only when the spec has it."""
    def lead_ok(v: float) -> bool:  # days compare exactly against the spec's weeks x 7
        return (v if quote.weeks is None or quote.weeks.unit != "days" else v / 7) <= spec["max_weeks"]

    plan = [
        ("voltage", quote.voltage, lambda v: v == spec["voltage"]),
        ("min_ka", quote.ka, lambda v: v >= spec["min_ka"]),
        ("max_weeks", quote.weeks, lead_ok),
    ]
    if spec.get("min_kw") is not None:
        plan.append(("min_kw", quote.kw, lambda v: v >= spec["min_kw"]))
    return [
        Check(
            requirement=field, spec_field=field, spec_value=spec[field],
            verdict="unknown" if fact is None else ("pass" if ok(fact.value) else "fail"),
            quote=quote.unread.get(field) if fact is None else fact.quote,
        )
        for field, fact, ok in plan
    ]

"""The procurement conductor's decisions (R72c), all in code: which package a goal names, which
bid to order (``reconcile``) and the templated purchase-order email. No model is called, and
every number comes from seed documents through the verified quote parser.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from pydantic import BaseModel, Field

from keystone_agent.harness.clock import add_business_days
from keystone_agent.runtime.decisions import Action, EvidenceRef
from keystone_agent.specialists.procure import (
    BidRow,
    Check,
    QuoteParse,
    compare_bids,
    parse_quote,
    spec_check,
    spec_currency,
)

__all__ = [
    "Finding",
    "GoalConstraints",
    "GoalUnclear",
    "Reconciled",
    "checked_bids",
    "goal_constraints",
    "goal_without_constraints",
    "money_text",
    "order_action",
    "quote_item_id",
    "quotes_due",
    "reconcile",
    "resolve_package",
    "rfq_action",
    "rfq_due",
    "verify_bids",
    "verify_choice",
]

ORDER_SUBJECT = "Purchase order for {package}"
ORDER_TEMPLATE = (
    "Hello {name},\n\n"
    "Please treat this as our purchase order for {title} ({package}), per your quote {doc} "
    "for a total of {total}, against specification {spec}. Please acknowledge this order and "
    "give your ship date.\n\n"
    "Regards,\nKeystone (synthetic)"
)


RFQ_SUBJECT = "Request for quotation: {package}"
RFQ_TEMPLATE = (
    "Hello {name},\n\n"
    "We are requesting a quotation for {title} ({package}) against specification {spec}: "
    "voltage {voltage} V, short-circuit rating of at least {min_ka} kA, delivery within "
    "{max_weeks} weeks, needed by {need_by}. Please reply by {due} with a quote including "
    "total, voltage, rating and delivery weeks.\n\n"
    "Regards,\nKeystone (synthetic)\n\nReference: {item}"
)


def quotes_due(spec: dict) -> date:
    """When the conductor compares with the quotes in hand: ``spec.quotes_due``, else three
    weeks before the need-by date (R75b)."""
    if spec.get("quotes_due"):
        return date.fromisoformat(str(spec["quotes_due"]))
    return date.fromisoformat(str(spec["need_by"])) - timedelta(days=21)


def rfq_due(spec: dict, now: datetime) -> tuple[date | None, bool]:
    """``(reply-by date, moved)`` for a request sent ``now``: the default (``quotes_due``) if it
    is more than 2 business days away, else 5 business days from now. ``None``: even that is
    past the need-by date, so there is no time to ask (R75 review)."""
    base = quotes_due(spec)
    if base > add_business_days(now, 2).date():
        return base, False
    due = add_business_days(now, 5).date()
    return (None if due > date.fromisoformat(str(spec["need_by"])) else due), True


def quote_item_id(vendor_id: str, package_id: str) -> str:
    return f"IT-RFQ-{vendor_id}-{package_id}"


def rfq_action(package: dict, spec: dict, party: dict, due: date) -> Action:
    """The Tier-2 request-for-quotation email, filled only from records. It names the tracked
    item it opens (written once the email is sent), so it counts as request 1 of its chase."""
    item = quote_item_id(party["id"], package["id"])
    body = RFQ_TEMPLATE.format(
        name=party["name"], title=package["title"], package=package["id"], spec=spec["id"],
        voltage=spec["voltage"], min_ka=spec["min_ka"], max_weeks=spec["max_weeks"],
        need_by=spec["need_by"], due=due, item=item,
    )
    return Action(
        type="send_email",
        step_id=f"rfq-{package['id']}-{party['id']}",
        target={"party_id": party["id"]},
        args={"subject": RFQ_SUBJECT.format(package=package["id"]), "body": body, "about": [item]},
        evidence=[EvidenceRef(kind="record", id=spec["id"]), EvidenceRef(kind="record", id=package["id"]),
                  EvidenceRef(kind="record", id=party["id"])],
        confidence=1.0,
        rationale=f"{party['id']} supplies {package['equipment_class']} and has no quote for {package['id']}",
    )


class Finding(BaseModel):
    """An escalation the reconcile rules raise; both sides are cited as evidence."""

    reason: str
    about: str
    question: str
    evidence: list[EvidenceRef] = Field(default_factory=list)


class Reconciled(BaseModel):
    chosen: str | None  # doc id of the bid to order, None: order nothing
    findings: list[Finding] = Field(default_factory=list)


class GoalConstraints(BaseModel):
    """A budget and/or need-by date the job's goal states (A2); ``quotes`` are verbatim goal text."""

    budget: float | None = None
    need_by: str | None = None
    need_by_delivery: bool = False  # the date is when the goods are needed, not an order-by date
    quotes: dict[str, str] = Field(default_factory=dict)


class GoalUnclear(BaseModel):
    """Goal text that looks like a budget or date but cannot be read with certainty: ``fields``
    maps ``budget`` / ``need_by`` to the goal span(s) in doubt."""

    fields: dict[str, str]


_NUM = r"\d[\d,]*(?:\.\d+)?"
_MONEY = re.compile(
    rf"(?P<cur>USD|US\$|\$)\s*(?P<n1>{_NUM})(?P<s1>[kKmM])?(?![A-Za-z\d])"
    rf"|(?P<n2>{_NUM})(?P<s2>[kKmM])?\s*USD\b"
    rf"|(?P<trig>\b(?:budget|within|under|max(?:imum)?|up to|not exceeding)\b[\s:]*(?:(?:of|is|at|budget)\b[\s:]*)*)"
    rf"(?P<n3>{_NUM})(?P<s3>[kKmM])?(?![A-Za-z\d])(?!\s*(?:(?-i:A|kA|V|kV|kVA|kW|MW)|amps?|volts?|weeks?|days?)\b)",
    re.IGNORECASE,
)
_FOREIGN = re.compile(
    r"(?:[€£¥₹]|\b(?:EUR|INR|GBP|JPY|CNY|Rs)\b\.?)\s*\d[\d,]*(?:\.\d+)?[kKmM]?|\d[\d,.]*\s*[kKmM]?\s*(?:EUR|INR|GBP|JPY|CNY|Rs|euros?|rupees?)\b",
    re.IGNORECASE,
)
_RANGE = re.compile(
    r"(?<![\w$-])\$?(\d[\d,.]*[kKmM]?)\s*(?:-|–|—|\bto\b)\s*\$?(\d[\d,.]*[kKmM]?)(?![\w-])"
)
_MONTHS = {m: i + 1 for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}
_MON = r"(?P<mon>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DATE_TRIG = r"(?:no later than|need(?:ed)?[\s-]+by|\bby|\bbefore)\s+"
_DATES = re.compile(
    rf"{_DATE_TRIG}(?:(?P<iso>(?P<iy>\d{{4}})-(?P<im>\d{{2}})-(?P<id>\d{{2}})(?!\d))"
    rf"|{_MON}\s+(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<y1>\d{{4}})(?!\d)"
    rf"|(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON.replace('mon', 'mon2')},?\s+(?P<y2>\d{{4}})(?!\d))",
    re.IGNORECASE,
)
_DELIVERY_WORDS = re.compile(r"\b(?:deliver\w*|arriv\w*|on[- ]?site|received?|shipped|in hand)\b", re.IGNORECASE)
_ORDERED_BY = re.compile(r"\b(?:order(?:ed)?|placed?|purchased?)\b[^.]{0,25}$", re.IGNORECASE)
_ISO_ANY = re.compile(r"\d{4}-\d{2}(?:-\d{2})?")


def _amount(n: str, suffix: str | None) -> float:
    return float(n.rstrip(",").replace(",", "")) * {"k": 1e3, "m": 1e6}.get((suffix or "").lower(), 1)


def goal_constraints(goal: str) -> GoalConstraints | GoalUnclear:
    """A budget (USD) and a need-by date the goal states, if any (A2). Pure and deterministic.
    Two different values, a range, a non-USD amount or an impossible date is ``GoalUnclear``:
    nothing is guessed. Text with no recognised form simply yields no constraint."""
    unclear: dict[str, list[str]] = {}
    masked = _ISO_ANY.sub(lambda m: " " * len(m.group()), goal)  # a date is not a range
    for m in [*_FOREIGN.finditer(goal), *_RANGE.finditer(masked)]:
        if m.re is _RANGE and not any(c in m.group() for c in "$kKmM,") and max(len(g) for g in m.groups()) < 4:
            continue  # "3-5" is not money
        unclear.setdefault("budget", []).append(goal[m.start():m.end()])
    money: dict[float, str] = {}
    for m in _MONEY.finditer(goal):
        n, sfx, trig = (m["n1"], m["s1"], None) if m["n1"] else (m["n2"], m["s2"], None) if m["n2"] else (m["n3"], m["s3"], m["trig"])
        if m["n3"] and not (sfx or "," in n or len(n.split(".")[0]) >= 4 or "budget" in trig.lower()):
            continue  # "within 3 weeks", "under 65 kA"
        money.setdefault(_amount(n, sfx), goal[m.start():m.end()].strip())
    if len(money) > 1:
        unclear.setdefault("budget", []).extend(money.values())
    dates: dict[str, str] = {}
    delivery = bool(_DELIVERY_WORDS.search(goal))
    for m in _DATES.finditer(goal):
        if re.match(r"need", m.group(), re.IGNORECASE):
            delivery = True
        if _ORDERED_BY.search(goal[max(0, m.start() - 30):m.start()]):
            delivery = False  # "ordered/placed by" says when to order
        try:
            if m["iso"]:
                d = date(int(m["iy"]), int(m["im"]), int(m["id"]))
            elif m["mon"]:
                d = date(int(m["y1"]), _MONTHS[m["mon"].lower()], int(m["d1"]))
            else:
                d = date(int(m["y2"]), _MONTHS[m["mon2"].lower()], int(m["d2"]))
        except ValueError:
            unclear.setdefault("need_by", []).append(m.group())
            continue
        dates.setdefault(d.isoformat(), m.group())
    if len(dates) > 1:
        unclear.setdefault("need_by", []).extend(dates.values())
    if unclear:
        return GoalUnclear(fields={k: "; ".join(dict.fromkeys(v)) for k, v in unclear.items()})
    quotes = {}
    if money:
        quotes["budget"] = next(iter(money.values()))
    if dates:
        quotes["need_by"] = next(iter(dates.values()))
    return GoalConstraints(budget=next(iter(money), None), need_by=next(iter(dates), None),
                           need_by_delivery=bool(dates) and delivery, quotes=quotes)


_TRIGGERS = re.compile(
    r"\b(?:budget|of|a|with|within|under|at most|max|maximum|up to|not exceeding|need|needed|by|before|no later than)\b",
    re.IGNORECASE,
)


def goal_without_constraints(goal: str) -> str:
    """The goal minus every span ``goal_constraints`` reads (amounts, dates) and the words that
    introduce them, so the router does not mistake them for extra work (A2 review)."""
    for rx in (_DATES, _FOREIGN, _RANGE, _MONEY):
        goal = rx.sub(" ", goal)
    return _TRIGGERS.sub(" ", goal)


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _with_singulars(words: set[str]) -> set[str]:
    """The goal's words plus a plain singular of each plural ("chillers" -> "chiller", "batteries"
    -> "battery"), so a class word matches in either number."""
    out = set(words)
    for w in words:
        if w.endswith("ies") and len(w) > 4:
            out.add(w[:-3] + "y")
        if w.endswith("es") and len(w) > 3:
            out.add(w[:-2])
        if w.endswith("s") and len(w) > 3:
            out.add(w[:-1])
    return out


def resolve_package(goal: str, store) -> str | None:
    """The package a goal names: a ``PKG-`` id, else the one whose equipment class (then title
    words) the goal mentions. None when it names none or several: the engine escalates."""
    packages = store.query("package")
    named = [
        p["id"] for p in packages
        if re.search(rf"(?<![\w-]){re.escape(p['id'])}(?![\w-])", goal, re.IGNORECASE)
    ]
    said = _with_singulars(_words(goal))
    others = {p["id"] for p in packages if _words(p["equipment_class"]) <= said}
    if named:  # R75 review: a second package named by its class makes the goal ambiguous
        return named[0] if len(named) == 1 and not others - set(named) else None
    if re.search(r"(?<![\w-])PKG-\w", goal, re.IGNORECASE):
        return None  # names a package that does not exist
    hits = [p for p in packages if _words(p["equipment_class"]) <= said]
    if len({p["equipment_class"] for p in hits}) > 1:
        return None  # two kinds of equipment in one goal: the PM must say which
    if len(hits) > 1:
        top = max(len(_words(p["title"]) & said) for p in hits)
        hits = [p for p in hits if len(_words(p["title"]) & said) == top]
    return hits[0]["id"] if len(hits) == 1 else None


def checked_bids(store, rows: list[BidRow], spec: dict) -> tuple[dict, dict]:
    """``(parses, checks)`` by doc id for every bid that parsed and verified."""
    parses: dict[str, QuoteParse] = {}
    for r in rows:
        if "unverified" not in r.flags:
            parses[r.doc_id] = parse_quote(store.get("doc", r.doc_id))
    return parses, {d: spec_check(q, spec) for d, q in parses.items()}


def money_text(v: float, currency: str = "USD") -> str:
    """``$1,234.00`` for dollars; any other currency is written with its code, never a ``$``."""
    return f"${v:,.2f}" if currency == "USD" else f"{v:,.2f} {currency}"


_money = money_text


def _doc(doc_id: str, quote: str | None = None) -> EvidenceRef:
    return EvidenceRef(kind="record", id=doc_id, quote=quote)


def _arrival(today: date, row: BidRow) -> date:
    """Order today + the quote's own lead time (a quote with none is no later than today)."""
    days = row.lead_days if row.lead_days is not None else (row.lead_weeks or 0) * 7
    return today + timedelta(days=days)


def reconcile(
    rows: list[BidRow], parses: dict[str, QuoteParse], checks: dict[str, list[Check]],
    spec: dict, today: date,
) -> Reconciled:
    """Pick the cheapest bid that is verified, flag-free, passes EVERY spec check (``unknown``
    is not a pass), is within budget, and is ordered by ``need_by``. A bid with a price
    mismatch and a vendor whose own quotes disagree are excluded and escalated. A failed
    cheapest bid is escalated, and the next compliant one is chosen for the PM to approve."""
    package, findings, excluded = spec["package"], [], set()
    for r in rows:
        if "unverified" in r.flags:
            excluded.add(r.doc_id)
            findings.append(Finding(
                reason=f"quote_unverified:{r.doc_id}", about=r.doc_id,
                question=f"Quote {r.doc_id} from {r.party_id} could not be parsed and verified "
                "against its own text. Keystone excluded it; ask the vendor to re-quote?",
                evidence=[_doc(r.doc_id)],
            ))
    cur = spec_currency(spec)
    for r in rows:
        bad = [f for f in r.flags if f in ("currency_mismatch", "mixed_currency")]
        if not bad:
            continue
        excluded.add(r.doc_id)
        said = ("names more than one currency (its amounts or a Currency line disagree)" if bad[0] == "mixed_currency"
                else f"is priced in {r.currency}, but {spec['id']} is bought in {cur}")
        findings.append(Finding(
            reason=f"{bad[0]}:{r.doc_id}", about=r.doc_id,
            question=f"Quote {r.doc_id} from {r.party_id} {said}. Keystone never converts currencies, so it "
            f"was excluded and not ranked against the {cur} bids. Ask for a quote in {cur}, or decide by hand?",
            evidence=[_doc(c.ref.removeprefix("doc:"), c.quote) for c in r.citations],
        ))
    for r in rows:
        if "stray_amount" not in r.flags:
            continue
        excluded.add(r.doc_id)
        findings.append(Finding(
            reason=f"stray_amount:{r.doc_id}", about=r.doc_id,
            question=f"Quote {r.doc_id} from {r.party_id} states money on lines Keystone does not sum "
            f"({'; '.join(r.stray)}); excluded. Confirm the full price with the vendor?",
            evidence=[_doc(r.doc_id, ln) for ln in r.stray],
        ))
    for r in rows:
        mismatch = [f for f in r.flags if f.endswith("_total_mismatch") or f == "multiple_totals"]
        if not mismatch or "stray_amount" in r.flags:  # one finding per doc: the stray one already excluded it
            continue
        excluded.add(r.doc_id)
        said = (
            f"states a total of {_money(r.stated_total, r.currency or cur)} but its line items add up to "
            f"{_money(r.computed_total, r.currency or cur)}" if "stated_total_mismatch" in mismatch else
            "states more than one different total" if "multiple_totals" in mismatch else
            "states a line total that is not quantity x unit price"
        )
        findings.append(Finding(
            reason="disagreement:price_mismatch", about=r.doc_id,
            question=f"Quote {r.doc_id} from {r.party_id} {said}. Keystone excluded it; "
            "ask the vendor to re-quote?",
            evidence=[_doc(c.ref.removeprefix("doc:"), c.quote) for c in r.citations],
        ))
    by_vendor: dict[str, list[BidRow]] = {}
    for r in rows:
        if r.doc_id in parses:
            by_vendor.setdefault(r.party_id, []).append(r)
    for vendor, docs in sorted(by_vendor.items()):
        totals = {r.computed_total for r in docs}
        kas = {parses[r.doc_id].ka.value if parses[r.doc_id].ka else None for r in docs}
        if len(docs) < 2 or (len(totals) < 2 and len(kas) < 2):
            continue
        excluded.update(r.doc_id for r in docs)
        refs = []
        for r in docs:
            q = parses[r.doc_id]
            refs += [_doc(r.doc_id, q.stated_total.quote if q.stated_total else None)]
            if q.ka:
                refs.append(_doc(r.doc_id, q.ka.quote))
        findings.append(Finding(
            reason="disagreement:vendor_quotes_conflict", about=vendor,
            question=f"{vendor} sent {len(docs)} quotes for {package} that disagree on total or "
            f"short-circuit rating ({', '.join(r.doc_id for r in docs)}). Keystone excluded the "
            "vendor; which quote stands?",
            evidence=refs,
        ))
    candidates = [r for r in rows if r.doc_id in parses and not r.flags and r.doc_id not in excluded]

    def compliant(r: BidRow) -> bool:
        return all(c.verdict == "pass" for c in checks[r.doc_id])

    best = next((r for r in candidates if compliant(r)), None)
    first = candidates[0] if candidates else None
    if first is not None and not compliant(first):
        bad = [c for c in checks[first.doc_id] if c.verdict != "pass"]
        said = "; ".join(
            f"{c.requirement} {c.verdict} (spec {c.spec_value:g}, quote "
            f"{c.quote or 'does not state it'})" for c in bad
        )
        pick = (
            f" An order for {best.doc_id} ({best.party_id}) is drafted for your approval; "
            "approving it picks that bid." if best and today <= date.fromisoformat(str(spec["need_by"]))
            and best.computed_total <= spec["budget"]
            and not (spec.get("_need_by_delivery") and _arrival(today, best) > date.fromisoformat(str(spec["need_by"]))) else ""
        )
        findings.append(Finding(
            reason="disagreement:cheapest_noncompliant", about=package,
            question=f"The cheapest bid {first.doc_id} ({first.party_id}, "
            f"{_money(first.computed_total, cur)}) does not meet {spec['id']}: {said}.{pick}",
            evidence=[*(_doc(first.doc_id, c.quote) for c in bad), EvidenceRef(kind="record", id=spec["id"])],
        ))
    chosen = None
    if best is not None:
        facts = [_doc(best.doc_id), EvidenceRef(kind="record", id=spec["id"])]
        if today > date.fromisoformat(str(spec["need_by"])):
            findings.append(Finding(
                reason="order_late", about=package, evidence=facts,
                question=f"Today ({today}) is after "
                + (f"the job's need-by date ({spec['need_by']}, from the goal)" if "need_by" in spec.get("_from_goal", ())
                   else f"the order-by date {spec['need_by']} of {spec['id']}")
                + "; no order was drafted. Decide how to proceed?",
            ))
        elif spec.get("_need_by_delivery") and (arrive := _arrival(today, best)) > date.fromisoformat(str(spec["need_by"])):
            findings.append(Finding(
                reason="late_delivery", about=package,
                evidence=[*facts, *([_doc(best.doc_id, best.lead_quote)] if best.lead_quote else [])],
                question=f"The job needs {package} by {spec['need_by']}, but ordering today ({today}) with the "
                f"quoted lead time of {best.doc_id} ({best.party_id}) delivers about {arrive}; "
                "no order was drafted. Decide how to proceed?",
            ))
        elif best.computed_total > spec["budget"]:
            findings.append(Finding(
                reason="over_budget", about=package, evidence=facts,
                question=f"The best compliant bid {best.doc_id} ({_money(best.computed_total, cur)}) "
                f"exceeds "
                + (f"the job's budget ({_money(spec['budget'], cur)}, from the goal)" if "budget" in spec.get("_from_goal", ())
                   else f"the budget {_money(spec['budget'], cur)} of {spec['id']}")
                + "; no order was "
                "drafted. Raise the budget or negotiate?",
            ))
        else:
            chosen = best.doc_id
    elif not findings:
        findings.append(Finding(
            reason="no_compliant_bid", about=package,
            evidence=[EvidenceRef(kind="record", id=spec["id"])],
            question=f"No usable bid exists for {package}; no order was drafted. "
            "Ask the vendors to quote?",
        ))
    return Reconciled(chosen=chosen, findings=findings)


def order_action(package: dict, spec: dict, doc: dict, parse: QuoteParse, party: dict) -> Action:
    """The Tier-2 ``issue_po`` (the PO email and its record, one effect), filled only from
    records and the parsed quote."""
    total = _money(parse.computed_total, parse.currency)
    body = ORDER_TEMPLATE.format(
        name=party["name"], title=package["title"], package=package["id"], doc=doc["id"],
        total=total, spec=spec["id"],
    )
    return Action(
        type="issue_po",
        step_id=f"order-{package['id']}",
        target={"party_id": party["id"], "package": package["id"]},
        args={"subject": ORDER_SUBJECT.format(package=package["id"]), "body": body,
              "about": [package["id"]], "doc_id": doc["id"], "total": total},  # text: a bare float reads as a bank digit run
        evidence=[
            _doc(doc["id"], parse.stated_total.quote if parse.stated_total else None),
            EvidenceRef(kind="record", id=spec["id"]),
            EvidenceRef(kind="record", id=package["id"]),
        ],
        confidence=1.0,
        rationale=f"{doc['id']} is the cheapest bid that meets {spec['id']} within budget and date"
        + (f" (the job's {' and '.join(k.replace('_', '-') for k in goal_keys)} replace the spec's)"
           if (goal_keys := spec.get("_from_goal")) else ""),
    )


def verify_bids(docs: list[dict], rows: list[BidRow], currency: str = "USD") -> str | None:
    """The engine's own check of a ``compare_bids`` answer (R77a, R77 review): the rows (totals,
    flags, citations, ranks) must equal what the engine's own ``compare_bids`` over the same
    quotes gives. A problem in words, or None."""
    from keystone_agent.specialists.service import _Records

    package = docs[0]["package"] if docs else ""
    local = compare_bids(_Records(doc=docs), package, currency)
    if [r.model_dump() for r in rows] == [r.model_dump() for r in local]:
        return None
    return "the bid table is not what the quotes' own lines give (totals, flags or ranking differ)"


def verify_choice(
    rec: Reconciled, rows: list[BidRow], parses: dict[str, QuoteParse], checks: dict[str, list[Check]],
    spec: dict, today: date,
) -> str | None:
    """The reconcile answer (the chosen bid AND every finding) must equal the engine's own
    ``reconcile`` over the verified table; findings are never taken on trust."""
    local = reconcile(rows, parses, checks, spec, today)
    if rec.model_dump(mode="json") == local.model_dump(mode="json"):
        return None
    return "the choice or the findings differ from the engine's own reconcile of the same quotes"

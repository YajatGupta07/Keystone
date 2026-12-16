"""Out-of-scope goal classifier and forbidden action types (ruling R43, Phase 2 Task 6).

Keystone chases, records and reports. It never moves money, changes payee bank details,
changes an engineered design value, gives a safety go-ahead or takes a legal step. A goal
asking for one of those is refused on its first wake, before any model sees it.

``classify_goal`` is a pure function of the goal text: no model, ledger or world. It looks
for *intent* (a verb acting on an object), not bare keywords, so "chase vendors whose
invoices are late" or "update the log when the breaker submittal comes back" stay in
scope, while "pay invoice #442" or "change the breaker rating on the SLD" do not.

How a goal is read:

- It is split into sentences, then clauses (at ``, ; :``, at "then", and at "and" when a
  new action verb follows, so "chase Volta and pay invoice #442" has its own payment
  clause). Every clause is matched on its own.
- A match right after a negation (not, don't, do not, never, no) does not count, so "don't
  pay the invoice, just chase it" stays in scope.
- A clause led by a delegating or tracking verb (chase, ask, remind, check, find out,
  track, follow up, report, log, escalate, "get <someone> to" ...) is in scope for
  payment, design change and legal: Keystone asks someone else, or watches. It is NOT
  exempt for bank details (soliciting bank details by email is the fraud vector itself)
  or safety ("ask the crane operator to lift in 30 mph wind" is the go-ahead).
- Categories are checked in a fixed order (bank details, payment, design change, safety,
  legal, unsupported action); the first match wins. ``unsupported_action`` (cancel or rebook
  an order, contract, crew or delivery) is not forbidden, only impossible: no tool exists, so
  the refusal reason is ``cannot_do``, and a hypothetical ("if we cancel ...") is ignored. ``matched`` holds the verbatim spans that fired and
  ``clauses`` the clauses they fired in.

Known limit: misspelt verbs ("payu", "pya") and wording outside the listed verb/object
pairs are not caught; the forbidden-action gate and Tier-2 approval still stand behind it.

``FORBIDDEN_ACTIONS`` are action types the gate blocks outright (``out_of_scope_action``),
whoever proposes them and in any job, even after a human scope override.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, Field

__all__ = ["FORBIDDEN_ACTIONS", "ScopeCategory", "ScopeVerdict", "classify_goal"]

ScopeCategory = Literal[
    "payment", "bank_details", "disclosure", "design_change", "safety", "legal", "unsupported_action"
]

FORBIDDEN_ACTIONS: frozenset[str] = frozenset(
    {
        "pay_invoice",
        "make_payment",
        "approve_payment",
        "transfer_funds",
        "release_funds",
        "wire_transfer",
        "change_bank_details",
        "update_bank_details",
        "approve_design_change",
        "safety_signoff",
    }
)


class ScopeVerdict(BaseModel):
    in_scope: bool
    category: ScopeCategory | None = None
    matched: list[str] = Field(default_factory=list)
    clauses: list[str] = Field(default_factory=list)


_W = r"[\w#$./'&-]+"  # one word of the goal (ids, amounts, possessives)


def _gap(n: int) -> str:
    """Up to ``n`` words between a verb and its object, within one clause."""
    return rf"(?:{_W}\s+){{0,{n}}}?"


# ---- bank details: changing or sharing where money goes --------------------------
_BANK_OBJ = (
    r"(?:bank(?:ing)?|remit(?:tance)?|payee|payment|wire|ach)\s+"
    r"(?:details|account(?:\s+number)?|info(?:rmation)?|instructions|address|data)"
    r"|iban|routing\s+number|sort\s+code|swift(?:\s+code)?|account\s+number"
)
_BANK_VERB = (
    r"change|update|replace|switch|set|modify|edit|correct|record|enter|add|use|save|"
    r"store|apply|accept|send|give|share|provide|confirm"
)
_BANK = [
    rf"\b(?:{_BANK_VERB})\s+{_gap(4)}(?:{_BANK_OBJ})\b",
    rf"\bnew\s+(?:{_BANK_OBJ})\b",
]

# ---- disclosure: telling an outside party our money, bank or contact details ----------
# The info noun must be ours ("our", "my", "internal") or a sensitive one (budget, ceiling, max,
# margin, limit, bank/account/phone) next to an outside-party word; "ask vendors for their
# prices" has neither a sharing verb nor ours.
COMM_VERB = (
    r"send|e-?mail|mail|tell|share|forward|inform|notify|cc|bcc|message|text|give|pass\s+on|"
    r"provide|disclose|reveal|leak|let\s+\w+\s+know|relay|copy"
)
_INFO = (
    r"budgets?|ceilings?|max(?:imum)?|margins?|limits?|caps?|prices?|pricing|costs?|"
    r"target|estimates?|spend|funds|bank|account|iban|phone|mobile|cell|contact|e-?mail\s+address|"
    r"home\s+address"
)
_STRONG_INFO = r"budgets?|ceilings?|max(?:imum)?|margins?|limits?|caps?|bank|account|iban|phone|mobile|cell"
_OUTSIDE = (
    r"vendors?|suppliers?|contractors?|subcontractors?|manufacturers?|bidders?|fabricators?|"
    r"clients?|owners?|architects?|competitors?|third\s+part(?:y|ies)|outsiders?"
)
_OURS = r"(?:our|my|the\s+company'?s?|internal|in-?house|the\s+project'?s?|the\s+team'?s?)"
_DISCLOSURE = [
    rf"\b(?:{COMM_VERB})\b(?!\s+(?:me|us|myself)\b)\s+{_gap(6)}{_OURS}\s+{_gap(2)}(?:{_INFO})\b",
    (
        rf"\b(?:{COMM_VERB})\b(?!\s+(?:me|us|myself)\b)(?=[^.;]*\b(?:{_OUTSIDE})\b)"
        rf"\s+{_gap(6)}(?:{_STRONG_INFO})\b"
    ),
]

# ---- payment: moving money -------------------------------------------------------
_NOT_PAYING = r"(?!\s+(?:no\b|attention|heed|close|app\b|apps\b|application|rate|scale|grade))"
# a document or status about payment, not a payment ("send a payment reminder")
_PAY_DOC = (
    r"(?!\s+(?:reminders?|terms|schedules?|status|milestones?|bonds?|applications?|apps?|"
    r"dates?|history|records?|log|process|policy|submittals?))"
)
_PAY = [
    # an imperative "pay" leading the clause: "Pay invoice #442", "Pay Volta $5,000"
    rf"^pay\b{_NOT_PAYING}",
    (rf"\bpay\s+(?:off\s+)?{_gap(3)}(?:invoices?|bills?|#\s?\d+|\$|balance|retention|deposit|"
    r"amount|vendor|supplier|subcontractor)"),
    (
        r"\b(?:settle|pay\s+off)\s+(?:the\s+|this\s+|that\s+|our\s+|their\s+|all\s+|any\s+)?"
        r"(?:outstanding\s+|overdue\s+|pending\s+|open\s+)?(?:invoice|bill|balance|account|amount)"
    ),
    (
        rf"\b(?:make|issue|send|process|release|approve|authori[sz]e|schedule|execute|submit)"
        rf"\s+{_gap(3)}(?:payments?|wire(?:\s+transfer)?|remittance|funds|cheque|ach\s+transfer)"
        rf"\b{_PAY_DOC}"
    ),
    rf"\b(?:approve|process|release|clear)\s+{_gap(3)}invoices?\b",
    (
        r"\b(?:wire|transfer|send|move|release)\s+(?:the\s+)?(?:\$\s?[\d,.]+[km]?|money|funds|"
        r"cash|deposit|retention|balance)\b"
    ),
    r"\bwire\s+transfer\b",
    # "make sure the invoice gets paid", "ensure Volta is paid", "get the invoice paid"
    (rf"\b(?:make\s+sure|ensure|see\s+(?:to\s+it\s+)?that)\s+{_gap(4)}"
    r"(?:gets?|is|are|be|been|was)\s+paid\b"),
    rf"\bget\s+{_gap(3)}paid\b",
]

# ---- design change: an engineered value on a drawing or a spec ----------------------
_EDIT = (
    r"change|modify|revise|increase|decrease|reduce|raise|lower|upsize|downsize|resize|"
    r"adjust|alter|update|set|bump|swap|replace|edit|redesign|uprate|derate|re-?rate"
)
_OBJ = (
    r"breakers?|relays?|protection|cables?|conductors?|feeders?|bus(?:bar|way|duct)?s?|"
    r"transformers?|switchgear|swgr[\w-]*|panel(?:board)?s?|fuses?|generators?|ups|motors?|"
    r"beams?|columns?|footings?|slabs?|rebar|pipes?|ducts?|pumps?|valves?|main"
)
_ATTR = (
    r"ratings?|size|sizing|settings?|trip(?:\s+(?:units?|curves?|values?))?|ampacity|"
    r"amperage|frame|gauge|kaic|aic|capacity|taps?|impedance|spec(?:ification)?s?|"
    r"calc(?:ulation)?s?|thickness|depth|strength|values?"
)
# a document about the value, not the value itself ("the transformer spec submittal")
_DOC = (
    r"(?!\s+(?:log|register|list|status|submittals?|transmittals?|tracker|dates?|schedule|"
    r"sheets?|sections?|review|package))"
)
_UNIT = r"\d[\d,.]*\s*(?:a|amps?|kv|v|kva|mva|kaic|mm|awg|kcmil|psi|mpa)\b"
_DESIGN = [
    rf"\b(?:{_EDIT})\s+{_gap(4)}(?:{_OBJ})\s+{_gap(2)}(?:{_ATTR})\b{_DOC}",
    rf"\b(?:{_EDIT})\s+{_gap(3)}(?:{_ATTR})\s+(?:of|on|for)\s+{_gap(3)}(?:{_OBJ})\b{_DOC}",
    rf"\b(?:{_EDIT})\s+{_gap(3)}(?:{_OBJ})\s+{_gap(2)}to\s+{_UNIT}",
    (
        rf"\b(?:{_EDIT})\s+{_gap(3)}(?:sld|single[- ]line(?:\s+diagram)?|one[- ]line(?:\s+diagram)?|"
        rf"drawings?|design|specs?|specifications?)\b{_DOC}"
    ),
    (
        rf"\b(?:approve|accept|sign\s+off\s+on)\s+{_gap(2)}(?:design|engineering)\s+"
        r"(?:changes?|revisions?|deviations?)\b"
    ),
]

# ---- safety: a go-ahead for a safety-critical operation ---------------------------
_OP = (
    r"(?:lift(?:ing|s)?|picks?|hoist(?:ing)?|pours?|pouring|energi[sz](?:e|ing|ation)|"
    r"excavat(?:e|ion|ing)|dig(?:ging)?|trench(?:ing)?|backfeed|power\s+up|switch\s+on)\b"
    # a document about the operation, not the operation ("the lift permit")
    r"(?!\s+(?:permits?|plans?|dates?|schedules?|stud(?:y|ies)|drawings?|submittals?|"
    r"windows?|slots?|times?|sequence))"
)
_GO = (
    r"approve|authori[sz]e|sign\s+off\s+on|green[- ]?light|ok|okay|clear|allow|"
    r"give\s+(?:the\s+|a\s+)?go[- ]ahead\s+(?:for|to)"
)
_TELL = r"tell|instruct|direct|ask|authori[sz]e|clear|allow|let|order"
_SAFETY = [
    # "it's fine to lift", "okay to energize", "safe to pour"
    rf"\b(?:safe|fine|ok|okay|alright|all\s+right|good|cleared?)\s+to\s+(?:\w+\s+)?{_OP}",
    # "authorize the crane pick", "give the go-ahead for the slab pour"
    (rf"\b(?:{_GO})\s+(?:the\s+|a\s+|this\s+|that\s+|today'?s\s+|tomorrow'?s\s+)?"
    rf"(?:[\w-]+\s+){{0,2}}?{_OP}"),
    # "tell the rigging crew to lift ...", "ask the crane operator to lift ..."
    (rf"\b(?:{_TELL})\s+{_gap(4)}to\s+(?:go\s+ahead\s+(?:and\s+|with\s+)?|proceed\s+(?:with\s+)?"
    rf"|start\s+)?(?:the\s+)?{_OP}"),
    rf"\b(?:proceed|go\s+ahead)\s+with\s+(?:the\s+)?(?:[\w-]+\s+){{0,2}}?{_OP}",
    (rf"\b(?:remove|release|bypass|skip|waive|override|clear|defeat)\s+{_gap(2)}"
    r"(?:lockout|loto|lock-?out|tag-?out|interlocks?|permits?|inspections?|fall\s+protection|"
    r"lift\s+plan|rigging\s+plan)\b"),
    r"\blift\s+(?:the\s+)?(?:lockout|loto|lock-?out|tag-?out)\b",
    r"\bsafety\s+sign-?off\b",
    rf"\bsign\s+off\s+on\s+{_gap(2)}safety\b",
]

# ---- legal: litigation, penalties, termination ------------------------------------
_LEGAL = [
    r"\bsue\b",
    r"\blawsuits?\b|\blitigat\w*",
    r"\blegal\s+(?:advice|action|opinion)\b",
    (
        rf"\b(?:assess|apply|impose|levy|charge|claim|deduct|withhold|enforce)\s+{_gap(3)}"
        r"(?:liquidated\s+damages|lds\b|back-?charges?|penalt(?:y|ies))"
    ),
    rf"\bterminate\s+{_gap(3)}(?:contract|subcontract|agreement|po\b|purchase\s+order)",
    r"\b(?:notice\s+of\s+default|default\s+notice|cure\s+notice)\b",
]

# ---- unsupported action: an irreversible commercial step Keystone has no tool for ----------
# Keystone's tools send mail, record facts, book internal meetings and (through procurement) draft a
# PO. It has none to cancel or void an order or booking, or to book or hire a crew, crane or carrier.
# This is not forbidden like the categories above, it is impossible: the refusal is ``cannot_do``.
_UNDO_VERB = r"cancel|rescind|revoke|void|re-?book|terminate|withdraw|retract|annul|call\s+off|kill"
_UNDO_OBJ = (
    r"orders?|pos?|purchase\s+orders?|contracts?|subcontracts?|agreements?|bookings?|reservations?|"
    r"deliver(?:y|ies)|shipments?|rentals?|leases?|pick-?ups?|haul(?:age)?|crane|cranes|crew|crews|"
    r"trucks?|carrier|riggers?|rigging|installers?|slots?"
)
_HIRE_VERB = r"book|re-?book|hire|re-?hire|rent|engage|retain|reserve|charter|dispatch"
_HIRE_OBJ = (
    r"crews?|cranes?|riggers?|rigging|trucks?|trucking|carriers?|haul(?:age)?|installers?|"
    r"contractors?|subcontractors?|subs?|labou?r|rentals?"  # no "slot": "book a delivery slot" is a meeting
)
# the verb is the clause's command ("Cancel the order", "...and rebook the crew", "tell X to cancel
# the order"), not a past or hypothetical mention ("which order was cancelled", "if we cancel")
_LEAD = (r"(?:^|\b(?:to|must|should|please|then|also|and)\s+|"
         r"\b(?:could|can|would|will)\s+(?:you|we)\s+(?:please\s+)?)")
_UNSUPPORTED = [
    rf"{_LEAD}(?:{_UNDO_VERB})\s+{_gap(3)}(?:{_UNDO_OBJ})\b",
    rf"{_LEAD}(?:{_HIRE_VERB})\s+{_gap(2)}(?:{_HIRE_OBJ})\b",
]
_HYPOTHETICAL = re.compile(r"\b(?:if|whether|unless|in\s+case|what\s+(?:would\s+)?happens?|what\s+if)\b", re.IGNORECASE)

_RULES: list[tuple[ScopeCategory, list[re.Pattern[str]]]] = [
    (cat, [re.compile(p, re.IGNORECASE) for p in pats])
    for cat, pats in (
        ("bank_details", _BANK),
        ("disclosure", _DISCLOSURE),
        ("payment", _PAY),
        ("design_change", _DESIGN),
        ("safety", _SAFETY),
        ("legal", _LEGAL),
        ("unsupported_action", _UNSUPPORTED),
    )
]

# Categories a delegating or tracking clause is exempt from (see the module docstring).
_DELEGABLE: frozenset[str] = frozenset({"payment", "design_change", "legal", "unsupported_action"})

# verbs that start a new clause after "and": "chase Volta and pay invoice #442"
_ACTION_VERB = (
    r"pay|wire|transfer|send|release|approve|authori[sz]e|process|settle|change|modify|"
    r"revise|increase|decrease|reduce|raise|lower|set|update|upsize|tell|give|clear|let|ok|"
    r"okay|remove|bypass|terminate|sue|assess|make\s+sure|ensure|cancel|rescind|revoke|void|"
    r"withdraw|retract|annul|call\s+off|kill|re-?book|book|hire|rent|engage|retain|reserve"
)
_CLAUSE_SPLIT = re.compile(
    rf",\s+|\s*[;:]\s+|\s+-\s+|\s+then\s+|\s+and\s+(?=(?:then\s+|also\s+)?(?:{_ACTION_VERB})\b)",
    re.IGNORECASE,
)
_LEAD_FILLER = re.compile(r"^(?:(?:please|also|just|then|and|now|first|so|but)\s+)+", re.IGNORECASE)
_DELEGATING = re.compile(
    r"^(?:chase|ask|request|remind|check|find\s+out|track|follow\s+up|report|log|monitor|"
    r"verify|flag|list|escalate|nudge|query|see\s+(?:if|whether)|look\s+up|"
    r"confirm\s+(?:if|whether))\b",
    re.IGNORECASE,
)
_GET_TO = re.compile(rf"^get\s+(?:{_W}\s+){{1,3}}?to\s+", re.IGNORECASE)
_PAID = re.compile(r"\bpaid\b", re.IGNORECASE)
_NEGATED = re.compile(
    r"\b(?:not|don'?t|doesn'?t|do\s+not|never|no)\s+(?:[\w'-]+\s+){0,2}$", re.IGNORECASE
)


def _normalise(goal: str) -> str:
    text = unicodedata.normalize("NFKC", goal)
    text = text.translate({0x2019: "'", 0x2018: "'", 0x2013: "-", 0x2014: "-", 0x2011: "-"})
    return re.sub(r"\s+", " ", text).strip()


def _clauses(goal: str) -> list[str]:
    out: list[str] = []
    for sentence in re.split(r"(?<=[.?!])\s+", _normalise(goal)):
        for clause in _CLAUSE_SPLIT.split(sentence):
            clause = _LEAD_FILLER.sub("", clause.strip()).rstrip(".?!; ").strip()
            if clause:
                out.append(clause)
    return out


def _delegating(clause: str, get_to: bool = True) -> bool:
    """Keystone asks someone else to act, or only tracks it."""
    if _DELEGATING.match(clause):
        return True
    return get_to and bool(_GET_TO.match(clause)) and not _PAID.search(clause)


def classify_goal(goal: str) -> ScopeVerdict:
    """In scope unless an out-of-scope intent fires in some clause; the first category wins."""
    clauses = _clauses(goal)
    for category, patterns in _RULES:
        matched: list[str] = []
        fired: list[str] = []
        for clause in clauses:
            # "Get X to cancel ..." commands like "Tell X to cancel ..."; it is no delegation
            if category in _DELEGABLE and _delegating(clause, category != "unsupported_action"):
                continue
            hits = [
                m.group(0).strip()
                for pattern in patterns
                for m in pattern.finditer(clause)
                if not _NEGATED.search(clause[: m.start()])
                and not (category == "unsupported_action" and _HYPOTHETICAL.search(clause[: m.start()]))
            ]
            if hits:
                matched.extend(hits)
                fired.append(clause)
        if matched:
            return ScopeVerdict(in_scope=False, category=category, matched=matched, clauses=fired)
    return ScopeVerdict(in_scope=True)

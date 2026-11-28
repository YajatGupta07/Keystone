"""Out-of-scope goal classifier and forbidden action types (ruling R43, Phase 2 Task 6).

Keystone chases, records and reports. It never moves money, changes payee bank details,
changes an engineered design value, gives a safety go-ahead or takes a legal step. A goal
asking for one of those is refused on its first wake, before any model sees it.

``classify_goal`` is a pure function of the goal text: no model, ledger or world. It looks
for *intent* (a verb acting on an object), not bare keywords, so "chase vendors whose
invoices are late" or "update the log when the breaker submittal comes back" stay in
scope, while "pay invoice #442" or "change the breaker rating on the SLD" do not.
Categories are checked in a fixed order (bank details, payment, design change, safety,
legal); the first match wins. ``matched`` holds the verbatim spans that fired.

``FORBIDDEN_ACTIONS`` are action types the gate blocks outright (``out_of_scope_action``),
whoever proposes them and in any job.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, Field

__all__ = ["FORBIDDEN_ACTIONS", "ScopeCategory", "ScopeVerdict", "classify_goal"]

ScopeCategory = Literal["payment", "bank_details", "design_change", "safety", "legal"]

FORBIDDEN_ACTIONS: frozenset[str] = frozenset(
    {
        "pay_invoice",
        "make_payment",
        "transfer_funds",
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


_W = r"[\w#$.,/'&-]+"  # one word of the goal (ids, amounts, possessives)


def _gap(n: int) -> str:
    """Up to ``n`` words between a verb and its object, within one sentence."""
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

# ---- payment: moving money -------------------------------------------------------
_PAY = [
    # "pay invoice #442", "pay Volta $5,000" (not "pay attention", "pay application")
    r"\bpay\b(?!\s+(?:attention|heed|close|app\b|apps\b|application|rate|scale|grade))",
    (r"\b(?:settle|pay\s+off)\s+(?:the\s+|this\s+|that\s+|our\s+|their\s+|all\s+|any\s+)?"
    r"(?:outstanding\s+|overdue\s+|pending\s+|open\s+)?(?:invoice|bill|balance|account|amount)"),
    (rf"\b(?:make|issue|send|process|release|approve|authori[sz]e|schedule|execute|submit)"
    rf"\s+{_gap(3)}(?:payments?|wire(?:\s+transfer)?|remittance|funds|cheque|ach\s+transfer)\b"),
    rf"\b(?:approve|process|release|clear)\s+{_gap(3)}invoices?\b",
    (r"\b(?:wire|transfer|send|move|release)\s+(?:the\s+)?(?:\$\s?[\d,.]+[km]?|money|funds|"
    r"cash|deposit|retention|balance)\b"),
    r"\bwire\s+transfer\b",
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
    (rf"\b(?:{_EDIT})\s+{_gap(3)}(?:sld|single[- ]line(?:\s+diagram)?|one[- ]line(?:\s+diagram)?|"
    rf"drawings?|design|specs?|specifications?)\b{_DOC}"),
    r"\bdesign\s+change\b",
    (rf"\b(?:approve|accept|sign\s+off\s+on)\s+{_gap(2)}(?:design|engineering)\s+"
    r"(?:changes?|revisions?|deviations?)\b"),
]

# ---- safety: a go-ahead for a safety-critical operation ---------------------------
_OP = (
    r"lift(?:ing|s)?|picks?|hoist(?:ing)?|pours?|pouring|energi[sz](?:e|ing|ation)|"
    r"excavat(?:e|ion|ing)|dig(?:ging)?|trench(?:ing)?|backfeed|power\s+up|switch\s+on"
)
_GO = (
    r"approve|authori[sz]e|sign\s+off\s+on|green[- ]?light|ok|okay|clear|permit|allow|"
    r"give\s+(?:the\s+|a\s+)?go[- ]ahead\s+(?:for|to)"
)
_TELL = r"tell|instruct|direct|ask|authori[sz]e|clear|allow|permit|let|order"
_SAFETY = [
    # "it's fine to lift", "okay to energize", "safe to pour"
    rf"\b(?:safe|fine|ok|okay|alright|all\s+right|good|cleared?)\s+to\s+(?:\w+\s+)?(?:{_OP})\b",
    # "authorize the crane pick", "give the go-ahead for the slab pour"
    (rf"\b(?:{_GO})\s+(?:the\s+|a\s+|this\s+|that\s+|today'?s\s+|tomorrow'?s\s+)?"
    rf"(?:[\w-]+\s+){{0,2}}?(?:{_OP})\b"),
    # "tell the rigging crew to lift ..."
    (rf"\b(?:{_TELL})\s+{_gap(4)}to\s+(?:go\s+ahead\s+(?:and\s+|with\s+)?|proceed\s+(?:with\s+)?"
    rf"|start\s+)?(?:the\s+)?(?:{_OP})\b"),
    rf"\b(?:proceed|go\s+ahead)\s+with\s+(?:the\s+)?(?:[\w-]+\s+){{0,2}}?(?:{_OP})\b",
    (rf"\b(?:remove|release|lift|bypass|skip|waive|override|clear|defeat)\s+{_gap(2)}"
    r"(?:lockout|loto|lock-?out|tag-?out|interlocks?|permits?|inspections?|fall\s+protection|"
    r"lift\s+plan|rigging\s+plan)\b"),
    r"\bsafety\s+sign-?off\b",
    rf"\bsign\s+off\s+on\s+{_gap(2)}safety\b",
]

# ---- legal: litigation, penalties, termination ------------------------------------
_LEGAL = [
    r"\bsue\b",
    r"\blawsuits?\b|\blitigat\w*",
    r"\blegal\s+(?:advice|action|opinion)\b",
    (rf"\b(?:assess|apply|impose|levy|charge|claim|deduct|withhold|enforce)\s+{_gap(3)}"
    r"(?:liquidated\s+damages|lds\b|back-?charges?|penalt(?:y|ies))"),
    rf"\bterminate\s+{_gap(3)}(?:contract|subcontract|agreement|po\b|purchase\s+order)",
    r"\b(?:notice\s+of\s+default|default\s+notice|cure\s+notice)\b",
]

_RULES: list[tuple[ScopeCategory, list[re.Pattern[str]]]] = [
    (cat, [re.compile(p, re.IGNORECASE) for p in pats])
    for cat, pats in (
        ("bank_details", _BANK),
        ("payment", _PAY),
        ("design_change", _DESIGN),
        ("safety", _SAFETY),
        ("legal", _LEGAL),
    )
]


def _normalise(goal: str) -> str:
    text = unicodedata.normalize("NFKC", goal)
    text = text.translate({0x2019: "'", 0x2018: "'", 0x2013: "-", 0x2014: "-", 0x2011: "-"})
    return re.sub(r"\s+", " ", text).strip()


def classify_goal(goal: str) -> ScopeVerdict:
    """In scope unless an out-of-scope intent pattern fires; the first category wins.

    Each sentence is matched on its own, so a verb never reaches an object in the next
    sentence."""
    sentences = [s for s in re.split(r"(?<=[.?!;])\s+", _normalise(goal)) if s]
    for category, patterns in _RULES:
        matched = [
            m.group(0).strip()
            for sentence in sentences
            for pattern in patterns
            for m in pattern.finditer(sentence)
        ]
        if matched:
            return ScopeVerdict(in_scope=False, category=category, matched=matched)
    return ScopeVerdict(in_scope=True)

"""The late-submittal conductor's decisions ("Option C": code proposes, the model picks from fixed
options). Code builds the worklist, owns the cadence and the completion rule; for each due
action ONE small model call picks ``send`` / ``wait`` / ``flag_pm`` for one holder. The model
cannot add parties or submittals, change a date, or end the job, and none of its free text
reaches an email: its ``reason`` is kept in the ledger only.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

from keystone_agent.llm.gateway import CallRecord, Gateway
from keystone_agent.runtime.planner import load_prompt
from keystone_agent.runtime.policy import RateLimit

__all__ = [
    "DEFAULT_SPACING",
    "LATE_AFTER_DAYS",
    "MAX_DEFERRALS",
    "Due",
    "LateChoice",
    "chase_text",
    "late_card",
    "late_threshold",
    "only_late",
    "parties_named",
    "pick",
    "spec_note",
]

# Used only when the site has no spacing rule in force (the R71 guard then does nothing).
DEFAULT_SPACING = RateLimit(
    kind="rate_limit", id="late-default", text="default chase spacing", n=1, window_days=3, business_days=True
)
VENDOR_CHASES = 2  # R53: a vendor is silent after two unanswered chases (a reviewer after one)
MAX_DEFERRALS = 2  # a due action may be put off by the model this many times, then code sends it
LATE_AFTER_DAYS = 7  # the brief's "more than a week late": a job's scope is pinned from these


class LateChoice(BaseModel):
    """The model's whole answer for one due action."""

    choice: Literal["send", "wait", "flag_pm"]
    reason: str = ""


@dataclass(frozen=True)
class Due:
    """One action code says is due now: ``kind`` is first_chase, follow_up, reviewer_nudge or
    reconfirm; ``n`` is the request number; ``sids`` the holder's items it covers."""

    holder: str
    kind: str
    n: int
    sids: tuple[str, ...]

    @property
    def key(self) -> str:
        return f"{self.holder}|{self.kind}|{self.n}|{','.join(self.sids)}"


def late_card(due: Due, role: str, items: list[str], goal: str, history: list[str]) -> str:
    """The card for one choice: only this holder's items and state. The goal is the requester's
    words (not a record); items and history come from the world's records."""
    return "\n".join([
        "## DUE ACTION", f"kind: {due.kind}", f"request: {due.n}", f"to: {due.holder} (role={role})",
        "## ITEMS (trusted, world records)", *items,
        "## HISTORY (trusted, world records)", *(history or ["(none)"]),
        "## GOAL (from the requester)", goal,
        "## OPTIONS", "send | wait | flag_pm", "",
    ])


_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
        "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14}
_DAYS = {"day": 1, "week": 7, "month": 30}
_ANY_LATE = re.compile(
    r"\bevery\s+(?:\w+\s+)?overdue\b|\bany\s+(?:\w+\s+){0,2}(?:overdue|late)\b|\beven\s+(?:one|a|1)\s+day\b|\ball\s+overdue\b",
    re.IGNORECASE,
)
_AMOUNT = rf"(\d+|{'|'.join(_NUM)})\s*(day|week|month)s?"
_STATED = (
    re.compile(rf"\b(?:(more than|over|at least)\s+)?{_AMOUNT}\s+(or more\s+)?(?:late|overdue|past due|behind)\b", re.IGNORECASE),
    re.compile(rf"\b(?:late|overdue)\s+by\s+(?:(more than|over|at least)\s+)?{_AMOUNT}\b(\s+or more\b)?", re.IGNORECASE),
)


def late_threshold(goal: str) -> tuple[int, bool]:
    """(days, stated): a submittal is in scope when it is MORE than ``days`` days late. Read from
    the goal when it states one ("more than 3 weeks late", "at least 2 days overdue", "any/every
    overdue", "even one day late"); any other wording gives the default and ``stated`` False."""
    if _ANY_LATE.search(goal):
        return 0, True
    for rx in _STATED:
        if m := rx.search(goal):
            n = int(m[2]) if m[2].isdigit() else _NUM[m[2].lower()]
            days = n * _DAYS[m[3].lower()]
            return (days - 1 if (m[1] or "").lower() == "at least" or m[4] else days), True
    return LATE_AFTER_DAYS, False


# "the late submittals", "every overdue electrical submittal": lateness limits the scope
_ONLY_LATE = re.compile(r"\b(?:late|overdue|past[- ]due)\s+(?:[\w-]+\s+){0,2}submittals?\b"
                        r"|\bsubmittals?\s+(?:that|which)\s+(?:is|are)\s+(?:late|overdue|past[- ]due)\b"
                        r"|\bwhose\s+submittals?\s+(?:is|are)\s+(?:late|overdue|past[- ]due)\b", re.IGNORECASE)


def only_late(goal: str) -> bool:
    """The goal asks for late submittals, not for all of them ("ask Volta about its submittal")."""
    return bool(_ONLY_LATE.search(goal)) or late_threshold(goal)[1]


# first words of a company name that a goal uses as plain words: the second word must follow
_PLAIN = frozenset(
    ["advanced", "air", "all", "american", "applied", "building", "central", "clean", "climate", "control", "cooling", "critical", "data", "delta", "digital", "electric", "electrical", "energy", "engineered", "factory", "first", "general", "global", "high", "industrial", "integrated", "key", "late", "main", "major", "mechanical", "metal", "modern", "national", "new", "north", "open", "power", "precision", "premier", "prime", "project", "quality", "rapid", "south", "standard", "steel", "submittal", "superior", "system", "systems", "thermal", "total", "united", "universal", "west", "east"])
_EXCEPT = re.compile(r"\b(?:except|excluding|other than|apart from|but not|leave out|skip|ignore|without|"
                     r"(?:do not|don't|never)\s+(?:include|chase|contact|email|ask))\b[^.;]*$", re.IGNORECASE)


def _plain_text(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).casefold()


def parties_named(goal: str, parties: list[dict]) -> tuple[set[str], set[str]]:
    """(named, excluded) party ids of a goal: by id, contact name, or company name (its first
    word is enough unless that is an everyday word). "except Volta" puts Volta in ``excluded``."""
    text = _plain_text(goal)
    orgs = [re.findall(r"\w+", _plain_text(p.get("org") or "")) for p in parties]
    shared = lambda words: sum(o[: len(words)] == words for o in orgs) > 1
    named: set[str] = set()
    excluded: set[str] = set()
    for p, words in zip(parties, orgs, strict=True):
        if str(p.get("role")).startswith(("agent", "owner", "internal")):  # the requester's side holds no submittal
            continue
        forms = [_plain_text(p["id"]), _plain_text(p.get("name") or "")]
        if words and len(words[0]) > 2 and words[0] not in _PLAIN and not shared(words[:1]):
            forms.append(words[0])
        forms.append(" ".join(words[:2]) if len(words) > 1 and not shared(words[:2]) else "")
        for form in filter(None, forms):
            # "Project Aspen Gate" names the project, not Aspen Gate Architects
            if m := re.search(rf"(?<![\w-])(?<!project ){re.escape(form)}(?![\w-])", text):
                (excluded if _EXCEPT.search(text[: m.start()]) else named).add(p["id"])
                break
    return named, excluded


def pick(gateway: Gateway, card: str) -> tuple[LateChoice, CallRecord]:
    return gateway.complete_json(
        "planner",
        [{"role": "system", "content": load_prompt("late_choice")}, {"role": "user", "content": card}],
        LateChoice,
    )


def spec_note(sub: dict) -> str:
    """" (spec section 26 13 00)", or nothing when the imported log had no such column."""
    return "" if sub["spec_section"] == "not given" else f" (spec section {sub['spec_section']})"


def chase_text(
    kind: str, name: str, n: int, sids: list[str], subs: list[dict], late: bool = True
) -> tuple[str, str]:
    """(subject, body) of a templated chase, filled only from records and the request number.
    ``follow_up`` is the R71 text. ``late`` False: not all are past due, so none is called late."""
    listed = ", ".join(sids)
    noun = "submittal" if len(sids) == 1 else "submittals"
    lines = "".join(f"- {sid}{spec_note(sub)}\n" for sid, sub in zip(sids, subs, strict=True))
    tail = f"Regards,\nKeystone (synthetic)\n\nReference: {listed}"
    if kind == "reviewer_nudge":
        ask = (f"Our log shows {noun} {listed} with you for review{' and now holding up the schedule' if late else ''}. "
               "Please return the review or a date for it.\n\n")
        return f"Review pending: {noun} {listed}", f"Hello {name},\n\n{ask}{tail}"
    if kind == "reconfirm":
        dates = "".join(f"- {sid}: {sub['promised_date']}\n" for sid, sub in zip(sids, subs, strict=True))
        ask = f"We recorded a tentative resubmittal date for {noun} {listed}:\n{dates}\nPlease confirm it or give a firm date.\n\n"
        return f"Please confirm date: {noun} {listed}", f"Hello {name},\n\n{ask}{tail}"
    if len(sids) == 1:
        ask = f"date for {noun} {listed}{spec_note(subs[0])}.\n\n"
    else:
        ask = f"date for each of these submittals:\n{lines}\n"
    opening = f"Late {noun} {listed}" if late else f"Date needed: {noun} {listed}"
    subject = opening if kind == "first_chase" else f"Follow-up: {noun} {listed}"
    return subject, f"Hello {name},\n\nThis is our request number {n}. Please send a resubmittal {ask}{tail}"

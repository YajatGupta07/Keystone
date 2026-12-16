"""The claim checker: every report line must be backed by evidence that is real and that
actually contains what the line says (ruling R39, Phase 2 Task 2).

``EvidenceResolver`` answers two questions about an ``EvidenceRef``:

- ``resolves(ref)``: does it point at something real?
  - message: exists, and its quote (if any) appears in the body (whitespace-normalised);
  - record: a submittal, party, equipment or message with that id, and its quote (if any)
    appears in the record's flattened values (F8: a quote must match the record);
  - activity: in the schedule; computation: in the given set (its text is its id plus
    the facts it computed, e.g. a CPM risk item's basis and margins);
  - human: an approval id a human granted or denied in this job, or ``goal`` (the job's goal
    text, A2); document: never.
- ``text_of(ref)``: the normalised text the ref points at, used for grounding.

``check_report`` then drops unresolvable refs, drops a line left with none
(``no_evidence``), and drops a line whose text names an ISO date or a world entity id that
none of its kept refs contains (``ungrounded:<token>``). A kept line that lost a ref has its
confidence capped at 0.8. ``at_risk`` always comes from the CPM risk list, never the LLM.

Everything here is deterministic: no model is consulted.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Collection, Iterable
from datetime import date, datetime, timedelta
from typing import NamedTuple

from pydantic import BaseModel, Field

from keystone_agent.runtime.decisions import EvidenceRef, Report
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.specialists.cpm import RiskItem, compute
from keystone_agent.specialists.extract import (
    has_id,
    normalize_text,
    quote_contains_date,
    resolve_quote,
)
from keystone_agent.world.service import AGENT_ID, WorldService

__all__ = [
    "RECORD_ENTITIES",
    "ClaimCheckResult",
    "DroppedClaim",
    "EvidenceResolver",
    "MsgFact",
    "card_quote_matches",
    "check_report",
    "cited_content_sha256",
    "comms_quote_matches",
    "facts_quote_matches",
    "flatten_record",
    "grounding_tokens",
    "msg_fact",
    "outbound_times",
    "record_row_text",
]

RECORD_ENTITIES = (
    "submittal", "party", "equipment", "item", "po", "policy", "message", "doc", "spec",
    "package", "meeting", "activity",  # a model may cite a schedule activity as a record
)
DROPPED_REF_CONFIDENCE_CAP = 0.8
_ISO_DATE = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")


class DroppedClaim(BaseModel):
    text: str
    reason: str  # "no_evidence" or "ungrounded:<token>"


class ClaimCheckResult(BaseModel):
    report: Report
    dropped: list[DroppedClaim] = Field(default_factory=list)


# the general agent's tools print a record as "<kind> <id>: {...}" (general._row); a quote of
# only that label names the record and says nothing more, the same as no quote
_ROW_LABEL = re.compile(r"\s*(?:party|equipment|activity|submittal|po|item|package|spec|doc|policy)\s+(\S+?)\s*:?\s*")
_PAIR = re.compile(r'\s*"?(\w+)"?\s*[:=]\s*"?([^",{}]*?)"?\s*(?:,|$)')


def _in_tool_row(quote: str, data: dict) -> bool:
    """The general agent's tools show a record as JSON (``general._row``). A quote that is only
    one of its top-level field names (bare or in quotes) says no more than a null quote does;
    ``field: value`` quotes are left to ``field_quote_matches``, which checks the value exactly."""
    name = quote.strip().strip('"').strip()
    return name != "history" and name in data


def field_quote_matches(quote: str, data: dict) -> bool:
    """R80: a quote made only of ``field: value`` pairs (as the general agent's JSON tool
    results show a record), each field a top-level key of the record with exactly that value."""
    pairs, pos = [], 0
    text = quote.strip().strip("{}")
    while pos < len(text):
        m = _PAIR.match(text, pos)
        if not m or m.end() == pos:
            return False
        pairs.append(m.groups())
        pos = m.end()
    return bool(pairs) and all(k in data and data[k] is not None and str(data[k]) == v.strip()
                               for k, v in pairs)


def record_row_text(entity: str, rec: dict) -> str:
    """R87 T1: a record as the general agent's read tools print it (``equipment GEN-2A: {...}``),
    so a quote copied from a tool result can be checked against the same text."""
    body = {k: v for k, v in rec.items() if k != "history"}
    return normalize_text(f"{entity} {rec['id']}: " + json.dumps(body, ensure_ascii=False, default=str))


def _squash(text: str) -> str:
    """R87 T7: all whitespace removed, so JSON spacing in a copied row quote does not matter."""
    return "".join(text.split())


def _in_row_text(cut: str, row: str, truncated: bool) -> bool:
    """R87 T1/T7: a quote copied from the tool row (JSON spacing ignored) resolves, but only when
    it stops at a field boundary, so a half value (``"id": "SWGR-2``) or bare JSON punctuation
    proves nothing. A card quote cut with "…" may stop anywhere."""
    q, r = _squash(cut), _squash(row)
    if len(q) < 8:
        return False
    i = r.find(q)
    while i != -1:
        end = i + len(q)
        if truncated or end == len(r) or r[end] in ",}:":
            return True
        i = r.find(q, i + 1)
    return False


def flatten_record(data: dict, include_history: bool = False) -> str:
    """Space-join ``str()`` of every scalar value, recursively (dict keys are not included).
    The ``history`` key is skipped unless ``include_history``."""
    parts: list[str] = []

    def walk(value: object) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                if k == "history" and not include_history:
                    continue
                walk(v)
        elif isinstance(value, list | tuple):
            for v in value:
                walk(v)
        elif value is not None:
            parts.append(str(value))

    walk(data)
    return normalize_text(" ".join(parts))


def cited_content_sha256(store, refs: Iterable[EvidenceRef]) -> dict[str, str | None]:
    """``{"<kind>:<id>": sha256}`` of the world object each record/activity ref points at,
    read store-direct (``WorldStore``; faults never apply), canonical JSON. None when it
    points at nothing. Messages never change and computations are derived, so neither is
    hashed. Logged with a decision so ``explain`` can tell whether a cited record has
    changed since the model saw it (R49 review)."""
    out: dict[str, str | None] = {}
    for ref in refs:
        if ref.kind == "record":
            entities: tuple[str, ...] = tuple(e for e in RECORD_ENTITIES if e != "message")
        elif ref.kind == "activity":
            entities = ("activity",)
        else:
            continue
        data = next((d for e in entities if (d := store.get(e, ref.id)) is not None), None)
        out[f"{ref.kind}:{ref.id}"] = (
            None
            if data is None
            else hashlib.sha256(
                json.dumps(data, sort_keys=True, default=str).encode("utf-8")
            ).hexdigest()
        )
    return out


def grounding_tokens(text: str, entity_ids: Iterable[str]) -> list[str]:
    """The ISO dates and world entity ids a line of text names, in order of appearance."""
    found: list[tuple[int, str]] = [(m.start(), m.group()) for m in _ISO_DATE.finditer(text)]
    for eid in entity_ids:
        for m in re.finditer(rf"(?<![\w-]){re.escape(eid)}(?![\w-])", text):
            found.append((m.start(), eid))
    seen: list[str] = []
    for _, tok in sorted(found):
        if tok not in seen:
            seen.append(tok)
    return seen


class EvidenceResolver:
    """Resolve evidence refs against the world and this job's ledger."""

    def __init__(
        self,
        world: WorldService,
        ledger: Ledger,
        job_id: str,
        computations: set[str],
        computation_texts: dict[str, str] | None = None,
        day0: date | None = None,
    ) -> None:
        self.world = world
        self.computations = computations
        self.computation_texts = computation_texts or {}
        self._activities: dict[str, str] | None = None
        self._day0 = day0
        self._dates: dict[str, str] | None = None
        self._goal = next(  # A2: ``human``/``goal`` is the job's own goal text
            (normalize_text(e.payload["goal"]) for e in ledger.events(job_id) if e.kind is EventKind.job_created), None)
        self._humans = {
            e.payload["approval_id"]
            for e in ledger.events(job_id)
            if e.kind in (EventKind.approval_granted, EventKind.approval_denied)
        }

    def _activity_names(self) -> dict[str, str]:
        if self._activities is None:
            self._activities = {a.id: a.name for a in self.world.schedule_get()}
        return self._activities

    def _activity_dates(self, id_: str) -> str:
        """R87 T6: the ISO dates of an activity's early and late start (day n = day0 + n days, as
        the CPM and the general agent's ``schedule`` tool show them)."""
        if self._day0 is None:
            return ""
        if self._dates is None:
            acts = self.world.schedule_get()
            cpm = compute(acts)
            self._dates = {a.id: f"{(self._day0 + timedelta(days=cpm.es[a.id])).isoformat()} "
                                 f"{(self._day0 + timedelta(days=cpm.ls[a.id])).isoformat()}" for a in acts}
        return self._dates.get(id_, "")

    def _record(self, id_: str) -> dict | None:
        for entity in RECORD_ENTITIES:
            try:
                return self.world.records_get(entity, id_)
            except KeyError:
                continue
        return None

    def _row_text(self, id_: str) -> str:
        """R87 T1: the tool-row text of the entity record holding ``id_``."""
        for entity in RECORD_ENTITIES:
            try:
                return record_row_text(entity, self.world.records_get(entity, id_))
            except KeyError:
                continue
        return ""

    def text_of(self, ref: EvidenceRef) -> str | None:
        """The normalised text a ref points at, or None if it points at nothing."""
        if ref.kind == "message":
            try:
                return normalize_text(self.world.mail_read(ref.id).body)
            except KeyError:
                return None
        if ref.kind == "record":
            data = self._record(ref.id)
            return None if data is None else flatten_record(data)
        if ref.kind == "activity":
            name = self._activity_names().get(ref.id)
            return None if name is None else normalize_text(f"{ref.id} {name} {self._activity_dates(ref.id)}")
        if ref.kind == "computation":
            if ref.id not in self.computations:
                return None
            return normalize_text(f"{ref.id} {self.computation_texts.get(ref.id, '')}")
        if ref.kind == "human":
            if ref.id == "goal":
                return self._goal
            return ref.id if ref.id in self._humans else None
        return None  # document, or anything unknown

    def _msg_fact(self, message_id: str) -> MsgFact | None:
        try:
            m = self.world.mail_read(message_id)
        except KeyError:
            return None
        return msg_fact(m.from_party, m.to_party, m.sent_at, m.about)

    def _outbound_times(self, sid: str, quote: str) -> set[str]:
        if "last_outbound" not in quote:
            return set()
        return outbound_times(
            ((m.from_party, m.subject, m.body, m.sent_at) for m in self.world.mail_search()), sid
        )

    def resolves(self, ref: EvidenceRef) -> bool:
        text = self.text_of(ref)
        if text is None:
            return False
        if ref.kind in ("message", "record"):
            label = _ROW_LABEL.fullmatch(ref.quote or "") if ref.kind == "record" else None
            if label is not None and label.group(1) == ref.id:
                return True
            quote = resolve_quote(ref.quote or "", text)
            cut = quote.rstrip("…").rstrip()  # a truncated card quote ends in "…"
            if not quote or quote in text or (cut and cut in text):
                return True
            if ref.kind == "record":  # the planner quotes the card's RECORDS line
                data = self._record(ref.id)
                return data is not None and (card_quote_matches(
                    quote, ref.id, data, self._outbound_times(ref.id, quote)
                ) or field_quote_matches(quote, data) or _in_tool_row(quote, data)
                    or _in_row_text(cut, self._row_text(ref.id), quote.endswith("…")))
            # the planner quotes the card's COMMS line (R63) or NEW FACTS line (R67)
            msg = self.world.mail_read(ref.id)
            return comms_quote_matches(quote, ref.id, self._msg_fact) or facts_quote_matches(
                quote, msg.from_party, text, ref.id
            )
        return True


def check_report(
    report: Report,
    resolver: EvidenceResolver,
    risk: list[RiskItem],
    entity_ids: set[str],
    withheld: Collection[str] = (),
) -> ClaimCheckResult:
    """``withheld``: message ids whose content the planner never saw (R42: bank-change
    requests and later mail from a frozen sender); a ref to one is dropped like an
    unresolvable one, and a line left with no evidence because of it is dropped as
    ``withheld``."""
    lines = []
    dropped: list[DroppedClaim] = []
    for line in report.lines:
        hidden = [e for e in line.evidence if e.id in withheld]  # any kind: a record ref to M-id leaks it too
        kept = [e for e in line.evidence if e not in hidden and resolver.resolves(e)]
        if not kept:
            reason = "withheld" if hidden else "no_evidence"
            dropped.append(DroppedClaim(text=line.text, reason=reason))
            continue
        texts = [resolver.text_of(e) or "" for e in kept]
        ids = {e.id for e in kept}
        ungrounded = next(
            (
                tok
                for tok in grounding_tokens(line.text, entity_ids)
                if tok not in ids and not any(re.search(rf"(?<![\w-]){re.escape(tok)}(?:(?![\w-])|(?=T\d))", t) for t in texts)
            ),
            None,
        )
        if ungrounded is not None:
            dropped.append(DroppedClaim(text=line.text, reason=f"ungrounded:{ungrounded}"))
            continue
        update: dict = {"evidence": kept}
        if len(kept) < len(line.evidence):
            update["confidence"] = min(line.confidence, DROPPED_REF_CONFIDENCE_CAP)
        lines.append(line.model_copy(update=update))
    at_risk = sorted(r.submittal_id for r in risk if r.at_risk is True)
    return ClaimCheckResult(report=Report(lines=lines, at_risk=at_risk), dropped=dropped)


# The state card renders a submittal as "<id> equipment=.. vendor=.. status=.. due=..
# days_late=.. promised_date=.. bic=.." (planner._record_lines), and the prompt tells the
# planner to quote only card text. Card keys -> record fields; derived keys (days_late,
# docs_missing, bic_days) are computed by the card and not checked here.
_CARD_FIELDS = {
    "equipment": "equipment_id",
    "vendor": "vendor_id",
    "status": "status",
    "due": "due",
    "promised_date": "promised_date",
    "bic": "ball_in_court",
}
_CARD_PAIR = re.compile(r"(\w+)=(\S+)")
_CARD_ID = re.compile(r"(?<![\w-])S-\d{6}-\d{2}(?![\w-])")  # submittal ids


_PARTY_FIELDS = {"role": "role", "remit": "remit_status"}  # PARTIES line (planner)


def card_quote_matches(
    quote: str, record_id: str, data: dict, outbound_times: Collection[str] = ()
) -> bool:
    """True if ``quote`` is (part of) the card line for this record: it names no OTHER
    record id, states at least one checked field, and every checked field it states equals
    the record's value (``none`` for an empty value). A wrong value on any field fails.
    The ref already names the record, so the quote need not repeat its id.
    A party record uses the PARTIES fields (``org`` is checked as a prefix of the flattened
    org); a submittal's per-item COMMS row states ``last_outbound=<ts>``, which must be in
    ``outbound_times`` (the send times of our messages about it, ISO seconds)."""
    for other in _CARD_ID.findall(quote):
        if other != record_id:
            return False
    party = "role" in data
    checked = 0
    for key, value in _CARD_PAIR.findall(quote):
        value = value.rstrip(".,;)")
        if key == "last_outbound":
            if value not in outbound_times:
                return False
            checked += 1
            continue
        if party and key == "org":
            if not normalize_text(str(data.get("org", ""))).startswith(value.rstrip("…")):
                return False
            checked += 1
            continue
        field = (_PARTY_FIELDS if party else _CARD_FIELDS).get(key)
        if field is None:
            continue
        actual = data.get(field)
        if field == "ball_in_court" and not actual:
            actual = data.get("vendor_id")  # the card's default holder (R47)
        expected = "none" if actual in (None, "") else str(actual)
        if value != expected:
            return False
        checked += 1
    return checked > 0


def outbound_times(messages: Iterable[tuple[str, str, str, datetime]], sid: str) -> set[str]:
    """ISO-second send times of our messages whose subject or body names ``sid`` (the card's
    per-item COMMS rows); ``messages`` are (from_party, subject, body, sent_at)."""
    return {
        sent.isoformat(timespec="seconds")
        for frm, subject, body, sent in messages
        if frm == AGENT_ID and has_id(sid, f"{subject} {body}")
    }


class MsgFact(NamedTuple):
    """What a COMMS quote may state about a message: direction, the other party, time, about."""

    outbound: bool
    party: str
    sent_at: datetime
    about: tuple[str, ...]


def msg_fact(from_party: str, to_party: str, sent_at: datetime, about: Iterable[str]) -> MsgFact:
    out = from_party == AGENT_ID
    return MsgFact(out, to_party if out else from_party, sent_at, tuple(about))


# The card's COMMS head line about a party: "<pid>: outbound=N last_outbound=<ts> about=<ids>
# last_inbound=<ts> last_outbound_id=<M-id> last_inbound_id=<M-id>" (planner, R55). Its
# outbound group (last_outbound, last_outbound_id, about) and inbound group (last_inbound,
# last_inbound_id) name two different messages once the vendor has replied (R67 F1).
_OUT_KEYS = {"last_outbound", "last_outbound_id", "about"}
_IN_KEYS = {"last_inbound", "last_inbound_id"}
_NOTHING = {"none", "never"}


def _group_ok(pairs: dict[str, str], fact: MsgFact, message_id: str | None) -> int | None:
    """Checks one group against a message: how many ids/times matched, None on a mismatch."""
    checked = 0
    for key, value in pairs.items():
        if key == "about":
            if any(i not in fact.about for i in value.split(",") if i and i != "none"):
                return None
        elif value in _NOTHING:
            continue
        elif key.endswith("_id"):
            if message_id is not None and value != message_id:
                return None
            checked += 1
        elif value != fact.sent_at.isoformat(timespec="seconds"):
            return None
        else:
            checked += 1
    return checked


def comms_quote_matches(
    quote: str, message_id: str, lookup: Callable[[str], MsgFact | None]
) -> bool:
    """R63/R67: True if ``quote`` is (part of) the card's COMMS line and one of its groups
    fully matches the cited message (at least one id or time checked). The other group's
    id, if given, must be a real message in the other direction with the same party at its
    stated time (and, for ``about``, naming those submittals). Counts are not checked; any
    other key fails. ``lookup(id)`` returns a ``MsgFact`` or None."""
    pairs = {k: v.rstrip(".,;)") for k, v in _CARD_PAIR.findall(quote)}
    if not pairs or any(k not in _OUT_KEYS | _IN_KEYS | {"outbound", "inbound"} for k in pairs):
        return False
    cited = lookup(message_id)
    if cited is None:
        return False
    out = {k: v for k, v in pairs.items() if k in _OUT_KEYS}
    inn = {k: v for k, v in pairs.items() if k in _IN_KEYS}
    mine, other = (out, inn) if cited.outbound else (inn, out)
    if not _group_ok(mine, cited, message_id):  # None or nothing checked
        return False
    oid = other.get("last_outbound_id" if cited.outbound is False else "last_inbound_id")
    if oid in _NOTHING or oid is None:
        # nothing to look up: a stated time or about without the id cannot be verified
        return all(
            v in _NOTHING or (k == "about" and v == "none") for k, v in other.items()
        )
    found = lookup(oid)
    if found is None or found.outbound == cited.outbound or found.party != cited.party:
        return False
    return _group_ok(other, found, oid) is not None


_FACT_DATE_KEYS = {"promised_date", "date"}


def facts_quote_matches(quote: str, sender: str, body: str, message_id: str) -> bool:
    """R67 F5: True if ``quote`` is (part of) the card's NEW FACTS line for this message:
    ``from=`` is the sender, a stated date is in the body, every ``submittals=`` id is in
    the body, and it names no other message id. ``intent``, ``confidence`` and ``strength``
    are the extractor's and not checked. A quote with nothing checkable fails."""
    for other in re.findall(r"(?<![\w-])M-\d+(?![\w-])", quote):
        if other != message_id:
            return False
    checked = 0
    for key, value in _CARD_PAIR.findall(quote):
        value = value.rstrip(".,;)")
        if key == "from":
            if value != sender:
                return False
        elif key in _FACT_DATE_KEYS:
            if value == "none":
                continue
            try:
                d = date.fromisoformat(value)
            except ValueError:
                return False
            if not quote_contains_date(body, d):
                return False
        elif key == "submittals":
            if any(i not in body for i in value.split(",") if i and i != "none"):
                return False
        else:
            continue
        checked += 1
    return checked > 0

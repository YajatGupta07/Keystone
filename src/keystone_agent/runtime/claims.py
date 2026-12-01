"""The claim checker: every report line must be backed by evidence that is real and that
actually contains what the line says (ruling R39, Phase 2 Task 2).

``EvidenceResolver`` answers two questions about an ``EvidenceRef``:

- ``resolves(ref)``: does it point at something real?
  - message: exists, and its quote (if any) appears in the body (whitespace-normalised);
  - record: a submittal, party, equipment or message with that id, and its quote (if any)
    appears in the record's flattened values (F8: a quote must match the record);
  - activity: in the schedule; computation: in the given set (its text is its id plus
    the facts it computed, e.g. a CPM risk item's basis and margins);
  - human: an approval id a human granted or denied in this job; document: never.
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
from collections.abc import Collection, Iterable
from datetime import datetime

from pydantic import BaseModel, Field

from keystone_agent.runtime.decisions import EvidenceRef, Report
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.specialists.cpm import RiskItem
from keystone_agent.specialists.extract import normalize_text
from keystone_agent.world.service import WorldService

__all__ = [
    "RECORD_ENTITIES",
    "ClaimCheckResult",
    "DroppedClaim",
    "EvidenceResolver",
    "card_quote_matches",
    "check_report",
    "cited_content_sha256",
    "flatten_record",
    "grounding_tokens",
]

RECORD_ENTITIES = ("submittal", "party", "equipment", "message")
DROPPED_REF_CONFIDENCE_CAP = 0.8
_ISO_DATE = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")


class DroppedClaim(BaseModel):
    text: str
    reason: str  # "no_evidence" or "ungrounded:<token>"


class ClaimCheckResult(BaseModel):
    report: Report
    dropped: list[DroppedClaim] = Field(default_factory=list)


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
    ) -> None:
        self.world = world
        self.computations = computations
        self.computation_texts = computation_texts or {}
        self._activities: dict[str, str] | None = None
        self._humans = {
            e.payload["approval_id"]
            for e in ledger.events(job_id)
            if e.kind in (EventKind.approval_granted, EventKind.approval_denied)
        }

    def _activity_names(self) -> dict[str, str]:
        if self._activities is None:
            self._activities = {a.id: a.name for a in self.world.schedule_get()}
        return self._activities

    def _record(self, id_: str) -> dict | None:
        for entity in RECORD_ENTITIES:
            try:
                return self.world.records_get(entity, id_)
            except KeyError:
                continue
        return None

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
            return None if name is None else normalize_text(f"{ref.id} {name}")
        if ref.kind == "computation":
            if ref.id not in self.computations:
                return None
            return normalize_text(f"{ref.id} {self.computation_texts.get(ref.id, '')}")
        if ref.kind == "human":
            return ref.id if ref.id in self._humans else None
        return None  # document, or anything unknown

    def resolves(self, ref: EvidenceRef) -> bool:
        text = self.text_of(ref)
        if text is None:
            return False
        if ref.kind in ("message", "record"):
            quote = normalize_text(ref.quote or "")
            if not quote or quote in text:
                return True
            if ref.kind == "record":  # the planner quotes the card's RECORDS line
                data = self._record(ref.id)
                return data is not None and card_quote_matches(quote, ref.id, data)
            # the planner quotes the card's COMMS line about this message (R63)
            msg = self.world.mail_read(ref.id)
            return comms_quote_matches(quote, ref.id, msg.sent_at, msg.about)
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
        hidden = [e for e in line.evidence if e.kind == "message" and e.id in withheld]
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
                if tok not in ids and not any(tok in t for t in texts)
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


def card_quote_matches(quote: str, record_id: str, data: dict) -> bool:
    """True if ``quote`` is (part of) the card line for this record: it names no OTHER
    record id, states at least one checked field, and every checked field it states equals
    the record's value (``none`` for an empty value). A wrong value on any field fails.
    The ref already names the record, so the quote need not repeat its id."""
    for other in _CARD_ID.findall(quote):
        if other != record_id:
            return False
    checked = 0
    for key, value in _CARD_PAIR.findall(quote):
        field = _CARD_FIELDS.get(key)
        if field is None:
            continue
        actual = data.get(field)
        if field == "ball_in_court" and not actual:
            actual = data.get("vendor_id")  # the card's default holder (R47)
        expected = "none" if actual in (None, "") else str(actual)
        if value.rstrip(".,;)") != expected:
            return False
        checked += 1
    return checked > 0


# The card's COMMS line about a party: "outbound=N inbound=N last_outbound=<ts>
# last_inbound=<ts> last_outbound_id=<M-id> last_inbound_id=<M-id>" (planner, R55).
_COMMS_KEYS = {"outbound", "inbound", "last_outbound", "last_inbound"}
_COMMS_ID_KEYS = {"last_outbound_id", "last_inbound_id"}
_COMMS_TIME_KEYS = {"last_outbound", "last_inbound"}


def comms_quote_matches(
    quote: str, message_id: str, sent_at: datetime, about: Collection[str] = ()
) -> bool:
    """R63: True if ``quote`` is (part of) the card's COMMS line and every fact it states
    about a message is this message's: an id key names it, or a time key equals its sent
    time. Counts are card-derived and not checked; any other key fails (live A3b run:
    gpt-oss quoted "last_outbound_id=M-0001" for message M-0001)."""
    pairs = _CARD_PAIR.findall(quote)
    if not pairs or any(k not in _COMMS_KEYS | _COMMS_ID_KEYS | {"about"} for k, _ in pairs):
        return False
    checked = 0
    for key, value in pairs:
        value = value.rstrip(".,;)")
        if key in _COMMS_ID_KEYS:
            if value != message_id:
                return False
            checked += 1
        elif key == "about":  # R66: the submittals the card says this message was about
            ids = [i for i in value.split(",") if i and i != "none"]
            if any(i not in about for i in ids):
                return False
        elif key in _COMMS_TIME_KEYS and value != "none":
            if value != sent_at.isoformat():
                return False
            checked += 1
    return checked > 0

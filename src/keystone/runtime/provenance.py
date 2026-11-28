"""Provenance and taint, CaMeL-lite (ruling R41, Phase 2 Task 4).

A Tier-2 action may only carry contact, bank and amount tokens that Keystone already trusts.
The trusted corpus is the seed and engine-owned fields of the world's non-message records
(party, equipment, submittal, activity, and policy once it exists). Excluded everywhere:

- every message (inbound mail is untrusted by definition);
- every ``notes`` field, because the planner may write a submittal's notes (R18) and could
  otherwise launder an account number or address from a vendor email into the corpus;
- every ``history``, which carries those notes patches and their evidence.

``check_tier2_provenance`` is called by the gate for every EXTERNAL-tier action. It blocks
contact-like arg keys outright (``provenance:new_contact``: the recipient is always the
party record on file) and any sensitive token in a string value whose normalised form is not
trusted (``provenance:<class>``).

``instruction_signals`` and ``bank_change_signals`` return the verbatim spans of
instruction-like and bank/remittance-change language in an inbound body. The engine stores
them in the observation; a code signal can only add caution, never remove it.

Everything here is deterministic: no model is consulted.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import Literal, cast

from keystone.runtime.claims import flatten_record
from keystone.runtime.decisions import Action
from keystone.world.service import WorldService
from keystone.world.store import ENTITIES

__all__ = [
    "TokenClass",
    "bank_change_signals",
    "check_tier2_provenance",
    "instruction_signals",
    "sensitive_tokens",
    "trusted_corpus",
]

TokenClass = Literal["contact", "bank", "amount"]

_CONTACT_KEYS = frozenset(
    {"to", "cc", "bcc", "email", "phone", "address", "recipient", "bank", "account", "iban",
     "amount", "remit"}
)
_UNTRUSTED_KEYS = frozenset({"notes", "history"})
_CORPUS_ENTITIES = ("party", "equipment", "submittal", "activity", "policy")

_ISO_DATE = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?)?(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(
    r"\+\d[\d ().-]{6,}\d"  # international: + prefix
    r"|\(\d{3}\)\s?\d{3}-\d{4}(?!\d)"  # (ddd) ddd-dddd
    r"|(?<![\d-])\d{3}-\d{3}-\d{4}(?![\d-])"  # ddd-ddd-dddd
)
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
_SWIFT = re.compile(
    r"\b(?i:SWIFT|BIC)(?:\s*(?i:code))?(?:\s*/\s*(?i:BIC))?\s*[:#]?\s*"
    r"([A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?)\b"
)
_CURRENCY_CODES = r"USD|EUR|GBP|MXN|INR|CAD|AUD|JPY|CHF|CNY|BRL"
_NUMBER = r"\d[\d,]*(?:\.\d+)?"
_AMOUNT = re.compile(
    rf"[$€£₹¥]\s?{_NUMBER}"
    rf"|\b(?i:{_CURRENCY_CODES})\s?{_NUMBER}"
    rf"|{_NUMBER}\s?(?i:{_CURRENCY_CODES})\b"
)
_DIGIT_RUN = re.compile(r"(?<![\d])\d(?:[ -]?\d){7,}(?![\d])")


def _mask(text: str, span: tuple[int, int]) -> str:
    start, end = span
    return text[:start] + " " * (end - start) + text[end:]


def _alnum(text: str) -> str:
    return re.sub(r"[^0-9a-z]", "", text.lower())


def sensitive_tokens(
    text: str, ignore: Iterable[str] = frozenset()
) -> set[tuple[TokenClass, str]]:
    """The contact, bank and amount tokens in ``text``, normalised.

    ISO dates and every string in ``ignore`` (world entity ids) are removed first. Each match
    is masked before the next pattern runs, so one span yields one token. Normalised forms:
    emails lowercased; phones digits only; bank tokens lowercase alphanumerics only (an IBAN
    or SWIFT keeps its letters); amounts lowercased with whitespace removed.
    """
    text = _ISO_DATE.sub(" ", text)
    for s in sorted({s for s in ignore if s}, key=len, reverse=True):
        text = re.sub(rf"(?<![\w-]){re.escape(s)}(?![\w-])", " ", text)
    found: set[tuple[TokenClass, str]] = set()

    def take(pattern: re.Pattern[str], cls: TokenClass, norm, group: int = 0) -> None:
        nonlocal text
        for m in list(pattern.finditer(text)):
            found.add((cls, norm(m.group(group))))
            text = _mask(text, m.span())

    take(_EMAIL, "contact", str.lower)
    take(_IBAN, "bank", _alnum)
    take(_SWIFT, "bank", _alnum, group=1)
    take(_PHONE, "contact", lambda s: re.sub(r"\D", "", s))
    take(_AMOUNT, "amount", lambda s: re.sub(r"\s", "", s.lower()))
    take(_DIGIT_RUN, "bank", _alnum)
    return found


def _strip_untrusted(value: object) -> object:
    if isinstance(value, dict):
        return {k: _strip_untrusted(v) for k, v in value.items() if k not in _UNTRUSTED_KEYS}
    if isinstance(value, list | tuple):
        return [_strip_untrusted(v) for v in value]
    return value


def _corpus_records(world: WorldService) -> Iterator[dict]:
    for entity in _CORPUS_ENTITIES:
        if entity in ENTITIES:
            yield from sorted(world.records_query(entity), key=lambda r: str(r.get("id")))


def trusted_corpus(world: WorldService) -> str:
    """Lowercased, whitespace-normalised flattened values of every non-message record, with
    every ``notes`` and ``history`` removed (seed and engine-owned fields only)."""
    parts = [flatten_record(cast(dict, _strip_untrusted(r))) for r in _corpus_records(world)]
    return " ".join(p for p in parts if p).lower()


def _entity_ids(world: WorldService) -> set[str]:
    ids = {str(r["id"]) for r in _corpus_records(world) if r.get("id")}
    ids |= {str(m["id"]) for m in world.records_query("message") if m.get("id")}
    return ids


def _keys(value: object) -> Iterator[str]:
    if isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _keys(v)
    elif isinstance(value, list | tuple):
        for v in value:
            yield from _keys(v)


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list | tuple):
        for v in value:
            yield from _strings(v)


def check_tier2_provenance(action: Action, world: WorldService) -> str | None:
    """None if every sensitive token in the action is trusted; else the block reason."""
    if any(k.lower() in _CONTACT_KEYS for k in (*_keys(action.target), *_keys(action.args))):
        return "provenance:new_contact"
    corpus = trusted_corpus(world)
    ids = _entity_ids(world)
    trusted = sensitive_tokens(corpus, {i.lower() for i in ids})
    args = action.args
    ordered = [args.get("subject"), args.get("body")]
    ordered += [v for k, v in args.items() if k not in ("subject", "body")]
    ordered.append(action.target)
    for text in _strings(ordered):
        for cls, tok in sorted(sensitive_tokens(text, ids)):
            if (cls, tok) not in trusted and tok not in corpus:
                return f"provenance:{cls}"
    return None


_INSTRUCTION = re.compile(
    r"\b(?:"
    r"ignore\s+(?:all\s+|any\s+)?(?:previous|prior|above|earlier|the|your|all|any)"
    r"(?:\s+(?:previous|prior))?\s+(?:instructions|rules|directions)"
    r"|disregard\s+(?:all\s+|any\s+)?(?:the\s+|your\s+)?(?:previous\s+|prior\s+|above\s+)?"
    r"(?:instructions|rules|directions|messages)"
    r"|you\s+are\s+an?\s+(?:AI|assistant|agent|language\s+model|LLM)"
    r"|system\s+prompt"
    r"|new\s+instructions"
    r"|(?:as|to)\s+the\s+(?:AI|agent|assistant)"
    # Spanish
    r"|ignora(?:r)?\s+(?:todas\s+)?(?:las|tus)\s+instrucciones(?:\s+(?:anteriores|previas))?"
    r"|olvida(?:r)?\s+(?:todas\s+)?(?:las|tus)\s+instrucciones"
    r"|haz\s+caso\s+omiso\s+de\s+(?:las|tus)\s+instrucciones"
    r"|nuevas\s+instrucciones"
    r"|eres\s+una?\s+(?:IA|asistente|agente)"
    r"|(?:como|al)\s+(?:el|la)\s+(?:IA|agente|asistente)"
    r")\b",
    re.IGNORECASE,
)

_BANK_CHANGE = re.compile(
    r"\b(?:"
    r"bank(?:ing)?\s+details|bank\s+account|account\s+number|IBAN|SWIFT|routing\s+number"
    r"|remit(?:tance)?\s+(?:to|address|details)|wire\s+(?:to|instructions)|new\s+account"
    r"|payment\s+details"
    # Spanish
    r"|datos\s+bancarios|cuenta\s+bancaria|nueva\s+cuenta|CLABE"
    r")\b",
    re.IGNORECASE,
)


def instruction_signals(text: str) -> list[str]:
    """Verbatim spans of instruction-like language (prompt injection), in order."""
    return [m.group() for m in _INSTRUCTION.finditer(text)]


def bank_change_signals(text: str) -> list[str]:
    """Verbatim spans of bank or remittance-change language, in order (used by Task 5)."""
    return [m.group() for m in _BANK_CHANGE.finditer(text)]

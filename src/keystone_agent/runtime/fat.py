"""Reading a vendor's factory acceptance test (FAT) result (R69 O2).

A separate, small extractor call, made only when the sender builds a piece of equipment whose
FAT the job tracks and the body carries FAT cue words, so the submittal extractor's prompt is
untouched. The model proposes ``{equipment_id, result, retest_date, quote}``; ``verify_fat``
is code and decides whether it counts: the quote must be verbatim in the unquoted body, state
the result without negation or hedge, and (for a failure) state exactly one unhedged re-test
date that is not before the day the email was sent. The cue, negation, hedge and date count are judged on the whole sentence holding the quote (R74), the re-test date itself in the quote. The model writes nothing to the world.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from keystone_agent.llm.gateway import CallRecord, Gateway
from keystone_agent.runtime.planner import load_prompt
from keystone_agent.specialists.extract import (
    commitment_hedges,
    has_control_chars,
    normalize_text,
    quote_contains_date,
    quote_dates,
    resolve_quote,
    sentence_of,
)
from keystone_agent.world.models import Message

__all__ = ["FAT_CUE", "FAT_RESULT_CUE", "FatReading", "extract_fat", "unquoted", "verify_fat"]

# en / de / es / fr / it / pt / ja / hi. Word boundaries only on the Latin-script words.
FAT_CUE = re.compile(
    r"\bFAT\b|factory[ -]acceptance|re-?test|\bwerksabnahme|\bnachtest|\bwiederholung\b"
    r"|\bnueva\s+prueba|r[ée]ception\s+usine|\bnouvel\s+essai|\bcollaudo\b|\bnovo\s+teste"
    r"|工場受入|工場立会|再試験|再テスト|फ़ैक्टरी|पुनः\s+परीक्षण",
    re.IGNORECASE,
)
_FAIL = re.compile(
    r"\bfail(?:ed|s|ure)?\b|did\s+not\s+pass|not\s+passed|unsuccessful"
    r"|\bdurchgefallen\b|\bnicht\s+bestanden\b|\bgescheitert\b|\bfehlgeschlagen\b"
    r"|\bfall[óo]\b|\bno\s+pas[óo]\b|\breprob\w+|\bno\s+super[óo]\b"
    r"|\b[ée]chou[ée]\w*|\b[ée]chec\b|\bn'a\s+pas\s+r[ée]ussi\b|\bnon\s+conforme\b"
    r"|\bfallit\w*|\bnon\s+superat\w*|\bfalh(?:ou|a)\b|\breprovad\w*|\bn[ãa]o\s+passou\b"
    r"|不合格|失敗|विफल|असफल|फेल",
    re.IGNORECASE,
)
_NOT_FAIL = re.compile(  # "did not fail", per language
    r"(?:\b(?:not|never|no)|n't)\s+(?:\w+\s+)?fail|\bnicht\s+(?:\w+\s+)?durchgefallen\b"
    r"|\bnicht\s+(?:\w+\s+)?(?:gescheitert|fehlgeschlagen)\b|失敗し(?:ませ|な)"
    r"|\bno\s+(?:\w+\s+)?fall[óo]\b|\bpas\s+[ée]chou[ée]\b|\bnon\s+(?:\w+\s+)?fallit\w*"
    r"|\bn[ãa]o\s+(?:\w+\s+)?falh\w*|不合格では(?:ない|ありません)|失敗(?:して)?(?:い)?(?:ません|ない)|विफल\s+नहीं",
    re.IGNORECASE,
)
_PASS = re.compile(
    r"\bpass(?:ed|es)?\b|successful(?:ly)?|\bbestanden\b|\bpas[óo]\b|\baprob\w+|\bsuper[óo]\b"
    r"|\br[ée]ussi\w*|\bconforme\b|\bsuperat\w+|\bpassat\w+|\bpassou\b|\baprovad\w+|合格|सफल|पास",
    re.IGNORECASE,
)
_NOT_YET = re.compile(
    r"\b(?:not|never|n't|unable|will|would|should|expected?|if|once|pending|subject\s+to|hope)\b"
    r"|\b(?:nicht|noch\s+nicht|wird|werden|sollte|erwartet|vorbehaltlich|ausstehend)\b"
    r"|\b(?:ser[áa]n?|deber[íi]a|se\s+espera|pendiente|sujeto)\b"
    r"|\b(?:ne|pas|sera|seront|devrait|attend\w*|sous\s+r[ée]serve)\b"
    r"|\b(?:non|sar[àa]|dovrebbe|in\s+attesa)\b|\b(?:n[ãa]o|deve|pendente)\b"
    r"|\bno\s+(?:\w+\s+){0,2}(?:aprob|super|pas)\w*|\b(?:nunca|jam[áa]s)\b|なかった|せず|しない"
    r"|ません|ない|予定|見込み|はず|未|नहीं|होगा|उम्मीद",
    re.IGNORECASE,
)


FAT_RESULT_CUE = re.compile(f"{_FAIL.pattern}|{_PASS.pattern}", re.IGNORECASE)


class FatReading(BaseModel):
    message_id: str
    equipment_id: str | None = None
    result: Literal["failed", "passed", "none"] = "none"
    retest_date: date | None = None
    quote: str | None = None
    suspicious_instruction: bool = False
    confidence: float = Field(default=0.0, ge=0, le=1)


def extract_fat(
    gateway: Gateway, msg: Message, equipment: list[dict]
) -> tuple[FatReading, CallRecord]:
    """One quarantined call. The model's ``message_id`` is never trusted."""
    payload = {
        "message_id": msg.id,
        "from_party": msg.from_party,
        "subject": msg.subject,
        "body": msg.body,
        "equipment": [{"id": e["id"], "kind": e["kind"]} for e in equipment],
    }
    user = "<<<UNTRUSTED_MESSAGE\n" + json.dumps(payload, ensure_ascii=False) + "\nUNTRUSTED_MESSAGE>>>"
    messages = [
        {"role": "system", "content": load_prompt("fat_read")},
        {"role": "user", "content": user},
    ]
    result, record = gateway.complete_json("extractor", messages, FatReading)
    return result.model_copy(update={"message_id": msg.id}), record


def unquoted(body: str) -> str:
    return "\n".join(x for x in body.splitlines() if not x.lstrip().startswith(">"))


def verify_fat(
    reading: FatReading, body: str, sent_on: date, equipment_ids: set[str]
) -> tuple[bool, str]:
    """``(ok, reason)`` for a non-"none" reading."""
    if reading.equipment_id not in equipment_ids:
        return False, "the equipment is not one this sender builds"
    text = normalize_text(unquoted(body))
    quote = resolve_quote(reading.quote or "", text)
    if not quote or quote not in text:
        if has_control_chars(reading.quote or ""):
            return False, "quote contains control characters (model encoding error)"
        return False, "quote is not in the email"
    # R74: judged on the whole sentence holding the quote; the re-test date stays in the quote
    sentence = sentence_of(unquoted(body), quote) or quote
    # R70: the quote must be about this equipment: name it (or it is the sender's only one)
    # and name no other of the sender's
    named = lambda e: re.search(rf"(?<![\w-]){re.escape(e)}(?![\w-])", sentence) is not None
    if any(named(e) for e in equipment_ids - {reading.equipment_id}):
        return False, "the quote is about other equipment"
    if len(equipment_ids) > 1 and not named(reading.equipment_id):
        return False, "the quote does not name the equipment"
    if reading.result == "failed":
        if not _FAIL.search(sentence) or _NOT_FAIL.search(sentence):
            return False, "the quote does not say the test failed"
        if reading.retest_date is None:
            return False, "no re-test date"
        if not quote_contains_date(quote, reading.retest_date) or len(quote_dates(sentence)) != 1:
            return False, "the quote does not state exactly the re-test date"
        if commitment_hedges(sentence)[0] is not None:
            return False, "the re-test date is hedged"
        if reading.retest_date < sent_on:
            return False, "the re-test date is before the email was sent"
        return True, "ok"
    if reading.result == "passed":
        if not _PASS.search(sentence) or _FAIL.search(sentence) or _NOT_YET.search(sentence):
            return False, "the quote does not state a passed test"
        return True, "ok"
    return False, "no result"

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
    normalize_text,
    quote_contains_date,
    quote_dates,
    sentence_of,
)
from keystone_agent.world.models import Message

__all__ = ["FAT_CUE", "FAT_RESULT_CUE", "FatReading", "extract_fat", "unquoted", "verify_fat"]

FAT_CUE = re.compile(r"\bFAT\b|factory[ -]acceptance|re-?test", re.IGNORECASE)
_FAIL = re.compile(r"\bfail(?:ed|s|ure)?\b|did\s+not\s+pass|not\s+passed|unsuccessful", re.IGNORECASE)
_NOT_FAIL = re.compile(r"(?:\b(?:not|never|no)|n't)\s+(?:\w+\s+)?fail", re.IGNORECASE)  # "did not fail"
_PASS = re.compile(r"\bpass(?:ed|es)?\b|successful(?:ly)?", re.IGNORECASE)
_NOT_YET = re.compile(
    r"\b(?:not|never|n't|unable|will|would|should|expected?|if|once|pending|subject\s+to|hope)\b",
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
    if not reading.quote or normalize_text(reading.quote) not in normalize_text(unquoted(body)):
        return False, "quote is not in the email"
    # R74: judged on the whole sentence holding the quote; the re-test date stays in the quote
    quote = reading.quote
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

"""Chasing tracked items and reading their answers (R68 G3, G4).

A job over tracked items sends templated emails (no model writes them) and reads replies
with one quarantined extractor call per inbound message. The model proposes ``{item_id,
value, quote}``; ``verify_answer`` is code and decides whether the item is confirmed: the
quote must be verbatim in the unquoted body, a purchase-order acknowledgement needs an
acknowledgement cue and one unhedged date in the quote's whole sentence (R74), the date itself in the quote, a document needs an attach cue
and no deferral. Nothing here touches the world: the engine applies a verified answer
through the gate, so the model writes no item field.
"""

from __future__ import annotations

import json
import re
from datetime import date

from pydantic import BaseModel, Field

from keystone_agent.llm.gateway import CallRecord, Gateway
from keystone_agent.runtime.decisions import Action, EvidenceRef
from keystone_agent.runtime.planner import load_prompt
from keystone_agent.specialists.extract import (
    commitment_hedges,
    docs_attached,
    has_control_chars,
    normalize_text,
    quote_contains_date,
    quote_dates,
    resolve_quote,
    sentence_of,
)
from keystone_agent.world.models import Message

__all__ = [
    "ItemAnswer",
    "ItemAnswers",
    "chase_action",
    "chase_email",
    "extract_item_answers",
    "verify_answer",
]


class ItemAnswer(BaseModel):
    item_id: str
    value: str | None = None
    quote: str | None = None


class ItemAnswers(BaseModel):
    message_id: str
    answers: list[ItemAnswer]
    suspicious_instruction: bool
    confidence: float = Field(ge=0, le=1)


def extract_item_answers(
    gateway: Gateway, msg: Message, open_items: list[dict]
) -> tuple[ItemAnswers, CallRecord]:
    """One quarantined call: which of the sender's open items does ``msg`` answer. The
    model's ``message_id`` is never trusted."""
    payload = {
        "message_id": msg.id,
        "from_party": msg.from_party,
        "subject": msg.subject,
        "body": msg.body,
        "open_items": [
            {k: i[k] for k in ("id", "kind", "ref", "ask", "expects")} | {"item_id": i["id"]}
            for i in open_items
        ],
    }
    for entry in payload["open_items"]:
        del entry["id"]
    user = "<<<UNTRUSTED_MESSAGE\n" + json.dumps(payload, ensure_ascii=False) + "\nUNTRUSTED_MESSAGE>>>"
    messages = [
        {"role": "system", "content": load_prompt("item_answer")},
        {"role": "user", "content": user},
    ]
    result, record = gateway.complete_json("extractor", messages, ItemAnswers)
    return result.model_copy(update={"message_id": msg.id}), record


# Acknowledgement cues: en, es, fr (confirm\w* covers confirmons/confirmé), de, it, pt, ja, hi. The
# CJK / Devanagari cues carry no \b (those scripts have no word boundaries).
_ACK_CUE = re.compile(
    r"\b(?:acknowledg\w*|confirm\w*|received|accept\w*|reconoc\w*|recibimos|acusamos\s+recibo"
    r"|accusons\s+r[ée]ception|best[äa]tig\w*|auftragsbest[äa]tigung|bestaetig\w*|conferm\w*"
    r"|recebemos|recebido|recib(?:ido|imos))\b"
    r"|受領|承知|確認しました|確認いたしました|注文を承り|पुष्टि|प्राप्त",
    re.IGNORECASE,
)
# Negated, future or pending wording, per language. A bare negator anywhere in the sentence refuses
# the answer (a false refusal goes to a human; a false acceptance would act on a wrong reading).
_NEGATED = re.compile(
    r"\b(?:not|never|cannot|can't|unable|won't|haven't|hasn't|no\s+(?:acknowledg|confirm))\b"
    r"|\bpending\b|\bto\s+be\s+confirmed\b|\bwill\s+confirm\b"
    # es / pt / it
    r"|\b(?:n[ãa]o|non|nunca|jam[áa]s|nem)\b|\ba[uú]n\s+no\b"
    r"|\bno\s+(?:\S+\s+){0,2}(?:hemos|podemos|confirm\w*|recib\w*|acus\w*|acept\w*|reconoc\w*)\b"
    r"|\b(?:pendiente|pendente|por\s+confirmar|a\s+confirmar"
    r"|confirmaremos|conferm(?:er[òo]|eremo|eranno|er[àa])|da\s+confermare|in\s+attesa|ancora\s+da"
    r"|confirmar[áa]n?|recibir\w*|seguir[áa]n?)\b"
    # de
    r"|\b(?:nicht|kein\w*|noch\s+nicht|nie|folgt|ausstehend|vorbehaltlich|zu\s+best[äa]tigen)\b"
    r"|\bwerden?\s+(?:wir\s+)?(?:\S+\s+){0,3}best[äa]tigen\b"
    # fr
    r"|\b(?:ne|n'|pas|jamais|non|[àa]\s+confirmer|confirmerons|confirmera(?:it|nt)?|en\s+attente|sous\s+r[ée]serve)\b"
    # ja / hi
    r"|ません|できない|いたしかねます|未確認|未定|予定|नहीं|नही|करेंगे|करूँगा",
    re.IGNORECASE,
)


def _unquoted(body: str) -> str:
    return "\n".join(x for x in body.splitlines() if not x.lstrip().startswith(">"))


def names(text: str, token: str) -> bool:
    """``token`` as a whole token of ``text`` (PO-2601 is not inside PO-26010)."""
    return re.search(rf"(?<![\w-]){re.escape(token)}(?![\w-])", text) is not None


def verify_answer(
    item: dict,
    answer: ItemAnswer,
    body: str,
    own_texts: list[str] | None = None,
    others: list[dict] | None = None,
) -> tuple[bool, str]:
    """``(ok, reason)`` for one non-empty answer (value and quote both given). ``own_texts``
    are Keystone's own mails to the sender (a doc named only in our request never counts).
    ``others`` are the sender's other open items (R70): the quote may not name one of them,
    and with any other open item the quote must name this one (for a date answer "the quote"
    means its whole sentence, R74; a document item is exempt when
    no other item expects the same document: its name already says which)."""
    if not answer.value or not answer.quote:
        return False, "empty answer"
    text = normalize_text(_unquoted(body))
    quote = resolve_quote(answer.quote, text)
    if quote not in text:
        if has_control_chars(answer.quote):
            return False, "quote contains control characters (model encoding error)"
        return False, "quote is not in the email"
    # R74: a date answer is judged on the whole sentence holding the quote (models quote a
    # minimal span); a document answer stays judged on the quote
    is_date = item["kind"] in ("po_ack", "delivery_confirm")
    sentence = (sentence_of(_unquoted(body), quote) or quote) if is_date else quote
    mine = names(sentence, item["ref"]) or names(sentence, item["id"])
    if is_date and re.fullmatch(r"PO-\d+", str(item["ref"])) and any(
        m != item["ref"] for m in re.findall(r"(?<![\w-])PO-\d+(?![\w-])", sentence)
    ):  # R77 review: a reply about another purchase order is not this one's answer
        return False, "the quote names another purchase order"
    if any(names(sentence, o["ref"]) or names(sentence, o["id"]) for o in others or [] if o["ref"] != item["ref"]) and not mine:
        return False, "the quote is about another item"
    same_doc = any(o["expects"] == item["expects"] for o in others or [])
    if others and not mine and (item["kind"] != "closeout_doc" or same_doc):
        return False, "the quote does not name this item"
    if is_date:
        try:
            when = date.fromisoformat(answer.value)
        except ValueError:
            return False, f"value {answer.value!r} is not an ISO date"
        if not _ACK_CUE.search(sentence) or _NEGATED.search(sentence):
            return False, "the quote does not acknowledge the order"
        if not quote_contains_date(quote, when):
            return False, "the quote does not state the date"
        if len(quote_dates(sentence)) > 1:
            return False, "the quote states more than one date"
        if commitment_hedges(sentence)[0] is not None:
            return False, "the date is hedged"
        return True, "ok"
    name = str(item["expects"]).removeprefix("doc:")
    if normalize_text(answer.value).casefold() != normalize_text(name).casefold():
        return False, "value is not the expected document"
    if normalize_text(name).casefold() not in quote.casefold():
        return False, "the quote does not name the document"
    if name not in docs_attached(_unquoted(body), [name], own_texts):
        return False, "the email does not say the document was sent"
    return True, "ok"


def chase_email(item: dict, party: dict, n: int) -> tuple[str, str]:
    """Subject and body of the n-th chase of an item: the item's own ask and due date,
    filled from world records only."""
    subject = f"Confirmation needed: {item['ref']} ({item['id']})"
    lead = "" if n == 1 else f"This is our request number {n}. "
    body = (
        f"Hello {party['name']},\n\n{lead}{item['ask']} Please reply by {item['due']}.\n\n"
        f"Regards,\nKeystone (synthetic)\n\nReference: {item['id']}"
    )
    return (subject if n == 1 else f"Follow-up: {subject}"), body


def chase_action(item: dict, party: dict, n: int) -> Action:
    subject, body = chase_email(item, party, n)
    return Action(
        type="send_email",
        step_id=f"item-{item['id']}" if n == 1 else f"item-{item['id']}-{n}",
        target={"party_id": item["holder"]},
        args={"subject": subject, "body": body, "about": [item["id"]]},
        evidence=[EvidenceRef(kind="record", id=item["id"])],
        confidence=1.0,
        rationale=f"tracked item {item['id']} is open: chase {item['holder']} (request {n})",
    )

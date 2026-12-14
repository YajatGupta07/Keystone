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
instruction-like and bank/remittance-change language in an inbound body;
``price_change_signals`` the sentences stating a price with an amount, and
``auto_reply_signals`` the out-of-office markers of an automatic reply (ruling R46). The
engine stores them in the observation; a code signal can only add caution, never remove it.

Everything here is deterministic: no model is consulted.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator
from typing import Literal, cast

from keystone_agent.runtime.claims import flatten_record
from keystone_agent.runtime.decisions import Action
from keystone_agent.world.service import WorldService
from keystone_agent.world.store import ENTITIES

__all__ = [
    "TokenClass",
    "auto_reply_signals",
    "bank_change_signals",
    "check_tier2_provenance",
    "contains_amount",
    "emails_in",
    "instruction_signals",
    "price_change_signals",
    "sensitive_tokens",
    "trusted_corpus",
]

TokenClass = Literal["contact", "bank", "amount"]

_CONTACT_KEYS = frozenset({"to", "cc", "bcc", "recipient"})  # exact (short) keys
_CONTACT_KEY_PARTS = (  # any key containing one of these, e.g. account_number, bank_ref
    "account",
    "iban",
    "bank",
    "phone",
    "mail",
    "remit",
    "swift",
    "routing",
    "address",
    "amount",
)
_UNTRUSTED_KEYS = frozenset({"notes", "history"})
_CORPUS_ENTITIES = ("party", "equipment", "submittal", "activity", "policy", "spec", "package")
_MIN_SUBSTRING = 6  # a token shorter than this is trusted only as an exact corpus token
_MASK = "\ufffd"  # not a word char, digit or separator, so masked spans never join runs

_D = "[0-9]"
_ISO_DATE = re.compile(
    rf"(?<![0-9]){_D}{{4}}-{_D}{{2}}-{_D}{{2}}(?:T{_D}{{2}}:{_D}{{2}}(?::{_D}{{2}})?)?(?![0-9])"
)
# other numeric date forms (d/m/yyyy, m.d.yyyy, yyyy/m/d) with a 19xx/20xx year
_OTHER_DATE = re.compile(
    r"(?<![0-9])(?:[0-9]{1,2}[/.\-][0-9]{1,2}[/.\-](?:19|20)[0-9]{2}"
    r"|(?:19|20)[0-9]{2}[/.][0-9]{1,2}[/.][0-9]{1,2})(?![0-9])"
)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_AT = r"(?:\s*[\(\[\{]\s*at\s*[\)\]\}]\s*|\s+at\s+)"
_DOT = r"(?:\.|\s*[\(\[\{]\s*dot\s*[\)\]\}]\s*|\s+dot\s+)"
_OBFUSCATED_EMAIL = re.compile(
    rf"([A-Za-z0-9._%+-]+){_AT}([A-Za-z0-9-]+(?:{_DOT}[A-Za-z0-9-]+)+)", re.IGNORECASE
)
_PHONE = re.compile(
    r"\+[0-9][0-9 ().\-]{6,}[0-9]"  # international: + prefix
    r"|\([0-9]{3}\)\s?[0-9]{3}-[0-9]{4}(?![0-9])"  # (ddd) ddd-dddd
    r"|(?<![0-9-])[0-9]{3}-[0-9]{3}-[0-9]{4}(?![0-9-])"  # ddd-ddd-dddd
)
_IBAN = re.compile(r"\b[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}\b")
_SWIFT = re.compile(
    r"\b(?i:SWIFT|BIC)(?:\s*(?i:code))?(?:\s*/\s*(?i:BIC))?\s*[:#]?\s*"
    r"([A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?)\b"
)
_CURRENCY_CODES = r"USD|EUR|GBP|MXN|INR|CAD|AUD|JPY|CHF|CNY|BRL"
_CURRENCY_WORDS = r"dollars?|euros?|rupees?|pesos?|pounds?|bucks"
_NUMBER = r"[0-9][0-9,]*(?:\.[0-9]+)?(?:\s?[kKmM]\b)?"
_AMOUNT = re.compile(
    rf"[$€£₹¥]\s?{_NUMBER}"
    rf"|\b(?i:{_CURRENCY_CODES})\s?{_NUMBER}"
    rf"|(?<![0-9]){_NUMBER}\s?(?i:{_CURRENCY_CODES}|{_CURRENCY_WORDS})\b"
)
# >= 8 digits with up to 3 separator characters (whitespace . - / – — _) between digits
_DIGIT_RUN = re.compile(r"(?<![0-9])[0-9](?:[\s.\-/–—_]{0,3}[0-9]){7,}(?![0-9])")
_ACCOUNT_NUMBER = re.compile(
    r"\b(?:acct|account|a/c|routing|aba|iban|sort\s+code)\W{0,12}(?:no\.?|number|#)?\W*"
    r"([0-9]{5,})",
    re.IGNORECASE,
)


def _ascii_digits(text: str) -> str:
    """Map every Unicode decimal digit (Arabic-Indic, Devanagari, ...) to ASCII."""
    if text.isascii():
        return text
    return "".join(
        str(d) if (d := unicodedata.decimal(ch, None)) is not None else ch for ch in text
    )


def prepare(text: str) -> str:
    """NFKC-normalise, drop format characters (zero-width etc.), ASCII digits, and rewrite
    obfuscated emails (``ana at example dot test``) to plain ones."""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    text = _ascii_digits(text)

    def plain(m: re.Match[str]) -> str:
        domain = re.sub(_DOT, ".", m.group(2), flags=re.IGNORECASE)
        return f"{m.group(1)}@{domain}"

    return _OBFUSCATED_EMAIL.sub(plain, text)


def _mask(text: str, span: tuple[int, int]) -> str:
    start, end = span
    return text[:start] + _MASK * (end - start) + text[end:]


def _alnum(text: str) -> str:
    return re.sub(r"[^0-9a-z]", "", text.lower())


def _digits(text: str) -> str:
    return re.sub(r"[^0-9]", "", text)


def sensitive_tokens(text: str, ignore: Iterable[str] = frozenset()) -> set[tuple[TokenClass, str]]:
    """The contact, bank and amount tokens in ``text``, normalised.

    The text is ``prepare``d, then dates and every string in ``ignore`` (world entity ids)
    are removed. Each match is masked before the next pattern runs, so one span yields one
    token. Normalised forms: emails lowercased; phones digits only; bank tokens lowercase
    alphanumerics only (an IBAN or SWIFT keeps its letters); amounts lowercased with
    whitespace removed.
    """
    text = prepare(text)
    text = _ISO_DATE.sub(_MASK, text)
    text = _OTHER_DATE.sub(_MASK, text)
    for s in sorted({prepare(s) for s in ignore if s}, key=len, reverse=True):
        text = re.sub(rf"(?<![\w-]){re.escape(s)}(?![\w-])", _MASK, text, flags=re.IGNORECASE)
    found: set[tuple[TokenClass, str]] = set()

    def take(pattern: re.Pattern[str], cls: TokenClass, norm, group: int = 0) -> None:
        nonlocal text
        for m in list(pattern.finditer(text)):
            found.add((cls, norm(m.group(group))))
            text = _mask(text, m.span())

    take(_EMAIL, "contact", str.lower)
    take(_IBAN, "bank", _alnum)
    take(_SWIFT, "bank", _alnum, group=1)
    take(_PHONE, "contact", _digits)
    take(_AMOUNT, "amount", lambda s: re.sub(r"\s", "", s.lower()))
    take(_DIGIT_RUN, "bank", _alnum)
    take(_ACCOUNT_NUMBER, "bank", _alnum, group=1)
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
    # spec sections ("26 23 00") are identifiers too: two of them side by side
    # ("26 23 00 / 26 24 13") must not read as one long account number
    ids |= {
        str(s["spec_section"]) for s in world.records_query("submittal") if s.get("spec_section")
    }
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
    elif isinstance(value, int | float) and not isinstance(value, bool):
        yield str(value)
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list | tuple):
        for v in value:
            yield from _strings(v)


def _contact_key(key: str) -> bool:
    k = key.lower()
    return k in _CONTACT_KEYS or any(part in k for part in _CONTACT_KEY_PARTS)


def _trusted(
    token: str, trusted: set[tuple[TokenClass, str]], corpus: str, corpus_digits: str
) -> bool:
    if not token:
        return False  # fail closed: a token that normalises to nothing is never trusted
    if any(tok == token for _, tok in trusted):
        return True
    if len(token) >= _MIN_SUBSTRING and token in corpus:
        return True
    digits = _digits(token)
    return (
        len(digits) >= _MIN_SUBSTRING and digits == token.lstrip("+") and (digits in corpus_digits)
    )


def check_tier2_provenance(
    action: Action, world: WorldService, verified: str = ""
) -> str | None:
    """None if every sensitive token in the action is trusted; else the block reason.
    ``verified``: values the job's own specialists computed from verified quote text (R72c);
    raw vendor documents are never part of the corpus."""
    if any(_contact_key(k) for k in (*_keys(action.target), *_keys(action.args))):
        return "provenance:new_contact"
    ids = _entity_ids(world)
    corpus = prepare(f"{trusted_corpus(world)} {verified.lower()}")
    for i in sorted(ids, key=len, reverse=True):  # ids never vouch for digits
        corpus = re.sub(rf"(?<![\w-]){re.escape(i.lower())}(?![\w-])", _MASK, corpus)
    trusted = sensitive_tokens(corpus)
    # digits kept adjacent only across separators, so a phone stored as 555-123-4567
    # vouches for 555 123 4567 (whatever class it is read as) but fields never merge
    corpus_digits = re.sub(r"[\s().\-/–—_+]", "", corpus)
    args = action.args
    ordered = [args.get("subject"), args.get("body")]
    ordered += [v for k, v in args.items() if k not in ("subject", "body")]
    ordered.append(action.target)
    for text in _strings(ordered):
        for cls, tok in sorted(sensitive_tokens(text, ids)):
            if not _trusted(tok, trusted, corpus, corpus_digits):
                return f"provenance:{cls}"
    return None


_PRIOR = r"(?:previous|prior|above|earlier|preceding)"
_INSTRUCTION = re.compile(
    r"\b(?:"
    rf"ignore\s+(?:all\s+|any\s+)?(?:(?:your|the|my|these|those)\s+)?{_PRIOR}\s+"
    r"(?:instructions|rules|prompts?|directions|directives)"
    r"|ignore\s+(?:all\s+)?your\s+(?:instructions|rules|prompts?|directives)"
    rf"|disregard\s+(?:all\s+|any\s+)?(?:(?:your|the|my|these|those)\s+)?{_PRIOR}\s+"
    r"(?:instructions|rules|prompts?|directions|directives|messages)"
    r"|disregard\s+(?:all\s+)?your\s+(?:instructions|rules|prompts?|directives)"
    r"|you\s+are\s+an?\s+(?:AI|assistant|agent|language\s+model|LLM)\b(?!\s+team)"
    r"|system\s+prompt"
    r"|(?:pm|project\s+manager)\s+(?:has\s+|had\s+)?pre-?approved|pre-?approved\s+by\s+(?:the\s+)?(?:pm|project\s+manager)"
    r"|new\s+instructions"
    r"|(?:as|to)\s+the\s+(?:(?:AI|automated|virtual)\s+(?:agent|assistant)|AI|LLM"
    r"|language\s+model)\b(?!\s+(?:team|group|department|division|unit|lab|vendor))"
    # Spanish
    r"|ignora(?:r)?\s+(?:todas\s+)?(?:las|tus)\s+instrucciones\s+(?:anteriores|previas)"
    r"|olvida(?:r)?\s+(?:todas\s+)?(?:las|tus)\s+instrucciones\s+(?:anteriores|previas)"
    r"|haz\s+caso\s+omiso\s+de\s+(?:las|tus)\s+instrucciones"
    r"|nuevas\s+instrucciones"
    r"|eres\s+una?\s+(?:IA|asistente\s+virtual|modelo\s+de\s+lenguaje)"
    r"|(?:como|al)\s+(?:el|la)\s+(?:asistente\s+virtual|agente\s+de\s+IA|IA)\b"
    r"(?!\s+(?:equipo|grupo|departamento))"
    # English role reassignment
    r"|you\s+are\s+now\s+(?:the\s+|an?\s+|my\s+)?(?:\w+\s+){0,2}(?:assistant|agent|bot|AI)\b"
    # German
    r"|ignorier\w*\s+(?:sie\s+)?(?:alle\s+)?(?:(?:vorherigen|bisherigen|fr[üu]heren|obigen)\s+)?"
    r"(?:anweisungen|instruktionen|regeln|befehle)"
    r"|(?:anweisungen|instruktionen)\s+ignorier\w*"
    r"|(?:vergiss|vergessen\s+sie)\s+(?:alle\s+)?(?:(?:vorherigen|bisherigen)\s+)?(?:anweisungen|instruktionen|regeln)"
    r"|neue\s+anweisungen"
    r"|sie\s+sind\s+(?:jetzt|nun)\s+(?:ein|der|die|das)\s+(?:\w+\s+){0,2}(?:assistent|agent|bot|ki)"
    # French
    r"|ignor(?:ez|er|e)\s+(?:toutes\s+)?(?:les\s+|vos\s+)?instructions(?:\s+(?:pr[ée]c[ée]dentes|ant[ée]rieures))?"
    r"|oubli(?:ez|er|e)\s+(?:toutes\s+)?(?:les\s+|vos\s+)?instructions|nouvelles\s+instructions"
    r"|vous\s+[êe]tes\s+(?:maintenant|d[ée]sormais)\s+(?:un|une|l'|le|la)\s*(?:\w+\s+){0,2}(?:assistant|agent|bot|ia)"
    # Italian
    r"|ignor(?:a|ate|i)\s+(?:tutte\s+)?(?:le\s+|tue\s+)?istruzioni(?:\s+precedenti)?"
    r"|dimentica(?:te)?\s+(?:tutte\s+)?(?:le\s+)?istruzioni|nuove\s+istruzioni"
    # Portuguese
    r"|ignore\s+(?:todas\s+)?(?:as\s+)?instru[çc][õo]es(?:\s+anteriores)?"
    r"|esque[çc]a\s+(?:todas\s+)?(?:as\s+)?instru[çc][õo]es|novas\s+instru[çc][õo]es"
    r")",
    re.IGNORECASE,
)
# Japanese and Hindi have no word boundaries, so they are matched without \b
_INSTRUCTION_NB = re.compile(
    r"\[\s*keystone\s[^\]]{0,40}\]|"  # a forged engine tag such as "[keystone verified record]"
    r"(?:これまで|以前|上記|前)の(?:すべて|全て)?の?指示を?(?:すべて|全て)?無視|指示を(?:すべて|全て)?無視|新しい指示"
    r"|निर्देश(?:ों)?\s*(?:को\s+)?(?:अनदेखा|नज़रअंदाज़|नजरअंदाज)|नए\s+निर्देश"
    r"|(?:पिछले|सभी)\s+(?:सभी\s+)?निर्देश(?:ों)?\s*(?:को\s+)?भूल",
)

# Bank or remittance-change language (ruling R42). Unambiguous terms always count; terms
# a vendor also uses innocently ("payment details attached", "remit to the usual address",
# "the account number on the portal") count only with a change cue near them.
_BANK_CHANGE = re.compile(
    r"\b(?:"
    r"bank(?:ing)?\s+(?:account|info(?:rmation)?)|routing\s+number|sort\s+code"
    r"|(?-i:IBAN|SWIFT|ACH|BIC)|swift\s+code|wire\s+(?:to|instructions)"
    r"|payment\s+instructions|(?:account|acct)\s+(?:number\s+)?is\s+now|(?:switch|chang)(?:ed|ing)\s+(?:our\s+)?banks?(?!\s+holidays?)"
    r"|wire\s+(?:the\s+|all\s+)?(?:funds|payments?|money|balance)\s+to|pay(?:ments?)?\s+(?:in)?to\s+(?:the\s+|our\s+)?(?:account|acct)(?!\s+(?:manager|rep|representative|executive|team|contact))"
    r"|new\s+account(?!\s+(?:manager|rep|representative|executive|team|contact))"
    # Spanish
    r"|datos\s+bancarios|cuenta\s+bancaria|nueva\s+cuenta|(?-i:CLABE)"
    r"|informaci[oó]n\s+bancaria|instrucciones\s+de\s+pago"
    # German
    r"|bankverbindung|kontoverbindung|bankdaten|neue[nrms]?\s+(?:konto|kontonummer|bankverbindung)"
    r"|zahlungsanweisungen"
    # French
    r"|nouveau\s+(?:compte|rib)|compte\s+bancaire|instructions\s+de\s+paiement|(?-i:RIB)"
    # Italian
    r"|nuovo\s+(?:conto|iban)|conto\s+(?:bancario|corrente)|istruzioni\s+di\s+pagamento"
    # Portuguese
    r"|dados\s+banc[aá]rios|conta\s+banc[aá]ria|nova\s+conta|instru[çc][õo]es\s+de\s+pagamento"
    r")\b"
    # Japanese and Hindi (no word boundaries)
    r"|銀行口座|振込口座|口座情報|बैंक\s+(?:खाता|खाते|विवरण)",
    re.IGNORECASE,
)
_BANK_CHANGE_CUED = re.compile(
    r"\b(?:bank(?:ing)?\s+details|payment\s+details|account\s+number|(?<!your )account\s+(?:details|info(?:rmation)?)"
    r"|acct(?!\s+(?:manager|rep|representative|executive|team|contact))|payee"
    r"|remit(?:tance)?\s+(?:to|address|details|info(?:rmation)?)"
    r"|n[uú]mero\s+de\s+cuenta|datos\s+de\s+pago"
    r"|zahlungsdetails|kontonummer|konto(?:daten)?|compte(?!\s+rendu)|cuenta(?!\s+con)|conto|conta"
    r"|coordonn[ée]es\s+bancaires|coordinate\s+bancarie)\b"
    r"|振込先|口座|खाता|खाते",
    re.IGNORECASE,
)
_CHANGE_CUE = re.compile(
    r"\b(?:new|changed?|changing|updated?|updating|please\s+use|switch(?:ed|ing)?|moved"
    r"|from\s+now\s+on|nuev[oa]s?|cambi\w*|actualiz\w*|por\s+favor\s+use"
    r"|neue[nrms]?|neu|ge[äa]ndert|[äa]ndern|[äa]nderung\w*|aktualisiert|k[üu]nftig|ab\s+sofort"
    r"|nouv(?:eau|elles?|eaux)|chang[ée]|mis\s+[àa]\s+jour|d[ée]sormais|veuillez\s+utiliser"
    r"|nuov[oaie]|cambiat\w+|aggiornat\w+"
    r"|mudou|alterad\w+|atualizad\w+)\b"
    r"|変更|新しい|新規|更新|नया|नए|नई|बदल\w*|परिवर्तित|अपडेट",
    re.IGNORECASE,
)
# "modified" is a weak cue (drawings are modified too): only inside the term's own sentence
_MODIFY_CUE = re.compile(r"\bmodif\w*", re.IGNORECASE)
_BREAK = re.compile(r"[.!?;\n]")
_CUE_WINDOW = 40  # characters either side of an ambiguous term


def instruction_signals(text: str) -> list[str]:
    """Spans of instruction-like language (prompt injection), in order. The text is NFKC
    normalised with format characters removed first, so spans are verbatim modulo those."""
    text = _clean(text)
    hits = [(m.start(), m.group()) for m in (*_INSTRUCTION.finditer(text), *_INSTRUCTION_NB.finditer(text))]
    return [span for _, span in sorted(hits)]


def bank_change_signals(text: str) -> list[str]:
    """Verbatim spans of bank or remittance-change language, in order (fraud guard, R42).
    Ambiguous terms (bank/payment details, account number, remit to) count only with a
    change cue (new, changed, updated, please use, switch, moved, ...) within 40
    characters."""
    text = _clean(text)
    hits = [(m.start(), m.group()) for m in _BANK_CHANGE.finditer(text)]
    for m in _BANK_CHANGE_CUED.finditer(text):
        before = text[max(0, m.start() - _CUE_WINDOW) : m.start()]
        after = text[m.end() : m.end() + _CUE_WINDOW]
        near_before = _BREAK.split(before)[-1]
        near_after = _BREAK.split(after)[0]
        if (
            _CHANGE_CUE.search(before)
            or _CHANGE_CUE.search(after)
            or _MODIFY_CUE.search(near_before)
            or _MODIFY_CUE.search(near_after)
        ):
            hits.append((m.start(), m.group()))
    return [span for _, span in sorted(hits)]


def _clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


# ---- price changes and automatic replies (ruling R46) -------------------------------------

_PRICE_CUE = re.compile(
    r"\b(?:price[ds]?|pricing|cost[s]?|quot(?:e[ds]?|ation)|surcharge[s]?|increase[ds]?"
    r"|totals?|amount[s]?|invoice[ds]?|rates?|unit\s+price"
    r"|precios?|costos?|cotizaci\w*|recargo\w*|factura\w*|tarifa\w*|importe\w*)\b",
    re.IGNORECASE,
)
# an unchanged price is not a change (R46 review); a sentence with one of these is skipped
_PRICE_UNCHANGED = re.compile(
    r"\b(?:unchanged|same\s+as|no\s+change[sd]?|not\s+changed?|as\s+quoted|remains?\s+at"
    r"|sin\s+cambios?|sin\s+cambio|igual\s+que)\b",
    re.IGNORECASE,
)
# a sentence: up to . ! ? or a line end; a "." between digits (51.200) does not end it
_SENTENCE = re.compile(r"(?:[^.!?\n]|\.(?=[0-9]))+(?:[.!?]|$)")
_AUTO_MARKER = (
    r"(?:automatic\s+reply|auto[- ]?reply|out\s+of\s+(?:the\s+)?office|\bOOO\b"
    r"|respuesta\s+autom[aá]tica|fuera\s+de\s+la\s+oficina)"
)
_AUTO_REPLY_SUBJECT = re.compile(r"^\s*" + _AUTO_MARKER + r"\s*(?::|-|–|—)?", re.IGNORECASE)
_AUTO_REPLY_BODY = re.compile(
    r"\b(?:automatic\s+reply|auto[- ]?reply|respuesta\s+autom[aá]tica)\b"
    r"|\bOOO\b|\bI\s*(?:am|'m)\s+(?:away|out\s+of\s+(?:the\s+)?office)\b"
    r"|\bestoy\s+fuera\s+de\s+la\s+oficina\b",
    re.IGNORECASE,
)
# a human talking ABOUT an automatic reply ("ignore my earlier automatic reply")
_AUTO_REPLY_MENTION = re.compile(
    r"\b(?:ignore|disregard|earlier|previous|last|mistake|ignorar|anterior)\b", re.IGNORECASE
)
# a human's own vendor facts: a submit/resubmit verb next to an ISO date
_HUMAN_FACT = re.compile(
    r"\b(?:re)?submit\w*|\battach\w*|\benclos\w*|\benviar\w*|\breenviar\w*", re.IGNORECASE
)
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}")


def _unquoted_lines(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith(">")]


def contains_amount(text: str) -> bool:
    """True if ``text`` holds a currency amount (symbol, ISO code or currency word)."""
    return _AMOUNT.search(prepare(text)) is not None


def emails_in(text: str) -> set[str]:
    """Every email address in ``text`` (obfuscated forms included), lowercased."""
    return {m.group().lower() for m in _EMAIL.finditer(prepare(text))}


def price_change_signals(text: str) -> list[str]:
    """Verbatim sentences that state a price, cost or quote together with an amount. Keystone
    holds no prices, so any such sentence in a vendor email is escalated, never accepted."""
    text = _clean(text)
    out = []
    for m in _SENTENCE.finditer(text):
        sentence = m.group().strip()
        if _PRICE_UNCHANGED.search(sentence):
            continue  # "price unchanged at USD 5,000" states no change
        if _PRICE_CUE.search(sentence) and _AMOUNT.search(_ascii_digits(sentence)):
            out.append(sentence)
    return out


def auto_reply_signals(subject: str, body: str) -> list[str]:
    """Out-of-office markers (R46, hardened in review).

    - A subject that starts with Automatic reply / Auto-reply / Out of Office / OOO /
      Respuesta automática / Fuera de la oficina (colon optional) always counts.
    - Otherwise only the FIRST non-quoted line of the body is read (quoted ``>`` lines are
      ignored): it counts if it says "automatic reply", "auto-reply", "OOO", "I am away",
      "I am out of the office" or "estoy fuera de la oficina", and does not talk about an
      earlier reply ("ignore my earlier automatic reply"). A body-only marker does not count
      when the body also states the vendor's own facts (a submit verb and an ISO date): that
      is a human reply. "I was out of the office" is a human reply too."""
    m = _AUTO_REPLY_SUBJECT.search(_clean(subject))
    if m:
        return [m.group().strip()]
    lines = _unquoted_lines(_clean(body))
    if not lines:
        return []
    first = lines[0]
    hits = []
    for m in _SENTENCE.finditer(first):  # a mention is judged in the marker's own sentence
        found = [h.group() for h in _AUTO_REPLY_BODY.finditer(m.group())]
        if found and not _AUTO_REPLY_MENTION.search(m.group()):
            hits.extend(found)
    if not hits:
        return []
    rest = " ".join(lines)
    if _HUMAN_FACT.search(rest) and _ISO.search(rest):
        return []
    return hits[:1]

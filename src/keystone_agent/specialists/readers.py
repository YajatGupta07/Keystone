"""Deterministic readers for money, unit values and lead times (Beta KNOWN_GAPS).

Rule for every reader here: read only what is unambiguous, return ``None`` otherwise (the caller
turns that into "unknown" and a human). Numbers are parsed in code, never taken from a model.
Nothing is converted unless the factor is exact (SI prefixes, 7 days = 1 week); currencies are
never converted at all.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import NamedTuple

__all__ = [
    "MONEY_PAT",
    "NUM_PAT",
    "STRAY_MONEY",
    "LeadTime",
    "Money",
    "currencies_of",
    "declared_currency",
    "find_money",
    "numbers_in",
    "parse_lead_time",
    "parse_number",
    "to_base_unit",
    "unresolved_codes",
]

ISO_CODES = ["USD", "EUR", "GBP", "JPY", "INR", "MXN", "CAD", "AUD", "NZD", "CHF", "CNY", "SGD", "HKD", "BRL", "ZAR", "SEK", "NOK", "DKK", "KRW", "AED", "SAR", "PLN", "CZK", "TRY"]
ZERO_DECIMAL = {"JPY", "KRW"}
_DOT_GROUP = {"EUR", "BRL", "DKK", "NOK", "TRY", "ARS"}  # "." groups thousands, "," is the decimal point
_CODE = "(?:" + "|".join(ISO_CODES) + ")"
_PRE = rf"(?:US\$|[$€£¥₹]|Rs\.?|{_CODE}\b)"
_SUF = rf"(?:[€£¥₹円]|\b{_CODE}\b)"
# 1 234 567 / 1,234,567.89 / 1.234.567,89 / 12,34,567.00 / 1234.5 ; a space only groups exactly 3 digits
NUM_PAT = r"\d{1,3}(?:[   ]\d{3})+(?:[.,]\d+)?|\d[\d.,]*\d|\d"
MONEY_PAT = rf"(?:{_PRE}[^\S\n]?(?:{NUM_PAT})(?:[^\S\n]?{_SUF})?|(?:{NUM_PAT})[^\S\n]?{_SUF})"
_MONEY = re.compile(
    rf"(?<![\w$])(?:(?P<pre>{_PRE})[^\S\n]?(?P<n1>{NUM_PAT})(?:[^\S\n]?(?P<suf1>{_SUF}))?|(?P<n2>{NUM_PAT})[^\S\n]?(?P<suf>{_SUF}))"
)
# any money-looking token, however glued (C$500, R$ 500,00, USD48,000, usd 4,800): for flagging only
STRAY_MONEY = re.compile(
    rf"(?:[$€£¥₹₩]|(?<![A-Za-z])(?:{_CODE}|Rs\.?|Fr\.?|kr\.?))\s?\d"
    rf"|\d\s?(?:[€£¥₹円₩]|{_CODE}(?![A-Za-z])|(?:kr|Fr)(?![A-Za-z]))",
    re.IGNORECASE,
)
_SYMBOL = {"US$": ("USD", False), "$": ("USD", True), "€": ("EUR", False), "£": ("GBP", False),
           "¥": ("JPY", True), "円": ("JPY", False), "₹": ("INR", False), "RS": ("INR", False)}
# a bare symbol may be one of several currencies; a quote that names one of them resolves it
_LOOSE = {"USD": {"USD", "MXN", "CAD", "AUD", "NZD", "SGD", "HKD"}, "JPY": {"JPY", "CNY"}}
_DECLARED = re.compile(
    rf"(?:currency|moneda|w[äa]hrung|devise|valuta|moeda|通貨)\s*[:：]\s*({_CODE})\b", re.IGNORECASE
)


class Money(NamedTuple):
    raw: str
    start: int
    end: int
    number: str  # the digits as written
    code: str  # ISO code, or the one a bare symbol usually means
    loose: bool  # True for a bare "$" or "¥"


def _grouped(ip: str, sep: str) -> bool:
    g = ip.split(sep)
    if not 1 <= len(g[0]) <= 3 or not all(x.isdigit() for x in g) or len(g[-1]) != 3 and len(g) > 1:
        return False
    mid = g[1:-1]
    return all(len(x) == 3 for x in mid) or (sep == "," and all(len(x) == 2 for x in mid))  # Indian


def parse_number(s: str, *, money: bool = False, zero_decimal: bool = False,
                 currency: str | None = None) -> Decimal | None:
    """``Decimal`` of one written number, or None when its separators are ambiguous or
    malformed. Money never has 3 decimals, so ``1.234`` / ``1,234`` is a thousands group there;
    for any other quantity a lone separator before exactly 3 digits is ambiguous (unless the
    integer part is 0, then it is a decimal point). With ``currency`` given, that lone separator
    is a thousands group only when it is the currency's own ("$1.125", "EUR 1,234" -> None)."""
    s = re.sub(r"[   ]", "", s)
    seps = [c for c in s if c in ".,"]
    if not s.replace(".", "").replace(",", "").isdigit():
        return None
    if not seps:
        return Decimal(s)
    last = max(s.rfind("."), s.rfind(","))
    ip, sep, fp = s[:last], s[last], s[last + 1 :]
    if len(set(seps)) == 2:  # the later one is the decimal point, the other groups thousands
        other = "," if sep == "." else "."
        if not (1 <= len(fp) <= 2 and fp.isdigit() and _grouped(ip, other)):
            return None
        out = Decimal(ip.replace(other, "") + "." + fp)
    elif len(seps) > 1:  # one kind, repeated: thousands groups only
        if not _grouped(s, sep):
            return None
        out = Decimal(s.replace(sep, ""))
    elif len(fp) == 3 and ip != "0":
        if not money or (currency is not None and sep != ("." if currency in _DOT_GROUP else ",")):
            return None
        out = Decimal(ip + fp) if 1 <= len(ip) <= 3 else None
    elif len(fp) in (1, 2) or ip == "0":
        out = Decimal(ip + "." + fp)
    else:
        return None
    if out is not None and zero_decimal and out != out.to_integral_value():
        return None  # yen has no minor unit: a fraction is a misread
    return out


def find_money(text: str) -> list[Money]:
    """Every amount with a currency symbol or code (prefix or suffix) in ``text``."""
    out = []
    for m in _MONEY.finditer(text):
        tok = m.group("pre") or m.group("suf")
        code, loose = _SYMBOL.get(tok.rstrip(".").upper() if tok[0].isalpha() else tok,
                                  (tok.upper(), False))
        if m.group("pre") and m.group("suf1"):  # "$1,000 MXN": the trailing code names the currency
            s1 = m.group("suf1")
            c2 = _SYMBOL.get(s1, (s1.upper(), False))[0]
            if c2 == code:
                loose = False
            elif loose and c2 in _LOOSE.get(code, ()):
                code, loose = c2, False
            else:
                code = f"{code}/{c2}"  # two currencies on one amount: never one readable value
        out.append(Money(m.group(0), m.start(), m.end(), m.group("n1") or m.group("n2"), code, loose))
    return out


def declared_currency(text: str) -> str | None:
    """The ISO code of a ``Currency: XXX`` line, None when there is none or several differ."""
    found = {c.upper() for c in _DECLARED.findall(text)}
    return found.pop() if len(found) == 1 else None


_WORDS = re.compile(
    r"(?<![A-Za-zÀ-ÿ])(?:(canadian)|(australian)|(mexican|pesos?)|(reais|brazilian)|(yuan|renminbi|rmb)"
    r"|(singapore)|(hong\s*kong)|(new\s+zealand)|(euros?)|(rupees?)|(yen)|(swiss|francs?)|(kronor|kronas?|kroner|krone)"
    r"|(sterling|pounds?))(?![A-Za-zÀ-ÿ])", re.IGNORECASE)
_WORD_CODE = ("CAD", "AUD", "MXN", "BRL", "CNY", "SGD", "HKD", "NZD", "EUR", "INR", "JPY", "CHF", "SEK", "GBP")


def unresolved_codes(text: str, amounts: list[Money], declared: str | None) -> bool:
    """True when a bare ``$``/``¥`` amount sits in a text that names an ISO code no amount resolves
    to (prose "prices are in MXN", "Currency - CAD"): the symbol's meaning is then in doubt."""
    if not any(m.loose for m in amounts):
        return False
    seen = set(currencies_of(amounts, declared)[0])
    words = {_WORD_CODE[m.lastindex - 1] for m in _WORDS.finditer(text)}  # "Canadian dollars", "pesos"
    return any(c not in seen for c in re.findall(rf"(?<![\w$]){_CODE}(?!\w)", text)) or bool(words - seen)


def currencies_of(amounts: list[Money], declared: str | None) -> tuple[set[str], list[str]]:
    """``(codes, per-amount code)``: a bare ``$`` or ``¥`` takes the declared currency when that
    is one it can mean; a declared currency no amount uses is itself a second currency (a
    conflict is never resolved by guessing)."""
    per = [declared if m.loose and declared in _LOOSE.get(m.code, ()) else m.code for m in amounts]
    codes = set(per)
    if declared and declared not in codes:
        codes.add(declared)
    return codes, per


def numbers_in(text: str) -> set[float]:
    """Every number written in ``text`` (any grouping style), for checking a value is in its quote."""
    out = set()
    for m in re.finditer(NUM_PAT, text):
        for money in (True, False):
            n = parse_number(m.group(0), money=money)
            if n is not None:
                out.add(float(n))
    return out


# ---- units ---------------------------------------------------------------------------------

# exact SI prefixes only; tons, TR, BTU/h, kVA vs kW are NOT here (not exact: unknown)
_BASE = {"V": ("V", 1), "kV": ("V", 1000), "MV": ("V", 10**6),
         "A": ("A", 1), "kA": ("A", 1000), "MA": ("A", 10**6),
         "W": ("W", 1), "kW": ("W", 1000), "MW": ("W", 10**6), "GW": ("W", 10**9),
         "kWe": ("W", 1000), "MWe": ("W", 10**6)}  # kWe: electrical output, same watts


def to_base_unit(number: str, unit: str, dimension: str, target: str) -> float | None:
    """``number`` written in ``unit`` as a value in ``target`` (e.g. 65000 A -> 65 kA), only
    when both units are SI-prefixed forms of ``dimension`` (V, A or W); None otherwise."""
    if unit not in _BASE or target not in _BASE or {_BASE[unit][0], _BASE[target][0]} != {dimension}:
        return None
    n = parse_number(number)
    return None if n is None else float(n * _BASE[unit][1] / _BASE[target][1])


# ---- lead time -----------------------------------------------------------------------------

_L = r"(?<![A-Za-zÀ-ÿ])"
_LE = r"(?![A-Za-zÀ-ÿ])"
_WEEK = (r"weeks?|wochen?|semanas?|semaines?|settimane|settimana|semana|週間|週|सप्ताह|हफ़्ते|हफ्ते|हफ्ता")
_DAY = r"days?|tagen?|d[ií]as?|jours?|giorni|giorno|dias?|日間|दिन"
_MONTH = r"months?|monate?n?|meses|mes|mois|mesi|mese|ヶ月|か月|ヵ月|カ月|महीने|महीना|माह"
_UNIT = re.compile(rf"(?:{_L}(?:(?P<w>{_WEEK})|(?P<d>{_DAY})|(?P<m>{_MONTH})){_LE}|(?P<cw>週間|週)|(?P<cd>日間)|(?P<cm>[ヶか]月|[ヵカ]月))",
                   re.IGNORECASE)
_BUSINESS = re.compile(
    r"(?<![A-Za-zÀ-ÿ])(?:business|working|h[áa]biles|[úu]teis|ouvr[ée]s|ouvrables|lavorativ\w+|werktag\w*|arbeitstag\w*)(?![A-Za-zÀ-ÿ])"
    r"|営業日|कार्य\s*दिवस|कार्यदिवस", re.IGNORECASE)
_RANGE = re.compile(rf"(?:{NUM_PAT})\s*(?:-|–|—|to|bis|a|à|au|al|e|~|〜|から)\s*(?:{NUM_PAT})")
LEAD_LABEL = (
    r"(?:delivery\s+time|delivery|lead\s*time|lieferzeit|lieferfrist|liefertermin|plazo\s+de\s+entrega"
    r"|tiempo\s+de\s+entrega|d[ée]lai\s+de\s+livraison|d[ée]lai|prazo\s+de\s+entrega|tempo\s+di\s+consegna"
    r"|consegna|納期|納品|आपूर्ति\s+समय|डिलीवरी(?:\s+समय)?)"
)


class LeadTime(NamedTuple):
    value: float | None  # in ``unit``; None when not one exact reading
    unit: str  # "weeks" | "days"
    note: str | None  # why value is None: "range", "months", "ambiguous", "no number"


# a calendar week ("week 32", "32nd week", "32. Woche", "semana 32", "第32週", "KW 32") is a date, not a duration
_CAL_WEEK = re.compile(
    r"(?<![A-Za-zÀ-ÿ])(?:week|woche|semana|semaine|settimana|wk|kw|cw)\s*(?:no\.?\s*)?\d"
    r"|\d+(?:st|nd|rd|th|\.|º|ª|ème)\s*(?:week|woche|semana|semaine|settimana)(?![A-Za-zÀ-ÿ])"
    r"|第\s*\d+\s*週", re.IGNORECASE)
# "6+ weeks", "at least / more than / over / minimum 6 weeks", "6 weeks or more" are lower bounds, never
# exact. "up to / within / no more than N" promises at most N, which is not a quoted delivery time: a
# bound is unknown too (a human decides whether "within 6 weeks" is firm).
_BOUND = re.compile(
    r"\d\s*\+|(?<![A-Za-zÀ-ÿ])(?:more\s+than|at\s+least|minimum|min\.?|over|exceeding|up\s*to|within|no\s+more\s+than"
    r"|maximum|max\.?|or\s+(?:more|longer|less|fewer)|mindestens|bis\s+zu|innerhalb|h[öo]chstens|m[áa]s\s+de|al\s+menos|m[íi]nimo"
    r"|approx\w*|about|around|circa|ca\.|estimated|aprox\w*|~|hasta|dentro\s+de|plus\s+de|au\s+moins|au\s+maximum|jusqu|sous|oltre|almeno|entro|mais\s+de|pelo\s+menos)(?![A-Za-zÀ-ÿ])"
    r"|以上|超|以内|以下|より多|未満", re.IGNORECASE)


def parse_lead_time(text: str) -> LeadTime:
    """A lead-time phrase in en/de/es/fr/pt/it/ja/hi. Weeks stay weeks; days become weeks only
    when an exact multiple of 7, else stay days; months are not an exact number of weeks and a
    range or a phrase holding several numbers is not one value: all of those give ``None``."""
    if _BUSINESS.search(text):  # 35 business days is about 7 weeks, not 5: not an exact reading
        return LeadTime(None, "weeks", "business days")
    if _CAL_WEEK.search(text):
        return LeadTime(None, "weeks", "calendar week")
    if _BOUND.search(text):
        return LeadTime(None, "weeks", "bound")
    nums = [m for m in re.finditer(NUM_PAT, text)]
    units = list(_UNIT.finditer(text))
    if _RANGE.search(text) and units:
        return LeadTime(None, "weeks", "range")
    if len(nums) != 1 or len(units) < 1:
        return LeadTime(None, "weeks", "ambiguous" if nums else "no number")
    n = parse_number(nums[0].group(0))
    u = units[0]
    if n is None or len({x.lastgroup for x in units}) != 1:
        return LeadTime(None, "weeks", "ambiguous")
    if n == 0:
        return LeadTime(None, "weeks", "zero")
    kind = u.lastgroup
    if kind in ("m", "cm"):
        return LeadTime(None, "weeks", "months")
    if kind in ("d", "cd"):
        return LeadTime(float(n / 7), "weeks", None) if n % 7 == 0 else LeadTime(float(n), "days", None)
    return LeadTime(float(n), "weeks", None)

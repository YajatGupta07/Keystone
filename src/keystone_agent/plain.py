"""Plain-English helpers for the story page and the live UI: dates, money, names, step phrases.

Pure string functions. Callers still pass every result through ``html.escape``.
"""

from __future__ import annotations

import re
from datetime import date

__all__ = [
    "STEP_PHRASES", "date_s", "humanize", "money", "names", "ordinal", "prose", "quote_value",
    "requirement_line", "step_phrase",
]

STEP_PHRASES = {  # compose-step / specialist name -> what a person would say
    "find_vendors": "Find vendors who can supply the package",
    "request_quotes": "Ask vendors who have not quoted to send a quote (needs your approval)",
    "compare_bids": "Compare their bids",
    "spec_check": "Check each quote against the spec",
    "reconcile": "Pick the best compliant bid",
    "place_order": "Place the order (needs your approval)",
    "watch_delivery": "Watch the delivery",
    "cross_check_dates": "Check the carrier's pickup date against the vendor's ship date",
}
_REQ = {  # requirement -> (label, how the need reads, unit)
    "voltage": ("Voltage", "needs {v}", " V"),
    "min_ka": ("Short-circuit rating", "needs at least {v}", " kA"),
    "max_weeks": ("Delivery", "needs within {v}", " weeks"),
}
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_CENTS = re.compile(r"\$(\d[\d,]*)\.00\b")
_ID = re.compile(r"\b(V-[A-Z0-9]+)\b")


def date_s(iso: str) -> str:
    """``2027-04-19`` -> ``19 Apr 2027``; anything else comes back unchanged."""
    try:
        d = date.fromisoformat(str(iso)[:10])
    except ValueError:
        return str(iso)
    return f"{d.day} {d:%b %Y}"


def money(x: object) -> str:
    """``155500.0`` -> ``$155,500``; cents only when there are some."""
    try:
        v = float(x)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return str(x)
    return f"${v:,.0f}" if v == int(v) else f"${v:,.2f}"


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def humanize(name: str) -> str:
    text = str(name).replace("_", " ").replace("-", " ").strip()
    return text[:1].upper() + text[1:]


def names(text: str, parties: dict) -> str:
    """Vendor ids in prose become their organisation name."""
    return _ID.sub(lambda m: str((parties.get(m.group(1)) or {}).get("org") or m.group(1)), text)


def prose(text: object, parties: dict | None = None) -> str:
    """Our own sentences (never verbatim quotes): dates as ``19 Apr 2027``, whole-dollar money,
    vendor ids as names, requirement keys as words."""
    s = str(text)
    s = _ISO.sub(lambda m: date_s(m.group(0)), s)
    s = _CENTS.sub(r"$\1", s)
    for key, (label, _, _) in _REQ.items():
        s = s.replace(key, label.lower() if key != "voltage" else "voltage")
    return names(s, parties) if parties else s


def step_phrase(step: dict, parties: dict | None = None) -> str:
    sid = str(step.get("id", ""))
    if sid in STEP_PHRASES:
        return STEP_PHRASES[sid]
    desc = str(step.get("description") or sid)
    first = desc.split(" ", 1)[0]
    if first in STEP_PHRASES:
        return STEP_PHRASES[first]
    if "_" in first:  # an unknown machine name: say it as words
        desc = humanize(first) + desc[len(first):]
    return prose(desc, parties)


def quote_value(quote: object) -> str:
    """The value part of a quote line: ``Delivery: 16 weeks from purchase order`` -> ``16 weeks``."""
    q = str(quote or "")
    q = q.split(":", 1)[1].strip() if ":" in q else q
    return q.split(" from ", 1)[0].strip()


def requirement_line(check: dict) -> str:
    """``Voltage: needs 480 V, quote says 480 V`` from one spec_check row."""
    req = str(check.get("requirement", ""))
    label, need, unit = _REQ.get(req, (humanize(req), "needs {v}", ""))
    try:
        v = f"{float(check.get('spec_value')):g}"
    except (TypeError, ValueError):
        v = str(check.get("spec_value"))
    said = quote_value(check.get("quote")) or "nothing stated"
    return f"{label}: {need.format(v=v + unit)}, quote says {said}"

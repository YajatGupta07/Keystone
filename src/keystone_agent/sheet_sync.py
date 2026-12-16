"""Write what Keystone recorded back into the user's submittal sheet.

Only two columns are ever written, "Keystone promised date" and "Keystone status", and only a
value that the run's ledger backs: the last applied ``update_record`` on that submittal. A
submittal the run recorded nothing for gets no cell. Nothing already in the sheet is overwritten
except those two columns, and a cell that already holds the value is left alone (idempotent).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from keystone_agent.importer import ImportErrors, id_column
from keystone_agent.story import load_run

__all__ = ["Change", "plan_sync", "recorded_facts"]

HEADINGS = {"promised_date": "Keystone promised date", "status": "Keystone status"}


@dataclass(frozen=True)
class Change:
    cell: str
    value: str
    why: str


def recorded_facts(run_dir: Path) -> dict[str, dict[str, tuple[str, int]]]:
    """submittal id -> {field: (value, ledger seq)} from update_record actions that were applied
    (executed or confirmed), later ones replacing earlier ones."""
    events = load_run(run_dir)["events"]
    actions = {e["payload"]["key"]: e["payload"].get("action") or {} for e in events if e["kind"] == "intent"}
    facts: dict[str, dict[str, tuple[str, int]]] = {}
    for e in events:
        if e["kind"] not in ("effect_executed", "effect_confirmed"):
            continue
        a = actions.get(e["payload"].get("key")) or {}
        target = a.get("target") or {}
        if a.get("type") != "update_record" or target.get("entity") != "submittal":
            continue
        patch = (a.get("args") or {}).get("patch") or {}
        for field in HEADINGS:
            if patch.get(field) is not None:
                facts.setdefault(target["id"], {})[field] = (str(patch[field]), e["seq"])
    return facts


def _letters(n: int) -> str:  # 0 -> A, 26 -> AA
    out = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def _start(a1: str) -> tuple[str, int, int]:
    """Sheet prefix ("Tab!" or ""), first column index and first row number of a range."""
    a1 = a1.strip()
    if "!" not in a1 and ":" not in a1 and not re.fullmatch(r"[A-Za-z]+\d+", a1):
        a1 += "!A1"  # a bare name is a tab, not column letters
    m = re.fullmatch(r"(?:(?P<tab>.+)!)?(?:(?P<col>[A-Za-z]+)(?P<row>\d*))?(?::.*)?", a1)
    if not m:
        raise ImportErrors([f"cannot read the range {a1!r}; use e.g. 'Submittals!A1:Z'"])
    col = 0
    for ch in (m["col"] or "A").upper():
        col = col * 26 + ord(ch) - 64
    return (m["tab"] + "!" if m["tab"] else ""), col - 1, int(m["row"] or 1)


def plan_sync(rows: list[list[str]], range_a1: str, facts: dict, id_heading: str | None = None) -> tuple[list[Change], list[str]]:
    """The exact cell changes, and notes on anything that could not be placed."""
    if not rows:
        raise ImportErrors(["the sheet range is empty"])
    tab, col0, row0 = _start(range_a1)
    head = [h.strip() for h in rows[0]]
    idc = id_column(head, id_heading)
    free = max((i + 1 for r in rows for i, c in enumerate(r) if c.strip()), default=0)  # past every used cell
    cols: dict[str, int] = {}
    changes: list[Change] = []
    for field, name in HEADINGS.items():
        hit = [i for i, h in enumerate(head) if h.casefold() == name.casefold()]
        if not hit:
            hit, free = [free], free + 1
            changes.append(Change(f"{tab}{_letters(col0 + hit[0])}{row0}", name, "new heading"))
        cols[field] = hit[0]
    where: dict[str, list[int]] = {}
    for n, r in enumerate(rows[1:], 1):
        if idc < len(r) and r[idc].strip():
            where.setdefault(r[idc].strip(), []).append(n)
    notes = [f"{sid}: recorded by the run but not in the sheet" for sid in facts if sid not in where]
    for sid, found in where.items():
        if sid not in facts:
            continue
        if len(found) > 1:
            notes.append(f"{sid}: appears in rows {', '.join(str(row0 + n) for n in found)}; skipped")
            continue
        r = rows[found[0]]
        for field, (value, seq) in facts[sid].items():
            now = r[cols[field]].strip() if cols[field] < len(r) else ""
            if now != value:
                changes.append(Change(f"{tab}{_letters(col0 + cols[field])}{row0 + found[0]}", value,
                                      f"{sid} {field} (ledger seq {seq})"))
    return changes, notes

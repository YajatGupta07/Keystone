"""Turn a project table (CSV or JSON) into the seed JSON ``keystone job --seed`` loads.

CSV: one table with a ``table`` column (party, equipment, activity, submittal, po, ...) and one
column per field; empty cells are left unset and list fields use ``;``. JSON: the seed shape
itself, ``{"party": [...], "submittal": [...]}``. Everything is checked here, at the trust
boundary, with the world's own models: required fields, ISO dates, email shape, unknown
columns, and ids that point at rows that exist.
"""

from __future__ import annotations

import csv
import json
import re
from datetime import date
from pathlib import Path
from typing import get_args, get_origin

from pydantic import ValidationError

from keystone_agent.world.seed import _MODELS

__all__ = ["ImportErrors", "import_table"]

_KINDS = {k: m for k, m in _MODELS.items() if k not in ("policy", "doc")}
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_REFS = {  # entity -> field -> the entity its value must name
    "submittal": {"vendor_id": "party", "equipment_id": "equipment"},
    "po": {"vendor_id": "party", "equipment_id": "equipment"},
}


class ImportErrors(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("\n".join(errors))
        self.errors = errors


def _read(path: Path) -> dict[str, list[dict]]:
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ImportErrors(["JSON input must be an object of lists, like a seed file"])
        tables = {k: v for k, v in data.items() if not k.startswith("_") and k != "synthetic"}
        bad = [k for k, v in tables.items() if not (isinstance(v, list) and all(isinstance(r, dict) for r in v))]
        if bad:
            raise ImportErrors([f"{k}: must be a list of objects" for k in bad])
        return tables
    if path.suffix.lower() != ".csv":
        raise ImportErrors([f"{path.name}: expected a .csv or .json file"])
    out: dict[str, list[dict]] = {}
    errors: list[str] = []
    try:
        with path.open(newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            if "table" not in (reader.fieldnames or []):
                raise ImportErrors(["CSV needs a 'table' column (party, equipment, submittal, po, ...)"])
            for row in reader:
                if row.pop(None, None):  # DictReader files cells beyond the header under None
                    errors.append(f"line {reader.line_num}: more cells than the header has columns")
                    continue
                kind = (row.pop("table") or "").strip()
                row = {k: v.strip() for k, v in row.items() if k and v and v.strip()}
                out.setdefault(kind, []).append(row)
    except csv.Error as e:
        raise ImportErrors([f"{path.name}: not readable as CSV ({e})"]) from e
    if errors:
        raise ImportErrors(errors)
    return out


def import_table(path: Path) -> dict:
    """The validated seed dict for ``path``; raises ImportErrors listing every problem."""
    errors: list[str] = []
    seed: dict = {"synthetic": False}
    for kind, rows in _read(Path(path)).items():
        model = _KINDS.get(kind)
        if model is None:
            errors.append(f"unknown kind {kind!r}; known: {', '.join(_KINDS)}")
            continue
        fields = model.model_fields
        for n, row in enumerate(rows, 1):
            where = f"{kind} #{n} ({row.get('id', '?')})"
            if unknown := sorted(set(row) - set(fields)):
                errors.append(f"{where}: unknown column(s) {', '.join(unknown)}")
                continue
            row = {k: ([x.strip() for x in v.split(";") if x.strip()] if isinstance(v, str) and get_origin(fields[k].annotation) is list else v)
                   for k, v in row.items()}
            for k, f in fields.items():  # an empty CSV list cell is an empty list
                if get_origin(f.annotation) is list:
                    row.setdefault(k, [])
            n_err = len(errors)
            for k, v in row.items():
                if isinstance(v, str) and date in (fields[k].annotation, *get_args(fields[k].annotation)):
                    try:
                        date.fromisoformat(v)
                    except ValueError:
                        errors.append(f"{where}: {k} {v!r} is not an ISO date (YYYY-MM-DD)")
            if kind == "party" and not _EMAIL.match(str(row.get("email", ""))):
                errors.append(f"{where}: email {row.get('email')!r} does not look like an address")
            if len(errors) > n_err:
                continue
            try:
                seed.setdefault(kind, []).append(model.model_validate(row).model_dump(mode="json"))
            except ValidationError as e:
                errors += [f"{where}: {'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()]
    for kind, rows in seed.items():
        if isinstance(rows, list):
            dupes = sorted({r["id"] for r in rows if [x["id"] for x in rows].count(r["id"]) > 1})
            errors += [f"{kind}: duplicate id {d!r}" for d in dupes]
    ids = {k: {r["id"] for r in seed.get(k, [])} for k in _KINDS}
    for kind, refs in _REFS.items():
        for r in seed.get(kind, []):
            for field, target in refs.items():
                if r[field] not in ids[target]:
                    errors.append(f"{kind} {r['id']}: {field} {r[field]!r} matches no {target} id")
    if "KEYSTONE" not in ids["party"]:
        errors.append("add a party with id KEYSTONE (role agent): the mailbox the agent writes from")
    if errors:
        raise ImportErrors(errors)
    return seed

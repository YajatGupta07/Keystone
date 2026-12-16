"""Turn a project table (CSV or JSON) into the seed JSON ``keystone job --seed`` loads.

CSV: one table with a ``table`` column (party, equipment, activity, submittal, po, ...) and one
column per field; empty cells are left unset and list fields use ``;``. JSON: the seed shape
itself, ``{"party": [...], "submittal": [...]}``. Everything is checked here, at the trust
boundary, with the world's own models: required fields, ISO dates, email shape, unknown
columns, and ids that point at rows that exist.

A CSV without a ``table`` column is read as a plain submittal log, one submittal per row: the
headings are matched by name (``_HEADINGS``) or given in ``columns``. Such a log has no schedule,
so Keystone chases and records dates but says the schedule risk is unknown.
"""

from __future__ import annotations

import csv
import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import get_args, get_origin

from pydantic import ValidationError

from keystone_agent.world.seed import _MODELS

__all__ = ["ImportErrors", "id_column", "import_sheet", "import_table"]

_KINDS = {k: m for k, m in _MODELS.items() if k not in ("policy", "doc")}
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_REFS = {  # entity -> field -> the entity its value must name
    "submittal": {"vendor_id": "party", "equipment_id": "equipment"},
    "po": {"vendor_id": "party", "equipment_id": "equipment"},
}


# our field -> headings it is found under (letters and digits only, lower case)
_HEADINGS = {
    "id": ("id", "number", "no", "submittal", "submittalid", "submittalno", "submittalnumber"),
    "vendor": ("vendor", "supplier", "company", "contractor", "subcontractor", "manufacturer", "responsiblecontractor"),
    "contact": ("contact", "contactname", "vendorcontact"),
    "email": ("email", "emailaddress", "contactemail", "vendoremail"),
    "due": ("due", "duedate", "submittalduedate"),
    "status": ("status",),
    "title": ("title", "description", "submittaltitle"),
    "spec_section": ("spec", "section", "specsection", "specification", "specificationsection"),
    "equipment": ("equipment", "equipmentid", "equipmenttag", "tag"),
    "needed_for": ("neededfor", "neededforactivity", "activity", "activityid", "scheduleactivity", "requiredfor"),
}
_NEEDED = ("id", "vendor", "email", "due")
_STATUS = {"": "pending", "open": "pending", "draft": "pending", "in_review": "submitted", "under_review": "submitted",
           "closed": "approved", "revise_and_resubmit": "revise_resubmit"}


class ImportErrors(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("\n".join(errors))
        self.errors = errors


def _norm(heading: str) -> str:
    return re.sub(r"[^a-z0-9]", "", heading.lower())


def id_column(headers: list[str], given: str | None = None) -> int:
    """Index of the submittal id column, found the way an import finds it."""
    if given:
        if given not in headers:
            raise ImportErrors([f"id: the sheet has no column {given!r}"])
        return headers.index(given)
    hits = [i for i, h in enumerate(headers) if _norm(h) in _HEADINGS["id"]]
    if len(hits) != 1:
        raise ImportErrors([f"id: could be {' or '.join(repr(headers[i]) for i in hits)}; say which one (--col id=<heading>)"
                            if hits else f"cannot tell which column holds: id. The sheet has: {', '.join(headers)}"])
    return hits[0]


def _log_columns(headers: list[str], given: dict[str, str]) -> dict[str, str]:
    """Which heading holds which of our fields; an unsure one is asked for, never guessed."""
    errors = [f"unknown field {f!r}; known: {', '.join(_HEADINGS)}" for f in given if f not in _HEADINGS]
    errors += [f"{f}: the file has no column {h!r}" for f, h in given.items() if h not in headers]
    found = {f: h for f, h in given.items() if f in _HEADINGS}
    for field, names in _HEADINGS.items():
        hits = [h for h in headers if _norm(h) in names and h not in given.values()]
        if field in found or not hits:
            continue
        if len(hits) > 1:
            errors.append(f"{field}: could be {' or '.join(map(repr, hits))}; say which one")
        found[field] = hits[0]
    if missing := [f for f in _NEEDED if f not in found]:
        errors.append(f"cannot tell which column holds: {', '.join(missing)}. Name it, e.g. {missing[0]}=<heading>. "
                      f"The file has: {', '.join(headers)}")
    if errors:
        raise ImportErrors(errors)
    return found


def _log_tables(rows: list[dict], cols: dict[str, str], date_format: str | None) -> dict[str, list[dict]]:
    """A plain submittal log as our own tables: one party per company and address."""
    parties: dict[tuple[str, str], dict] = {}
    equipment: dict[str, dict] = {}
    submittals: list[dict] = []
    errors: list[str] = []
    for n, row in enumerate(rows, 2):  # row 1 is the heading
        if row.get(None):
            errors.append(f"row {n}: more cells than the header has columns")
        r = {f: (row.get(h) or "").strip() for f, h in cols.items()}
        if not any(r.values()):
            continue
        errors += [f"row {n}: no {f}" for f in ("id", "vendor") if not r[f]]
        key = (r["vendor"].casefold(), r["email"].casefold())
        if key not in parties:
            slug = "V-" + (re.sub(r"\W+", "-", r["vendor"]).strip("-").upper())
            same = sum(p["id"] == slug or p["id"].startswith(f"{slug}~") for p in parties.values())
            parties[key] = {"id": f"{slug}~{same + 1}" if same else slug, "org": r["vendor"], "role": "vendor",
                            "name": r.get("contact") or r["vendor"], "email": r["email"],
                            "timezone": "UTC", "language": "en"}
        tag = r.get("equipment") or f"EQ-{r['id']}"
        equipment.setdefault(tag, {"id": tag, "kind": r.get("title") or "not given", "rating": "", "location": ""})
        due = re.sub(r"[ T]0?0:00(:00)?(\.0+)?Z?$", "", r["due"])  # Excel writes a plain date with an empty time
        if date_format:
            try:
                due = datetime.strptime(due, date_format).date().isoformat()
            except ValueError:
                pass  # reported below with its row, like any other bad date
        status = re.sub(r"[^a-z]+", "_", r.get("status", "").lower()).strip("_")
        submittals.append({"id": r["id"], "spec_section": r.get("spec_section") or "not given", "equipment_id": tag,
                           "vendor_id": parties[key]["id"], "status": _STATUS.get(status, status), "due": due,
                           "review_days": 0, "fab_lead_days": 0, "needed_for": r.get("needed_for", "")})
    if not submittals and not errors:
        errors = ["the file has headings but no rows"]
    if errors:
        raise ImportErrors(errors)
    agent = {"id": "KEYSTONE", "org": "Keystone (agent)", "name": "Keystone", "role": "agent",
             "email": "keystone@example.test", "timezone": "UTC", "language": "en"}
    return {"party": [*parties.values(), agent], "equipment": list(equipment.values()), "submittal": submittals}


def _read(path: Path, columns: dict[str, str], date_format: str | None) -> dict[str, list[dict]]:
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
            head = f.readline()
            f.seek(0)
            # Excel in much of Europe writes ";": count separators outside quoted headings
            sep = max(",;\t", key=re.sub(r'"[^"]*"', "", head).count)
            reader = csv.DictReader(f, delimiter=sep)
            if "table" not in (reader.fieldnames or []):
                heads = [h for h in reader.fieldnames or [] if h]
                cols = _log_columns(heads, columns)
                return {"_columns": cols, "_ignored": ", ".join(h for h in heads if h not in cols.values()),
                        **_log_tables(list(reader), cols, date_format)}
            for row in reader:
                if row.pop(None, None):  # DictReader files cells beyond the header under None
                    errors.append(f"line {reader.line_num}: more cells than the header has columns")
                    continue
                if not any((v or "").strip() for v in row.values()):
                    continue
                kind = (row.pop("table") or "").strip()
                row = {k: v.strip() for k, v in row.items() if k and v and v.strip()}
                out.setdefault(kind, []).append(row)
    except UnicodeDecodeError as e:
        raise ImportErrors([f"{path.name}: not a UTF-8 file. In Excel, save it as 'CSV UTF-8'"]) from e
    except csv.Error as e:
        raise ImportErrors([f"{path.name}: not readable as CSV ({e})"]) from e
    if errors:
        raise ImportErrors(errors)
    return out


def import_table(path: Path, columns: dict[str, str] | None = None, date_format: str | None = None) -> dict:
    """The validated seed dict for ``path``; raises ImportErrors listing every problem.
    ``columns`` (our field -> the file's heading) and ``date_format`` (strptime) are for a plain
    submittal log; the headings used come back under ``_columns``, the others under ``_ignored``."""
    return _validated(_read(Path(path), columns or {}, date_format))


def import_sheet(rows: list[list[str]], columns: dict[str, str] | None = None, date_format: str | None = None) -> dict:
    """The same as ``import_table`` for a spreadsheet's cells; the first row holds the headings."""
    if not rows:
        raise ImportErrors(["the sheet range is empty"])
    heads = [h.strip() for h in rows[0]]
    dicts = []
    for r in rows[1:]:  # a cell beyond the heading goes under None, as csv.DictReader does
        d = {h: (r[i] if i < len(r) else "") for i, h in enumerate(heads) if h}
        if len(r) > len(heads):
            d[None] = r[len(heads):]
        dicts.append(d)
    cols = _log_columns([h for h in heads if h], columns or {})
    return _validated({"_columns": cols, "_ignored": ", ".join(h for h in heads if h and h not in cols.values()),
                       **_log_tables(dicts, cols, date_format)})


def _validated(tables: dict) -> dict:
    errors: list[str] = []
    seed: dict = {"synthetic": False}
    if used := tables.pop("_columns", None):
        seed |= {"_columns": used, "_ignored": tables.pop("_ignored")}
    for kind, rows in tables.items():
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
                        errors.append(f"{where}: {k} {v!r} is not an ISO date (YYYY-MM-DD){'; give its format, e.g. %m/%d/%Y' if used else ''}")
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

"""Read a schedule from Primavera P6 (.xer) or Microsoft Project (.xml) into our Activity list.

Our critical-path code (specialists/cpm.py) models one thing: finish-to-start links with no lag.
A real plan often has start-to-start, finish-to-finish or lagged links. Quietly turning those
into finish-to-start would change the schedule and so the float, and the float decides which
submittals are at risk. So such a link is REFUSED, with every offending link listed, and the
owner fixes the plan or the link first. Nothing is dropped and nothing is guessed.

Activity ids: P6 uses the task code (what the planner sees in the Activity ID column). Project
uses ``T<UID>``: the UID never changes when rows are sorted or inserted, while the row number
(ID) and the WBS code do. Durations are hours / 8 rounded up to whole days, in both formats.
"""

from __future__ import annotations

import csv
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from keystone_agent.importer import ImportErrors
from keystone_agent.specialists.cpm import compute
from keystone_agent.world.models import Activity

__all__ = ["merge_schedule", "read_msp_xml", "read_schedule", "read_xer"]

HOURS_PER_DAY = 8


def _days(hours: float) -> int:
    return math.ceil(hours / HOURS_PER_DAY)


def _checked(acts: list[Activity], links: list[tuple[str, str, str, float]], what: str) -> list[Activity]:
    """``links`` are (successor id, predecessor id, type FS/SS/FF/SF, lag hours). All problems at once."""
    by_id = {a.id: a for a in acts}
    errors = [f"link {p} -> {s}: {t} with lag {lag:g}h is not modelled (only finish-to-start with no lag); "
              f"change it in the plan, or split the activity" if (t, lag) != ("FS", 0) else ""
              for s, p, t, lag in links if s in by_id and p in by_id]
    errors += [f"link {p} -> {s}: {', '.join(x for x in (s, p) if x not in by_id)} is not a task in the {what} file"
               for s, p, _, _ in links if s not in by_id or p not in by_id]
    if errors := [e for e in errors if e]:
        raise ImportErrors(errors)
    for s, p, _, _ in links:
        if p not in by_id[s].predecessors:
            by_id[s].predecessors.append(p)
    try:
        compute(acts)  # reuses the CPM's own cycle check
    except ValueError as e:
        raise ImportErrors([str(e)]) from None
    return acts


def _text(path: Path) -> str:
    raw = Path(path).read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")  # P6 writes Windows-1252 by default


def read_xer(path: Path) -> list[Activity]:
    tables: dict[str, list[dict[str, str]]] = {}
    name, fields = "", []
    for line in csv.reader(_text(path).splitlines(), delimiter="\t"):
        if not line:
            continue
        if line[0] == "%T":
            name, fields = line[1], []
            tables.setdefault(name, [])
        elif line[0] == "%F":
            fields = line[1:]
        elif line[0] == "%R" and name:
            tables[name].append(dict(zip(fields, line[1:] + [""] * (len(fields) - len(line) + 1), strict=False)))
    if "TASK" not in tables:
        raise ImportErrors([f"{Path(path).name}: no TASK table; is this a P6 .xer export?"])
    acts: list[Activity] = []
    code_of: dict[str, str] = {}  # task_id -> task_code
    errors: list[str] = []
    for row in tables["TASK"]:
        code, tid = row.get("task_code", "").strip(), row.get("task_id", "").strip()
        hours = row.get("target_drtn_hr_cnt", "").strip() or row.get("remain_drtn_hr_cnt", "").strip()
        try:
            dur = _days(float(hours))
        except ValueError:
            errors.append(f"task {code or tid}: no duration (target_drtn_hr_cnt or remain_drtn_hr_cnt)")
            continue
        if not code or code in code_of.values():
            errors.append(f"task {tid}: " + ("no task_code" if not code else f"duplicate task_code {code!r}"))
            continue
        code_of[tid] = code
        acts.append(Activity(id=code, name=row.get("task_name", "").strip() or code, duration_days=dur, predecessors=[]))
    if errors:
        raise ImportErrors(errors)
    links = []
    for row in tables.get("TASKPRED", []):
        t = {"PR_FS": "FS", "PR_SS": "SS", "PR_FF": "FF", "PR_SF": "SF"}.get(row.get("pred_type", ""), row.get("pred_type", "?"))
        succ, pred = row.get("task_id", ""), row.get("pred_task_id", "")
        links.append((code_of.get(succ, f"task_id {succ}"), code_of.get(pred, f"task_id {pred}"), t,
                      float(row.get("lag_hr_cnt") or 0)))
    return _checked(acts, links, "TASK table of the XER")


_DURATION = re.compile(r"P(?:(\d+)D)?(?:T(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?)?$")


def read_msp_xml(path: Path) -> list[Activity]:
    text = _text(path)
    if "<!DOCTYPE" in text or "<!ENTITY" in text:  # entity expansion is a known attack on XML parsers
        raise ImportErrors([f"{Path(path).name}: DOCTYPE and ENTITY are not allowed in a project file"])
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise ImportErrors([f"{Path(path).name}: not valid XML ({e})"]) from e
    ns = {"p": root.tag[1:root.tag.index("}")]} if root.tag.startswith("{") else {}
    q = "p:" if ns else ""

    def get(el: ET.Element, tag: str) -> str:
        return (el.findtext(f"{q}{tag}", default="", namespaces=ns) or "").strip()

    tasks = root.findall(f"{q}Tasks/{q}Task", ns)
    if not tasks:
        raise ImportErrors([f"{Path(path).name}: no Tasks/Task; is this a Microsoft Project XML export?"])
    acts: list[Activity] = []
    links: list[tuple[str, str, str, float]] = []
    errors: list[str] = []
    for t in tasks:
        if get(t, "Summary") == "1" or get(t, "IsNull") == "1" or not get(t, "UID"):
            continue  # summary rows only group the real tasks; a link to one is refused below
        uid = f"T{get(t, 'UID')}"
        m = _DURATION.match(get(t, "Duration"))
        if not m or m.group(0) == "P":
            errors.append(f"task {uid} ({get(t, 'Name')}): duration {get(t, 'Duration')!r} is not like PT16H0M0S")
            continue
        d, h, mi, s = (float(x or 0) for x in m.groups())
        acts.append(Activity(id=uid, name=get(t, "Name") or uid, duration_days=_days(d * HOURS_PER_DAY + h + mi / 60 + s / 3600),
                             predecessors=[]))
        for link in t.findall(f"{q}PredecessorLink", ns):
            kind = {"0": "FF", "1": "FS", "2": "SF", "3": "SS"}.get(get(link, "Type") or "1", "?")
            lag_h = float(get(link, "LinkLag") or 0) / 600  # tenths of a minute
            links.append((uid, f"T{get(link, 'PredecessorUID')}", kind, lag_h))
    if errors:
        raise ImportErrors(errors)
    return _checked(acts, links, "Tasks list of the project (summary tasks are not imported)")


def read_schedule(path: Path) -> list[Activity]:
    suffix = Path(path).suffix.lower()
    if suffix == ".xer":
        return read_xer(path)
    if suffix == ".xml":
        return read_msp_xml(path)
    raise ImportErrors([f"{Path(path).name}: expected a .xer (Primavera P6) or .xml (Microsoft Project) file"])


def merge_schedule(seed: dict, activities: list[Activity]) -> dict:
    """Add the activities to a seed; every submittal's ``needed_for`` must name one of them."""
    if seed.get("activity"):
        raise ImportErrors(["the table already has activity rows; use either them or --schedule"])
    known = {a.id for a in activities}
    bad = sorted({f"{s['id']} -> {s['needed_for']!r}" for s in seed.get("submittal", []) if s["needed_for"] not in known})
    if bad:
        raise ImportErrors([(f"needed_for names no activity in the schedule: {', '.join(bad)}. "
                            f"(give each submittal a 'Needed for' column holding an activity id; the schedule has "
                            f"{len(known)} activities, e.g. {', '.join(sorted(known)[:5])})")])
    return {**seed, "activity": [a.model_dump(mode="json") for a in activities]}

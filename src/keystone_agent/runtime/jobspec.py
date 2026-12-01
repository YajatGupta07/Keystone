"""Job router and compiler for jobs the submittal path was never built for (R68 G2).

``route_goal`` is deterministic (keywords, no model): a goal that names submittals keeps
today's path untouched; anything else is compiled once into a ``JobSpec`` by the planner
model. ``validate_spec`` is code: the model chooses a primitive from a whitelist and a
selector over real item fields, and a spec that matches no item is invalid. The model writes
nothing else: items are engine-owned and chased from templates (``runtime/chase.py``).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from pydantic import BaseModel, Field

from keystone_agent.llm.gateway import CallRecord, Gateway, LLMOutputInvalid
from keystone_agent.runtime.planner import _flat, load_prompt
from keystone_agent.world.store import WorldStore

__all__ = [
    "CAPABILITIES",
    "ITEM_KINDS",
    "PRIMITIVES",
    "SELECTOR_FIELDS",
    "CompileResult",
    "JobSpec",
    "compile_card",
    "compile_job",
    "route_goal",
    "validate_spec",
]

PRIMITIVES = ("chase_confirm", "collect_doc", "report_only", "unsupported")
ITEM_KINDS = {"chase_confirm": "po_ack", "collect_doc": "closeout_doc"}  # primitive -> kind
SELECTOR_FIELDS = frozenset({"id", "kind", "ref", "holder", "status", "due", "expects", "answer"})
CAPABILITIES = (
    "chase_confirm (get purchase orders acknowledged), collect_doc (get closeout documents "
    "sent), report_only (list tracked items and their status), and the submittal log job"
)
_SUBMITTAL = re.compile(r"submittal|resubmit", re.IGNORECASE)
# "FAT", "factory test", or lowercase "fat" only next to an equipment tag ("fat of SWGR-2A"):
# "cut the fat from the budget" is not a factory test
_FAT = re.compile(
    r"\bFAT\b|(?i:factory[ -](?:acceptance|test))"
    r"|(?i:\bfat\b)(?=.*\b[A-Z]{2,}-\d)|\b[A-Z]{2,}-\d\w*\b.*(?i:\bfat\b)"
)


def route_goal(goal: str) -> str:
    """``"submittal"`` (the built-in path, unchanged), ``"fat"`` (a factory acceptance test
    watch, R69) or ``"compile"``. Keywords only."""
    if _SUBMITTAL.search(goal):
        return "submittal"
    return "fat" if _FAT.search(goal) else "compile"


class JobSpec(BaseModel):
    primitive: str
    item_kind: str | None = None
    selector: dict[str, str] = Field(default_factory=dict)
    reason: str = ""


@dataclass
class CompileResult:
    spec: JobSpec | None = None
    matched: list[str] = field(default_factory=list)
    error: str | None = None  # None: valid (or unsupported); else why it is invalid
    records: list[dict] = field(default_factory=list)  # CallRecords as dicts


def compile_card(store: WorldStore, goal: str) -> str:
    """The user message of the compile call: the goal and the world's item vocabulary."""
    items = store.query("item")
    kinds = []
    for kind in sorted({i["kind"] for i in items}):
        of_kind = [i for i in items if i["kind"] == kind]
        refs = ", ".join(sorted({i["ref"] for i in of_kind}))
        holders = ", ".join(sorted({i["holder"] for i in of_kind}))
        kinds.append(f"{kind}: {len(of_kind)} items, refs {refs}, holders {holders}")
    parties = sorted(p["id"] for p in store.query("party") if p["role"] != "agent")
    equipment = sorted(e["id"] for e in store.query("equipment"))
    lines = [
        "## GOAL",
        _flat(goal, 500),
        "## ITEM KINDS",
        *kinds,
        "## ITEM FIELDS",
        ", ".join(sorted(SELECTOR_FIELDS)),
        "## PARTIES",
        ", ".join(parties),
        "## EQUIPMENT",
        ", ".join(equipment),
        "## PRIMITIVES",
        ", ".join(PRIMITIVES),
    ]
    return "\n".join(lines) + "\n"


def validate_spec(spec: JobSpec, store: WorldStore) -> tuple[str | None, list[str]]:
    """``(error, matched item ids)``. ``unsupported`` is valid here (the engine refuses it)."""
    if spec.primitive not in PRIMITIVES:
        return f"primitive {spec.primitive!r} is not one of {', '.join(PRIMITIVES)}", []
    if spec.primitive == "unsupported":
        return None, []
    kinds = set(ITEM_KINDS.values())
    want = ITEM_KINDS.get(spec.primitive)
    if want is not None and spec.item_kind != want:
        return f"{spec.primitive} needs item_kind {want!r}, got {spec.item_kind!r}", []
    if spec.item_kind is not None and spec.item_kind not in kinds:
        return f"item_kind {spec.item_kind!r} is not one of {', '.join(sorted(kinds))}", []
    unknown = sorted(set(spec.selector) - SELECTOR_FIELDS)
    if unknown:
        allowed = ", ".join(sorted(SELECTOR_FIELDS))
        return f"selector field(s) {', '.join(unknown)} are not item fields ({allowed})", []
    filters = dict(spec.selector)
    if spec.item_kind is not None and filters.setdefault("kind", spec.item_kind) != spec.item_kind:
        return f"selector kind {filters['kind']!r} contradicts item_kind", []
    matched = [i["id"] for i in store.query("item", **filters)]
    if not matched:
        return f"selector {spec.selector!r} matches no item", []
    return None, matched


def compile_job(gateway: Gateway, store: WorldStore, goal: str) -> CompileResult:
    """One compile call; an invalid spec gets one repair call, then ``error`` is set."""
    messages = [
        {"role": "system", "content": load_prompt("compile")},
        {"role": "user", "content": compile_card(store, goal)},
    ]
    out = CompileResult()
    for attempt in range(2):
        try:
            spec, record = gateway.complete_json("planner", messages, JobSpec)
        except LLMOutputInvalid as exc:
            out.error = f"model output invalid: {exc.errors}"
            break
        _log(out, record)
        out.spec = spec
        out.error, out.matched = validate_spec(spec, store)
        if out.error is None:
            return out
        if attempt == 0:
            messages = [
                *messages,
                {"role": "assistant", "content": spec.model_dump_json()},
                {"role": "user", "content": f"Invalid: {out.error}. Return a corrected JobSpec."},
            ]
    return out


def _log(out: CompileResult, record: CallRecord) -> None:
    out.records.append(asdict(record))

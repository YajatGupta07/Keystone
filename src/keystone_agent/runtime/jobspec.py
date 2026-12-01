"""Job router and compiler for jobs the submittal path was never built for (R68 G2).

``route_goal`` is deterministic (keywords, no model): a goal that names submittals keeps
today's path untouched. ``route_job`` adds the playbook rules (R72a): one confident item
playbook becomes a ``JobSpec`` with no model call; anything else is compiled once into a
``JobSpec`` by the planner model. ``validate_spec`` is code: the model chooses a primitive from a whitelist and a
selector over real item fields, and a spec that matches no item is invalid. The model writes
nothing else: items are engine-owned and chased from templates (``runtime/chase.py``).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from pydantic import BaseModel, Field

from keystone_agent.llm.gateway import CallRecord, Gateway, LLMOutputInvalid
from keystone_agent.runtime.planner import _flat, load_prompt
from keystone_agent.runtime.playbooks import Playbook, default_playbooks
from keystone_agent.world.store import WorldStore

__all__ = [
    "CAPABILITIES",
    "ITEM_KINDS",
    "PRIMITIVES",
    "SELECTOR_FIELDS",
    "CompileResult",
    "JobSpec",
    "RouteResult",
    "compile_card",
    "compile_job",
    "resolve_job",
    "route_goal",
    "route_job",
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


def _hits(goal: str, words: list[str]) -> int:
    """Distinct keywords found in the goal (word start, plain inflections)."""
    return sum(
        bool(re.search(rf"\b{re.escape(k)}(?:es|ed|ing|s|e)?\b", goal, re.IGNORECASE))
        for k in words
    )


# shortcut: a bare "not" is left out ("chase the vendors who have not answered" is a normal job)
# so "not" in other phrasings is not caught; the model call handles those when no verb/noun fits.
_NEGATION = re.compile(r"\b(?:don't|do not|never|cancel|stop|without|unless)\b", re.IGNORECASE)


def _hints(goal: str, store: WorldStore) -> dict[str, str] | None:
    """Selector from ids of real parties (holder), equipment and item refs (ref) named in the
    goal; None when one field would need two values (ambiguous)."""
    found: dict[str, set[str]] = {"holder": set(), "ref": set()}
    ids = {
        "holder": [p["id"] for p in store.query("party") if p["role"] != "agent"],
        "ref": [e["id"] for e in store.query("equipment")] + [i["ref"] for i in store.query("item")],
    }
    for field_, names in ids.items():
        for name in names:
            if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", goal, re.IGNORECASE):
                found[field_].add(name)
    if any(len(v) > 1 for v in found.values()):
        return None
    return {k: next(iter(v)) for k, v in found.items() if v}


def route_job(goal: str, store: WorldStore, playbooks: dict[str, Playbook]) -> RouteResult:
    """The submittal and FAT regexes first (``route_goal``, unchanged); then a confident rule
    match needs an action word AND an object word of exactly one item playbook (a negation
    compiles); a playbook with no nouns (report_items) needs its verb plus the nouns of exactly
    one other playbook, which gives the item kind. Anything else is ``compile``."""
    route = route_goal(goal)
    if route != "compile":
        return RouteResult(route)
    if _NEGATION.search(goal):
        return RouteResult("compile")
    item_pbs = [p for p in playbooks.values() if p.route == "items"]
    proc = [p for p in playbooks.values() if p.route == "procure" and _hits(goal, p.verbs) and _hits(goal, p.nouns)]
    scores: dict[str, int] = {}  # verb hits + noun hits, only when both are >= 1
    noun_hit = [p for p in item_pbs if p.nouns and _hits(goal, p.nouns)]
    for pb in item_pbs:
        v = _hits(goal, pb.verbs)
        if pb.nouns and v and (n := _hits(goal, pb.nouns)):
            scores[pb.id] = v + n
    kind = None
    bare = [p for p in item_pbs if not p.nouns and _hits(goal, p.verbs)]
    if len(bare) == 1 and len(noun_hit) == 1:
        scores[bare[0].id] = _hits(goal, bare[0].verbs)
        kind = noun_hit[0].item_kind
    top = max(scores.values(), default=0)
    winners = [i for i, n in scores.items() if n == top]
    if proc:  # R72c: one procurement playbook and no item playbook fits
        return RouteResult("procure", playbook=proc[0].id) if len(proc) == 1 and not scores else RouteResult("compile")
    if len(winners) != 1 or (bare and bare[0].id in scores and len(scores) > 1):
        return RouteResult("compile")
    pb = playbooks[winners[0]]
    kind = pb.item_kind or kind
    selector = _hints(goal, store)
    if selector is None:
        return RouteResult("compile")
    spec = JobSpec(primitive=pb.primitive or "", item_kind=kind, selector=selector,
                   reason=f"rule: playbook {pb.id}", playbook=pb.id)
    error, matched = validate_spec(spec, store, playbooks)
    return RouteResult("compile") if error else RouteResult("rule", spec, matched, pb.id)


class JobSpec(BaseModel):
    primitive: str
    item_kind: str | None = None
    selector: dict[str, str] = Field(default_factory=dict)
    reason: str = ""
    playbook: str | None = None  # the item playbook id the spec follows (R72a)


@dataclass
class RouteResult:
    route: str  # "submittal" | "fat" | "rule" (confident playbook, spec set) | "procure" | "compile"
    spec: JobSpec | None = None
    matched: list[str] = field(default_factory=list)
    playbook: str | None = None


@dataclass
class CompileResult:
    spec: JobSpec | None = None
    matched: list[str] = field(default_factory=list)
    error: str | None = None  # None: valid (or unsupported); else why it is invalid
    records: list[dict] = field(default_factory=list)  # CallRecords as dicts
    routed_by: str = "model"  # "rule" when a playbook matched and no model was called


def compile_card(store: WorldStore, goal: str, playbooks: dict[str, Playbook] | None = None) -> str:
    """The user message of the compile call: the playbook menu (static, so first), the goal and
    the world's item vocabulary."""
    menu = [
        f"{p.id}: {p.title} ({p.primitive})"
        for p in (playbooks if playbooks is not None else default_playbooks()).values()
        if p.route == "items"
    ]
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
        "## PLAYBOOKS",
        *menu,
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


def validate_spec(
    spec: JobSpec, store: WorldStore, playbooks: dict[str, Playbook] | None = None
) -> tuple[str | None, list[str]]:
    """``(error, matched item ids)``. ``unsupported`` is valid here (the engine refuses it)."""
    if spec.primitive not in PRIMITIVES:
        return f"primitive {spec.primitive!r} is not one of {', '.join(PRIMITIVES)}", []
    if spec.playbook is not None:
        known = playbooks if playbooks is not None else default_playbooks()
        pb = known.get(spec.playbook)
        if pb is None:
            return f"unknown playbook {spec.playbook!r}", []
        if pb.route != "items":
            return f"playbook {pb.id!r} is not an item playbook", []
        if pb.primitive != spec.primitive:
            return f"primitive {spec.primitive!r} contradicts playbook {pb.id!r} ({pb.primitive})", []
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


def resolve_job(
    gateway: Gateway, store: WorldStore, goal: str, playbooks: dict[str, Playbook] | None = None
) -> CompileResult:
    """A confident playbook rule (no model call), else the compile call."""
    playbooks = playbooks if playbooks is not None else default_playbooks()
    routed = route_job(goal, store, playbooks)
    if routed.route == "rule":
        return CompileResult(spec=routed.spec, matched=routed.matched, routed_by="rule")
    return compile_job(gateway, store, goal, playbooks)


def compile_job(
    gateway: Gateway, store: WorldStore, goal: str, playbooks: dict[str, Playbook] | None = None
) -> CompileResult:
    """One compile call; an invalid spec gets one repair call, then ``error`` is set."""
    messages = [
        {"role": "system", "content": load_prompt("compile")},
        {"role": "user", "content": compile_card(store, goal, playbooks)},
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
        out.error, out.matched = validate_spec(spec, store, playbooks)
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

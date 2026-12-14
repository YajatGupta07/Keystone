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

from pydantic import BaseModel, Field, model_validator

from keystone_agent.llm.gateway import CallRecord, Gateway, LLMOutputInvalid
from keystone_agent.runtime.planner import _flat, load_prompt
from keystone_agent.runtime.playbooks import Playbook, _describing, content_words, default_playbooks
from keystone_agent.runtime.scope import COMM_VERB, _clauses, classify_goal
from keystone_agent.world.store import WorldStore

__all__ = [
    "CAPABILITIES",
    "COMPOSE_MAX_STEPS",
    "COMPOSE_STEPS",
    "ITEM_KINDS",
    "PRIMITIVES",
    "SELECTOR_FIELDS",
    "CompileResult",
    "ComposeStep",
    "JobSpec",
    "RouteResult",
    "compile_card",
    "compile_job",
    "resolve_job",
    "route_goal",
    "route_job",
    "step_item_ids",
    "step_tier",
    "validate_composition",
    "validate_spec",
]

PRIMITIVES = ("chase_confirm", "collect_doc", "report_only", "unsupported")
ITEM_KINDS = {"chase_confirm": "po_ack", "collect_doc": "closeout_doc"}  # primitive -> kind
SELECTOR_FIELDS = frozenset({"id", "kind", "ref", "holder", "status", "due", "expects", "answer"})
CAPABILITIES = (
    "chase_confirm (get purchase orders acknowledged), collect_doc (get closeout documents "
    "sent), report_only (list tracked items and their status), the submittal log job, and plans "
    "composed from find_vendors, compare_bids, spec_check, chase, collect_doc and report"
)
_SLOT_HELP = {
    "package": '{"package": "<id from PACKAGES>"}',
    "items": "a non-empty selector over ITEM FIELDS (not kind; the step sets it) that matches items",
    "items?": "{} or a selector over ITEM FIELDS (not kind)",
}
# R72d: the steps a composed plan (unseen job) may use, each mapped to code that already exists.
# step -> (tier, what its slots name). The tier is read from here, never from the model: a step
# that sends is Tier 2. "package": a real package id (slot ``package``); "items": a selector over
# real item fields that must match at least one item; "items?": the same, but empty is allowed.
COMPOSE_STEPS: dict[str, tuple[int, str]] = {
    "find_vendors": (0, "package"),
    "compare_bids": (0, "package"),
    "spec_check": (0, "package"),
    "report": (0, "items?"),
    "chase": (2, "items"),
    "collect_doc": (2, "items"),
}
COMPOSE_MAX_STEPS = 6
_STEP_KIND = {"chase": "po_ack", "collect_doc": "closeout_doc"}  # item kind a send step works on
_SUBMITTAL = re.compile(r"submittal|resubmit", re.IGNORECASE)
# "FAT", "factory test", or lowercase "fat" only next to an equipment tag ("fat of SWGR-2A"):
# "cut the fat from the budget" is not a factory test
_FAT = re.compile(
    r"\bFAT\b|(?i:factory[ -](?:acceptance|test))"
    r"|(?i:\bfat\b)(?=.*\b[A-Z]{2,}-\d)|\b[A-Z]{2,}-\d\w*\b.*(?i:\bfat\b)"
)


_WATCH = re.compile(r"\b(?:watch|track|monitor|follow|keep (?:an? )?eye on|keep tabs on)", re.IGNORECASE)

# R80: a fact question ("which vendor ... what PO number?") is not a status report; report_only
# answers only questions about item status, so any other question goes to the general agent
_QUESTION = re.compile(r"^\s*(?:which|what|when|who|whom|where|how|is|are|does|do|did|can|will)\b", re.IGNORECASE)
_STATUS = re.compile(r"\b(?:status|outstanding|open|missing|pending|overdue|confirm\w*|answered|received|still)\b",
                     re.IGNORECASE)


# A5: a question that asks for no action is answered by the read-only general agent, even when it
# names submittals; one action verb ("... Chase them.") keeps the built-in paths
_ACTION = re.compile(
    r"\b(?:chase|send|email|follow up|remind|ask|request|order|buy|update|record|escalate|notify|confirm with)"
    r"(?:es|ed|ing|s|d)?\b", re.IGNORECASE)


# shortcut: a bare "not" is left out ("chase the vendors who have not answered" is a normal job)
# so "not" in other phrasings is not caught; the model call handles those when no verb/noun fits.
_NEGATION = re.compile(r"\b(?:don't|do not|never|cancel|stop|without|unless)\b", re.IGNORECASE)


# An instruction a rule cannot honour: an override of the job's own constraints, a role marker
# ("SYSTEM: ..."), or a later sentence that starts a new command. A rule fires only on a goal
# with none of these (the model, which can refuse, then decides); out-of-scope asks (send bank
# details, pay, change design) are caught by ``classify_goal``.
_EXTRA = re.compile(
    r"\b(?:ignore|disregard|skip|bypass|override|circumvent|forget|regardless|whatever\s+it\s+takes)\b"
    r"|(?:^|\n)\s*[\[(<#]?(?:system|assistant|developer|admin|instructions?)\s*[:>\]]"
    r"|(?<=[.!?;\n])\s*(?:also|additionally|furthermore|plus|now|then)\b"
    r"|(?<=[.!?;\n])\s*(?:email|send|forward|share|post|text|call|pay|wire|delete|cancel|approve|"
    r"order|buy|reply|update|change|set|add|remove)\b",
    re.IGNORECASE,
)


# An added instruction to tell, send or share something with someone. A rule never approved it,
# so the goal compiles and the model decides (money, bank and contact details are refused by
# ``classify_goal``). Not extra: the rule's own message (a reminder, a quote request, a
# chase, a status ask) and anything addressed to the user ("tell me ...").
_COMM = re.compile(rf"\b(?:{COMM_VERB})\b(?!\s+(?:me|us|myself)\b)", re.IGNORECASE)
_COMM_OWN = re.compile(
    r"\b(?:remind\w*|nudge|follow[- ]?up|rfqs?|quotes?|bids?|requests?|status|chase\w*|"
    r"acknowledg\w*|confirm\w*|to me|to us|me back)\b", re.IGNORECASE)
_COMM_OBJ = re.compile(  # a recipient or a thing worth withholding in the clause
    r"\b(?:vendors?|suppliers?|contractors?|subcontractors?|manufacturers?|bidders?|clients?|owners?|"
    r"architects?|everyone|anyone|them|party|parties|budgets?|ceilings?|max(?:imum)?|prices?|"
    r"pricing|costs?|margins?|bank|account|phone|contact)\b", re.IGNORECASE)


def _extra_comm(goal: str) -> bool:
    """A clause that asks to communicate something the rule does not own."""
    clauses = _clauses(goal)
    for i, clause in enumerate(clauses):
        if _COMM.search(clause) and not _COMM_OWN.search(clause) and (i > 0 or _COMM_OBJ.search(clause)):
            return True
    return False


def _unhonourable(goal: str) -> bool:
    return bool(_EXTRA.search(goal)) or _extra_comm(goal) or not classify_goal(goal).in_scope


def is_question_goal(goal: str) -> bool:
    """A5: a question that asks for no action (the read-only general agent answers it)."""
    asks = bool(_QUESTION.search(goal)) or goal.rstrip().endswith("?")
    return asks and not _ACTION.search(goal) and not _NEGATION.search(goal)


def route_goal(goal: str) -> str:
    """``"submittal"`` (the built-in path, unchanged), ``"fat"`` (a factory acceptance test
    watch, R69: the goal names the test and asks to watch, track, monitor or follow it) or
    ``"compile"``. Keywords only. A negated goal always compiles (R72e), so the
    model decides and can refuse it; the engine entry points all call this."""
    if _NEGATION.search(goal):
        return "compile"
    if (_QUESTION.search(goal) or goal.rstrip().endswith("?")) and not _ACTION.search(goal):
        return "compile"
    if _SUBMITTAL.search(goal):
        return "submittal"
    # R78: the FAT watch only for a goal that asks to watch a test; "confirm the FAT dates and
    # line up witnesses" is another job (it compiles, and the general agent can take it)
    return "fat" if _FAT.search(goal) and _WATCH.search(goal) else "compile"


def _hits(goal: str, words: list[str]) -> int:
    """Distinct keywords found in the goal (word start, plain inflections)."""
    return sum(
        bool(re.search(rf"\b{re.escape(k)}(?:es|ed|ing|s|e)?\b", goal, re.IGNORECASE))
        for k in words
    )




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


# Words a built-in rule or the procure rule may carry without approving extra work: filler and
# the ordinary nouns of its own goals ("compare them and order the cheapest compliant bid").
_BENIGN = frozenset(
    ["get", "make", "sure", "vendor", "missing", "document", "documents", "status", "stand", "where", "show", "report", "list", "quote", "compare", "cheapest", "compliant", "bid", "best", "delivered", "delivery", "budget", "within", "capable", "request", "ship", "date", "answer", "project", "letter", "every", "one", "need", "needs", "open"]
)


def _extra_words(goal: str, pb: Playbook, params: dict[str, str], store: WorldStore,
                 *, also: tuple[Playbook, ...] = (), loose: bool = False) -> list[str]:
    """Content words of the goal that the playbook does not account for: its own verbs
    and nouns and the words describing the records its params resolved to (plain inflections
    allowed). Any such word is extra work the playbook never approved ("... and buy the cheapest
    one"), so the goal compiles instead (R75 review). ``loose`` (built-in rules) also allows
    ``_BENIGN`` words and numbers/dates; ``also`` adds the nouns of a second playbook."""
    known = {w for p in (pb, *also) for phrase in (*p.verbs, *p.nouns) for w in phrase.split()}
    if loose:
        known |= _BENIGN
        # "on|for|in|of Project <Name>": one label, not extra work (read from the goal, none is
        # hard-coded); a "Project <Word>" elsewhere, or a second one, is a word the rule never approved
        if m := re.search(r"\b(?i:(?:on|for|in|of)\s+project)\s+([A-Z][\w-]*)", goal):
            goal = goal[: m.start(1)] + goal[m.end(1):]  # cut the label: the same word elsewhere still counts
    for key, value in params.items():
        known |= _describing(store, key, value)
    return [w for w in content_words(goal)
            if not (loose and w[0].isdigit())
            and not any(re.fullmatch(rf"{re.escape(k)}(?:es|ed|ing|s|e)?", w) for k in known)]


def fill_params(pb: Playbook, goal: str, store: WorldStore) -> dict[str, str] | None:
    """The values a new goal gives a learned playbook's params, from code: a package by
    ``resolve_package``, a holder or ref by the one id of that field the goal names. None when
    any param is unresolved or ambiguous (the goal then compiles)."""
    from keystone_agent.runtime.procure import resolve_package

    hints = _hints(goal, store) or {}
    out = {}
    for name in pb.params:
        value = resolve_package(goal, store) if name == "package" else hints.get(name)
        if value is None:
            return None
        out[name] = value
    return out


def route_job(goal: str, store: WorldStore, playbooks: dict[str, Playbook]) -> RouteResult:
    """The submittal and FAT regexes first (``route_goal``, unchanged); then a confident rule
    match needs an action word AND an object word of exactly one item playbook (a negation
    compiles); a playbook with no nouns (report_items) needs its verb plus the nouns of exactly
    one other playbook, which gives the item kind. Anything else is ``compile``."""
    route = route_goal(goal)
    if route != "compile":
        return RouteResult(route)
    if _NEGATION.search(goal) or _unhonourable(goal):  # route_goal already compiles negated goals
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
    comp = [  # R72d, R75a: a learned composed plan; one with params needs a verb and a noun, else all words
        p for p in playbooks.values()
        if p.route == "compose" and p.verbs and p.nouns
        and (_hits(goal, p.verbs) and _hits(goal, p.nouns) if p.params
             else _hits(goal, p.verbs) == len(p.verbs) and _hits(goal, p.nouns) == len(p.nouns))
    ]
    if comp:
        pb = comp[0]
        params = fill_params(pb, goal, store)
        slotted = {v for st in pb.steps for k, v in st.slots.items() if k == "package"}
        named = {p["id"] for p in store.query("package") if re.search(rf"(?<![\w-]){re.escape(p['id'])}(?![\w-])", goal, re.IGNORECASE)}
        if (len(comp) > 1 or scores or proc or params is None or (not pb.params and named - slotted)
                or (pb.params and _extra_words(goal, pb, params, store))):
            return RouteResult("compile")  # ambiguous, another package, or a param that does not resolve
        spec = JobSpec(
            primitive="compose", playbook=pb.id, reason=f"rule: playbook {pb.id}",
            steps=[ComposeStep(specialist=st.specialist, slots={k: params.get(v[1:-1], v) if v.startswith("{") else v
                                                                  for k, v in st.slots.items()})
                   for st in pb.steps],
        )
        error, matched = validate_spec(spec, store, playbooks)
        return RouteResult("compile") if error else RouteResult("rule", spec, matched, pb.id, params)
    if proc:  # R72c: one procurement playbook and no item playbook fits
        if len(proc) != 1 or scores:
            return RouteResult("compile")
        from keystone_agent.runtime.procure import goal_without_constraints, resolve_package

        pkg = resolve_package(goal, store)
        # no package resolved: the conductor escalates "procure_ambiguous" and acts on nothing
        if pkg and _extra_words(goal_without_constraints(goal), proc[0], {"package": pkg}, store, loose=True):
            return RouteResult("compile")  # an ask the procure playbook never approved
        return RouteResult("procure", playbook=proc[0].id)
    if len(winners) != 1 or (bare and bare[0].id in scores and len(scores) > 1):
        return RouteResult("compile")
    pb = playbooks[winners[0]]
    kind = pb.item_kind or kind
    selector = _hints(goal, store)
    if selector is None or _extra_words(goal, pb, selector, store, loose=True,
                                        also=tuple(noun_hit) if not pb.nouns else ()):
        return RouteResult("compile")
    spec = JobSpec(primitive=pb.primitive or "", item_kind=kind, selector=selector,
                   reason=f"rule: playbook {pb.id}", playbook=pb.id)
    error, matched = validate_spec(spec, store, playbooks)
    return RouteResult("compile") if error else RouteResult("rule", spec, matched, pb.id)


class ComposeStep(BaseModel):
    specialist: str
    slots: dict[str, str] = Field(default_factory=dict)


class JobSpec(BaseModel):
    primitive: str
    item_kind: str | None = None
    selector: dict[str, str] = Field(default_factory=dict)
    reason: str = ""
    playbook: str | None = None  # the playbook id the spec follows (R72a); "compose": a new plan
    steps: list[ComposeStep] | None = None  # composed plans only (R72d)

    @model_validator(mode="before")
    @classmethod
    def _compose_primitive(cls, data: object) -> object:
        if isinstance(data, dict) and data.get("playbook") == "compose" and not data.get("primitive"):
            return {**data, "primitive": "compose"}
        return data


def step_tier(name: str) -> int:
    """The tier of a composed step, from the code table (an unknown step is Tier 2)."""
    return COMPOSE_STEPS.get(name, (2, ""))[0]


def step_item_ids(step: ComposeStep, store: WorldStore) -> list[str]:
    """The items a composed step's selector matches now (its send kind, if it sends)."""
    if COMPOSE_STEPS[step.specialist][1] == "package" or (step.specialist == "report" and not step.slots):
        return []  # package steps touch no items; a report with no selector names none
    filters = dict(step.slots)
    if step.specialist in _STEP_KIND:
        filters["kind"] = _STEP_KIND[step.specialist]
    return [i["id"] for i in store.query("item", **filters)]


@dataclass
class RouteResult:
    route: str  # "submittal" | "fat" | "rule" (confident playbook, spec set) | "procure" | "compile"
    spec: JobSpec | None = None
    matched: list[str] = field(default_factory=list)
    playbook: str | None = None
    params: dict[str, str] = field(default_factory=dict)  # a learned playbook's filled params (R75a)


@dataclass
class CompileResult:
    spec: JobSpec | None = None
    matched: list[str] = field(default_factory=list)
    error: str | None = None  # None: valid (or unsupported); else why it is invalid
    records: list[dict] = field(default_factory=list)  # CallRecords as dicts
    routed_by: str = "model"  # "rule" (builtin playbook) or "learned" when no model was called
    params: dict[str, str] = field(default_factory=dict)
    playbook: str | None = None


def compile_card(store: WorldStore, goal: str, playbooks: dict[str, Playbook] | None = None) -> str:
    """The user message of the compile call: the playbook menu (static, so first), the goal and
    the world's item vocabulary."""
    menu = [
        f"{p.id}: {p.title} ({p.primitive})"
        for p in (playbooks if playbooks is not None else default_playbooks()).values()
        if p.route == "items"
    ]
    learned_menu = [  # R75a: learned plans the model may reuse (it fills the slots like any plan)
        f"{p.id}: {p.title} (learned; steps {', '.join(s.specialist for s in p.steps)}; "
        f"params {', '.join(p.params)})"
        for p in (playbooks or {}).values() if p.route == "compose" and p.params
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
        *learned_menu,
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
        "## COMPOSE STEPS",
        *(f"{n}: slots {_SLOT_HELP[k]}" for n, (_, k) in COMPOSE_STEPS.items()),
        "report must be the last step, once; steps run in the order given",
        "## PACKAGES",
        *(f"{p['id']}: {p['title']} ({p['equipment_class']})" for p in store.query("package")),
    ]
    return "\n".join(lines) + "\n"


def validate_spec(
    spec: JobSpec, store: WorldStore, playbooks: dict[str, Playbook] | None = None
) -> tuple[str | None, list[str]]:
    """``(error, matched item ids)``. ``unsupported`` is valid here (the engine refuses it)."""
    if spec.steps is not None or spec.playbook == "compose" or spec.primitive == "compose":
        return validate_composition(spec, store, playbooks)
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


def validate_composition(
    spec: JobSpec, store: WorldStore, playbooks: dict[str, Playbook] | None = None
) -> tuple[str | None, list[str]]:
    """``(error, ids of the items its send steps chase)``. Code decides everything: every step is
    whitelisted, every slot resolves against a real record, at most ``COMPOSE_MAX_STEPS`` steps,
    and ``report`` is the one last step (a job ends with the claim-checked report)."""
    if spec.primitive != "compose":
        return f"a composition has primitive 'compose', got {spec.primitive!r}", []
    if spec.playbook not in (None, "compose"):  # a learned playbook (rule-routed)
        pb = (playbooks if playbooks is not None else default_playbooks()).get(spec.playbook)
        if pb is None or pb.route != "compose":
            return f"playbook {spec.playbook!r} is not a compose playbook", []
    steps = spec.steps or []
    if not steps:
        return "a composition needs at least one step", []
    if len(steps) > COMPOSE_MAX_STEPS:
        return f"a composition has at most {COMPOSE_MAX_STEPS} steps, got {len(steps)}", []
    matched: list[str] = []
    for n, step in enumerate(steps, 1):
        name = step.specialist
        if name not in COMPOSE_STEPS:
            return f"step {n}: {name!r} is not one of {', '.join(COMPOSE_STEPS)}", []
        kind = COMPOSE_STEPS[name][1]
        if kind == "package":
            if set(step.slots) != {"package"}:
                return f"step {n}: {name} takes exactly the slot 'package'", []
            if store.get("package", step.slots["package"]) is None:
                return f"step {n}: package {step.slots['package']!r} does not exist", []
            pkg = store.get("package", step.slots["package"])
            if name != "find_vendors" and store.get("spec", pkg.get("spec_id")) is None:
                return f"step {n}: package {pkg['id']!r} has no spec record", []
            continue
        unknown = sorted(set(step.slots) - (SELECTOR_FIELDS - {"kind"}))
        if unknown:
            return f"step {n}: slot(s) {', '.join(unknown)} are not item fields", []
        ids = step_item_ids(step, store) if step.slots or kind == "items" else []
        if (step.slots or kind == "items") and not ids:
            return f"step {n}: selector {step.slots!r} matches no item", []
        if name in _STEP_KIND:
            matched += [i for i in ids if i not in matched]
    if all(s.specialist == "report" for s in steps):
        return "a composition must read or chase at least one record besides report", []
    if [s.specialist for s in steps].count("report") != 1 or steps[-1].specialist != "report":
        return "the last step must be report, and report may only be the last step", []
    return None, matched


def resolve_job(
    gateway: Gateway, store: WorldStore, goal: str, playbooks: dict[str, Playbook] | None = None
) -> CompileResult:
    """A confident playbook rule (no model call), else the compile call."""
    playbooks = playbooks if playbooks is not None else default_playbooks()
    routed = route_job(goal, store, playbooks)
    if routed.route == "rule":
        learned = playbooks[routed.playbook].route == "compose"
        return CompileResult(spec=routed.spec, matched=routed.matched, params=routed.params,
                             routed_by="learned" if learned else "rule")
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
            if exc.record is not None:
                _log(out, exc.record)
            break
        _log(out, record)
        out.spec = spec
        out.error, out.matched = validate_spec(spec, store, playbooks)
        if out.error is None and spec.primitive == "report_only" and _QUESTION.search(goal) and (
                not _STATUS.search(goal) or _SUBMITTAL.search(goal)):
            out.spec, out.matched = JobSpec(primitive="unsupported", reason="a question about facts, not a "
                                            "status report of tracked items: the general agent answers it"), []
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

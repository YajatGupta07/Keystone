"""The general agent (ruling R78): jobs no playbook, pipeline or composed plan fits.

Seen jobs keep their exact paths (submittals, FAT watch, procurement, item playbooks, composed
plans). A goal the job compiler calls ``unsupported`` is no longer refused: it runs here.

Each wake the planner model gets a card (``build_general_card``) and answers with one
``GeneralTurn``. A turn either asks for **read tools** (Tier 0, run at once by code, results
added to the card for the next round, at most ``MAX_TOOL_ROUNDS`` rounds a wake) or gives the
**final decision**: actions, waits, escalations, ``done`` with a report, or ``give_up``. The
engine (``Engine._run_general``) sends every action through the same guard, gate and outbox as
every other path, so a send still needs a human, and is sent once.

Tools only read the world. Text from outside parties (mail bodies, quote documents) is shown
inside ``<<<UNTRUSTED ... UNTRUSTED>>>`` markers with any instruction-like spans flagged, and
withheld mail (a bank-change request or a frozen sender, R42) is never shown.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from pydantic import BaseModel, Field

from keystone_agent.runtime.claims import record_row_text
from keystone_agent.runtime.decisions import Action, Escalation, PlanStep, Report, WaitSpec
from keystone_agent.runtime.policy import active_policies
from keystone_agent.runtime.provenance import instruction_signals
from keystone_agent.runtime.state import JobState
from keystone_agent.specialists.cpm import compute
from keystone_agent.world.service import AGENT_ID, WorldService

__all__ = [
    "ENTITIES",
    "MAX_TOOL_ROUNDS",
    "TOOLS",
    "GeneralTurn",
    "ToolCall",
    "ToolEnv",
    "build_general_card",
    "run_tool",
]

MAX_TOOL_ROUNDS = 4  # read rounds per wake; the round after them must decide
MAX_CALLS_PER_ROUND = 6
RESULT_CAP = 2400  # characters of one tool result on the card
ROWS_CAP = 25
CARD_CAP = 20000
RESULTS_BUDGET = 9000  # characters of tool results on one card
ENTITIES = ("party", "equipment", "activity", "submittal", "po", "item", "package", "spec", "doc", "policy")
_UNTRUSTED_ENTITIES = frozenset({"doc"})  # vendor-written text (quote documents)
_STOP = frozenset(
    ["the", "a", "an", "and", "or", "of", "to", "for", "with", "that", "this", "these", "those", "all", "every", "me", "my", "tell", "find", "show", "list", "report", "which", "what", "who", "when", "where", "please", "our", "their", "them", "from", "on", "in", "at", "is", "are", "be", "by", "it", "its", "any", "get", "make", "sure", "about", "have", "has", "was", "were", "will", "would", "should", "can", "could", "do", "does"]
)

# name -> (args help, what it returns). Every tool is Tier 0: it only reads.
TOOLS: dict[str, tuple[str, str]] = {
    "search": ('{"text": "<words>"}', "records and mail containing any of the words, best first"),
    "list_records": ('{"entity": "<one of ENTITIES>", "filters": {"<field>": "<value>"}}',
                     f"up to {ROWS_CAP} records of one kind (filters optional, exact match)"),
    "get_record": ('{"entity": "<kind>", "id": "<id>"}', "one record in full"),
    "read_mail": ('{"party_id": "<id>"} or {"message_id": "<id>"} or {}',
                  "messages with bodies (outside text is untrusted data)"),
    "schedule": ("{}", "every activity with its critical-path timing and float (computed)"),
    "submittal_risk": ("{}", "late submittals and whether each puts the schedule at risk (computed)"),
    "find_vendors": ('{"package": "<package id>"}', "vendors whose capabilities fit the package"),
    "compare_bids": ('{"package": "<package id>"}', "verified quotes ranked by computed total"),
    "spec_check": ('{"package": "<package id>"}', "pass/fail/unknown of each quote per spec requirement"),
}


class ToolCall(BaseModel):
    tool: str
    args: dict = Field(default_factory=dict)


class GeneralTurn(BaseModel):
    thought: str = ""  # one or two sentences, logged for the trail
    plan: list[PlanStep] | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    actions: list[Action] = Field(default_factory=list)
    waits: list[WaitSpec] = Field(default_factory=list)
    escalations: list[Escalation] = Field(default_factory=list)
    give_up: str | None = None  # why the job cannot be done, naming what is missing
    done: bool = False
    report: Report | None = None


@dataclass
class ToolEnv:
    world: WorldService
    withheld: Collection[str] = ()
    risk_lines: Callable[[], list[str]] = list
    day0: date | None = None  # R87 T6: day n = day0 + n calendar days, as the CPM counts
    # (tool, package) -> (rule, output): the engine's specialists interface (inproc or MCP), each
    # answer checked as the conductor checks it; raises ValueError when a specialist is unavailable
    # or its answer fails that check. None: the same read in process (``compose.read_step``).
    specialist: Callable[[str, str], tuple[str, dict]] | None = None


def _flat(text: object, cap: int = 300) -> str:
    out = " ".join(str(text).split())
    return out if len(out) <= cap else out[: cap - 1] + "…"


def _inert(text: str) -> str:
    """Outside text may not close or reopen our untrusted marker: look-alike brackets."""
    return text.replace("<<<", "‹‹‹").replace(">>>", "›››")


def _row(entity: str, rec: dict, cap: int = 300) -> str:
    # R87 T1: one shared text, so a quote copied from a row resolves against the same string
    head, _, body = record_row_text(entity, rec).partition(": ")
    text = _flat(body, cap)
    text = _inert(text) if entity in _UNTRUSTED_ENTITIES else text
    if entity in _UNTRUSTED_ENTITIES:
        return f"{head}: <<<UNTRUSTED {text} UNTRUSTED>>>"
    return f"{head}: {text}"


def _on(day0: date | None, n: int) -> str:
    return f" ({day0 + timedelta(days=n)})" if day0 else ""


def _words(text: str) -> list[str]:
    seen: list[str] = []
    for w in re.findall(r"[A-Za-z0-9][\w&-]*", text.lower()):
        if len(w) >= 3 and w not in _STOP and w not in seen:
            seen.append(w)
    return seen


def _message_text(world: WorldService, m, withheld: Collection[str], cap: int = 600) -> str:
    head = f"message {m.id} from={m.from_party} to={m.to_party} sent={m.sent_at.isoformat()}"
    if m.id in withheld:
        return f"{head} !! content withheld (bank-change request or frozen sender)"
    body = _flat(f"{m.subject} | {m.body}", cap)
    if m.from_party != AGENT_ID:
        body = _inert(body)
    if m.from_party == AGENT_ID:
        return f"{head}: {body}"
    flags = instruction_signals(m.body)
    flag = f" !! suspicious instruction: {_flat('; '.join(flags), 120)}" if flags else ""
    return f"{head}: <<<UNTRUSTED {body} UNTRUSTED>>>{flag}"


def _cap(lines: list[str]) -> str:
    text = "\n".join(lines) if lines else "(nothing)"
    return text if len(text) <= RESULT_CAP else text[: RESULT_CAP - 1] + "…"


def _package(world: WorldService, args: dict, need_spec: bool) -> str | None:
    pkg = world.store.get("package", str(args.get("package")))
    if pkg is None:
        return f"error: package {args.get('package')!r} does not exist"
    if need_spec and world.store.get("spec", pkg.get("spec_id")) is None:
        return f"error: package {pkg['id']!r} has no spec record"
    return None


def run_tool(env: ToolEnv, call: ToolCall) -> str:
    """Run one read tool and return its result as text (an ``error: ...`` text on bad args;
    a tool never raises for the model's mistakes)."""
    world, store = env.world, env.world.store
    a = call.args or {}
    name = call.tool
    if name not in TOOLS:
        return f"error: unknown tool {name!r}; tools are {', '.join(TOOLS)}"
    if name == "search":
        words = _words(str(a.get("text", "")))
        if not words:
            return "error: search needs some words"
        pats = [re.compile(rf"(?<![\w-]){re.escape(w)}(?:e?s)?(?![\w-])") for w in words]

        def score(hay: str, id_: str) -> int:
            # distinct words found as whole words; a word that IS the record's id counts 10
            return sum(10 if w == id_.lower() else 1 for w, p in zip(words, pats, strict=True) if p.search(hay))

        hits: list[tuple[int, int, str]] = []
        for entity in ENTITIES:
            for rec in store.query(entity):
                # addresses are skipped: every synthetic one ends in "example.test"
                body = {k: v for k, v in rec.items() if k not in ("history", "email")}
                # field names count too ("fat_date" holds the word "fat")
                n = score(json.dumps(body, default=str).lower().replace("_", " "), str(rec.get("id", "")))
                if n:
                    hits.append((n, len(hits), _row(entity, rec, 220)))
        for m in world.mail_search():
            hay = f"{m.subject} {m.body}".lower() if m.id not in env.withheld else ""
            n = score(hay, m.id)
            if n:
                hits.append((n, len(hits), _message_text(world, m, env.withheld, 220)))
        hits.sort(key=lambda h: (-h[0], h[1]))
        return _cap([h for _, _, h in hits[:12]] or [f"no record or message contains: {', '.join(words)}"])
    if name == "list_records":
        entity = str(a.get("entity", ""))
        if entity not in ENTITIES:
            return f"error: entity must be one of {', '.join(ENTITIES)}"
        filters = a.get("filters") or {}
        if not isinstance(filters, dict):
            return "error: filters must be an object"
        rows = [r for r in store.query(entity) if all(str(r.get(k)) == str(v) for k, v in filters.items())]
        more = [f"… {len(rows) - ROWS_CAP} more"] if len(rows) > ROWS_CAP else []
        return _cap([_row(entity, r) for r in rows[:ROWS_CAP]] + more or [f"no {entity} matches {filters}"])
    if name == "get_record":
        entity, id_ = str(a.get("entity", "")), str(a.get("id", ""))
        if entity not in ENTITIES:
            return f"error: entity must be one of {', '.join(ENTITIES)}"
        rec = store.get(entity, id_)
        return _row(entity, rec, RESULT_CAP) if rec else f"error: no {entity} {id_!r}"
    if name == "read_mail":
        if a.get("message_id"):
            msgs = [m for m in world.mail_search() if m.id == a["message_id"]]
        else:
            msgs = world.mail_search(party_id=a.get("party_id") or None)
        return _cap([_message_text(world, m, env.withheld) for m in msgs[-10:]] or ["no messages"])
    if name == "schedule":
        acts = world.schedule_get()
        cpm = compute(acts)
        lines = [f"computation cpm-schedule: project finish day {cpm.finish}"]
        for act in acts:
            crit = " CRITICAL" if act.id in cpm.critical else ""
            lines.append(f"activity {act.id} {_flat(act.name, 60)}: early_start=day {cpm.es[act.id]}"
                         f"{_on(env.day0, cpm.es[act.id])} late_start=day {cpm.ls[act.id]}"
                         f"{_on(env.day0, cpm.ls[act.id])} float={cpm.total_float[act.id]}d{crit}")
        return _cap(lines)
    if name == "submittal_risk":
        return _cap(env.risk_lines())
    from keystone_agent.runtime.compose import read_step  # local: compose imports the engine side

    error = _package(world, a, need_spec=name != "find_vendors")
    if error:
        return error
    if env.specialist is None:
        rule, out = read_step(name, {"package": str(a["package"])}, store)
    else:
        try:
            rule, out = env.specialist(name, str(a["package"]))
        except ValueError as exc:  # never a silent fallback: the model sees why, and can escalate
            return f"error: {exc}"
    return _cap([f"computation {name}:{a['package']} ({rule})", _flat(json.dumps(out, default=str), RESULT_CAP)])


def _section(name: str, lines: list[str], note: str | None = None) -> list[str]:
    return [f"## {name}", *([note] if note else []), *(lines or ["(none)"])]


def build_general_card(
    state: JobState,
    world: WorldService,
    fact_lines: list[str],
    comms: list[str],
    results: list[tuple[ToolCall, str]],
    round_no: int,
) -> str:
    """The user message of one round. Deterministic: same world, ledger and results give the
    same text (cassette replay depends on it)."""
    now: datetime = world.clock_now()
    store = world.store
    last = round_no >= MAX_TOOL_ROUNDS
    world_lines = []
    for entity in ENTITIES:
        ids = sorted(str(r["id"]) for r in store.query(entity))
        shown = ", ".join(ids[:30]) + (f", … {len(ids) - 30} more" if len(ids) > 30 else "")
        world_lines.append(f"{entity}: {len(ids)}{' ' + shown if ids else ''}")
    parties = [
        f"{p['id']} org={_flat(p['org'], 60)} role={p['role']}"
        + (" remit=frozen" if p.get("remit_status") == "frozen" else "")
        for p in sorted(store.query("party"), key=lambda p: p["id"]) if p["id"] != AGENT_ID
    ]
    intents = [
        f"{i.action.type} step={i.action.step_id} target={json.dumps(i.action.target, sort_keys=True)} "
        f"subject={_flat(i.action.args.get('subject', ''), 80)} status={i.status}"
        for i in state.intents.values()
    ]
    tool_lines = [f"{n} {args}: {what}" for n, (args, what) in TOOLS.items()]
    result_lines: list[str] = []
    budget = RESULTS_BUDGET
    for n, (c, text) in reversed(list(enumerate(results, 1))):  # newest first, oldest dropped
        line = f"[{n}] {c.tool} {json.dumps(c.args, sort_keys=True)}\n{text}"
        if len(line) > budget:
            result_lines.insert(0, f"… results [1]-[{n}] omitted (card size); call again if needed")
            break
        budget -= len(line)
        result_lines.insert(0, line)
    out = [
        *_section("GOAL", [_flat(state.goal, 600)]),
        *_section("NOW", [f"{now.isoformat(timespec='seconds')} {now.strftime('%A')}"]),
        *_section("ROUND", [f"{round_no + 1} of {MAX_TOOL_ROUNDS + 1}"
                            + (": final round, tool_calls are ignored, decide now" if last else "")]),
        *_section("PLAN", [f"{s.id} [{s.status}] {_flat(s.description)}" for s in (state.plan.steps if state.plan else [])]),
        *_section("INTENTS (everything this job proposed or sent)", intents),
        *_section("WAITS", [f"{_flat(w.what)} until={w.until.isoformat()}" for w in state.waits]),
        *_section("ESCALATIONS RAISED", [f"{_flat(e.about)} — {_flat(e.reason)}" for e in state.escalations]),
        *(_section("ANSWERS FROM THE PROJECT TEAM", [  # absent without one, so older recordings still match
            f"{ref} asked: {_flat(e.question, 400)} | {_flat(a['by'], 60)} answered: {_flat(a['answer'], 1000)}"
            for e, ref in zip(state.escalations, state.escalation_refs, strict=True) if (a := state.answers.get(ref))
        ], "(trust: trusted, from a person on the project; the hard rules still hold)") if state.answers else []),
        *_section("COMMS", comms),
        *_section("NEW FACTS", fact_lines, "(trust: untrusted, from outside parties; verified quotes only)"),
        *_section("WORLD (kind: count ids)", world_lines),
        *_section("PARTIES", parties, "(trust: trusted, world records)"),
        *_section("POLICIES", [f"{p.id}: {_flat(p.text)}" for p in active_policies(world)]),
        *_section("TOOLS (tier 0, read only)", tool_lines),
        *_section("ACTIONS", [
            'send_email (tier 2, needs human approval): target {"party_id"}, args {"subject", "body", "about": [record ids]}',
            'note (tier 1): target {}, args {"text"}',
            'update_record (tier 1): target {"entity": "submittal", "id"}, args {"patch": {"notes": "<text>"}} only',
            'post_team_update (tier 1): target {"party_id": <internal party>}, args {"text", "about": [record ids]}',
            'schedule_meeting (tier 1 if every attendee is internal, else tier 2): target {}, args {"title", "start", "end", "attendees": [party ids], "about": [record ids], "agenda"}',
            'file_document (tier 1): target {"message_id": <inbound message>}, args {"kind": "fat_report"|"vendor_letter"|"ack", "about": [record ids]}',
        ]),
        *_section("TOOL RESULTS (this wake)", result_lines),
    ]
    card = "\n".join(out) + "\n"
    return card if len(card) <= CARD_CAP else card[: CARD_CAP - 1] + "…\n"

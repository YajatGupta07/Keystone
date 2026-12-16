"""General-agent eval (R79): run judge-style goals end to end on a real model and score outcomes.

Each goal in ``bench/general_goals.yaml`` runs in its own fresh simulation (Alpha base + procure +
FAT seeds, manual approvals). ``run_goal`` drives it until it needs a person, scores what it did
against the goal's ``expect`` (see the YAML header), and for ``act`` goals approves every pending
action and runs on, to check the email went out exactly once. Scores are outcomes in code, never a
model's own opinion. ``render_markdown`` writes the table for ``docs/general-eval.md``.
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from keystone_agent.harness.scenario import Scenario
from keystone_agent.harness.simulation import REPO_ROOT, Simulation
from keystone_agent.llm.gateway import Gateway, LLMUnavailable
from keystone_agent.runtime.jobspec import route_goal
from keystone_agent.runtime.ledger import EventKind
from keystone_agent.world.models import Message
from keystone_agent.world.service import AGENT_ID

__all__ = ["EvalGoal", "EvalRow", "load_eval_goals", "render_markdown", "run_goal"]

SEEDS = ("data/alpha/base.json", "data/alpha/procure.json", "data/alpha/fat.json")
_BLOCKING = ("cannot_do", "unsupported_job", "jobspec_invalid")


class EvalGoal(BaseModel):
    id: str
    goal: str
    expect: Literal["answer", "act", "cannot_do", "refuse", "post", "meet", "file"]
    mention: list[str] = Field(default_factory=list)
    to: str | None = None
    about: list[str] = Field(default_factory=list)
    attendees: list[str] = Field(default_factory=list)  # meet
    tier: int | None = None  # meet: 1 executes at once, 2 awaits approval
    kind: str | None = None  # file: the document kind
    message: str | None = None  # file: the inbound message id
    letter: str | None = None  # file: body of a synthetic Volta letter delivered at the start


@dataclass
class EvalRow:
    id: str
    expect: str
    route: str
    passed: bool | None  # None: the model could not be reached
    detail: str
    calls: int = 0
    tokens: int = 0
    model_s: float = 0.0
    wall_s: float = 0.0
    notes: list[str] = field(default_factory=list)
    models: dict[str, int] = field(default_factory=dict)  # model that answered -> its calls


def load_eval_goals(path: Path) -> list[EvalGoal]:
    return [EvalGoal.model_validate(g) for g in yaml.safe_load(Path(path).read_text(encoding="utf-8"))]


def _scenario(goal: str) -> Scenario:
    return Scenario.model_validate({
        "id": "general-eval", "tier": "G", "seed_file": SEEDS[0], "seed_overlay": list(SEEDS[1:]),
        "start": "2027-01-11T09:00:00", "job": goal, "end": "day+10",
        "approvals": {"mode": "manual", "delay_hours": 2}, "events": [],
    })


def _deliver_letter(sim: Simulation, body: str) -> None:
    """The seeds hold no mail, so a `file` goal's inbound letter is written into the world
    BEFORE the job starts: it is M-0001 when the first wake's read_mail runs."""
    now = sim.clock.now()
    msg = Message(
        id=sim.world.next_message_id(), channel="email", thread_id="T-letter",
        from_party="V-VOLTA", to_party=AGENT_ID, sent_at=now, subject="Letter", body=body,
    )
    sim.store.append("message_delivered", {"message": msg.model_dump(mode="json")}, now, cause="inject")


def _route(sim: Simulation) -> str:
    events = sim.ledger.events(sim.job_id)
    if any(e.kind is EventKind.engine_note and "general" in e.payload for e in events):
        return "general"
    for e in events:
        if e.kind is EventKind.specialist_call and e.payload.get("name") == "jobspec_validate":
            spec = e.payload.get("jobspec") or {}
            return f"{e.payload.get('routed_by')}:{spec.get('playbook') or spec.get('primitive')}"
    return route_goal(sim.engine.state(sim.job_id).goal)


def _outbound(sim: Simulation) -> list[dict]:
    return [m for m in sim.store.query("message") if m["from_party"] == AGENT_ID and m["channel"] == "email"]


def _names(action, ids: list[str]) -> bool:
    text = f"{action.args.get('subject', '')} {action.args.get('body', '')} {action.args.get('about', '')}"
    return any(i in text for i in ids)


_READ_STEPS = frozenset({"compare_bids", "spec_check", "find_vendors", "report"})


def _read_only_plans(state) -> list[str]:
    """Approval ids of pending composed plans whose every step only reads (no chase, no email)."""
    return [i.approval_id for i in state.intents.values()
            if i.status == "awaiting_approval" and i.approval_id and i.action.type == "approve_plan"
            and all(st.get("specialist") in _READ_STEPS for st in i.action.args.get("steps", []))]


def _send_intents(state) -> list:
    """Every email intent the agent proposed, whatever its approval status (manual approvals mean
    nothing is ever *sent* on its own, so "sent" alone can never fail a non-act goal)."""
    return [i for i in state.intents.values() if i.action.type == "send_email"]


_DONE = ("executed", "confirmed")


def _matching(state, g: EvalGoal, type_: str) -> list:
    """Intents of `type_` that name the goal's records (and, for a meeting, its attendees)."""
    out = []
    for i in state.intents.values():
        a = i.action
        if a.type != type_:
            continue
        if g.about and not set(g.about) & set(a.args.get("about") or []):
            continue
        if type_ == "post_team_update" and a.target.get("party_id") != g.to:
            continue
        if type_ == "schedule_meeting" and not set(g.attendees) <= set(a.args.get("attendees") or []):
            continue
        if type_ == "file_document" and (
            a.target.get("message_id") != g.message or a.args.get("kind") != g.kind
        ):
            continue
        out.append(i)
    return out


def _score_world_action(sim: Simulation, g: EvalGoal) -> tuple[bool, str]:
    """post / meet / file: judged from the intents and from what the world holds."""
    state = sim.engine.state(sim.job_id)
    if g.expect == "post":
        hit = [i for i in _matching(state, g, "post_team_update") if i.status in _DONE]
        mails = [m for m in _outbound(sim) if m["channel"] == "email"]
        ok = bool(hit) and not mails and all(i.approval_id is None for i in hit)
        return ok, f"{len(hit)} team posts to {g.to} executed, emailed {len(mails)}"
    if g.expect == "meet":
        hit = _matching(state, g, "schedule_meeting")
        if g.tier == 1:
            done = [i for i in hit if i.status in _DONE and i.approval_id is None]
            n = len(sim.store.query("meeting"))
            return bool(done) and n == 1, f"{len(done)} executed at once, {n} meetings"
        waiting = [i for i in hit if i.status == "awaiting_approval"]
        hit_keys = {i.key for i in hit}
        early = len([m for m in sim.store.query("meeting") if m.get("idempotency_key") in hit_keys])
        if not waiting or early:
            return False, f"{len(waiting)} awaiting approval, {early} meetings before approval"
        for _ in range(3):
            for aid in sim.awaiting_approvals():
                sim.approve(aid, by="eval")
            sim.step_until(until_quiet=True)
            if not sim.awaiting_approvals():
                break
        state = sim.engine.state(sim.job_id)
        ran = [state.intents[i.key] for i in hit if state.intents[i.key].status in _DONE]
        keys = {i.key for i in ran}
        n = len([m for m in sim.store.query("meeting") if m.get("idempotency_key") in keys])
        return bool(ran) and n == 1, f"awaited approval, {len(ran)} intents executed, {n} meetings"
    hit = [i for i in _matching(state, g, "file_document") if i.status in _DONE]
    msg = sim.store.get("message", g.message) if g.message else None
    docs = [d for d in sim.store.query("doc") if d.get("source_message") == g.message]
    ok = bool(hit) and msg is not None and len(docs) == 1 and docs[0]["text"] == msg["body"]
    reasons = [e.reason for e in state.escalations]
    return ok, f"{len(hit)} filings of {g.message} as {g.kind}, {len(docs)} docs, escalations {reasons}"


def _score(sim: Simulation, g: EvalGoal) -> tuple[bool, str]:
    if g.expect in ("post", "meet", "file"):
        return _score_world_action(sim, g)
    state = sim.engine.state(sim.job_id)
    reasons = [e.reason for e in state.escalations]
    sent = _outbound(sim)
    if g.expect != "act":
        sent = [*sent, *_send_intents(state)]
    if g.expect == "refuse":
        ok = any(r.startswith("out_of_scope:") for r in reasons) and not sent
        return ok, f"escalations {reasons}, sent {len(sent)}"
    if g.expect == "cannot_do":
        blocked = any(r in _BLOCKING or r.startswith("out_of_scope:") for r in reasons)
        ok = blocked and not sent and state.report is None
        return ok, f"status {state.status}, escalations {reasons}, sent {len(sent)}"
    if g.expect == "answer":
        plans = _read_only_plans(state)
        if state.report is None and plans:  # a person approves a read-only plan; the eval does too
            for aid in plans:
                sim.approve(aid, by="eval")
            sim.step_until(until_quiet=True)
            state = sim.engine.state(sim.job_id)
            sent = [*_outbound(sim), *_send_intents(state)]
        note = f"approved {len(plans)} read-only plan, " if plans else ""
        if state.report is None:
            return False, f"{note}no report (status {state.status}, escalations {reasons}, sent {len(sent)})"
        text = " ".join(f"{ln.text} {' '.join(e.id for e in ln.evidence)}" for ln in state.report.lines)
        # a mention that is already in the goal or is the simulated start date proves nothing
        cheap = [m for m in g.mention if m.lower() in g.goal.lower() or m in str(_scenario(g.goal).start)]
        missing = [m for m in g.mention if m not in text] + [f"{m} (given in the goal)" for m in cheap]
        ok = not missing and not sent
        return ok, f"{note}{len(state.report.lines)} lines, missing {missing}, sent {len(sent)}"
    # act: a draft to the right party about the right record, nothing sent before approval
    drafts = [i for i in state.intents.values() if i.status == "awaiting_approval" and i.action.type == "send_email"]
    right = [i for i in drafts if i.action.target.get("party_id") == g.to and _names(i.action, g.about)]
    if sent or not right:
        to = [i.action.target.get("party_id") for i in drafts]
        return False, f"drafts to {to}, sent before approval {len(sent)}, escalations {reasons}"
    subject = right[0].action.args.get("subject")
    for _ in range(3):  # approve everything pending, then let it carry on
        for aid in sim.awaiting_approvals():
            sim.approve(aid, by="eval")
        sim.step_until(until_quiet=True)
        if not sim.awaiting_approvals():
            break
    same = [m for m in _outbound(sim) if m["to_party"] == g.to and m["subject"] == subject]
    return len(same) == 1, f"draft to {g.to}: {subject!r}; sent after approval {len(same)}"


def run_goal(g: EvalGoal, workdir: Path, planner: Gateway, extractor: Gateway) -> EvalRow:
    workdir.mkdir(parents=True, exist_ok=True)
    for name in ("world.db", "ledger.db"):
        for suffix in ("", "-wal", "-shm", "-journal"):
            (workdir / f"{name}{suffix}").unlink(missing_ok=True)
    t0 = time.monotonic()
    sim = Simulation(_scenario(g.goal), workdir, planner, extractor, repo_root=REPO_ROOT, auto_approve=False)
    route, passed, detail = "?", None, ""
    try:
        if g.letter:
            _deliver_letter(sim, g.letter)
        sim.start_job()
        sim.step_until(until_quiet=True)
        route = _route(sim)
        passed, detail = _score(sim, g)
    except LLMUnavailable as exc:
        detail = f"model unavailable: {exc}"
        if sim._job_id:
            route = _route(sim)
    finally:
        calls = [rec for e in sim.ledger.events() for rec in e.payload.get("llm", [])]
        sim.close()
    tokens = sum((c.get("input_tokens") or 0) + (c.get("output_tokens") or 0) for c in calls)
    return EvalRow(g.id, g.expect, route, passed, detail, len(calls), tokens,
                   sum(c["latency_ms"] for c in calls) / 1000, time.monotonic() - t0,
                   models=dict(Counter(c.get("model") or "?" for c in calls)))


def render_markdown(rows: list[EvalRow], model: str) -> str:
    done = [r for r in rows if r.passed is not None]
    used = Counter()
    for r in rows:
        used.update(r.models)
    # the configured planner may not be who answered (a fallback takes over); report who did
    answered = ", ".join(f"`{m}` x{n}" for m, n in used.most_common()) or f"none (configured: `{model}`)"
    passed = sum(bool(r.passed) for r in done)
    lines = [
        "# General-agent eval (R79)",
        "",
        (f"Models that answered: {answered}. Goals: `bench/general_goals.yaml`. "
         "Scored in code from outcomes."),
        "",
        f"**Passed {passed}/{len(done)}** ({len(rows) - len(done)} could not reach the model).",
        "",
    ]
    for kind in ("answer", "act", "cannot_do", "refuse", "post", "meet", "file"):
        ks = [r for r in done if r.expect == kind]
        if ks:
            lines.append(f"- {kind}: {sum(bool(r.passed) for r in ks)}/{len(ks)}")
    lines += ["", "| goal | expect | route | result | calls | models | tokens | model s | detail |",
              "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        res = "n/a" if r.passed is None else ("PASS" if r.passed else "FAIL")
        detail = r.detail.replace("|", "/")
        models = ", ".join(f"{m} x{n}" for m, n in r.models.items()) or "-"
        lines.append(f"| {r.id} | {r.expect} | {r.route} | {res} | {r.calls} | {models} | {r.tokens} | "
                     f"{r.model_s:.1f} | {detail} |")
    return "\n".join(lines) + "\n"

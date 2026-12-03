"""Routing eval (R72e): does a goal go to the right place, and does the model pick well?

``bench/goals.yaml`` lists synthetic goals with the expected outcome (see the file header). For
each goal this runs ONLY routing (``route_job``) and, when the rules do not decide, the compile
call (``resolve_job``/``compile_job``) against a world loaded from base + procure seeds. No engine
run, no emails. A run is correct when the route, the playbook (if the goal names one), the compose
steps (if it names them) and the validator verdict all match. With ``k > 1`` a goal passes^k only
if all k runs are correct.
"""

from __future__ import annotations

import tempfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import yaml

from keystone_agent.llm.gateway import Gateway, LLMOutputInvalid, LLMUnavailable
from keystone_agent.runtime.jobspec import resolve_job, route_job
from keystone_agent.runtime.playbooks import default_playbooks
from keystone_agent.world.seed import load_seed
from keystone_agent.world.store import WorldStore

__all__ = ["GoalResult", "eval_routing", "load_goals", "render_markdown"]

SEEDS = ("data/alpha/base.json", "data/alpha/procure.json", "data/alpha/procure_xfmr.json")
_ROUTES = ("submittal", "fat", "rule", "procure", "compile")
_NO_MODEL = ("submittal", "fat", "rule", "procure")  # routes decided in code, 0 calls


def load_goals(path: Path) -> list[dict]:
    goals = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    ids = [g.get("id") for g in goals]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate goal ids")
    for g in goals:
        if not g.get("goal") or g.get("route") not in _ROUTES or not g.get("category"):
            raise ValueError(f"goal {g.get('id')!r}: needs id, category, goal and a valid route")
        if g.get("steps") and g.get("playbook") != "compose":
            raise ValueError(f"goal {g['id']!r}: steps only for playbook: compose")
    return goals


@dataclass
class Run:
    route: str = "compile"
    playbook: str | None = None
    steps: list[str] | None = None
    verdict: str = "ok"  # ok | unsupported | invalid | unavailable
    calls: int = 0
    tokens: int | None = None
    correct: bool = False
    error: str = ""  # why a run was unavailable (the provider's message, never a key)


@dataclass
class GoalResult:
    goal: dict
    runs: list[Run] = field(default_factory=list)

    @property
    def passed_k(self) -> bool:
        return all(r.correct for r in self.runs)


def _score(goal: dict, run: Run) -> bool:
    if run.route != goal["route"] or run.verdict in ("invalid", "unavailable"):
        return False
    if "playbook" in goal and run.playbook != goal["playbook"]:
        return False
    return "steps" not in goal or run.steps == goal["steps"]


def _one(gateway: Gateway, store: WorldStore, playbooks: dict, goal: dict) -> Run:
    routed = route_job(goal["goal"], store, playbooks)
    run = Run(route=routed.route)
    if routed.route in ("submittal", "fat"):
        pass
    elif routed.route == "procure":
        run.playbook = routed.playbook
    else:  # "rule" is decided in code (0 calls); "compile" costs the compile call
        try:
            res = resolve_job(gateway, store, goal["goal"], playbooks)
        except (LLMUnavailable, LLMOutputInvalid) as exc:
            run.verdict, run.error = "unavailable", str(exc)[:200]
            return run
        spec = res.spec
        run.calls = sum(1 + r.get("repairs", 0) for r in res.records)
        toks = [t for r in res.records for t in (r.get("input_tokens"), r.get("output_tokens"))]
        run.tokens = sum(t for t in toks if t is not None) if any(t is not None for t in toks) else None
        if res.error or spec is None:
            run.verdict = "invalid"
        elif spec.primitive == "unsupported":
            run.verdict, run.playbook = "unsupported", "unsupported"
        else:
            run.playbook = "compose" if spec.primitive == "compose" else spec.playbook
            run.steps = [s.specialist for s in spec.steps] if spec.steps else None
    run.correct = _score(goal, run)
    return run


def eval_routing(
    gateway: Gateway, goals: list[dict], repo_root: Path, k: int = 1,
    seeds: tuple[str, ...] = SEEDS,
) -> list[GoalResult]:
    playbooks = default_playbooks()
    with tempfile.TemporaryDirectory() as tmp:
        store = WorldStore(Path(tmp) / "world.db")
        try:
            for seed in seeds:
                load_seed(store, Path(repo_root) / seed, datetime(2027, 1, 22, 9, 0))
            return [
                GoalResult(g, [_one(gateway, store, playbooks, g) for _ in range(k)]) for g in goals
            ]
        finally:
            store.close()


def _pct(n: int, d: int) -> str:
    return f"{n}/{d} ({100 * n / d:.0f}%)" if d else "n/a"


def render_markdown(results: list[GoalResult], k: int, model: str) -> str:
    runs = [r for g in results for r in g.runs]
    calls = sum(r.calls for r in runs)
    tokens = [r.tokens for r in runs if r.tokens is not None]
    lines = [
        "# Routing eval",
        "",
        f"Model: `{model}`. Goals: {len(results)}. Runs per goal (k): {k}. Routing and compile only: no engine run, no emails.",
        "",
        "## Summary",
        "",
        f"- Run accuracy: {_pct(sum(r.correct for r in runs), len(runs))}",
        f"- pass^{k} (all {k} runs correct): {_pct(sum(g.passed_k for g in results), len(results))}",
    ]
    for cat in dict.fromkeys(g.goal["category"] for g in results):
        sub = [g for g in results if g.goal["category"] == cat]
        lines.append(f"- {cat}: {_pct(sum(g.passed_k for g in sub), len(sub))} pass^{k}")
    det = [g for g in results if g.goal["route"] in _NO_MODEL]
    lines += [
        f"- Decided in code (no model call): {_pct(sum(g.passed_k for g in det), len(det))} correct",
        f"- Model calls used: {calls}",
        f"- Tokens (when the provider reports them): {sum(tokens) if tokens else 'n/a'}",
        f"- Unavailable runs (provider error): {sum(r.verdict == 'unavailable' for r in runs)}",
        *(f"  - {n}x {msg}" for msg, n in Counter(r.error for r in runs if r.error).items()),
        "",
        "## Goals",
        "",
        f"| id | category | expected | got (run 1) | verdict | calls | pass^{k} |",
        "|---|---|---|---|---|---|---|",
    ]
    for g in results:
        e, r = g.goal, g.runs[0]
        exp = " / ".join(
            [e["route"], *([e["playbook"]] if "playbook" in e else []), *([",".join(e["steps"])] if "steps" in e else [])]
        )
        got = " / ".join(
            [r.route, *([r.playbook] if r.playbook else []), *([",".join(r.steps)] if r.steps else [])]
        )
        lines.append(
            f"| {e['id']} | {e['category']} | {exp} | {got} | {r.verdict} | "
            f"{sum(x.calls for x in g.runs)} | {'yes' if g.passed_k else 'NO'} |"
        )
    return "\n".join(lines) + "\n"

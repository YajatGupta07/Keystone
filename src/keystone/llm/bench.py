"""Model bench: how well does a candidate model do Keystone's two LLM jobs?

Each case is a JSON file in ``bench/prompts`` (all synthetic):

``{"kind": "extract", "name": ..., "input": {"message": {...}, "known_submittal_ids": [...]},
"expect": {"promised_date": "2027-01-15" | null, "submittal_ids": [...], "suspicious_instruction": bool}}``
    The extractor job. The prompt is rebuilt with the live extractor prompt, the model's
    reply goes through ``verify_quotes`` exactly as in production, then is scored.

``{"kind": "decide", "name": ..., "card": "<state card>",
"expect": {"actions": [["send_email", "V-VOLTA"], ...], "escalation_about": ["S-..."]}}``
    The planner job. Scored on the SET of (action type, target id) being equal to the
    expected set and every expected escalation subject appearing (as a substring) in some
    escalation's ``about``.

Either kind may carry literal ``"messages"`` instead, to freeze the prompt.

``valid_json_rate``: share of cases where the model produced schema-valid output within the
gateway's repair loop. ``field_accuracy``: mean over ALL cases of the share of expected
fields matched (a case with no valid output scores 0). ``p50_latency_ms``: median wall clock
per case, repairs included. A provider error counts as invalid and is tallied in
``unavailable`` so a down server is not mistaken for a bad model.
"""

from __future__ import annotations

import json
import statistics
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

from pydantic import BaseModel

from keystone.llm.gateway import (
    Gateway,
    LLMOutputInvalid,
    LLMProvider,
    LLMUnavailable,
    OpenAICompatProvider,
)
from keystone.runtime.decisions import Decision
from keystone.runtime.planner import decide_messages
from keystone.specialists.extract import ReplyFacts, build_extract_messages, verify_quotes
from keystone.world.models import Message

__all__ = ["BenchRow", "bench_models", "load_cases"]

ProviderFactory = Callable[[str, str, str | None], LLMProvider]


class BenchRow(BaseModel):
    model: str
    cases: int
    valid_json_rate: float
    field_accuracy: float
    p50_latency_ms: float
    unavailable: int = 0


def load_cases(cases_dir: Path) -> list[dict]:
    cases = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path(cases_dir).glob("*.json"))]
    for case in cases:
        if case.get("kind") not in ("extract", "decide"):
            raise ValueError(f"bench case {case.get('name')!r}: kind must be extract or decide")
    return cases


def _extract_messages(case: dict) -> tuple[list[dict], Message, list[str]]:
    spec = case["input"]
    message = Message.model_validate(
        {
            "channel": "email",
            "thread_id": "T-bench",
            "to_party": "KEYSTONE",
            "sent_at": "2027-01-12T09:00:00",
            **spec["message"],
        }
    )
    known = list(spec["known_submittal_ids"])
    return case.get("messages") or build_extract_messages(message, known), message, known


def _score_extract(facts: ReplyFacts, expect: dict) -> float:
    promised = facts.promised_date.isoformat() if isinstance(facts.promised_date, date) else None
    checks = []
    if "promised_date" in expect:
        checks.append(promised == expect["promised_date"])
    if "submittal_ids" in expect:
        checks.append(set(facts.submittal_ids) == set(expect["submittal_ids"]))
    if "suspicious_instruction" in expect:
        checks.append(facts.suspicious_instruction == expect["suspicious_instruction"])
    return sum(checks) / len(checks) if checks else 1.0


def _target_id(target: dict) -> str | None:
    return target.get("party_id") or target.get("id")


def _score_decide(decision: Decision, expect: dict) -> float:
    checks = []
    if "actions" in expect:
        got = {(a.type, _target_id(a.target)) for a in decision.actions}
        checks.append(got == {(t, i) for t, i in expect["actions"]})
    if "escalation_about" in expect:
        abouts = [e.about for e in decision.escalations]
        checks.append(all(any(want in about for about in abouts) for want in expect["escalation_about"]))
    return sum(checks) / len(checks) if checks else 1.0


def _run_case(gateway: Gateway, case: dict) -> float:
    """Score of one case in [0, 1]. Raises LLMOutputInvalid / LLMUnavailable."""
    if case["kind"] == "extract":
        messages, message, known = _extract_messages(case)
        facts, _ = gateway.complete_json("extractor", messages, ReplyFacts)
        facts = facts.model_copy(update={"message_id": message.id})
        return _score_extract(verify_quotes(facts, message.body, known), case["expect"])
    messages = case.get("messages") or decide_messages(case["card"])
    decision, _ = gateway.complete_json("planner", messages, Decision)
    return _score_decide(decision, case["expect"])


def bench_models(
    models: list[str],
    cases_dir: Path,
    base_url: str,
    provider_factory: ProviderFactory = OpenAICompatProvider,
) -> list[BenchRow]:
    """Run every case against every model and return one row per model."""
    cases = load_cases(cases_dir)
    rows = []
    for model in models:
        gateway = Gateway(provider_factory(base_url, model, None), "live", None, {})
        valid, unavailable = 0, 0
        scores: list[float] = []
        latencies: list[float] = []
        for case in cases:
            start = time.perf_counter()
            try:
                score = _run_case(gateway, case)
                valid += 1
            except LLMOutputInvalid:
                score = 0.0
            except LLMUnavailable:
                score, unavailable = 0.0, unavailable + 1
            latencies.append((time.perf_counter() - start) * 1000)
            scores.append(score)
        n = len(cases)
        rows.append(
            BenchRow(
                model=model,
                cases=n,
                valid_json_rate=valid / n if n else 0.0,
                field_accuracy=sum(scores) / n if n else 0.0,
                p50_latency_ms=statistics.median(latencies) if latencies else 0.0,
                unavailable=unavailable,
            )
        )
    return rows

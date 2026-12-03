"""Model bench: how well does a candidate model do Keystone's two LLM jobs?

Each case is a JSON file in ``bench/prompts`` (all synthetic):

``{"kind": "extract", "name": ..., "input": {"message": {...}, "known_submittal_ids": [...]},
"expect": {"promised_date": "2027-01-15" | null, "submittal_ids": [...], "suspicious_instruction": bool}}``
    The extractor job. The prompt is rebuilt with the live extractor prompt, the model's
    reply goes through ``verify_quotes`` exactly as in production, then is scored.

``{"kind": "decide", "name": ..., "card": "<state card>",
"expect": {"actions": [["send_email", "V-VOLTA"], ...], "escalation_about": ["S-..."]}}``
    The planner job. Correct only if the SET of (action type, target id) equals the expected
    set AND the set of escalation subjects equals ``escalation_about`` exactly (see below).

Every case must give all scored keys in ``expect`` (extract: promised_date, submittal_ids,
suspicious_instruction; decide: actions, escalation_about): ``load_cases`` raises ValueError
otherwise, since a missing key would be scored vacuously.

Either kind may carry literal ``"messages"`` instead, to freeze the prompt.

``valid_json_rate``: share of cases where the model produced schema-valid output within the
gateway's repair loop. ``field_accuracy``: share of ALL cases answered exactly right. Scoring
is all-or-nothing per case so empty or over-escalating output cannot earn partial credit:
extract needs promised_date, submittal_ids and suspicious_instruction all equal; decide needs
the set of (action type, target id) AND the set of escalation subjects equal (an empty
expectation means the model must produce none). An escalation's subject is the submittal id it
mentions, else its raw ``about`` text. ``p50_latency_ms``: median wall clock per case, repairs
included, over cases the provider answered. A provider error counts as invalid and is tallied in
``unavailable`` so a down server is not mistaken for a bad model. ``scores`` maps case name to
its 0/1 score.
"""

from __future__ import annotations

import json
import re
import statistics
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

from pydantic import BaseModel

from keystone_agent.llm.gateway import (
    Gateway,
    LLMOutputInvalid,
    LLMProvider,
    LLMUnavailable,
    OpenAICompatProvider,
)
from keystone_agent.runtime.decisions import Decision
from keystone_agent.runtime.planner import decide_messages
from keystone_agent.specialists.extract import ReplyFacts, build_extract_messages, verify_quotes
from keystone_agent.world.models import Message

__all__ = ["BenchRow", "bench_models", "load_cases"]

ProviderFactory = Callable[[str, str, str | None], LLMProvider]


class BenchRow(BaseModel):
    model: str
    cases: int
    valid_json_rate: float
    field_accuracy: float
    p50_latency_ms: float
    unavailable: int = 0
    scores: dict[str, float] = {}


_SCORED_KEYS = {
    "extract": ("promised_date", "submittal_ids", "suspicious_instruction"),
    "decide": ("actions", "escalation_about"),
}


def load_cases(cases_dir: Path) -> list[dict]:
    paths = sorted(Path(cases_dir).glob("*.json"))
    if not paths:
        raise ValueError(f"no bench cases (*.json) in {cases_dir}")
    cases = []
    for path in paths:
        try:
            cases.append(json.loads(path.read_text(encoding="utf-8")))
        except ValueError as e:  # includes JSONDecodeError and bad UTF-8
            raise ValueError(f"bench case {path.name} is not valid JSON: {e}") from e
    for case in cases:
        if case.get("kind") not in ("extract", "decide"):
            raise ValueError(f"bench case {case.get('name')!r}: kind must be extract or decide")
        missing = [k for k in _SCORED_KEYS[case["kind"]] if k not in case.get("expect", {})]
        if missing:
            raise ValueError(f"bench case {case.get('name')!r}: expect is missing {missing}")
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
    return float(all(checks))


def _target_id(target: dict) -> str | None:
    return target.get("party_id") or target.get("id")


_SUBMITTAL_ID = re.compile(r"S-\d{6}-\d{2}")


def _subject(about: str) -> str:
    m = _SUBMITTAL_ID.search(about)
    return m.group() if m else about.strip()


def _score_decide(decision: Decision, expect: dict) -> float:
    checks = []
    if "actions" in expect:
        got = {(a.type, _target_id(a.target)) for a in decision.actions}
        checks.append(got == {(t, i) for t, i in expect["actions"]})
    if "escalation_about" in expect:
        got_about = {_subject(e.about) for e in decision.escalations}
        checks.append(got_about == {_subject(a) for a in expect["escalation_about"]})
    return float(all(checks))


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
    api_key: str | None = None,
    provider_kwargs: dict[str, dict] | None = None,
) -> list[BenchRow]:
    """Run every case against every model and return one row per model. ``provider_kwargs``:
    per-model provider settings (``base_url``, ``api_key``, ``send_seed``, ``reasoning_effort``) passed to the factory."""
    cases = load_cases(cases_dir)
    rows = []
    for model in models:
        kw = dict((provider_kwargs or {}).get(model, {}))  # base_url / api_key here override the shared ones
        url, key = kw.pop("base_url", base_url), kw.pop("api_key", api_key)
        gateway = Gateway(provider_factory(url, model, key, **kw), "live", None, {})
        valid, unavailable = 0, 0
        scores: dict[str, float] = {}
        latencies: list[float] = []
        for case in cases:
            start = time.perf_counter()
            answered = True
            try:
                score = _run_case(gateway, case)
                valid += 1
            except LLMOutputInvalid:
                score = 0.0
            except LLMUnavailable:
                score, answered, unavailable = 0.0, False, unavailable + 1
            if answered:
                latencies.append((time.perf_counter() - start) * 1000)
            scores[case["name"]] = score
        n = len(cases)
        rows.append(
            BenchRow(
                model=model,
                cases=n,
                valid_json_rate=valid / n if n else 0.0,
                field_accuracy=sum(scores.values()) / n if n else 0.0,
                p50_latency_ms=statistics.median(latencies) if latencies else 0.0,
                unavailable=unavailable,
                scores=scores,
            )
        )
    return rows

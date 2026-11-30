"""Computed confidence and per-tier thresholds (ruling R40, Phase 2 Task 3).

Every confidence the engine acts on is computed here from named signals, never taken
from the model alone and never hard-coded:

- ``deterministic(rule)``: a rule fired in code (a suspicious-instruction signal, two
  candidate dates, a gate block...). Its value is 1.0 because it is the rule's verdict,
  and the rule is named in its signals.
- ``score_extraction``: the extractor's own confidence (already halved by
  ``verify_quotes`` on a failed date quote) times whether every submittal id appears
  verbatim in the body, times a recency factor (F4 stale aging).
- ``score_action``: the planner's own confidence times the fraction of its evidence refs
  that resolve to real objects.

A score derived from a model is capped at ``LLM_CAP``. ``below_threshold`` compares a score
with the minimum for the action's reversibility tier (``THRESHOLDS``).

Everything here is a pure function: no model, ledger or clock is consulted.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from buzzers_blaster.runtime.claims import EvidenceResolver
from buzzers_blaster.runtime.decisions import Action
from buzzers_blaster.specialists.extract import ReplyFacts, normalize_text

__all__ = [
    "LLM_CAP",
    "THRESHOLDS",
    "ConfidenceScore",
    "below_threshold",
    "deterministic",
    "score_action",
    "score_extraction",
]

THRESHOLDS: dict[int, float] = {0: 0.0, 1: 0.6, 2: 0.75}
LLM_CAP = 0.95
IDS_NOT_VERBATIM = 0.8
FRESH_FOR = timedelta(days=7)
DECAY_PER_DAY = 0.05
RECENCY_FLOOR = 0.5


class ConfidenceScore(BaseModel):
    value: float = Field(ge=0, le=1)
    basis: Literal["deterministic", "extraction", "planner"]
    signals: dict[str, float]


def deterministic(rule: str) -> ConfidenceScore:
    """A rule's verdict in code: certain that the rule fired."""
    return ConfidenceScore(value=1.0, basis="deterministic", signals={f"rule:{rule}": 1.0})


def _recency(sent_at: datetime, now: datetime) -> float:
    age = now - sent_at
    if age <= FRESH_FOR:
        return 1.0
    age_days = age / timedelta(days=1)
    return max(RECENCY_FLOOR, 1.0 - DECAY_PER_DAY * (age_days - FRESH_FOR.days))


def score_extraction(
    facts: ReplyFacts, body: str, sent_at: datetime, now: datetime
) -> ConfidenceScore:
    text = normalize_text(body).casefold()
    verbatim = all(normalize_text(sid).casefold() in text for sid in facts.submittal_ids)
    signals = {
        "model": facts.confidence,
        "ids_verbatim": 1.0 if verbatim else IDS_NOT_VERBATIM,
        "recency": _recency(sent_at, now),
    }
    value = min(LLM_CAP, math.prod(signals.values()))
    return ConfidenceScore(value=round(value, 6), basis="extraction", signals=signals)


def score_action(action: Action, resolver: EvidenceResolver) -> ConfidenceScore:
    total = len(action.evidence)
    resolved = sum(1 for e in action.evidence if resolver.resolves(e))
    signals = {
        "model": action.confidence,
        "evidence": resolved / total if total else 0.0,
    }
    value = min(LLM_CAP, signals["model"] * signals["evidence"])
    return ConfidenceScore(value=round(value, 6), basis="planner", signals=signals)


def below_threshold(
    score: ConfidenceScore, tier: int, thresholds: dict[int, float] = THRESHOLDS
) -> bool:
    """True if the score is under the minimum for ``tier`` (unknown tiers use the highest)."""
    minimum = thresholds.get(int(tier), max(thresholds.values()))
    return score.value < minimum

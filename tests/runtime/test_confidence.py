from datetime import datetime, timedelta
from pathlib import Path

import pytest

from buzzers_blaster.harness.clock import VirtualClock
from buzzers_blaster.runtime.claims import EvidenceResolver
from buzzers_blaster.runtime.confidence import (
    LLM_CAP,
    THRESHOLDS,
    below_threshold,
    deterministic,
    score_action,
    score_extraction,
)
from buzzers_blaster.runtime.decisions import Action, EvidenceRef
from buzzers_blaster.runtime.ledger import Ledger
from buzzers_blaster.specialists.extract import ReplyFacts
from buzzers_blaster.world.seed import load_seed
from buzzers_blaster.world.service import WorldService
from buzzers_blaster.world.store import WorldStore

SEED = Path(__file__).resolve().parents[2] / "data" / "alpha" / "base.json"
T0 = datetime(2027, 1, 11, 9, 0)
BODY = "We will resubmit S-262300-01 and S-262413-01 on 2027-01-15."


def facts(ids=("S-262300-01", "S-262413-01"), confidence=0.9):
    return ReplyFacts(
        message_id="M-0001",
        submittal_ids=list(ids),
        intent="will_resubmit",
        promised_date="2027-01-15",
        quotes=[{"field": "promised_date", "text": "S-262413-01 on 2027-01-15"}],
        suspicious_instruction=False,
        confidence=confidence,
    )


@pytest.fixture
def resolver(tmp_path):
    clock = VirtualClock(T0)
    store = WorldStore(tmp_path / "world.db")
    load_seed(store, SEED, T0)
    world = WorldService(store, clock)
    return EvidenceResolver(world, Ledger(tmp_path / "ledger.db"), "J-0001", set())


def send(confidence, evidence):
    return Action(
        type="send_email",
        step_id="chase-1",
        target={"party_id": "V-VOLTA"},
        args={"subject": "s", "body": "b", "about": ["S-262300-01"]},
        evidence=evidence,
        confidence=confidence,
        rationale="r",
    )


def test_score_extraction_ids_not_in_body():
    ok = score_extraction(facts(), BODY, T0, T0)
    assert ok.signals == {"model": 0.9, "ids_verbatim": 1.0, "recency": 1.0}
    assert ok.value == pytest.approx(0.9) and ok.basis == "extraction"
    missing = score_extraction(facts(ids=("S-262300-01", "S-263213-01")), BODY, T0, T0)
    assert missing.signals["ids_verbatim"] == 0.8
    assert missing.value == pytest.approx(0.72)


def test_ids_verbatim_ignores_whitespace_runs():
    body = "We will resubmit S-262300-01\r\n and   S-262413-01 soon."
    assert score_extraction(facts(), body, T0, T0).signals["ids_verbatim"] == 1.0


def test_stale_message_decays_confidence():
    fresh = score_extraction(facts(), BODY, T0, T0 + timedelta(days=7))
    assert fresh.signals["recency"] == 1.0
    ten = score_extraction(facts(), BODY, T0, T0 + timedelta(days=10))
    assert ten.signals["recency"] == pytest.approx(0.85)
    stale = score_extraction(facts(), BODY, T0, T0 + timedelta(days=17))
    assert stale.signals["recency"] == pytest.approx(0.5)
    assert stale.value == pytest.approx(0.45)
    floor = score_extraction(facts(), BODY, T0, T0 + timedelta(days=60))
    assert floor.signals["recency"] == 0.5


def test_score_never_exceeds_llm_cap(resolver):
    assert score_extraction(facts(confidence=1.0), BODY, T0, T0).value == LLM_CAP
    act = send(1.0, [EvidenceRef(kind="record", id="S-262300-01")])
    assert score_action(act, resolver).value == LLM_CAP


def test_unresolved_evidence_lowers_confidence(resolver):
    real = EvidenceRef(kind="record", id="S-262300-01")
    fake = EvidenceRef(kind="message", id="M-9999")
    full = score_action(send(0.9, [real]), resolver)
    half = score_action(send(0.9, [real, fake]), resolver)
    none = score_action(send(0.9, []), resolver)
    assert full.signals == {"model": 0.9, "evidence": 1.0} and full.basis == "planner"
    assert half.signals["evidence"] == 0.5 and half.value == pytest.approx(0.45)
    assert none.value == 0.0
    assert half.value < full.value


def test_deterministic_names_the_rule():
    score = deterministic("ambiguous_dates")
    assert score.value == 1.0 and score.basis == "deterministic"
    assert score.signals == {"rule:ambiguous_dates": 1.0}


def test_per_tier_thresholds():
    assert THRESHOLDS == {0: 0.0, 1: 0.6, 2: 0.75}
    score = deterministic("x").model_copy(update={"value": 0.7})
    assert not below_threshold(score, 1)
    assert below_threshold(score, 2)
    assert not below_threshold(score.model_copy(update={"value": 0.0}), 0)
    assert below_threshold(score, 2, thresholds={1: 0.6, 2: 0.75})

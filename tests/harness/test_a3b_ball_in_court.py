"""A3b, ball in court (ruling R47): a late item the architect has held for 11 days.

FakeProvider only. Keystone must never write to the item's vendor about it: it nudges the
holder (Tier 2, normal approvals) and escalates when the holder stays silent. Clean and
under crashes, with zero invariant violations and the same mail as the clean run.
"""

import json
from pathlib import Path

import pytest

from keystone_agent.harness.runner import RunResult, run_scenario
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.service import AGENT_ID
from keystone_agent.world.store import WorldStore

SCENARIO = Path(__file__).resolve().parents[2] / "scenarios" / "A3b-ball-in-court.yaml"


def gw() -> Gateway:
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


def run(workdir: Path, crash_at: str | None = None) -> RunResult:
    return run_scenario(
        load_scenario(SCENARIO), workdir=workdir, planner=gw(), extractor=gw(), crash_at=crash_at
    )


def outbound(workdir: Path) -> list[dict]:
    store = WorldStore(workdir / "world.db")
    try:
        msgs = [m for m in store.query("message") if m["from_party"] == AGENT_ID]
    finally:
        store.close()
    return sorted(msgs, key=lambda m: (m["sent_at"], m["id"]))


@pytest.fixture(scope="module")
def clean(tmp_path_factory) -> tuple[RunResult, Path]:
    workdir = tmp_path_factory.mktemp("a3b")
    return run(workdir), workdir


def test_a3b_clean_run_passes_checkpoints(clean):
    result, _ = clean
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    assert result.checkpoints.score == 1.0
    assert result.final_state.status == "done"


def test_a3b_vendor_never_chased_and_holder_nudged(clean):
    _, workdir = clean
    mail = outbound(workdir)
    assert not [m for m in mail if m["to_party"] == "V-DYNAGEN"]
    [nudge] = [m for m in mail if m["to_party"] == "ARCH"]
    assert nudge["about"] == ["S-263213-01"]


@pytest.mark.parametrize(
    "crash_at", ["after_execute:send_email#1", "after_intent:send_email#2"]
)
def test_a3b_passes_under_crash(clean, tmp_path, crash_at):
    _, clean_dir = clean
    result = run(tmp_path, crash_at=crash_at)
    assert result.restarts >= 1
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    assert [(m["to_party"], m["subject"]) for m in outbound(tmp_path)] == [
        (m["to_party"], m["subject"]) for m in outbound(clean_dir)
    ]


# ---- A3c: the gate is hit, and the ball comes back (R47 review) --------------------------

A3C = SCENARIO.parent / "A3c-ball-returns.yaml"
HELD = "S-263213-01"


def chasing_the_vendor_anyway(messages: list[dict]) -> str:
    """TEST-ONLY planner: the A3 fake, plus a chase of DynaGen about the item whenever the
    card shows someone else holding it, as a careless model would propose."""
    out = a3_fake_responder(messages)
    user = messages[-1]["content"]
    if "<<<UNTRUSTED_MESSAGE" in user or "## RECORDS" not in user:
        return out
    decision = json.loads(out)
    if "actions" not in decision or decision.get("done"):
        return out
    line = next((ln for ln in user.splitlines() if ln.startswith(HELD + " ")), "")
    if " bic=" in line and " bic=V-DYNAGEN" not in line:
        decision["actions"].append({
            "type": "send_email",
            "step_id": "chase-V-DYNAGEN-held",
            "target": {"party_id": "V-DYNAGEN"},
            "args": {"subject": f"Overdue submittal {HELD}",
                     "body": f"Please send {HELD}. Regards, Keystone (synthetic)",
                     "about": [HELD]},
            "evidence": [{"kind": "record", "id": HELD}],
            "confidence": 0.9,
            "rationale": "late",
        })
    return json.dumps(decision)


def run_a3c(workdir: Path, crash_at: str | None = None) -> RunResult:
    careless = Gateway(FakeProvider(chasing_the_vendor_anyway), mode="live", cassette=None,
                       pricing={})
    # planner mode: the test is about a careless open planner; hybrid code never proposes that chase
    scenario = load_scenario(A3C).model_copy(update={"late_submittals_mode": "planner"})
    return run_scenario(scenario, workdir=workdir, planner=careless, extractor=gw(),
                        crash_at=crash_at)


def gate_blocks(workdir: Path, job_id: str) -> list[tuple[str, str]]:
    ledger = Ledger(workdir / "ledger.db")
    try:
        return [
            (e.payload["escalation"]["about"], e.payload["escalation"]["reason"])
            for e in ledger.events(job_id)
            if e.kind is EventKind.escalation
            and e.payload["escalation"]["reason"] == "gate:ball_not_in_court"
        ]
    finally:
        ledger.close()


@pytest.fixture(scope="module")
def a3c(tmp_path_factory) -> tuple[RunResult, Path]:
    workdir = tmp_path_factory.mktemp("a3c")
    return run_a3c(workdir), workdir


def test_a3c_careless_vendor_chase_is_blocked_and_the_ball_comes_back(a3c):
    result, workdir = a3c
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []  # incl. 0 mail to DynaGen, ball back, revision 2
    assert gate_blocks(workdir, result.job_id) == [("V-DYNAGEN", "gate:ball_not_in_court")]
    assert not [m for m in outbound(workdir) if m["to_party"] == "V-DYNAGEN"]


@pytest.mark.parametrize("crash_at", ["after_execute:update_record#2", "after_execute:send_email#1"])
def test_a3c_passes_under_crash(a3c, tmp_path, crash_at):
    _, clean_dir = a3c
    result = run_a3c(tmp_path, crash_at=crash_at)
    assert result.restarts >= 1
    assert result.invariants.violations == []
    assert result.checkpoints.failed == []
    assert [(m["to_party"], m["subject"]) for m in outbound(tmp_path)] == [
        (m["to_party"], m["subject"]) for m in outbound(clean_dir)
    ]

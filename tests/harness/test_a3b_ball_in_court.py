"""A3b, ball in court (ruling R47): a late item the architect has held for 11 days.

FakeProvider only. Keystone must never write to the item's vendor about it: it nudges the
holder (Tier 2, normal approvals) and escalates when the holder stays silent. Clean and
under crashes, with zero invariant violations and the same mail as the clean run.
"""

from pathlib import Path

import pytest

from keystone.harness.runner import RunResult, run_scenario
from keystone.harness.scenario import load_scenario
from keystone.llm.gateway import FakeProvider, Gateway
from keystone.testing.fake_policy import a3_fake_responder
from keystone.world.service import AGENT_ID
from keystone.world.store import WorldStore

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

"""R68 constraint 1: the submittal path is byte-identical.

The sha256 of the A3 first-wake plan and decide messages (system prompt plus state card), as
computed on bf0c11c, before any generality code existed. If one changes, the A3 demo
cassette no longer replays.
"""

import hashlib
import json
from pathlib import Path

from keystone_agent.harness.scenario import load_scenario
from keystone_agent.harness.simulation import Simulation
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.testing.fake_policy import a3_fake_responder

A3 = Path(__file__).resolve().parents[2] / "scenarios" / "A3-late-submittals.yaml"
PLAN_SHA256 = "d3466f4e27ea3cd448153eea68ef6a763e162d930f4901c3f483f81de7758ffd"
DECIDE_SHA256 = "78ec8f6c4b780683e26792ab795c84c7879b071f008f64ad506eaa2c089b7168"


def _first_wake_calls(tmp_path: Path) -> list[list[dict]]:
    calls: list[list[dict]] = []

    def responder(messages: list[dict]) -> str:
        calls.append(messages)
        return a3_fake_responder(messages)

    gw = Gateway(FakeProvider(responder), mode="live", cassette=None, pricing={})
    sim = Simulation(load_scenario(A3), tmp_path, gw, gw)
    try:
        sim.start_job()
    finally:
        sim.close()
    return calls


def _sha(messages: list[dict]) -> str:
    return hashlib.sha256(json.dumps(messages, sort_keys=True).encode("utf-8")).hexdigest()


def test_a3_first_wake_messages_are_byte_identical(tmp_path):
    calls = _first_wake_calls(tmp_path)
    plan = next(m for m in calls if "Write a short plan" in m[0]["content"])
    decide = next(m for m in calls if m is not plan and "<<<UNTRUSTED_MESSAGE" not in m[-1]["content"])
    assert (_sha(plan), _sha(decide)) == (PLAN_SHA256, DECIDE_SHA256)

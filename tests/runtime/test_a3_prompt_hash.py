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


EXTRACT_MESSAGES_SHA256 = "771c5662e009730b48ea986d35b26f92d05444b7e5396f49673b77f1f020d199"
EXTRACTOR_PROMPT_SHA256 = "cf9865f1d6f6fd90e4b5d50922360f0db56a5f3a42d52c3deaf914a04eee7331"


def test_a3_extractor_messages_are_byte_identical():
    """R69: the FAT read is a separate call, so the submittal extractor's prompt and payload
    stay as they were on ed117d3 (the A3 demo cassette is keyed on them)."""
    from datetime import datetime

    from keystone_agent.specialists.extract import EXTRACTOR_PROMPT, build_extract_messages
    from keystone_agent.world.models import Message

    msg = Message(
        id="M-1", channel="email", thread_id="T-1", from_party="V-VOLTA", to_party="KEYSTONE",
        sent_at=datetime(2027, 1, 12, 9, 0), subject="Re: S-262300-01",
        body="Hi, S-262300-01 will be resubmitted on 2027-01-20. FAT failed too.",
    )
    messages = build_extract_messages(msg, ["S-262300-01", "S-262413-01"])
    assert _sha(messages) == EXTRACT_MESSAGES_SHA256
    assert hashlib.sha256(EXTRACTOR_PROMPT.encode("utf-8")).hexdigest() == EXTRACTOR_PROMPT_SHA256

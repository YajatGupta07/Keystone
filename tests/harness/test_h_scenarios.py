"""R69 O2/O4: the FAT cascade, clean and under crashes. FakeProvider only, no network."""

from pathlib import Path

import pytest

from keystone_agent.harness.runner import RunResult, run_scenario
from keystone_agent.harness.scenario import Scenario, load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.service import AGENT_ID
from keystone_agent.world.store import WorldStore

SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"
CRASHES = [
    "after_execute:send_email#1",
    "after_intent:update_record#1",
    "after_execute:update_record#1",
    "after_execute:update_record#2",
    "after_intent:update_record#3",
    "after_execute:update_schedule#1",
    "after_intent:post_team_update#1",
    "after_execute:post_team_update#1",
    "after_intent:schedule_meeting#1",
    "after_execute:schedule_meeting#1",
]


def run(workdir: Path, crash_at: str | None = None, sc: Scenario | None = None) -> RunResult:
    gw = Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})
    sc = sc or load_scenario(SCENARIOS / "H1-fat-cascade.yaml")
    return run_scenario(sc, workdir=workdir, planner=gw, extractor=gw, crash_at=crash_at)


def events(workdir: Path):
    ledger = Ledger(workdir / "ledger.db")
    try:
        return ledger.events()
    finally:
        ledger.close()


def calls(workdir: Path) -> list[tuple]:
    """The cascade's calls without ledger positions, which a crash legitimately shifts."""
    return [
        (e.payload["name"], e.payload["rule"], e.payload["output_sha256"], e.payload["verdict"])
        for e in events(workdir)
        if e.kind is EventKind.specialist_call and "cascade_id" in e.payload
    ]


def outbound(workdir: Path) -> list[tuple]:
    store = WorldStore(workdir / "world.db")
    try:
        msgs = [m for m in store.query("message") if m["from_party"] == AGENT_ID]
    finally:
        store.close()
    return sorted((m["to_party"], m["subject"], m["sent_at"]) for m in msgs)


def test_clean_run_reaches_every_checkpoint(tmp_path):
    result = run(tmp_path)
    assert result.checkpoints.failed == [] and result.checkpoints.score == 1.0
    assert result.invariants.violations == []


def test_the_cascade_is_two_chains_in_registry_order_with_parents(tmp_path):
    run(tmp_path)
    evs = events(tmp_path)
    seen = [e for e in evs if e.kind is EventKind.specialist_call and "cascade_id" in e.payload]
    first = [c for c in seen if c.payload["cascade_id"] == seen[0].payload["cascade_id"]]
    assert [c.payload["name"] for c in first] == [
        "fat_apply", "slip_impact", "ship_release_check", "retest_meeting", "schedule_apply",
        "delivery_reconfirm", "pm_alert",
    ]
    assert all(c.payload["verdict"] == "ok" for c in first)
    by_seq = {e.seq: e for e in evs}
    obs = by_seq[first[0].parent_seq]
    assert obs.kind is EventKind.observation and obs.payload["fat"]["result"] == "failed"
    assert by_seq[first[1].parent_seq] is first[0]  # slip_impact was caused by fat_apply
    assert by_seq[first[3].parent_seq] is first[0]  # the re-test meeting by fat_apply (fat_date)
    assert by_seq[first[4].parent_seq] is first[1]  # the schedule write by slip_impact
    assert by_seq[first[5].parent_seq] is first[2]  # delivery by the shipping check
    second = [c for c in seen if c not in first]
    assert [c.payload["name"] for c in second] == ["fat_apply", "ship_release_check", "delivery_reconfirm"]


def test_the_alert_cites_the_message_the_computation_and_the_policy(tmp_path):
    run(tmp_path)
    esc = next(
        e.payload["escalation"] for e in events(tmp_path)
        if e.kind is EventKind.escalation and e.payload["escalation"]["reason"].startswith("fat_slip")
    )
    assert [(r["kind"]) for r in esc["evidence"]] == ["message", "computation", "record"]
    assert esc["evidence"][2]["id"] == "POL-SHIP-1"
    assert "12 days" in esc["question"] and "POL-SHIP-1" in esc["question"]


@pytest.mark.parametrize("crash", CRASHES)
def test_a_crash_changes_neither_the_mail_nor_the_cascade(crash, tmp_path):
    clean = run(tmp_path / "clean")
    crashed = run(tmp_path / "crash", crash_at=crash)
    assert crashed.checkpoints.failed == [] and crashed.invariants.violations == []
    assert crashed.restarts == 1
    assert outbound(tmp_path / "crash") == outbound(tmp_path / "clean")
    assert calls(tmp_path / "crash") == calls(tmp_path / "clean")  # same derived sequence
    assert clean.checkpoints.score == 1.0


def test_two_clean_runs_derive_the_same_calls(tmp_path):
    run(tmp_path / "a")
    run(tmp_path / "b")
    assert calls(tmp_path / "a") == calls(tmp_path / "b") and len(calls(tmp_path / "a")) == 10


def explainer(workdir: Path):
    from datetime import datetime

    from keystone_agent.harness.clock import VirtualClock
    from keystone_agent.runtime.explain import Explainer
    from keystone_agent.runtime.state import fold
    from keystone_agent.world.service import WorldService

    store = WorldStore(workdir / "world.db")
    ledger = Ledger(workdir / "ledger.db")
    world = WorldService(store, VirtualClock(datetime(2027, 2, 1)))
    return Explainer(ledger, world, lambda j: fold(ledger.events(j)), lambda j: set()), ledger, store


def test_explain_draws_the_cascade_as_a_tree(tmp_path):
    run(tmp_path)
    ex, ledger, store = explainer(tmp_path)
    try:
        trigger = next(
            e for e in ledger.events()
            if e.kind is EventKind.observation and (e.payload.get("fat") or {}).get("result") == "failed"
        )
        out = ex.explain(f"CAS-{trigger.seq}")
        assert out.resolved_as == "cascade"
        depth = {n.name: n.depth for n in out.cascade}
        assert depth == {
            "observation": 0, "fat_apply": 1, "slip_impact": 2, "ship_release_check": 2,
            "retest_meeting": 2, "ship_release": 2, "schedule_apply": 3, "delivery_reconfirm": 3,
            "pm_alert": 3, "fat_slip": 4,
        }
        assert out.cascade[0].seq == trigger.seq and out.cascade[0].parent_seq is None
        by_seq = {n.seq: n for n in out.cascade}
        assert all(n.parent_seq in by_seq for n in out.cascade[1:])  # a connected tree
        assert next(n for n in out.cascade if n.name == "ship_release").detail.startswith("requires")
        with pytest.raises(ValueError):
            ex.explain("CAS-999999")
    finally:
        ledger.close()
        store.close()


def test_a_tool_outage_during_the_fat_apply_is_retried_not_lost(tmp_path):
    """Audit: one records_update outage in fat_apply must not mark the cascade done."""
    import yaml

    root = SCENARIOS.parent
    raw = yaml.safe_load((SCENARIOS / "H1-fat-cascade.yaml").read_text(encoding="utf-8"))
    raw["events"].insert(
        0,
        {"at": "day+3 09:59", "kind": "fault",
         "data": {"tool": "records_update", "until": "day+3 10:30", "count": 1}},
    )
    raw["seed_file"] = str(root / raw["seed_file"])
    raw["seed_overlay"] = str(root / raw["seed_overlay"])
    path = tmp_path / "s.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    result = run(tmp_path / "w", sc=load_scenario(path))
    assert any(e.kind is EventKind.effect_failed for e in events(tmp_path / "w"))
    assert result.checkpoints.failed == []

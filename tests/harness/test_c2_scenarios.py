"""R72c C5: the procurement conductor, clean and under a crash. FakeProvider only, no network."""

import json
from pathlib import Path

import pytest

from keystone_agent.harness.clock import VirtualClock
from keystone_agent.harness.runner import RunResult, run_scenario
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.explain import Explainer
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.runtime.state import fold
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.service import AGENT_ID, WorldService
from keystone_agent.world.store import WorldStore

SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"
# (scenario, a crash point that fires, extractor calls = vendor replies read)
CASES = [
    ("C2-procure-switchgear", "after_execute:issue_po#1", 1),
    ("C2-procure-disagreement", "after_execute:issue_po#1", 1),
    ("C2-over-budget", "after_intent:send_email#1", 0),  # that point never fires,
]


def gw() -> Gateway:
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


def run(name: str, workdir: Path, crash_at: str | None = None) -> RunResult:
    return run_scenario(load_scenario(SCENARIOS / f"{name}.yaml"), workdir=workdir,
                        planner=gw(), extractor=gw(), crash_at=crash_at)


def mail(workdir: Path) -> list[tuple]:
    store = WorldStore(workdir / "world.db")
    try:
        return sorted((m["to_party"], m["subject"], m["sent_at"]) for m in store.query("message")
                      if m["from_party"] == AGENT_ID)
    finally:
        store.close()


@pytest.mark.parametrize(("name", "crash", "reads"), CASES)
def test_clean_and_crash(name, crash, reads, tmp_path):
    clean = run(name, tmp_path / "clean")
    assert clean.checkpoints.failed == [] and clean.checkpoints.score == 1.0
    assert clean.invariants.violations == []
    # no planner call at all; the extractor only reads the vendor's reply
    assert [c["role"] for c in clean.llm_calls] == ["extractor"] * reads
    crashed = run(name, tmp_path / "crash", crash_at=crash)
    assert crashed.invariants.violations == [] and crashed.checkpoints.failed == []
    assert crashed.restarts == 1  # over-budget sends nothing: its scripted crash_point fires
    assert mail(tmp_path / "crash") == mail(tmp_path / "clean")


def test_happy_path_event_tree_and_report(tmp_path):
    result = run("C2-procure-switchgear", tmp_path)
    ledger = Ledger(tmp_path / "ledger.db")
    try:
        events = ledger.events(result.job_id)
        calls = [e.payload["name"] for e in events
                 if e.kind is EventKind.specialist_call and "cascade_id" in e.payload]
        assert calls == ["find_vendors", "compare_bids", "spec_check", "spec_check", "spec_check",
                         "reconcile", "place_order", "watch_delivery"]
        plan = next(e for e in events if e.kind is EventKind.plan_proposed)
        parents = {e.seq: e.parent_seq for e in events
                   if e.kind is EventKind.specialist_call and "cascade_id" in e.payload}
        assert all(p in parents or p == plan.seq for p in parents.values())
        store = WorldStore(tmp_path / "world.db")
        try:
            explainer = Explainer(ledger, WorldService(store, VirtualClock(plan.sim_time)),
                                  lambda j: fold(ledger.events(j)), lambda j: set())
            tree = explainer.explain(f"CAS-{plan.seq}")
        finally:
            store.close()
        assert [n.name for n in tree.cascade if n.kind == "specialist_call"] == calls
    finally:
        ledger.close()
    lines = result.final_state.report.lines
    assert lines and all(line.evidence for line in lines)
    text = " ".join(line.text for line in lines)
    assert "DOC-Q-VOLTA" in text and "PO-2607" in text and "approved by the auto-approver (simulation)" in text and "a human" not in text
    assert any(e.kind == "human" for line in lines for e in line.evidence)


def test_disagreement_never_orders_the_noncompliant_bid(tmp_path):
    run("C2-procure-disagreement", tmp_path)
    assert [m[0] for m in mail(tmp_path)] == ["V-ARCLINE"]


def test_unresolvable_package_escalates_without_a_model_call(tmp_path):
    sc = load_scenario(SCENARIOS / "C2-procure-switchgear.yaml")
    sc = sc.model_copy(update={"job": "Order the chiller package", "checkpoints": []})
    result = run_scenario(sc, workdir=tmp_path, planner=gw(), extractor=gw())
    assert result.llm_calls == [] and result.final_state.refused
    assert [e.reason for e in result.final_state.escalations] == ["procure_ambiguous"]
    assert mail(tmp_path) == []


def test_order_and_quotes_go_through_the_executors(tmp_path):
    result = run("C2-procure-rfq", tmp_path)  # the quotes arrive as vendor replies
    assert result.invariants.violations == []
    seed_file = load_scenario(SCENARIOS / "C2-procure-rfq.yaml").seed_file
    seed = {p["id"] for p in json.loads((SCENARIOS.parent / seed_file).read_text())["po"]}
    store, ledger = WorldStore(tmp_path / "world.db"), Ledger(tmp_path / "ledger.db")
    try:
        intents = [r for j in {e.job_id for e in ledger.events()} for r in fold(ledger.events(j)).intents.values()]
        new = [p for p in store.query("po") if p["id"] not in seed]
        po_intents = [r for r in intents if r.action.type == "issue_po"]
        assert len(new) == 1 and len(po_intents) == 1
        assert new[0]["idempotency_key"] == po_intents[0].key
        filed = [r for r in intents if r.action.type == "file_document"]
        assert filed and all(r.action.step_id.startswith("docs-quote-") for r in filed)
        for r in filed:
            doc = store.get("doc", r.action.args["doc_id"])
            msg = store.get("message", r.action.target["message_id"])
            assert doc["text"] == msg["body"] and doc["idempotency_key"] == r.key
    finally:
        store.close()
        ledger.close()


def test_a_settled_order_without_its_po_escalates_once(tmp_path, monkeypatch):
    real = WorldStore.query
    monkeypatch.setattr(
        WorldStore, "query", lambda self, e, **f: [] if e == "po" and f else real(self, e, **f)
    )
    result = run("C2-procure-switchgear", tmp_path)
    ledger = Ledger(tmp_path / "ledger.db")
    try:
        raised = [e.payload["escalation"]["reason"] for e in ledger.events() if e.kind is EventKind.escalation]
        assert raised.count("po_missing:PKG-SWGR-480") == 1
    finally:
        ledger.close()
    assert result is not None


def _die_once_recording(monkeypatch, kind: str) -> list:
    """The process dies after the ``kind`` data event landed, before ``effect_recorded``."""
    from keystone_agent.harness.faults import SimulatedCrash
    from keystone_agent.world.service import WorldService as WS

    real, fired = WS._record_effect, []

    def die(self, key, k, result):
        if k == kind and not fired:
            fired.append(key)
            raise SimulatedCrash("before_effect_recorded")
        return real(self, key, k, result)

    monkeypatch.setattr(WS, "_record_effect", die)
    return fired


def _escalation_reasons(workdir: Path) -> list[str]:
    ledger = Ledger(workdir / "ledger.db")
    try:
        return [e.payload["escalation"]["reason"] for e in ledger.events()
                if e.kind is EventKind.escalation]
    finally:
        ledger.close()


def test_a_crash_between_the_po_and_its_effect_record_still_tracks_the_ack(tmp_path, monkeypatch):
    """Review fix 3: reconcile confirmed the torn PO but no effect record existed, so ``_order``
    escalated a false ``po_missing`` and never created the po_ack item."""
    fired = _die_once_recording(monkeypatch, "po_issue")
    result = run("C2-procure-switchgear", tmp_path)
    assert fired and result.restarts == 1
    assert not [r for r in _escalation_reasons(tmp_path) if r.startswith("po_missing")]
    store = WorldStore(tmp_path / "world.db")
    try:
        (po,) = [p for p in store.query("po") if p.get("idempotency_key")]  # the seed's have none
        assert store.get("item", f"IT-{po['id']}")["kind"] == "po_ack"
    finally:
        store.close()
    # checkpoints are not asserted: the torn PO's vendor never saw the mail (the sim's
    # outbound callback fires after effect_recorded), so the ack is chased, as with mail_send
    assert result.invariants.violations == []


def test_a_crash_between_a_quote_doc_and_its_effect_record_still_answers_the_item(
    tmp_path, monkeypatch
):
    fired = _die_once_recording(monkeypatch, "doc_file")
    result = run("C2-procure-rfq", tmp_path)
    assert fired and result.restarts == 1
    store = WorldStore(tmp_path / "world.db")
    try:
        quote_items = [i for i in store.query("item") if i["kind"] == "quote"]
        assert quote_items and all(i["status"] == "confirmed" for i in quote_items)
    finally:
        store.close()
    assert result.invariants.violations == [] and result.checkpoints.failed == []

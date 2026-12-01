from datetime import datetime
from pathlib import Path

import pytest

from keystone_agent.harness.clock import VirtualClock
from keystone_agent.runtime.claims import (
    EvidenceResolver,
    check_report,
    flatten_record,
    grounding_tokens,
)
from keystone_agent.runtime.decisions import EvidenceRef, Report, ReportLine
from keystone_agent.runtime.ledger import Ledger
from keystone_agent.world.seed import load_seed
from keystone_agent.world.service import WorldService
from keystone_agent.world.store import WorldStore

SEED = Path(__file__).resolve().parents[2] / "data" / "alpha" / "base.json"
T0 = datetime(2027, 1, 4, 9, 0)


@pytest.fixture
def ctx(tmp_path):
    store = WorldStore(tmp_path / "world.db")
    load_seed(store, SEED, T0)
    world = WorldService(store, VirtualClock(T0))
    ledger = Ledger(tmp_path / "ledger.db")
    world.records_update("submittal", "S-262300-01", {"promised_date": "2027-01-15"}, "k-test", [])
    resolver = EvidenceResolver(world, ledger, "J1", {"cpm-risk:S-262300-01"})
    ids = {r["id"] for e in ("submittal", "party", "equipment") for r in world.records_query(e)}
    ids |= {a.id for a in world.schedule_get()}
    return resolver, ids


def rec(id_, quote=None):
    return EvidenceRef(kind="record", id=id_, quote=quote)


def line(text, *refs, confidence=0.9):
    return ReportLine(text=text, evidence=list(refs), confidence=confidence)


def run(ctx, *lines):
    resolver, ids = ctx
    return check_report(Report(lines=list(lines)), resolver, [], ids)


def test_claim_check_drops_line_with_ungrounded_date(ctx):
    out = run(ctx, line("S-262300-01 resubmits 2027-02-01", rec("S-262300-01")))
    assert out.report.lines == []
    assert [(d.text, d.reason) for d in out.dropped] == [
        ("S-262300-01 resubmits 2027-02-01", "ungrounded:2027-02-01")
    ]


def test_claim_check_drops_line_with_ungrounded_submittal_id(ctx):
    out = run(ctx, line("S-263213-01 is late too", rec("S-262300-01")))
    assert out.report.lines == []
    assert out.dropped[0].reason == "ungrounded:S-263213-01"


def test_claim_check_keeps_grounded_line(ctx):
    out = run(
        ctx,
        line("S-262300-01: status pending", rec("S-262300-01")),
        line("S-262300-01 resubmits 2027-01-15 (V-VOLTA)", rec("S-262300-01")),
    )
    assert len(out.report.lines) == 2 and out.dropped == []


def test_record_quote_must_match_record_value(ctx):
    resolver, _ = ctx
    assert resolver.resolves(rec("S-262300-01", quote="2027-01-15"))
    assert not resolver.resolves(rec("S-262300-01", quote="2027-03-01"))
    assert not resolver.resolves(rec("S-NOPE"))


def test_line_confidence_lowered_when_ref_dropped(ctx):
    out = run(ctx, line("S-262300-01: pending", rec("S-262300-01"), rec("S-NOPE"), confidence=0.95))
    assert [ln.confidence for ln in out.report.lines] == [0.8]
    assert [e.id for e in out.report.lines[0].evidence] == ["S-262300-01"]
    kept = run(ctx, line("S-262300-01: pending", rec("S-262300-01"), confidence=0.95))
    assert kept.report.lines[0].confidence == 0.95


def test_line_with_no_real_evidence_is_dropped(ctx):
    out = run(ctx, line("all good", EvidenceRef(kind="human", id="lee")))
    assert out.report.lines == [] and out.dropped[0].reason == "no_evidence"


def test_computation_ref_grounds_its_submittal_id(ctx):
    ref = EvidenceRef(kind="computation", id="cpm-risk:S-262300-01")
    assert run(ctx, line("S-262300-01 is at risk", ref)).report.lines


def test_grounding_tokens_respect_id_boundaries():
    assert grounding_tokens("A110 and XA1100 on 2027-01-15", {"A110"}) == ["A110", "2027-01-15"]


def test_flatten_record_skips_history():
    data = {"id": "S-1", "promised_date": "2027-01-15", "history": [{"patch": {"x": "OLD"}}]}
    assert flatten_record(data) == "S-1 2027-01-15"
    assert "OLD" in flatten_record(data, include_history=True)


def test_computation_text_includes_its_facts(ctx, tmp_path):
    resolver, _ = ctx
    r = EvidenceResolver(
        resolver.world,
        Ledger(tmp_path / "other.db"),
        "J1",
        {"cpm-risk:S-262300-01"},
        computation_texts={"cpm-risk:S-262300-01": "vendor_date margin -3"},
    )
    ref = EvidenceRef(kind="computation", id="cpm-risk:S-262300-01")
    assert r.text_of(ref) == "cpm-risk:S-262300-01 vendor_date margin -3"


def test_record_quote_in_card_format_resolves(ctx):
    """Regression (first real-model run): gpt-oss quoted the card's RECORDS line, which is
    not a substring of the record's raw values; that zeroed every chase's confidence."""
    resolver, _ = ctx
    line = (
        "S-262300-01 equipment=SWGR-2A vendor=V-VOLTA status=pending due=2026-12-21 "
        "days_late=21 promised_date=2027-01-15"
    )
    assert resolver.resolves(rec("S-262300-01", quote=line))
    assert resolver.resolves(rec("S-262300-01", quote="S-262300-01 vendor=V-VOLTA"))
    assert resolver.resolves(rec("S-262300-01", quote="vendor=V-VOLTA"))  # 2nd live run


def test_record_quote_in_card_format_with_wrong_value_fails(ctx):
    resolver, _ = ctx
    assert not resolver.resolves(rec("S-262300-01", quote="S-262300-01 status=approved"))
    assert not resolver.resolves(rec("S-262300-01", quote="S-262300-01 vendor=V-POLAR"))
    assert not resolver.resolves(
        rec("S-262300-01", quote="S-263213-01 equipment=GEN-2A vendor=V-DYNAGEN")
    )
    assert not resolver.resolves(rec("S-262300-01", quote="S-262300-01 days_late=21"))


def test_card_quote_checks_ball_in_court():
    from keystone_agent.runtime.claims import card_quote_matches

    data = {"id": "S-1", "vendor_id": "V-A", "status": "pending", "ball_in_court": "ARCH"}
    assert card_quote_matches("status=pending bic=ARCH bic_days=11", "S-1", data)
    assert not card_quote_matches("status=pending bic=V-A", "S-1", data)
    legacy = {"id": "S-1", "vendor_id": "V-A", "status": "pending"}  # no field: the vendor
    assert card_quote_matches("bic=V-A", "S-1", legacy)


def test_comms_card_quote_resolves_for_its_own_message(ctx, tmp_path):
    """R63 (live A3b run): gpt-oss cites M-0001 quoting the card's COMMS line."""
    resolver, _ = ctx
    world = resolver.world
    world.mail_send("V-VOLTA", "Chase S-262300-01", "Date?", None, "k-c1", about=["S-262300-01"])
    msg = [m for m in world.mail_search() if m.to_party == "V-VOLTA"][-1]
    sent = msg.sent_at.isoformat()
    ok = [
        f"last_outbound_id={msg.id}",
        f"outbound=1 last_outbound={sent}",
        f"outbound=1 last_outbound={sent} last_outbound_id={msg.id}",
    ]
    for q in ok:
        assert resolver.resolves(EvidenceRef(kind="message", id=msg.id, quote=q)), q
    bad = [
        "last_outbound_id=M-9999",
        "outbound=1 last_outbound=2030-01-01T00:00:00",
        "status=pending",
        "outbound=3",
    ]
    for q in bad:
        assert not resolver.resolves(EvidenceRef(kind="message", id=msg.id, quote=q)), q


def test_comms_quote_with_about_resolves_only_for_the_messages_items(ctx):
    """R66 (live A3b run): the COMMS line also shows about=<ids>."""
    resolver, _ = ctx
    world = resolver.world
    world.mail_send("V-VOLTA", "Chase", "Date?", None, "k-c2", about=["S-262300-01", "S-262413-01"])
    msg = [m for m in world.mail_search() if m.to_party == "V-VOLTA"][-1]
    sent = msg.sent_at.isoformat()
    ok = f"outbound=1 last_outbound={sent} about=S-262300-01,S-262413-01"
    assert resolver.resolves(EvidenceRef(kind="message", id=msg.id, quote=ok))
    bad = f"outbound=1 last_outbound={sent} about=S-263353-01"
    assert not resolver.resolves(EvidenceRef(kind="message", id=msg.id, quote=bad))

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from keystone_agent.harness.clock import VirtualClock
from keystone_agent.runtime.claims import (
    EvidenceResolver,
    check_report,
    flatten_record,
    grounding_tokens,
    record_row_text,
)
from keystone_agent.runtime.decisions import EvidenceRef, Report, ReportLine
from keystone_agent.runtime.ledger import Ledger
from keystone_agent.specialists.cpm import compute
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


# ---- R67: the card's own line shapes must be citable ---------------------------------------


def _deliver(world, mid, frm, body, at, subject="Re: chase"):
    world._store.append(
        "message_delivered",
        {
            "message": {
                "id": mid, "channel": "email", "thread_id": "T-1", "from_party": frm,
                "to_party": "KEYSTONE", "sent_at": at.isoformat(), "subject": subject,
                "body": body, "language": "en",
            }
        },
        at,
    )  # fmt: skip


def _comms_head(world, pid):
    from keystone_agent.runtime.planner import _comms_lines

    ids = [r["id"] for r in world.records_query("submittal")]
    return next(e for e in _comms_lines(world, ids) if e.startswith(pid)).splitlines()[0]


def test_whole_comms_head_line_resolves_for_its_ids(ctx):
    """R67 F1: a silent vendor (last_inbound=never) and a vendor that replied."""
    resolver, _ = ctx
    world = resolver.world
    out = world.mail_send("V-VOLTA", "Chase S-262300-01", "Date?", None, "k-1", about=["S-262300-01"])
    head = _comms_head(world, "V-VOLTA")
    assert "last_inbound=never" in head and "last_inbound_id=none" in head
    assert resolver.resolves(EvidenceRef(kind="message", id=out.message_id, quote=head))
    _deliver(world, "M-9001", "V-VOLTA", "We resubmit 2027-01-15.", T0.replace(hour=11))
    head = _comms_head(world, "V-VOLTA")
    assert "last_inbound_id=M-9001" in head
    for mid in (out.message_id, "M-9001"):
        assert resolver.resolves(EvidenceRef(kind="message", id=mid, quote=head)), mid
    bad = head.replace("last_inbound_id=M-9001", "last_inbound_id=M-9999")
    assert not resolver.resolves(EvidenceRef(kind="message", id=out.message_id, quote=bad))
    wrong_time = head.replace("last_inbound=2027-01-04T11:00:00", "last_inbound=2027-01-04T12:00:00")
    assert wrong_time != head
    assert not resolver.resolves(EvidenceRef(kind="message", id=out.message_id, quote=wrong_time))
    swapped = head.replace("last_inbound_id=M-9001", f"last_inbound_id={out.message_id}")
    assert not resolver.resolves(EvidenceRef(kind="message", id="M-9001", quote=swapped))


def test_risk_line_computation_id_resolves(tmp_path):
    from keystone_agent.runtime.planner import _risk_lines
    from keystone_agent.specialists.cpm import RiskItem

    item = RiskItem(
        submittal_id="S-262300-01", at_risk=True, basis="vendor_date",
        arrival_day=70, late_start_day=60, margin_days=-10,
    )  # fmt: skip
    line = _risk_lines([item])[0]
    cid = line.split(": ", 1)[0]
    assert cid == "cpm-risk:S-262300-01"
    store = WorldStore(tmp_path / "w.db")
    load_seed(store, SEED, T0)
    res = EvidenceResolver(WorldService(store, VirtualClock(T0)), Ledger(tmp_path / "l.db"), "J1", {cid})
    assert res.resolves(EvidenceRef(kind="computation", id=cid, quote=line))
    assert not res.resolves(EvidenceRef(kind="computation", id="S-262300-01"))


def test_parties_line_and_comms_item_row_resolve(ctx):
    """R67 F4."""
    resolver, _ = ctx
    world = resolver.world
    party = next(p for p in world.records_query("party") if p["id"] == "V-VOLTA")
    word = party["org"].split()[0]
    ok = f"V-VOLTA org={word} role={party['role']}"
    assert resolver.resolves(rec("V-VOLTA", ok))
    assert not resolver.resolves(rec("V-VOLTA", f"V-VOLTA org={word} role=architect"))
    assert not resolver.resolves(rec("V-VOLTA", "V-VOLTA org=Nonesuch role=" + party["role"]))
    world.mail_send("V-VOLTA", "Chase S-262300-01", "Date?", None, "k-2", about=["S-262300-01"])
    sent = [m for m in world.mail_search() if m.to_party == "V-VOLTA"][-1].sent_at
    row = f"S-262300-01: outbound=1 last_outbound={sent.isoformat(timespec='seconds')}"
    assert resolver.resolves(rec("S-262300-01", row))
    assert not resolver.resolves(rec("S-262300-01", "outbound=1 last_outbound=2030-01-01T00:00:00"))
    assert not resolver.resolves(rec("S-262413-01", row))


def test_new_facts_header_quote_resolves_only_when_true(ctx):
    """R67 F5."""
    resolver, _ = ctx
    world = resolver.world
    body = "Hello. We resubmit S-262300-01 on 2027-01-15. Thanks."
    _deliver(world, "M-9002", "V-VOLTA", body, T0.replace(hour=12))

    def ok(q):
        return resolver.resolves(EvidenceRef(kind="message", id="M-9002", quote=q))

    hdr = "M-9002 from=V-VOLTA intent=will_resubmit promised_date=2027-01-15 submittals=S-262300-01 confidence=0.90"
    assert ok(hdr)
    assert not ok(hdr.replace("from=V-VOLTA", "from=V-POLAR"))
    assert not ok(hdr.replace("2027-01-15", "2027-01-20"))
    assert not ok(hdr.replace("submittals=S-262300-01", "submittals=S-262413-01"))
    assert not ok(hdr.replace("M-9002", "M-9003"))
    assert not ok("intent=will_resubmit confidence=0.90")
    assert ok("commitment[S-262300-01]: date=2027-01-15 strength=firm")
    assert ok("We resubmit S-262300-01 on 2027-01…")  # truncated verbatim quote


def test_a_meeting_record_resolves_as_evidence(ctx, tmp_path):
    """Review fix 5: ``meeting`` was missing from RECORD_ENTITIES, so ``record:MTG-...`` never
    resolved and a report line citing a meeting was dropped."""
    resolver, ids = ctx
    resolver.world.meeting_create(
        "FAT witness", datetime(2027, 1, 20, 9), datetime(2027, 1, 20, 11), ["P-PM", "V-VOLTA"],
        ["S-262300-01"], "witness", "km1",
    )
    out = check_report(
        Report(lines=[line("MTG-0001 books the witness", rec("MTG-0001"))]), resolver, [], ids
    )
    assert [ln.text for ln in out.report.lines] == ["MTG-0001 books the witness"]


def test_a_record_ref_resolves_an_activity_id(ctx, tmp_path):
    """The model may cite an activity as ``record``; it resolves, and is hashed. A ref that
    matches nothing still fails."""
    from keystone_agent.runtime.claims import cited_content_sha256

    resolver, _ = ctx
    act = resolver.world.schedule_get()[0].id
    assert resolver.resolves(rec(act)) and not resolver.resolves(rec("NOPE"))
    hashes = cited_content_sha256(resolver.world.store, [rec(act), rec("NOPE")])
    assert hashes[f"record:{act}"] is not None and hashes["record:NOPE"] is None


def test_exact_tool_row_quotes_resolve(ctx):
    """R87 T1: a quote copied from the general agent's `entity ID: {json}` tool row resolves."""
    resolver, _ = ctx
    gen = resolver.world.records_get("equipment", "GEN-2A")
    row = record_row_text("equipment", gen)
    assert resolver.resolves(rec("GEN-2A", row))
    sub = resolver.world.records_get("submittal", "S-236426-01")
    cut = record_row_text("submittal", sub)
    cut = cut[: cut.index('"promised_firm"') + len('"promised_firm"')]
    assert resolver.resolves(rec("S-236426-01", cut))
    assert resolver.resolves(rec("S-236426-01", cut + "…"))


def test_changed_or_misattributed_tool_row_does_not_resolve(ctx):
    resolver, _ = ctx
    row = record_row_text("submittal", resolver.world.records_get("submittal", "S-236426-01"))
    assert not resolver.resolves(rec("S-236426-01", row.replace('"V-POLAR"', '"ARCH"', 1)))
    assert not resolver.resolves(rec("S-262300-01", row))


def test_schedule_dates_ground_an_activity_citation(ctx):
    """R87 T6: day n = day0 + n calendar days, so a line with the dates the schedule tool prints is kept."""
    resolver, ids = ctx
    resolver._day0 = T0.date()
    act = resolver.world.schedule_get()[1]
    aid = act.id
    es = compute(resolver.world.schedule_get()).es[act.id]
    d = (T0.date() + timedelta(days=es)).isoformat()
    ok = check_report(Report(lines=[line(f"{aid} starts on day {es} ({d}).",
                                         EvidenceRef(kind="activity", id=aid))]), resolver, [], ids)
    assert len(ok.report.lines) == 1
    bad = check_report(Report(lines=[line(f"{aid} starts on 2031-05-05.",
                                          EvidenceRef(kind="activity", id=aid))]), resolver, [], ids)
    assert bad.report.lines == []


def test_row_quote_ignores_json_spacing_but_not_values(ctx):
    """R87 T7: a quote that drops the space after a comma or colon still resolves."""
    resolver, _ = ctx
    assert resolver.resolves(rec("S-262300-01", 'quipment_id": "SWGR-2A","fab_lead_days":20'))
    assert not resolver.resolves(rec("S-262300-01", 'quipment_id": "SWGR-2A","fab_lead_days":21'))


def test_id_is_not_grounded_by_a_longer_id_in_the_evidence_text(ctx):
    resolver, ids = ctx
    out = check_report(
        Report(lines=[line("S-26230 is late", rec("S-262300-01"))]), resolver, [], ids | {"S-26230"}
    )
    assert out.report.lines == [] and out.dropped[0].reason == "ungrounded:S-26230"


def test_a_date_is_grounded_by_an_iso_datetime_in_the_evidence_text():
    """Meeting starts and message times are stored as ``2027-01-15T09:00:00``; the date alone
    still grounds on them (review of the whole-token match)."""

    class Stub:
        def resolves(self, ref):
            return True

        def text_of(self, ref):
            return "MTG-1 start: 2027-01-15T09:00:00"

    out = check_report(Report(lines=[line("MTG-1 is on 2027-01-15", rec("MTG-1"))]), Stub(), [], {"MTG-1"})
    assert [ln.text for ln in out.report.lines] == ["MTG-1 is on 2027-01-15"]

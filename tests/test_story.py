"""keystone story: a run's ledger as a step-through HTML page. FakeProvider only, no network."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from keystone_agent.cli import app
from keystone_agent.harness.runner import run_scenario
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.story import load_run, render_story
from keystone_agent.testing.fake_policy import a3_fake_responder

SCENARIOS = Path(__file__).resolve().parents[1] / "scenarios"


def run(name: str, workdir: Path, crash_at: str | None = None) -> None:
    def gw() -> Gateway:
        return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})

    run_scenario(load_scenario(SCENARIOS / f"{name}.yaml"), workdir=workdir,
                 planner=gw(), extractor=gw(), crash_at=crash_at)


def page(workdir: Path, name: str) -> str:
    return render_story(name, load_run(workdir))


@pytest.fixture(scope="module")
def a3(tmp_path_factory) -> str:
    d = tmp_path_factory.mktemp("a3")
    run("A3-late-submittals", d)
    return page(d, "A3-late-submittals")


def test_a3_page_has_goal_email_escalation_report(a3):
    assert "Review the submittal log" in a3
    assert "M-0001" in a3 and 'class="card email' in a3
    assert 'class="card escalation' in a3
    assert 'class="card report' in a3
    assert "<mark>" in a3  # a verified quote highlighted in a reply
    assert "S-262300-01" in a3


def test_page_is_offline(a3):
    assert "<script src=" not in a3 and "http://" not in a3 and "https://" not in a3


def test_crash_run_shows_restart_band(tmp_path):
    run("A3-late-submittals", tmp_path, crash_at="after_execute:send_email#2")
    html = page(tmp_path, "A3-late-submittals")
    assert 'class="band restart' in html
    assert "reconciled M-0002: already delivered, not resent" in html


def test_procure_cards(tmp_path):
    run("C2-procure-disagreement", tmp_path)
    html = page(tmp_path, "C2-procure-disagreement")
    assert 'class="card escalation disagree' in html
    assert "DOC-Q-VOLTA" in html and "min_ka" in html  # bid table + spec ticks


def test_escapes_data_and_survives_unknown_kinds():
    data = {
        "events": [
            {"seq": 1, "kind": "job_created", "sim_time": "2027-01-11T09:00:00", "parent_seq": None,
             "payload": {"goal": "<script>alert(1)</script>"}},
            {"seq": 2, "kind": "from_the_future", "sim_time": "2027-01-11T09:00:00",
             "parent_seq": None, "payload": {"x": "<img src=x onerror=y>"}},
            {"seq": 3, "kind": "observation", "sim_time": "2027-01-11T10:00:00", "parent_seq": None,
             "payload": {"from_party": "V-X", "message_id": "M-1", "facts": {
                 "message_id": "M-1", "quotes": [{"field": "d", "text": "<b>2027</b>"}]}}},
        ],
        "messages": {"M-1": {"id": "M-1", "from_party": "V-X", "body": "ok <b>2027</b> <i>x</i>"}},
        "parties": {},
    }
    html = render_story("X", data)
    assert "<script>alert" not in html and "&lt;script&gt;alert(1)" in html
    assert "<img src=x" not in html and "from_the_future" in html
    assert "<mark>&lt;b&gt;2027&lt;/b&gt;</mark>" in html


def test_cli_missing_run_dir_hints(tmp_path):
    r = CliRunner().invoke(app, ["story", "A3", "--run-dir", str(tmp_path / "nope")])
    assert r.exit_code != 0
    assert "run it first: keystone run" in r.output.replace("\n", " ")


def test_cli_writes_story(tmp_path):
    run("A3-late-submittals", tmp_path)
    out = tmp_path / "s.html"
    r = CliRunner().invoke(app, ["story", "A3", "--run-dir", str(tmp_path), "--out", str(out)])
    assert r.exit_code == 0, r.output
    assert out.read_text(encoding="utf-8").startswith("<!doctype html>")


# ---- review fixes -------------------------------------------------------------------------

T = "2027-01-11T09:00:00"


def ev(seq, kind, payload, parent=None, t=T):
    return {"seq": seq, "kind": kind, "sim_time": t, "parent_seq": parent, "payload": payload}


def synth(*events, messages=None) -> str:
    return render_story("X", {"events": list(events), "messages": messages or {}, "parties": {}})


INTENT = {"action": {"type": "send_email", "step_id": "s", "target": {"party_id": "V-X"},
                     "args": {"subject": "S", "body": "B"}, "evidence": []}, "key": "K1"}


def test_spec_check_dict_shape_and_none_money():
    html = synth(
        ev(1, "specialist_call", {"name": "spec_check", "output": {"checks": {
            "DOC-Q-A": [{"requirement": "min_ka", "verdict": "pass", "quote": "65 kA", "spec_value": 65}]}}}),
        ev(2, "specialist_call", {"name": "compare_bids", "output": {"bids": [
            {"rank": 1, "party_id": "V", "doc_id": "D", "computed_total": None}]}}),
        ev(3, "specialist_call", {"name": "place_order", "output": {"total": "n/a"}}),
    )
    assert "DOC-Q-A" in html and "min_ka" in html


def test_unreadable_db_is_run_missing(tmp_path):
    from keystone_agent.story import RunMissing

    (tmp_path / "ledger.db").write_text("not a database")
    (tmp_path / "world.db").write_text("not a database")
    with pytest.raises(RunMissing):
        load_run(tmp_path)
    r = CliRunner().invoke(app, ["story", "A3", "--run-dir", str(tmp_path)])
    assert r.exit_code != 0 and "run it first" in r.output.replace("\n", " ")


def test_odd_path_loads_read_only(tmp_path):
    d = tmp_path / "a#b%20c"
    d.mkdir()
    run("A3-late-submittals", d)
    before = sorted(p.name for p in d.glob("*.db"))
    assert load_run(d)["events"]
    assert sorted(p.name for p in d.glob("*.db")) == before  # read-only: no db is created


def test_cli_out_creates_parent(tmp_path):
    run("A3-late-submittals", tmp_path)
    out = tmp_path / "new" / "dir" / "s.html"
    r = CliRunner().invoke(app, ["story", "A3", "--run-dir", str(tmp_path), "--out", str(out)])
    assert r.exit_code == 0 and out.exists()


def test_auto_approval_is_not_called_human(a3):
    assert "auto-approved (simulation)" in a3
    assert "approved by auto" not in a3
    assert "approvals (human)" in a3 and "approvals (auto)" in a3


def test_human_approval_named():
    html = synth(ev(1, "intent", INTENT), ev(2, "approval_requested", {"approval_id": "AP", "key": "K1"}),
                 ev(3, "approval_granted", {"approval_id": "AP", "by": "lee"}))
    assert "approved by lee" in html and "auto-approved" not in html


def test_fake_model_badge(a3):
    assert "test-only scripted model, not a real LLM" in a3


def test_real_model_no_badge():
    html = synth(ev(1, "plan_proposed", {"plan": {"steps": []}, "llm": [{"model": "openai/gpt-oss-120b", "role": "planner"}]}))
    assert "openai/gpt-oss-120b" in html and "test-only scripted" not in html


def test_crash_run_says_not_resent(tmp_path):
    run("A3-late-submittals", tmp_path, crash_at="after_execute:send_email#2")
    html = page(tmp_path, "A3-late-submittals")
    assert "recovered after restart: already sent, NOT resent" in html
    assert "already delivered, not resent" in html


def test_restart_without_reconcile_is_not_called_crash():
    html = synth(ev(1, "restart", {}))
    assert "process restarted" in html and "crashed" not in html


def test_duplicate_not_counted_as_sent():
    html = synth(ev(1, "intent", INTENT),
                 ev(2, "effect_executed", {"key": "K1", "result": {"duplicate": True, "message_id": "M-9"}}))
    assert "already sent M-9, not resent" in html and "duplicate suppressed" in html
    assert "<b>0</b>emails sent" in html


def test_recovered_failures_collapse_and_clear_red():
    fails = [ev(2 + i, "effect_failed", {"key": "K1", "error": "tool_unavailable"}) for i in range(3)]
    html = synth(ev(1, "intent", INTENT), *fails,
                 ev(5, "effect_executed", {"key": "K1", "result": {"message_id": "M-1"}}),
                 ev(6, "effect_confirmed", {"key": "K1"}))
    assert "FAILED ×3 (tool_unavailable)" in html and "retried" in html
    assert 'class="card email step"' in html


def test_unrecovered_failure_is_red():
    html = synth(ev(1, "intent", INTENT), ev(2, "effect_failed", {"key": "K1", "error": "x"}))
    assert 'class="card email bad step"' in html


def test_wake_error_card_and_quiet_notes():
    html = synth(ev(1, "engine_note", {"wake_error": "ReplayMiss"}), ev(2, "engine_note", {"wake_end": 1}))
    assert "run stopped: ReplayMiss" in html and "wake_end" not in html


def test_orphan_policy_card_and_block_red():
    html = synth(ev(1, "policy_eval", {"key": "Z", "verdicts": [
        {"rule_id": "POL-1", "verdict": "block", "detail": "too many"}]}))
    assert "POL-1" in html and 'class="card policy bad' in html


# ---- plain English (live-ui fix round) -------------------------------------------------------

PARTIES = {"V-X": {"id": "V-X", "name": "Ana", "org": "Xylo Co."}}


def plain(*events, messages=None, policies=None) -> str:
    return render_story("X", {"events": list(events), "messages": messages or {}, "parties": PARTIES,
                              "policies": policies or {}})


def test_email_titles_follow_what_happened():
    ask = ev(2, "approval_requested", {"approval_id": "AP", "key": "K1"})
    assert "Wants to email Xylo Co. \u2014 waiting for your approval" in plain(ev(1, "intent", INTENT), ask)
    assert "Emailed" not in plain(ev(1, "intent", INTENT), ask)
    denied = plain(ev(1, "intent", INTENT), ask,
                   ev(3, "approval_denied", {"approval_id": "AP", "note": "too dear", "by": "presenter"}))
    assert "Email to Xylo Co. rejected by you: too dear" in denied and "Emailed" not in denied
    stale = plain(ev(1, "intent", INTENT), ask, ev(3, "approval_granted", {"approval_id": "AP", "by": "presenter"}),
                  ev(4, "effect_failed", {"key": "K1", "error": "approval_stale"}))
    assert "Email to Xylo Co. not sent: the records changed after it was drafted" in stale
    sent = plain(ev(1, "intent", INTENT), ev(2, "effect_executed", {"key": "K1", "result": {"message_id": "M-1"}}))
    assert "Emailed Xylo Co." in sent


def test_purchase_order_wording():
    order = {"action": {**INTENT["action"], "step_id": "order-PKG"}, "key": "K1"}
    html = plain(ev(1, "intent", order), ev(2, "approval_requested", {"approval_id": "AP", "key": "K1"}))
    assert "Wants to place a purchase order with Xylo Co." in html


def test_plan_spec_policy_and_record_sentences():
    html = plain(
        ev(1, "plan_proposed", {"plan": {"steps": [{"id": "find_vendors", "description": "find_vendors on package"},
                                                    {"id": "x", "description": "ask V-X about it_now"}]}}),
        ev(2, "specialist_call", {"name": "compare_bids", "output": {"bids": [
            {"rank": 1, "party_id": "V-X", "doc_id": "D-1", "computed_total": 155500.0}]}}),
        ev(3, "specialist_call", {"name": "spec_check", "output": {"doc_id": "D-1", "checks": [
            {"requirement": "min_ka", "verdict": "fail", "quote": "Short-circuit rating: 50 kA", "spec_value": 65.0},
            {"requirement": "voltage", "verdict": "pass", "quote": "Voltage: 480 V", "spec_value": 480.0}]}}),
        ev(4, "policy_eval", {"key": "K1", "verdicts": [{"rule_id": "POL-1", "verdict": "pass", "kind": "rate_limit",
                                                         "detail": "prior: S=1; limit 2"}]}),
        ev(5, "intent", {"action": {"type": "update_record", "step_id": "a", "target": {"entity": "submittal",
            "id": "S-1"}, "args": {"patch": {"promised_date": "2027-01-15"}}, "evidence": []}, "key": "K1"}),
        policies={"POL-1": "At most 2 chases per vendor in 30 days."},
    )
    assert "Find vendors who can supply the package" in html and "ask Xylo Co. about it_now" in html
    assert "Checked Xylo Co.&#x27;s quote against the spec: fails 1 of 2" in html
    assert "Short-circuit rating: needs at least 65 kA, quote says 50 kA" in html
    assert "$155,500" in html and "Xylo Co." in html
    assert "Site rule: At most 2 chases per vendor in 30 days &mdash; OK, this is the 2nd" in html
    assert "Recorded the promised date for S-1: 15 Jan 2027" in html


def test_plain_helpers():
    from keystone_agent.plain import date_s, money, prose

    assert date_s("2027-04-19") == "19 Apr 2027" and date_s("soon") == "soon"
    assert money(155500.0) == "$155,500" and money(12.5) == "$12.50"
    assert prose("ships 2027-04-19 for $155,500.00") == "ships 19 Apr 2027 for $155,500"


def test_rfq_cards_say_what_happened_in_plain_words(tmp_path):
    run("C2-procure-rfq-silent", tmp_path)
    html = page(tmp_path, "C2-procure-rfq-silent")
    assert "Asked 2 vendors who had not quoted to send a quote" in html
    assert "Request for quotation: PKG-SWGR-480" in html
    assert "sent a quote" in html and "Quote received and read by code" in html


def test_po_order_renders_as_the_email_card(tmp_path):
    run("C2-procure-disagreement", tmp_path)
    html = page(tmp_path, "C2-procure-disagreement")
    assert 'class="card email' in html and "Purchase order for PKG-SWGR-480" in html


def test_story_renders_team_post_and_meeting():
    parties = {"P-PM": {"id": "P-PM", "name": "Pat", "org": "Owner"}}
    post = {"action": {"type": "post_team_update", "step_id": "s1", "target": {"party_id": "P-PM"},
                       "args": {"text": "Test moved to Monday.", "about": ["SWGR-2A"]}, "evidence": []},
            "key": "K-T"}
    meet = {"action": {"type": "schedule_meeting", "step_id": "s2", "target": {},
                       "args": {"title": "Factory test plan", "start": "2027-01-12T15:00:00",
                                "end": "2027-01-12T16:00:00", "attendees": ["P-PM", "V-X"],
                                "about": [], "agenda": "walk it"}, "evidence": []}, "key": "K-M"}
    html = render_story("X", {
        "events": [ev(1, "intent", post), ev(2, "effect_executed", {"key": "K-T", "result": {"message_id": "M-9"}}),
                   ev(3, "intent", meet),
                   ev(4, "effect_executed", {"key": "K-M", "result": {"meeting_id": "MTG-0001"}})],
        "messages": {"M-9": {"id": "M-9", "channel": "team", "to_party": "P-PM", "subject": "Team update",
                             "body": "Test moved to Monday."}},
        "parties": {**PARTIES, **parties},
        "meetings": {"MTG-0001": {"id": "MTG-0001", "title": "Factory test plan",
                                  "start": "2027-01-12T15:00:00", "end": "2027-01-12T16:00:00",
                                  "attendees": ["P-PM", "V-X"], "status": "invited",
                                  "rsvps": {"P-PM": "accepted", "V-X": "needsAction"}}}})
    assert "card team" in html and "Test moved to Monday." in html and "Posted to the team" in html
    assert "card email" not in html
    assert "card meeting" in html and "Factory test plan" in html
    assert "Xylo Co." in html and "accepted" in html and "12 Jan" in html
    assert "&lt;b&gt;" not in html  # party names are markup once, never escaped twice


def test_reopened_item_is_not_a_none_ship_date():
    reopen = {"action": {"type": "update_record", "step_id": "r1", "target": {"entity": "item", "id": "IT-DEL-0001"},
                         "args": {"patch": {"answer": None, "answer_quote": None, "status": "open"}},
                         "evidence": [{"id": "IT-DEL-0001", "kind": "record", "quote": None}],
                         "rationale": "shipping is blocked by a failed factory test: reconfirm delivery"}, "key": "K-R"}
    html = plain(ev(1, "intent", reopen), ev(2, "effect_executed", {"key": "K-R", "result": {}}))
    assert "None" not in html and "Purchase order" not in html
    assert "Reopened IT-DEL-0001" in html


def test_team_post_not_counted_as_email_sent():
    post = {"action": {"type": "post_team_update", "step_id": "s1", "target": {"party_id": "V-X"},
                       "args": {"text": "hi", "about": []}, "evidence": []}, "key": "K-T"}
    html = plain(ev(1, "intent", post), ev(2, "effect_executed", {"key": "K-T", "result": {"message_id": "M-9"}}))
    assert "team posts" in html and "emails sent" in html
    from keystone_agent.story import build_story
    stats = build_story({"events": [ev(1, "intent", post), ev(2, "effect_executed", {"key": "K-T", "result": {"message_id": "M-9"}})],
                         "messages": {}, "parties": {}})["stats"]
    assert (stats["sent"], stats["team"]) == (0, 1)

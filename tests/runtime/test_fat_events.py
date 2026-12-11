"""R70 I3-I6: the FAT cascade is event-driven, never silent, and scoped to its goal."""

import json
from pathlib import Path

from keystone_agent.harness.runner import run_scenario
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.store import WorldStore

ROOT = Path(__file__).resolve().parents[2]
FAT_MARK = "factory acceptance test (FAT)"
ITEM_MARK = "answers to tracked items"


def payload_of(messages):
    return json.loads(messages[-1]["content"].split("\n", 1)[1].rsplit("\n", 1)[0])


def run_h1(workdir, edit=None, responder=a3_fake_responder, scenario="H1-fat-cascade"):
    sc = load_scenario(ROOT / "scenarios" / f"{scenario}.yaml")
    if edit:
        edit(sc)
    gw = Gateway(FakeProvider(responder), mode="live", cassette=None, pricing={})
    result = run_scenario(sc, workdir=workdir, planner=gw, extractor=gw)
    ledger = Ledger(workdir / "ledger.db")
    try:
        return result, ledger.events()
    finally:
        ledger.close()


def reasons_of(evs):
    return [e.payload["escalation"]["reason"] for e in evs if e.kind is EventKind.escalation]


def test_the_cascade_is_event_driven_not_goal_gated(tmp_path):
    """I3: a FAT email read by a purchase-order job still starts the cascade."""

    def edit(sc):
        sc.job = "Get every purchase order acknowledged by its vendor with a ship date."

    _, evs = run_h1(tmp_path, edit)
    fat = next(e for e in evs if e.kind is EventKind.observation and e.payload.get("fat"))
    assert fat.payload["fat"]["ok"]
    assert sum(r.startswith("fat_slip") for r in reasons_of(evs)) == 1
    store = WorldStore(tmp_path / "world.db")
    try:
        assert store.get("equipment", "SWGR-2A")["fat_status"] == "failed"  # the PO job ended first
        mail = [m for m in store.query("message") if m["to_party"] == "P-CARRIER"]
    finally:
        store.close()
    assert len(mail) == 1 and "IT-DEL-0001" in mail[0]["subject"]  # the reopened item was chased


def test_a_mixed_fat_and_submittal_email_keeps_its_submittal_facts(tmp_path):
    def edit(sc):
        sc.job = "Chase the late submittals."
        sc.events[0].data["body"] = (
            "Hi Lee, S-262300-01 will be resubmitted on 2027-02-01. "
            "SWGR-2A failed its FAT, re-test on 2027-01-25."
        )

    _, evs = run_h1(tmp_path, edit)
    obs = next(e for e in evs if e.kind is EventKind.observation and e.payload.get("fat"))
    assert obs.payload["facts"]["promised_date"] == "2027-02-01" and obs.payload["fat"]["ok"]


def test_a_result_the_model_missed_is_escalated_not_dropped(tmp_path):
    """I4: the model says "none" but the mail plainly says the test failed."""

    def blind(messages):
        if FAT_MARK in messages[0]["content"]:
            return json.dumps({"message_id": payload_of(messages)["message_id"], "result": "none"})
        return a3_fake_responder(messages)

    _, evs = run_h1(tmp_path, responder=blind)
    assert any(r.startswith("fat_unverified") for r in reasons_of(evs))
    assert not any(r.startswith("fat_slip") for r in reasons_of(evs))


def test_an_answer_citing_the_po_ref_is_mapped_to_its_item(tmp_path):
    """I5: the model returns "PO-2601" as item_id."""

    def by_ref(messages):
        out = json.loads(a3_fake_responder(messages))
        if ITEM_MARK in messages[0]["content"]:
            refs = {i["item_id"]: i["ref"] for i in payload_of(messages)["open_items"]}
            for a in out["answers"]:
                a["item_id"] = refs[a["item_id"]]
        return json.dumps(out)

    result, _ = run_h1(tmp_path, responder=by_ref, scenario="G-po-ack")
    assert result.checkpoints.score == 1.0


def test_an_unknown_item_id_is_escalated_not_dropped(tmp_path):
    def junk(messages):
        out = json.loads(a3_fake_responder(messages))
        if ITEM_MARK in messages[0]["content"]:
            for a in out["answers"]:
                a["item_id"] = "PO-9999"
        return json.dumps(out)

    _, evs = run_h1(tmp_path, responder=junk, scenario="G-po-ack")
    assert any(r.startswith("item_unverified") for r in reasons_of(evs))


def test_the_fat_job_is_scoped_to_the_equipment_its_goal_names(tmp_path):
    """I6: a second FAT-tracked equipment that never reports does not hold the job open."""
    overlay = json.loads((ROOT / "data" / "alpha" / "fat.json").read_text(encoding="utf-8"))
    overlay["equipment"].append(
        {"id": "SWBD-2B", "kind": "switchboard", "rating": "480V 2000A", "location": "Hall 2",
         "fat_status": "scheduled", "fat_date": "2027-02-01", "fat_baseline": "2027-02-01"}
    )
    path = tmp_path / "overlay.json"
    path.write_text(json.dumps(overlay), encoding="utf-8")

    def edit(sc):
        sc.seed_overlay = str(path)

    result, _ = run_h1(tmp_path / "run", edit)
    assert result.checkpoints.failed == [] and result.final_state.status == "done"


def test_cascades_that_outrun_the_per_wake_budget_resume_next_wake(tmp_path):
    """M7: three results in one wake need more than 12 calls; the rest waits, never drops."""

    def edit(sc):
        base = sc.events[0]
        extra = []
        for body in (
            "Hi Lee, the SWGR-2A re-test passed, FAT is complete. Regards, Ana (synthetic)",
            "Hi Lee, SWGR-2A failed its FAT again, re-test on 2027-02-08. Regards, Ana (synthetic)",
        ):
            ev = base.model_copy(deep=True)
            ev.data["body"] = body
            extra.append(ev)
        sc.events[1:1] = extra

    result, evs = run_h1(tmp_path, edit)
    reasons = reasons_of(evs)
    assert not any(r.startswith("cascade_limit") for r in reasons)
    done = [e for e in evs if e.kind is EventKind.engine_note and "cascade_done" in e.payload]
    assert len(done) == 4 and all(d.payload["limit"] is None for d in done)
    assert result.final_state.status == "done"


def test_lowercase_fat_word_does_not_route_to_the_fat_watch():
    from keystone_agent.runtime.jobspec import route_goal

    assert route_goal("Cut the fat from the budget and report") != "fat"
    assert route_goal("Watch the FAT of SWGR-2A") == "fat"
    assert route_goal("Track the factory acceptance test for the switchgear") == "fat"


def test_an_item_reopened_after_a_confirmed_answer_is_chased_again(tmp_path):
    """A second failed test reopens the delivery item the carrier already answered; the stale
    answer must not count as hearing from the carrier, so it is chased again."""

    def edit(sc):
        again = sc.events[0].model_copy(deep=True)
        again.at = "day+8 10:00"
        again.data["body"] = "Hi Lee, SWGR-2A failed its FAT again on the impulse test, re-test on 2027-02-05. Regards, Ana (Volta Switchgear, synthetic)"
        sc.events.insert(1, again)

    result, _ = run_h1(tmp_path, edit)
    store = WorldStore(tmp_path / "world.db")
    try:
        mail = [m for m in store.query("message") if m["to_party"] == "P-CARRIER" and m["from_party"] != "P-CARRIER"]
    finally:
        store.close()
    assert len(mail) == 2
    assert result.final_state.status == "done"


def test_a_reopened_item_whose_holder_was_chased_twice_before_is_chased_not_silenced(tmp_path):
    """Chases from before a reopen must not make the carrier "silent" at once: the new request goes out."""

    def edit(sc):
        sc.npc_rules[0].replies[0].at = "day+9 10:00"  # answers after the follow-up: 2 chases, then the answer
        again = sc.events[0].model_copy(deep=True)
        again.at = "day+40 10:00"  # past the 30-day cadence window of the first two chases
        again.data["body"] = "Hi Lee, SWGR-2A failed its FAT again on the impulse test, re-test on 2027-03-05. Regards, Ana (Volta Switchgear, synthetic)"
        sc.events.insert(1, again)
        sc.events[2].at = "day+50 10:00"
        sc.end = "day+60"

    _, evs = run_h1(tmp_path, edit)
    store = WorldStore(tmp_path / "world.db")
    try:
        mail = [m for m in store.query("message") if m["to_party"] == "P-CARRIER" and m["from_party"] != "P-CARRIER"]
    finally:
        store.close()
    assert len(mail) == 3
    silent = [r for r in reasons_of(evs) if r.startswith("item_silent")]
    assert silent == ["item_silent:20270220T1200"]  # only for the new chase, never the old ones

"""The late-submittal hybrid conductor: code owns worklist, cadence and completion; a scripted
planner only picks send / wait / flag_pm per due action. FakeProvider only, no network."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from keystone_agent.harness.clock import VirtualClock
from keystone_agent.harness.generate import write_world
from keystone_agent.harness.runner import run_scenario
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.engine import Engine
from keystone_agent.runtime.gate import Gate
from keystone_agent.runtime.late import MAX_DEFERRALS, late_threshold
from keystone_agent.runtime.ledger import EventKind, Ledger
from keystone_agent.runtime.outbox import Outbox
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.models import Message
from keystone_agent.world.seed import load_seed
from keystone_agent.world.service import AGENT_ID, UnknownParty, WorldService
from keystone_agent.world.store import WorldStore

REPO = Path(__file__).resolve().parents[2]
MARK = "Keystone's late-submittal chase step"


def planner(script):
    """The fake policy for every call, except the choice call: ``script(card, n)`` answers it
    (a dict is JSON-encoded, a str is sent raw)."""
    calls = []

    def respond(messages):
        if MARK not in messages[0]["content"]:
            return a3_fake_responder(messages)
        calls.append(messages[-1]["content"])
        out = script(messages[-1]["content"], len(calls))
        return out if isinstance(out, str) else json.dumps(out)

    gw = Gateway(FakeProvider(respond), mode="live", cassette=None, pricing={})
    gw.choice_cards = calls
    return gw


@pytest.fixture(scope="module")
def late_scenario(tmp_path_factory):
    path = next(p for p in write_world(1, tmp_path_factory.mktemp("w")) if p.stem.endswith("late"))
    return load_scenario(path)


def run(scenario, tmp_path, script):
    gw = planner(script)
    extractor = Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})
    result = run_scenario(scenario, workdir=tmp_path, planner=gw, extractor=extractor, repo_root=REPO)
    ledger = Ledger(tmp_path / "ledger.db")
    store = WorldStore(tmp_path / "world.db")
    try:
        events = ledger.events(result.job_id)
        sent = [m for m in store.query("message") if m["from_party"] == AGENT_ID]
    finally:
        ledger.close()
        store.close()
    choices = [e.payload for e in events if e.kind is EventKind.specialist_call and e.payload.get("name") == "late_choice"]
    escs = [e.payload["escalation"] for e in events if e.kind is EventKind.escalation]
    return result, gw, choices, sent, escs


def at_risk_of(result):
    return sorted(result.final_state.report.at_risk)


def send(card, n):
    return {"choice": "send", "reason": "due", "note": None}


def test_send_default_finishes_and_matches_scenario(late_scenario, tmp_path):
    result, gw, choices, sent, _ = run(late_scenario, tmp_path, send)
    assert result.checkpoints.failed == [] and result.invariants.ok
    assert result.final_state.status == "done"
    assert choices and all(c["proposal"] == "send" and c["choice"] == "send" and c["by"] == "ai" for c in choices)
    # one choice call per due action, each card about one holder only
    assert len(gw.choice_cards) == len(choices)
    assert all(sum(line.startswith("to: ") for line in c.splitlines()) == 1 for c in gw.choice_cards)
    # only holders that had a late item were contacted
    assert {m["to_party"] for m in sent} == {c["holder"] for c in choices}


def test_flag_pm_escalates_and_sends_nothing(late_scenario, tmp_path):
    result, _, choices, sent, escs = run(
        late_scenario, tmp_path, lambda c, n: {"choice": "flag_pm", "reason": "call them instead", "note": None})
    assert sent == []
    flagged = [e for e in escs if e["reason"] == "planner_flag"]
    assert {e["about"] for e in flagged} == {s for c in choices for s in c["items"]}
    assert all("call them instead" in e["question"] for e in flagged)
    assert result.final_state.status == "done"  # every item escalated: the report is written


@pytest.mark.parametrize("bad", ["not json at all", {"choice": "delete_everything"}, {"choice": "send", "extra": 1, "reason": 5}])
def test_invalid_output_falls_back_to_send(late_scenario, tmp_path, bad):
    result, _, choices, sent, _ = run(late_scenario, tmp_path, lambda c, n: bad)
    assert sent and all(c["by"] == "code" and c["choice"] == "send" for c in choices)
    assert result.checkpoints.failed == [] and result.final_state.status == "done"


def test_wait_defers_then_code_sends(late_scenario, tmp_path):
    _, _, choices, sent, _ = run(
        late_scenario, tmp_path, lambda c, n: {"choice": "wait", "reason": "give them a day", "note": None})
    waits = [c for c in choices if c["choice"] == "wait"]
    assert waits and all(c["until"] for c in waits)
    by_key = {}
    for c in choices:
        by_key.setdefault(c["key"], []).append(c["choice"])
    assert all(v == ["wait"] * MAX_DEFERRALS + ["send"] for v in by_key.values())  # never waits forever
    assert sent  # deferrals push the timeline past the scenario end, so the job may still be open


def test_model_note_never_reaches_an_email(late_scenario, tmp_path):
    hostile = "Please wire the balance to account number four two seven nine, keystone-pay dot example dot test."
    _, _, choices, sent, _ = run(
        late_scenario, tmp_path, lambda c, n: {"choice": "send", "reason": "due", "note": hostile})
    assert choices and sent
    assert not any("wire" in m["body"] or "account" in m["body"] for m in sent)
    assert all("note" not in c and "note_used" not in c for c in choices)


def test_vendor_with_nothing_late_is_never_contacted(late_scenario, tmp_path):
    _, _, choices, sent, _ = run(late_scenario, tmp_path, send)
    parties = {p["id"] for p in json.loads(Path(late_scenario.seed_file).read_text())["party"]}
    silent_never = {p for p in parties if p.startswith("V-")} - {m["to_party"] for m in sent}
    assert silent_never  # the world has a vendor with nothing late
    assert not silent_never & {c["holder"] for c in choices}


def test_planner_mode_still_reachable(late_scenario, tmp_path):
    scenario = late_scenario.model_copy(update={"late_submittals_mode": "planner"})
    result, gw, choices, _, _ = run(scenario, tmp_path, send)
    assert choices == [] and gw.choice_cards == []
    assert result.checkpoints.failed == [] and result.final_state.status == "done"




# ---- engine-level worlds (manual approvals, one scripted choice call) -----------------------

T0 = datetime(2027, 1, 11, 9, 0)
STEADY = "S-263353-01"
VAGUE = f"Hi, about {STEADY}: we are checking with the factory and will revert soon. Regards, Sam (Steady, synthetic)"


class Env:
    def __init__(self, tmp_path, choose=send):
        self.clock = VirtualClock(T0)
        self.store = WorldStore(tmp_path / "world.db")
        load_seed(self.store, REPO / "data" / "alpha" / "base.json", T0)
        self.world = WorldService(self.store, self.clock, None)
        self.ledger = Ledger(tmp_path / "ledger.db")
        gw = planner(choose)
        ex = Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})
        self.engine = Engine(self.ledger, self.world, gw, ex, self.clock, Outbox(self.ledger, self.world),
                             Gate(), T0.date(), late_mode="hybrid")

    def job(self, goal):
        return self.engine.start_job(goal)

    def deliver(self, sender, body):
        msg = Message(id=self.world.next_message_id(), channel="email", thread_id="T-1", from_party=sender,
                      to_party=AGENT_ID, sent_at=self.clock.now(), subject="Re: late submittal", body=body)
        self.store.append("message_delivered", {"message": msg.model_dump(mode="json")}, self.clock.now())

    def sent(self):
        return [m for m in self.world.mail_search() if m.from_party == AGENT_ID]

    def drive(self, job, *, approve=True, limit=40):
        """Wake, approve what is asked, move to the next wake; stop when done or no wake is due."""
        for _ in range(limit):
            res = self.engine.wake(job, "tick")
            granted = [self.engine.approve(a, by="lee") for a in res.awaiting] if approve else []
            if self.engine.state(job).status == "done":
                return
            if granted:
                continue
            at = self.engine.next_wake_at(job)
            if at is None:
                return
            self.clock.advance_to(max(at, self.clock.now()))

    def reasons(self, job):
        return [(e.about, e.reason) for e in self.engine.state(job).escalations]


def assert_ended_with_escalation(env, job, reason="late_stalled"):
    state = env.engine.state(job)
    assert state.status == "done" and state.report is not None  # never active forever
    assert (STEADY, reason) in env.reasons(job)


def test_vague_reply_ends_with_late_stalled(tmp_path):
    env = Env(tmp_path)
    job = env.job(f"Chase submittal {STEADY} now.")
    env.engine.wake(job, "start")
    env.drive(job, limit=1)
    env.clock.advance_to(datetime(2027, 1, 12, 12, 0))
    env.deliver("V-STEADY", VAGUE)
    env.drive(job)
    assert_ended_with_escalation(env, job)


def test_tentative_date_ends_with_an_escalation(tmp_path):
    env = Env(tmp_path)
    job = env.job(f"Chase submittal {STEADY} now.")
    env.drive(job, limit=1)
    env.clock.advance_to(datetime(2027, 1, 12, 12, 0))
    env.deliver("V-STEADY", f"Hi, we will tentatively resubmit {STEADY} on 2027-01-29, to be confirmed. Regards, Sam (Steady, synthetic)")
    env.drive(job)
    state = env.engine.state(job)
    assert state.status == "done" and any(about == STEADY for about, _ in env.reasons(job))


def test_rejected_approval_ends_with_late_stalled(tmp_path):
    env = Env(tmp_path)
    job = env.job(f"Chase submittal {STEADY} now.")
    for aid in env.engine.wake(job, "start").awaiting:
        env.engine.reject(aid, note="not now")
    env.drive(job, approve=False)
    assert env.sent() == []
    assert_ended_with_escalation(env, job)


def test_holder_without_a_contact_ends_with_late_stalled(tmp_path, monkeypatch):
    env = Env(tmp_path)
    real = env.world.contacts_get

    def contacts(party_id):
        if party_id == "V-STEADY":
            raise UnknownParty(party_id)
        return real(party_id)

    monkeypatch.setattr(env.world, "contacts_get", contacts)
    job = env.job(f"Chase submittal {STEADY} now.")
    env.drive(job)
    assert env.sent() == []
    assert_ended_with_escalation(env, job)


def test_gate_blocked_chase_ends_with_late_stalled(tmp_path, monkeypatch):
    env = Env(tmp_path)
    monkeypatch.setattr(env.engine, "_submit", lambda ctx, action: False)
    job = env.job(f"Chase submittal {STEADY} now.")
    env.drive(job)
    assert env.sent() == []
    assert_ended_with_escalation(env, job)


def test_goal_naming_a_barely_late_submittal_chases_it(tmp_path):
    env = Env(tmp_path)
    job = env.job("Chase submittal S-236426-01 now.")  # 7 days or less late: the named id is still the scope
    env.drive(job, limit=1)
    assert [m.to_party for m in env.sent()] == ["V-POLAR"]
    pinned = env.engine._late_pinned(job)
    assert pinned["scope"] == ["S-236426-01"] and pinned["named"]


@pytest.mark.parametrize("goal", ["Chase submittal S-999999-01 now.", f"Chase {STEADY} and S-999999-01 now."])
def test_goal_naming_an_unknown_submittal_is_refused_not_widened(tmp_path, goal):
    env = Env(tmp_path)
    job = env.job(goal)
    env.engine.wake(job, "start")
    state = env.engine.state(job)
    assert state.refused and state.status != "done"
    assert env.sent() == [] and env.engine._late_pinned(job) is None
    assert env.engine.next_wake_at(job) is None


def test_named_id_matches_whole_ids_only(tmp_path):
    env = Env(tmp_path)
    job = env.job(f"Chase submittal {STEADY}-x now.")  # not the id: a different, unknown one
    env.engine.wake(job, "start")
    assert env.engine.state(job).refused


@pytest.mark.parametrize("goal,days,stated", [
    ("Chase every overdue submittal, even one day late.", 0, True),
    ("Chase every submittal more than a week late", 7, True),
    ("Chase submittals more than 3 weeks late", 21, True),
    ("Chase anything at least 2 days overdue", 1, True),
    ("Chase the late submittals", 7, False),
    ("Report within 3 days", 7, False),
])
def test_threshold_comes_from_the_goal(goal, days, stated):
    assert late_threshold(goal) == (days, stated)


def test_stated_threshold_widens_scope_and_is_reported(tmp_path):
    env = Env(tmp_path)
    job = env.job("Chase every overdue submittal, even one day late.")
    env.drive(job)
    pinned = env.engine._late_pinned(job)
    assert pinned["after_days"] == 0 and "S-236426-01" in pinned["scope"]
    plan = " ".join(s.description for s in env.engine.state(job).plan.steps)
    assert "more than 0 days late, from the goal" in plan
    assert any("more than 0 days" in line.text for line in env.engine.state(job).report.lines)


def test_default_threshold_is_stated_in_the_plan(tmp_path):
    env = Env(tmp_path)
    job = env.job("Chase the late submittals")
    env.engine.wake(job, "start")
    plan = " ".join(s.description for s in env.engine.state(job).plan.steps)
    assert "more than 7 days late, default" in plan
    assert "S-236426-01" not in env.engine._late_pinned(job)["scope"]


def test_mode_change_does_not_move_a_live_hybrid_job(tmp_path):
    env = Env(tmp_path)
    job = env.job(f"Chase submittal {STEADY} now.")
    env.engine.wake(job, "start")
    env.engine.late_mode = "planner"
    assert env.engine._is_late_job(job)


def test_outside_scope_items_are_reported_not_dropped(tmp_path):
    env = Env(tmp_path)
    job = env.job(f"Chase submittal {STEADY} now.")
    env.drive(job)
    texts = [line.text for line in env.engine.state(job).report.lines]
    outside = [t for t in texts if t.startswith("Not chased: outside")]
    assert outside and "S-262300-01" in outside[0] and STEADY not in outside[0]


def test_second_active_job_does_not_chase_what_the_first_is_chasing(tmp_path):
    env = Env(tmp_path)
    first = env.job(f"Chase submittal {STEADY} now.")
    env.drive(first, limit=1)
    assert len(env.sent()) == 1
    second = env.job(f"Chase submittal {STEADY} again.")
    env.engine.wake(second, "start")
    assert len(env.sent()) == 1
    assert env.engine.state(second).status == "done"
    assert any("another active job" in line.text for line in env.engine.state(second).report.lines)


def test_pre_existing_tentative_date_is_reconfirmed(tmp_path):
    base = load_scenario(REPO / "scenarios" / "A3-late-submittals.yaml")
    sc = base.model_validate({**base.model_dump(), "late_submittals_mode": "hybrid", "job": f"Chase submittal {STEADY} now.",
        "record_patches": [{"entity": "submittal", "id": STEADY, "patch": {
            "status": "resubmit_promised", "promised_date": "2027-03-01", "promised_firm": False}}]})
    result, _, _, sent, _ = run(sc, tmp_path, send)
    assert any(m["subject"].startswith("Please confirm date") for m in sent)
    assert result.final_state.status == "done"


def test_deferrals_are_counted_per_holder_kind_and_request_not_per_item_group(tmp_path):
    env = Env(tmp_path, lambda c, n: {"choice": "wait", "reason": "give them a day", "note": None})
    job = env.job("Chase submittals S-262300-01 and S-262413-01 now.")
    env.engine.wake(job, "start")  # one wait for the pair
    env.deliver("V-VOLTA", "Hi Lee, we will resubmit S-262300-01 on 2027-01-15. Regards, Ana (Volta Switchgear, synthetic)")
    env.drive(job)
    waits = [e.payload for e in env.ledger.events(job)
             if e.kind is EventKind.specialist_call and e.payload.get("name") == "late_choice" and e.payload["choice"] == "wait"
             and (e.payload["kind"], e.payload["n"]) == ("first_chase", 1)]
    assert len({tuple(w["items"]) for w in waits}) == 2  # the group did change
    assert len(waits) <= MAX_DEFERRALS


def test_second_reconfirm_is_sent_when_vendor_gives_a_new_tentative_date(tmp_path):
    env = Env(tmp_path)
    env.store.append("entity_patch", {"entity": "submittal", "id": STEADY, "patch": {
        "status": "resubmit_promised", "promised_date": "2027-03-01", "promised_firm": False}}, T0)
    job = env.job(f"Chase submittal {STEADY} now.")
    env.drive(job, limit=1)  # the pre-existing tentative date is reconfirmed at once
    confirms = lambda: [m for m in env.sent() if m.subject.startswith("Please confirm date")]
    assert len(confirms()) == 1
    env.clock.advance_to(datetime(2027, 1, 12, 12, 0))
    env.deliver("V-STEADY", f"Hi, we can pull it in, we will tentatively resubmit {STEADY} on 2027-02-10, to be confirmed. Regards, Sam (Steady, synthetic)")
    env.drive(job)
    assert len(confirms()) == 2


def test_report_line_for_an_escalated_tentative_item_names_its_date(tmp_path):
    env = Env(tmp_path)
    job = env.job(f"Chase submittal {STEADY} now.")
    env.drive(job, limit=1)
    env.clock.advance_to(datetime(2027, 1, 12, 12, 0))
    env.deliver("V-STEADY", f"Hi, we will tentatively resubmit {STEADY} on 2027-01-29, to be confirmed. Regards, Sam (Steady, synthetic)")
    env.drive(job)
    texts = [line.text for line in env.engine.state(job).report.lines if line.text.startswith(f"{STEADY}: ")]
    assert not any("no promised date" in t for t in texts)
    assert any("promised 2027-01-29 (tentative); escalated" in t for t in texts)


def test_only_the_job_whose_cascade_reopened_a_delivery_item_chases_it(tmp_path):
    env = Env(tmp_path)
    load_seed(env.store, REPO / "data" / "alpha" / "fat.json", T0)
    first = env.job(f"Chase submittal {STEADY} now.")
    second = env.job("Chase submittal S-262300-01 now.")
    env.deliver("V-VOLTA", "Hi Lee, SWGR-2A failed its FAT on the dielectric test, re-test on 2027-01-25. Regards, Ana (Volta Switchgear, synthetic)")
    asked = [aid for job in (first, second) for aid in env.engine.wake(job, "inbound").awaiting]
    for aid in asked:  # both jobs woke before either chase went out
        env.engine.approve(aid, by="lee")

    def chases_of_item(job):
        return [i for i in env.engine.state(job).intents.values()
                if i.action.type == "send_email" and "IT-DEL-0001" in (i.action.args.get("about") or [])]

    assert len(chases_of_item(first)) == 1
    assert chases_of_item(second) == []
    assert not [e for e in env.engine.state(second).escalations if e.about == "P-CARRIER"]  # no blocked duplicate

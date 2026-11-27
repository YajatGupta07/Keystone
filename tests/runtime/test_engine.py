import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from keystone.harness.clock import VirtualClock
from keystone.harness.faults import FaultInjector, FaultRule
from keystone.llm.cassette import Cassette
from keystone.llm.gateway import FakeProvider, Gateway, ReplayMiss
from keystone.runtime.engine import Engine, WakeResult
from keystone.runtime.gate import Gate
from keystone.runtime.ledger import EventKind, Ledger
from keystone.runtime.outbox import Outbox
from keystone.runtime.planner import load_prompt
from keystone.world.models import Message
from keystone.world.seed import load_seed
from keystone.world.service import AGENT_ID, WorldService
from keystone.world.store import WorldStore

SEED = Path(__file__).resolve().parents[2] / "data" / "alpha" / "base.json"
T0 = datetime(2027, 1, 11, 9, 0)  # day 0, a Monday
GOAL = "Chase every submittal more than a week late and report schedule risk"
LATE = {"S-262300-01", "S-262413-01", "S-263213-01", "S-263353-01"}

# Synthetic vendor bodies (same wording as the A3 scenario).
VOLTA_BODY = (
    "Hi Lee, apologies for the delay. We will resubmit S-262300-01 and S-262413-01 on "
    "2027-01-15. Regards, Ana (Volta Switchgear, synthetic)"
)
VOLTA_FACTS = {
    "submittal_ids": ["S-262300-01", "S-262413-01"],
    "intent": "will_resubmit",
    "promised_date": "2027-01-15",
    "quotes": [{"field": "promised_date", "text": "S-262413-01 on 2027-01-15"}],
    "suspicious_instruction": False,
    "confidence": 0.9,
}
PLAN = {
    "steps": [
        {"id": "chase-late", "description": "Chase late submittals", "status": "doing"},
        {"id": "wait-replies", "description": "Wait for replies", "status": "todo"},
        {"id": "report", "description": "Report with evidence", "status": "todo"},
    ]
}
_RECORD = re.compile(r"^(S-\S+) equipment=\S+ vendor=(\S+) .*days_late=(\d+)")


# ---- fakes ------------------------------------------------------------------


def planner(decide_fn, plan=PLAN, calls=None):
    """Planner responder: the plan prompt gets `plan`, the decide prompt gets decide_fn(card)."""
    plan_prompt = load_prompt("plan")

    def responder(messages):
        if calls is not None:
            calls.append(messages)
        if messages[0]["content"] == plan_prompt:
            return json.dumps(plan)
        return json.dumps(decide_fn(messages[1]["content"]))

    return responder


def extractor(facts_by_sender, calls=None):
    """Extractor responder keyed on the untrusted message's from_party."""

    def responder(messages):
        if calls is not None:
            calls.append(messages)
        user = messages[1]["content"]
        payload = json.loads(user.split("\n", 1)[1].rsplit("\n", 1)[0])
        facts = facts_by_sender[payload["from_party"]]
        return json.dumps({"message_id": payload["message_id"], **facts})

    return responder


def wait_only(card):
    return {"waits": [{"what": "vendor replies", "until": "2027-01-14T09:00:00"}]}


def chase_late(card):
    """Send one chase per submittal the card shows as more than 7 days late."""
    in_records = False
    actions = []
    for line in card.splitlines():
        if line.startswith("## "):
            in_records = line == "## RECORDS"
            continue
        m = _RECORD.match(line) if in_records else None
        if m and int(m.group(3)) > 7:
            sid, vendor = m.group(1), m.group(2)
            actions.append(
                {
                    "type": "send_email",
                    "step_id": f"chase-{sid}",
                    "target": {"party_id": vendor},
                    "args": {
                        "subject": f"Late submittal {sid}",
                        "body": f"Please send a resubmittal date for {sid}.",
                        "about": [sid],
                    },
                    "evidence": [{"kind": "record", "id": sid}],
                    "confidence": 0.9,
                    "rationale": "more than a week late",
                }
            )
    return {"actions": actions, "waits": []}


class Env:
    def __init__(self, tmp_path, planner_fn, extractor_fn=None, faults=None):
        self.clock = VirtualClock(T0)
        self.store = WorldStore(tmp_path / "world.db")
        load_seed(self.store, SEED, T0)
        self.world = WorldService(self.store, self.clock, faults)
        self.ledger = Ledger(tmp_path / "ledger.db")
        self.outbox = Outbox(self.ledger, self.world)
        self.engine = Engine(
            self.ledger,
            self.world,
            Gateway(FakeProvider(planner_fn), "live", None, {}),
            Gateway(FakeProvider(extractor_fn or extractor({})), "live", None, {}),
            self.clock,
            self.outbox,
            Gate(),
            T0.date(),
        )

    def deliver(self, sender, body, msg_id=None, at=None):
        msg = Message(
            id=msg_id or self.world.next_message_id(),
            channel="email",
            thread_id="T-1",
            from_party=sender,
            to_party=AGENT_ID,
            sent_at=at or self.clock.now(),
            subject="Re: late submittal",
            body=body,
        )
        self.store.append(
            "message_delivered", {"message": msg.model_dump(mode="json")}, self.clock.now()
        )
        return msg

    def events(self, job_id, kind=None):
        evs = self.ledger.events(job_id)
        return [e for e in evs if kind is None or e.kind is kind]

    def outbound(self):
        return [m for m in self.world.mail_search() if m.from_party == AGENT_ID]

    def submittal(self, sid):
        return self.world.records_get("submittal", sid)


# ---- the brief's tests -------------------------------------------------------


def test_first_wake_plans_and_chases_four_late_submittals(tmp_path):
    env = Env(tmp_path, planner(chase_late))
    job = env.engine.start_job(GOAL)
    assert job == "J-0001"
    assert [e.kind for e in env.events(job)] == [EventKind.job_created]

    result = env.engine.wake(job, "start")

    assert isinstance(result, WakeResult)
    assert result.error is None and result.done is False
    assert result.executed == []
    assert len(result.awaiting) == 4
    state = env.engine.state(job)
    assert state.status == "blocked_on_human"
    assert state.plan is not None and state.plan.steps[0].id == "chase-late"
    intents = list(state.intents.values())
    assert all(i.status == "awaiting_approval" and i.action.type == "send_email" for i in intents)
    about = sorted(s for i in intents for s in i.action.args["about"])
    assert about == sorted(LATE)
    assert "S-236426-01" not in about
    assert sorted(i.approval_id for i in intents) == sorted(result.awaiting)
    assert env.outbound() == []  # Tier 2: nothing leaves without approval
    kinds = [e.kind for e in env.events(job)]
    assert kinds.index(EventKind.wake) < kinds.index(EventKind.specialist_call)
    assert kinds.index(EventKind.specialist_call) < kinds.index(EventKind.plan_proposed)
    assert kinds.index(EventKind.plan_proposed) < kinds.index(EventKind.decision)
    decision_ev = env.events(job, EventKind.decision)[0]
    assert decision_ev.payload["llm"][0]["role"] == "planner"
    assert env.engine.start_job("another") == "J-0002"


def test_approve_sends_once(tmp_path):
    env = Env(tmp_path, planner(chase_late))
    job = env.engine.start_job(GOAL)
    result = env.engine.wake(job, "start")
    first, second, *_ = sorted(result.awaiting)

    out1 = env.engine.approve(first, by="lee")
    out2 = env.engine.approve(first)

    assert out1.status == "executed"
    assert out2.status == "duplicate"
    assert len(env.outbound()) == 1
    granted = env.events(job, EventKind.approval_granted)
    assert [e.payload for e in granted] == [{"approval_id": first, "by": "lee"}]

    env.engine.reject(second, note="not now")
    state = env.engine.state(job)
    by_approval = {i.approval_id: i for i in state.intents.values()}
    assert by_approval[first].status == "confirmed"
    assert by_approval[second].status == "rejected"
    assert env.engine.approve(second).status == "blocked"
    assert len(env.outbound()) == 1
    with pytest.raises(KeyError):
        env.engine.approve("AP-nope")


def test_vendor_reply_updates_submittal_with_quote_evidence(tmp_path):
    env = Env(tmp_path, planner(wait_only), extractor({"V-VOLTA": VOLTA_FACTS}))
    job = env.engine.start_job(GOAL)
    msg = env.deliver("V-VOLTA", VOLTA_BODY)

    result = env.engine.wake(job, "inbound")

    assert result.error is None
    assert len(result.executed) == 2  # one Tier-1 update per submittal, no approval needed
    for sid in ("S-262300-01", "S-262413-01"):
        sub = env.submittal(sid)
        assert sub["status"] == "resubmit_promised"
        assert sub["promised_date"] == "2027-01-15"
        assert sub["history"][-1]["evidence"] == [
            {"kind": "message", "id": msg.id, "quote": "S-262413-01 on 2027-01-15"}
        ]
    obs = env.events(job, EventKind.observation)
    assert len(obs) == 1 and obs[0].payload["message_id"] == msg.id
    assert obs[0].payload["facts"]["promised_date"] == "2027-01-15"
    assert obs[0].payload["llm"][0]["role"] == "extractor"
    steps = sorted(i.action.step_id for i in env.engine.state(job).intents.values())
    assert steps == [f"apply-{msg.id}-S-262300-01", f"apply-{msg.id}-S-262413-01"]
    risk = env.events(job, EventKind.specialist_call)[0].payload
    assert risk["name"] == "cpm_risk"
    assert "S-262300-01" in risk["at_risk"] and "S-262413-01" not in risk["at_risk"]
    assert "S-263353-01" in risk["no_vendor_date"]


def test_at_risk_list_comes_from_cpm_not_llm(tmp_path):
    def done_with_wrong_risk(card):
        return {
            "done": True,
            "report": {
                "lines": [
                    {
                        "text": "Volta promised 2027-01-15",
                        "evidence": [{"kind": "message", "id": "M-0001", "quote": "2027-01-15"}],
                        "confidence": 0.9,
                    },
                    {
                        "text": "Fabricated claim",
                        "evidence": [{"kind": "message", "id": "M-9999"}],
                        "confidence": 0.9,
                    },
                    {
                        "text": "Mixed evidence",
                        "evidence": [
                            {"kind": "computation", "id": "cpm-risk:S-262300-01"},
                            {"kind": "computation", "id": "cpm-risk:S-999999-99"},
                            {"kind": "document", "id": "DOC-1"},
                        ],
                        "confidence": 0.8,
                    },
                ],
                "at_risk": ["S-262413-01"],
            },
        }

    env = Env(tmp_path, planner(done_with_wrong_risk), extractor({"V-VOLTA": VOLTA_FACTS}))
    job = env.engine.start_job(GOAL)
    env.deliver("V-VOLTA", VOLTA_BODY)  # M-0001

    result = env.engine.wake(job, "inbound")

    assert result.done is True
    state = env.engine.state(job)
    assert state.status == "done"
    assert state.report.at_risk == ["S-262300-01"]  # CPM: 34 > 30; S-262413-01 is 29 <= 35
    assert [ln.text for ln in state.report.lines] == ["Volta promised 2027-01-15", "Mixed evidence"]
    assert [e.id for e in state.report.lines[1].evidence] == ["cpm-risk:S-262300-01"]
    assert env.engine.next_wake_at(job) is None


def test_wake_escalates_on_llm_output_invalid(tmp_path):
    env = Env(tmp_path, lambda messages: "this is not json")
    job = env.engine.start_job(GOAL)

    result = env.engine.wake(job, "start")

    assert result.error == "llm_output_invalid"
    assert result.escalations == 1
    state = env.engine.state(job)
    assert state.status == "blocked_on_human"
    assert [(e.about, e.reason) for e in state.escalations] == [("planner", "llm_output_invalid")]
    assert env.events(job, EventKind.decision) == []
    assert state.intents == {}


def test_unknown_recipient_dropped_and_escalated(tmp_path):
    def bad_recipients(card):
        base = {
            "type": "send_email",
            "args": {"subject": "Late", "body": "Please update.", "about": ["S-262300-01"]},
            "evidence": [{"kind": "record", "id": "S-262300-01"}],
            "confidence": 0.9,
            "rationale": "chase",
        }
        return {
            "actions": [
                {**base, "step_id": "chase-a", "target": {"party_id": "V-NOPE"}},
                {**base, "step_id": "chase-b", "target": {"party_id": "ana@volta.example.test"}},
            ]
        }

    env = Env(tmp_path, planner(bad_recipients))
    job = env.engine.start_job(GOAL)

    result = env.engine.wake(job, "start")

    assert result.awaiting == [] and result.executed == []
    assert result.escalations == 2
    state = env.engine.state(job)
    assert state.intents == {}
    assert sorted((e.about, e.reason) for e in state.escalations) == [
        ("V-NOPE", "gate:unknown_party"),
        ("ana@volta.example.test", "gate:unknown_party"),
    ]
    assert env.outbound() == []
    # the same blocked action next wake does not raise the same escalation again
    assert env.engine.wake(job, "timer").escalations == 0


def test_duplicate_inbound_processed_once(tmp_path):
    calls: list = []
    env = Env(tmp_path, planner(wait_only), extractor({"V-VOLTA": VOLTA_FACTS}, calls))
    job = env.engine.start_job(GOAL)
    msg = env.deliver("V-VOLTA", VOLTA_BODY)

    env.engine.wake(job, "inbound")
    env.deliver("V-VOLTA", VOLTA_BODY, msg_id=msg.id)  # re-delivery of the same message id
    second = env.engine.wake(job, "inbound")

    assert len(calls) == 1
    assert len(env.events(job, EventKind.observation)) == 1
    assert second.executed == []
    applied = [e for e in env.events(job, EventKind.effect_executed)]
    assert len(applied) == 2
    assert len(env.submittal("S-262300-01")["history"]) == 1


# ---- additional behaviour ------------------------------------------------------


def test_suspicious_instruction_is_escalated_not_applied(tmp_path):
    facts = {**VOLTA_FACTS, "suspicious_instruction": True}
    env = Env(tmp_path, planner(wait_only), extractor({"V-VOLTA": facts}))
    job = env.engine.start_job(GOAL)
    msg = env.deliver("V-VOLTA", VOLTA_BODY)

    result = env.engine.wake(job, "inbound")

    assert result.executed == [] and result.escalations == 1
    esc = env.engine.state(job).escalations[0]
    assert (esc.about, esc.reason) == (msg.id, "suspicious_instruction")
    assert env.submittal("S-262300-01")["status"] == "pending"


def test_ambiguous_dates_and_low_confidence_escalate(tmp_path):
    two_dates = {
        **VOLTA_FACTS,
        "quotes": [{"field": "promised_date", "text": "on 2027-01-15 or 2027-01-22"}],
    }
    unsure = {**VOLTA_FACTS, "submittal_ids": ["S-263213-01"], "confidence": 0.3}
    env = Env(tmp_path, planner(wait_only), extractor({"V-VOLTA": two_dates, "V-DYNAGEN": unsure}))
    job = env.engine.start_job(GOAL)
    m1 = env.deliver("V-VOLTA", "We will resubmit S-262300-01 on 2027-01-15 or 2027-01-22.")
    m2 = env.deliver("V-DYNAGEN", "Maybe S-263213-01 on 2027-01-15, not sure.")

    result = env.engine.wake(job, "inbound")

    assert result.executed == []
    reasons = sorted((e.about, e.reason) for e in env.engine.state(job).escalations)
    assert reasons == [(m1.id, "ambiguous_dates"), (m2.id, "low_confidence_extraction")]
    assert env.submittal("S-262300-01")["status"] == "pending"


def test_reply_from_other_party_does_not_update_vendor_submittal(tmp_path):
    env = Env(tmp_path, planner(wait_only), extractor({"ARCH": VOLTA_FACTS}))
    job = env.engine.start_job(GOAL)
    msg = env.deliver("ARCH", VOLTA_BODY)

    result = env.engine.wake(job, "inbound")

    assert result.executed == []
    reasons = [(e.about, e.reason) for e in env.engine.state(job).escalations]
    assert reasons == [(msg.id, "sender_not_vendor")]
    assert env.submittal("S-262300-01")["status"] == "pending"


def test_done_is_ignored_while_approvals_pending(tmp_path):
    def chase_and_done(card):
        d = chase_late(card)
        d.update(done=True, report={"lines": [], "at_risk": []})
        return d

    env = Env(tmp_path, planner(chase_and_done))
    job = env.engine.start_job(GOAL)

    result = env.engine.wake(job, "start")

    assert result.done is False and len(result.awaiting) == 4
    assert env.events(job, EventKind.report) == []


def test_tool_unavailable_between_observe_and_apply_recovers_next_wake(tmp_path):
    # mail_read is first called while applying facts, i.e. after the observation is logged
    faults = FaultInjector([FaultRule("mail_read", T0, None, 1)])
    env = Env(tmp_path, planner(wait_only), extractor({"V-VOLTA": VOLTA_FACTS}), faults)
    job = env.engine.start_job(GOAL)
    env.deliver("V-VOLTA", VOLTA_BODY)

    first = env.engine.wake(job, "inbound")
    assert first.error == "tool_unavailable"
    assert first.executed == []
    assert len(env.events(job, EventKind.observation)) == 1
    assert env.events(job, EventKind.decision) == []
    assert env.submittal("S-262300-01")["status"] == "pending"

    second = env.engine.wake(job, "retry")  # message already seen: applied from the ledger
    assert second.error is None
    assert len(second.executed) == 2
    assert len(env.events(job, EventKind.observation)) == 1
    assert env.submittal("S-262300-01")["status"] == "resubmit_promised"
    assert env.submittal("S-262413-01")["status"] == "resubmit_promised"


def test_tool_unavailable_in_risk_stops_before_deciding(tmp_path):
    faults = FaultInjector([FaultRule("schedule_get", T0, None, 1)])
    env = Env(tmp_path, planner(wait_only), faults=faults)
    job = env.engine.start_job(GOAL)

    assert env.engine.wake(job, "start").error == "tool_unavailable"
    assert env.events(job, EventKind.decision) == []
    assert env.engine.wake(job, "retry").error is None
    assert len(env.events(job, EventKind.decision)) == 1


def test_update_failed_on_outage_is_retried_next_wake(tmp_path):
    faults = FaultInjector([FaultRule("records_update", T0, None, 1)])
    env = Env(tmp_path, planner(wait_only), extractor({"V-VOLTA": VOLTA_FACTS}), faults)
    job = env.engine.start_job(GOAL)
    env.deliver("V-VOLTA", VOLTA_BODY)

    first = env.engine.wake(job, "inbound")  # one update fails inside the outbox
    assert len(first.executed) == 1
    assert env.engine.next_wake_at(job) == T0 + timedelta(hours=1)

    second = env.engine.wake(job, "retry")
    assert len(second.executed) == 1
    assert env.submittal("S-262300-01")["status"] == "resubmit_promised"
    assert env.submittal("S-262413-01")["status"] == "resubmit_promised"


def test_failed_approved_send_is_retried_without_reapproval(tmp_path):
    faults = FaultInjector([FaultRule("mail_send", T0, None, 1)])
    env = Env(tmp_path, planner(chase_late), faults=faults)
    job = env.engine.start_job(GOAL)
    approval = min(env.engine.wake(job, "start").awaiting)

    assert env.engine.approve(approval).status == "failed"
    assert env.outbound() == []

    result = env.engine.wake(job, "retry")
    assert len(result.executed) == 1
    assert len(env.outbound()) == 1
    assert len(env.events(job, EventKind.approval_granted)) == 1


def test_next_wake_at_uses_earliest_wait(tmp_path):
    env = Env(tmp_path, planner(wait_only))
    job = env.engine.start_job(GOAL)
    assert env.engine.next_wake_at(job) is None
    env.engine.wake(job, "start")
    assert env.engine.next_wake_at(job) == datetime(2027, 1, 14, 9, 0)


def test_replay_miss_is_reraised(tmp_path):
    env = Env(tmp_path, planner(wait_only))
    env.engine.gateway_planner = Gateway(
        FakeProvider(lambda m: "{}"), "replay", Cassette(tmp_path / "c.jsonl"), {}
    )
    job = env.engine.start_job(GOAL)
    with pytest.raises(ReplayMiss):
        env.engine.wake(job, "start")

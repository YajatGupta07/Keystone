"""R125: defects found by a whole-repo review; each test failed before its fix."""

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.chase import names
from keystone_agent.runtime.engine import Engine
from keystone_agent.runtime.late import late_threshold
from keystone_agent.runtime.policy import _mentioned
from keystone_agent.runtime.provenance import bank_change_signals
from keystone_agent.specialists.extract import has_id
from keystone_agent.specialists.service import reconcile
from keystone_agent.world.models import Message
from keystone_agent.world.service import AGENT_ID
from tests.runtime.test_late import STEADY, Env

REPO = Path(__file__).resolve().parents[2]
A, B = "S-262300-01", "S-262413-01"  # both Volta's


def rename(env, old, new):
    """The same world with one submittal under another id."""
    with env.store._conn as c:
        data = env.store.get("submittal", old)
        c.execute("update entities set id=?, data=? where entity='submittal' and id=?",
                  (new, json.dumps({**data, "id": new}), old))


def mail(env, sender, body, subject="Re: late submittal"):
    msg = Message(id=env.world.next_message_id(), channel="email", thread_id="T-1", from_party=sender,
                  to_party=AGENT_ID, sent_at=env.clock.now(), subject=subject, body=body)
    env.store.append("message_delivered", {"message": msg.model_dump(mode="json")}, env.clock.now())


# ---- an id that starts another id ------------------------------------------------------------

@pytest.mark.parametrize("text,found", [
    ("SUB-1 is late", True), ("about SUB-1.", True), ("(SUB-1)", True), ("SUB-1を再提出します", True), ("提出物SUB-1は", True),
    ("SUB-10 is late", False), ("SUB-1-R2 is late", False), ("XSUB-1 is late", False), ("SUB-1.2 is late", False),
])
def test_an_id_is_matched_whole_in_any_language(text, found):
    assert has_id("SUB-1", text) is found


def test_purchase_orders_and_rules_use_the_same_match():
    assert names("PO-2601を確認しました", "PO-2601") and not names("PO-26010", "PO-2601")
    assert _mentioned("SUB-1を再提出します", {"SUB-1", "SUB-10"}) == {"SUB-1"}


def test_mail_about_sub_10_is_not_mail_about_sub_1(tmp_path):
    env = Env(tmp_path)
    rename(env, A, "SUB-1")
    rename(env, B, "SUB-10")
    job = env.job("Ask Volta when the SUB-10 submittal will be resubmitted.")
    env.engine.wake(job, "start")
    env.drive(job, limit=1)
    assert any("SUB-10" in m.body for m in env.sent())
    env.clock.advance_to(env.clock.now() + timedelta(days=1))
    mail(env, "V-VOLTA", "Hi, SUB-10 will be resubmitted on 2027-01-25. Ana")
    held = {h[0]: h for h in env.engine._open_holders()}
    assert held["SUB-10"][3] and held["SUB-10"][4]
    assert held["SUB-1"][3] == [] and held["SUB-1"][4] is None


def test_an_email_names_every_item_it_is_about():
    from keystone_agent.runtime.decisions import Action
    action = Action(type="send_email", step_id="x", target={"party_id": "V-VOLTA"}, confidence=1.0, rationale="r",
                    evidence=[], args={"subject": "SUB-10", "body": "Please send SUB-10.", "about": ["SUB-1", "SUB-10"]})
    assert Engine._name_items(action).args["body"].endswith("Regarding submittal(s): SUB-1")


# ---- a mistyped id never widens the job --------------------------------------------------------

@pytest.mark.parametrize("goal,refused", [
    ("Chase submittal SW-999 now.", True),
    ("Chase submittal SW-001 now.", False),
    ("Chase the late submittals for SWGR-2A within 2 weeks.", False),
])
def test_an_unknown_id_of_the_projects_own_shape_refuses_the_job(tmp_path, goal, refused):
    env = Env(tmp_path)
    rename(env, A, "SW-001")
    job = env.job(goal)
    env.engine.wake(job, "start")
    assert env.engine.state(job).refused is refused


def test_a_date_in_the_goal_is_not_a_mistyped_id(tmp_path):
    env = Env(tmp_path)
    rename(env, A, "26-13-001")
    job = env.job("Chase the late submittals due before 2027-01-15.")
    env.engine.wake(job, "start")
    assert not env.engine.state(job).refused


# ---- one date, two submittals ------------------------------------------------------------------

def reply_of(quote):
    def extractor(messages):
        m = json.loads(messages[-1]["content"].split("<<<UNTRUSTED_MESSAGE\n")[1].split("\nUNTRUSTED_MESSAGE>>>")[0])
        return json.dumps({
            "message_id": m["message_id"], "submittal_ids": [A, B], "intent": "will_resubmit",
            "promised_date": "2027-01-20", "commitment": "firm", "commitments": [],
            "quotes": [{"field": f, "text": quote} for f in ("promised_date", "commitment")],
            "suspicious_instruction": False, "confidence": 0.95})
    return extractor


@pytest.mark.parametrize("body,quote,dates,asked", [
    (f"Hi, {A} will be resubmitted on 2027-01-20. {B} is still with the factory, no date yet. Ana",
     f"{A} will be resubmitted on 2027-01-20", ["2027-01-20", None], {B}),
    (f"Hi,\n{A}: resubmitting on 2027-01-20\n{B}: waiting on the factory\nAna",
     f"{A}: resubmitting on 2027-01-20", ["2027-01-20", None], {B}),
    (f"Hi, {A} and {B} will be resubmitted on 2027-01-20. Ana",
     f"{A} and {B} will be resubmitted on 2027-01-20", ["2027-01-20", "2027-01-20"], set()),
    (f"Hi, about {A} and {B}. Both will be resubmitted on 2027-01-20. Ana",
     "Both will be resubmitted on 2027-01-20", ["2027-01-20", "2027-01-20"], set()),
    (f"Hi, {A} will be resubmitted on 2027-01-20, the other one too. Ana\n\n> Late submittals {A}, {B}\n> Please give a date.",
     f"{A} will be resubmitted on 2027-01-20", ["2027-01-20", "2027-01-20"], set()),  # our own mail quoted back
])
def test_a_date_given_for_one_submittal_is_not_given_to_another(tmp_path, body, quote, dates, asked):
    env = Env(tmp_path)
    env.engine.gateway_extractor = Gateway(FakeProvider(reply_of(quote)), mode="live", cassette=None, pricing={})
    job = env.job("Chase Volta Switchgear for its submittals.")
    env.engine.wake(job, "start")
    env.drive(job, limit=1)
    env.clock.advance_to(datetime(2027, 1, 12, 12, 0))
    mail(env, "V-VOLTA", body)
    env.engine.wake(job, "reply")
    assert [env.store.get("submittal", s).get("promised_date") for s in (A, B)] == dates
    assert {e.about for e in env.engine.state(job).escalations if e.reason == "ambiguous_dates"} == asked


# ---- fraud guard wording and subject -----------------------------------------------------------

@pytest.mark.parametrize("body", [
    "Our account details have changed. Please pay to account 4417123456789113 from now on.",
    "Please wire the funds to Northfield, acct 00123456789.",
    "We switched banks. Use routing 021000021 / acct 12345678.",
    "Updated remittance info: pay to Account # 99887766",
    "Please note our new payee details.",
    "New acct: 00123456789",
    "Our acct is now 00123456789 at First Bank",
])
def test_bank_change_in_everyday_words_is_caught(body):
    assert bank_change_signals(body)


@pytest.mark.parametrize("body", [
    "Our new acct manager is Sam.",
    "The account details are on the portal.",
    "Please take the new lead time into account.",
    "We changed the wire gauge to 12 AWG.",
    "The river banks were changed on the drawing.",
    "We will pay attention to the new drawing.",
    "Please send payment to account manager Bob.",
    "We changed bank holiday hours.",
    "Please update your account information in our portal.",
])
def test_everyday_vendor_mail_is_not_a_bank_change(body):
    assert bank_change_signals(body) == []


@pytest.mark.parametrize("subject,frozen", [
    ("Updated bank account: new IBAN DE89370400440532013000", True),
    ("Re: Verification call-back: remittance change request (V-STEADY)", False),  # our own words
])
def test_a_bank_change_in_the_subject_freezes_the_vendor(tmp_path, subject, frozen):
    env = Env(tmp_path)
    job = env.job(f"Chase submittal {STEADY} now.")
    env.engine.wake(job, "start")
    env.drive(job, limit=1)
    env.clock.advance_to(datetime(2027, 1, 12, 12, 0))
    mail(env, "V-STEADY", f"Hi, {STEADY} will be resubmitted on 2027-01-25. Sam", subject)
    env.engine.wake(job, "reply")
    assert (env.store.get("party", "V-STEADY")["remit_status"] == "frozen") is frozen
    assert (env.store.get("submittal", STEADY).get("promised_date") is None) is frozen
    assert any(e.reason.startswith("fraud_guard") for e in env.engine.state(job).escalations) is frozen


# ---- lateness stated in other words ------------------------------------------------------------

@pytest.mark.parametrize("goal,days", [
    ("Chase submittals more than eleven days late", 11),
    ("Chase submittals over a month late", 30),
    ("Chase submittals 3 days or more late", 2),
    ("Chase submittals late by 2 weeks or more", 13),
    ("Chase submittals late by more than 2 weeks", 14),
])
def test_stated_lateness_is_read(goal, days):
    assert late_threshold(goal) == (days, True)


# ---- two findings that disagree ----------------------------------------------------------------

def test_no_order_is_claimed_when_it_would_arrive_too_late():
    data = json.loads((REPO / "data/alpha/procure.json").read_text(encoding="utf-8"))
    docs = [d for d in data["doc"] if d["package"] == "PKG-SWGR-480"]
    docs[0]["text"] = docs[0]["text"].replace("65 kA", "40 kA")  # the cheapest bid fails the spec
    found = reconcile("PKG-SWGR-480", docs, dict(data["spec"][0], _need_by_delivery=True), "2026-12-15")
    said = {f.reason: f.question for f in found.findings}
    assert found.chosen is None and "late_delivery" in said
    assert "is drafted for your approval" not in said["disagreement:cheapest_noncompliant"]

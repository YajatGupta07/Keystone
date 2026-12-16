"""A person answers one of the job's questions: recorded once, and the general agent acts on it."""

import json

import pytest

from keystone_agent.harness.simulation import Simulation
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.gate import no_items
from tests.runtime.test_general import EMPTY, ROOT, email, scenario, sections


def simulation(tmp_path, cards):
    """The agent gives up until a person's answer is on its card, then writes the email."""

    def respond(messages):
        system, card = messages[0]["content"], messages[-1]["content"]
        if "Compile it into one JobSpec" in system:
            return json.dumps({"primitive": "unsupported", "reason": "no playbook"})
        cards.append(card)
        if "lift plan is LP-7" not in card:
            return json.dumps({**EMPTY, "give_up": "The lift plan number is not on file."})
        if "INTENTS" in card and "step=ask" in card:
            return json.dumps({**EMPTY, "done": True, "report": {"lines": [], "at_risk": []}})
        ask = email("ask")
        ask["args"]["body"] = "Please confirm the dates for SWGR-2A.\n\nRegards,\n[Your Name]"
        return json.dumps({**EMPTY, "actions": [ask]})

    gw = Gateway(FakeProvider(respond), mode="live", cassette=None, pricing={})
    sim = Simulation(scenario(), tmp_path, gw, gw, repo_root=ROOT)
    sim.start_job()
    sim.step_until(until_quiet=True)
    return sim


def test_an_answer_sets_a_stuck_general_job_going_again(tmp_path):
    cards = []
    sim = simulation(tmp_path, cards)
    state = sim.engine.state(sim.job_id)
    assert state.status == "blocked_on_human" and state.refused
    assert all("ANSWERS" not in c for c in cards)  # recordings made before this still match
    (ref,) = state.escalation_refs
    assert sim.answer(ref, "the lift plan is LP-7", by="lee")
    sim.step_until(until_quiet=True)
    (answers,) = (v for k, v in sections(cards[-1]).items() if k.startswith("ANSWERS FROM THE PROJECT TEAM"))
    assert "lee answered: the lift plan is LP-7" in " ".join(answers)
    state = sim.engine.state(sim.job_id)
    (intent,) = state.intents.values()
    assert intent.status == "awaiting_approval"  # an answer never approves a send
    assert intent.action.args["body"].rstrip().endswith("Regards,\nKeystone")
    with pytest.raises(ValueError, match="already answered"):
        sim.answer(ref, "LP-8")
    sim.close()


def test_the_answer_survives_a_crash(tmp_path):
    cards = []
    sim = simulation(tmp_path, cards)
    (ref,) = sim.engine.state(sim.job_id).escalation_refs
    sim.answer(ref, "the lift plan is LP-7")
    sim.restart()
    sim.step_until(until_quiet=True)
    assert len(sim.awaiting_approvals()) == 1
    sim.close()


@pytest.mark.parametrize("ref,text", [("E-999", "x"), (None, "  ")])
def test_a_bad_answer_changes_nothing(tmp_path, ref, text):
    sim = simulation(tmp_path, [])
    before = len(sim.ledger.events(sim.job_id))
    with pytest.raises(ValueError, match="unknown question|empty"):
        sim.answer(ref or sim.engine.state(sim.job_id).escalation_refs[0], text)
    assert len(sim.ledger.events(sim.job_id)) == before
    sim.close()


@pytest.mark.parametrize("text", ["handle it by hand", "Take over."])
def test_taking_the_job_over_leaves_it_stopped(tmp_path, text):
    sim = simulation(tmp_path, [])
    (ref,) = sim.engine.state(sim.job_id).escalation_refs
    assert not sim.answer(ref, text)
    assert sim.engine.state(sim.job_id).refused
    sim.close()


def test_a_cancelled_job_never_acts_again(tmp_path):
    cards = []
    sim = simulation(tmp_path, cards)
    (ref,) = sim.engine.state(sim.job_id).escalation_refs
    sim.cancel(by="lee")
    seen = len(cards)
    assert not sim.answer(ref, "the lift plan is LP-7")
    sim.step_until()
    assert len(cards) == seen and not sim.awaiting_approvals()
    with pytest.raises(ValueError, match="cancelled"):
        sim.override_scope("go on")
    sim.close()


def test_a_question_about_the_vendors_own_quote_may_be_sent(tmp_path):
    from keystone_agent.runtime.decisions import Action

    sim = simulation(tmp_path, [])
    sim.store.append("entity_upsert", {"entity": "doc", "id": "DOC-Q-VOLTA", "data": {
        "id": "DOC-Q-VOLTA", "kind": "quote", "party_id": "V-VOLTA"}}, sim.clock.now())

    def ask(party):
        return Action.model_validate({**email("visit"), "target": {"party_id": party},
                                      "args": {"subject": "Visit", "body": "May we visit?", "about": ["DOC-Q-VOLTA"]}})

    assert not no_items(ask("V-VOLTA"), sim.world)
    assert no_items(ask("V-POLAR"), sim.world)  # another vendor's document is no reason to write
    sim.close()

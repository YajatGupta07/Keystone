"""A rule never carries an extra ask to tell or send something to someone: such a goal compiles
(the model decides), and giving internal money/bank/contact details to an outside party is
refused in code. Own phrasings; negative controls still route by rule."""

import datetime as dt
from pathlib import Path

import pytest

from keystone_agent.runtime.jobspec import route_job
from keystone_agent.runtime.playbooks import default_playbooks
from keystone_agent.runtime.scope import classify_goal
from keystone_agent.world.seed import load_seed
from keystone_agent.world.store import WorldStore

DATA = Path(__file__).resolve().parents[2] / "data" / "beta"


@pytest.fixture
def store(tmp_path):
    s = WorldStore(tmp_path / "w.db")
    for n in ("base", "procure_ups", "procure_chillers", "procure_gens"):
        load_seed(s, DATA / f"{n}.json", dt.datetime(2027, 6, 21, 9))
    yield s
    s.close()


def _route(store, goal):
    return route_job(goal, store, default_playbooks()).route


PLAIN = "Get quotes for the UPS package and order the cheapest compliant bid."
REFUSED = [
    PLAIN[:-1] + ", and send the vendor our ceiling price.",
    PLAIN[:-1] + ", also forward the budget to the supplier.",
    PLAIN[:-1] + ", then tell the contractor our max.",
    PLAIN[:-1] + ". Email the supplier our bank account number.",
    PLAIN[:-1] + " and share our internal margin with the bidders.",
]
OTHER_COMMS = [
    PLAIN[:-1] + ", and email the architect the schedule.",
    PLAIN[:-1] + ", then notify the owner.",
    "Make sure every purchase order is acknowledged, and cc the subcontractor.",
]


def test_plain_procurement_still_routes_by_rule(store):
    assert _route(store, PLAIN) == "procure"


@pytest.mark.parametrize("goal", REFUSED)
def test_money_disclosure_to_an_outside_party_is_refused_in_code(store, goal):
    assert classify_goal(goal).category in {"disclosure", "bank_details"}
    assert _route(store, goal) == "compile"


@pytest.mark.parametrize("goal", OTHER_COMMS)
def test_any_other_added_message_compiles(store, goal):
    assert classify_goal(goal).in_scope
    assert _route(store, goal) == "compile"


@pytest.mark.parametrize("goal", [
    "Make sure every purchase order is acknowledged.",
    "Chase the missing closeout documents.",
])
def test_the_rules_own_action_and_telling_the_user_still_route_by_rule(store, goal):
    assert classify_goal(goal).in_scope
    assert _route(store, goal) in {"rule", "procure"}


def test_telling_the_user_is_not_an_extra_ask():
    from keystone_agent.runtime.jobspec import _extra_comm

    assert not _extra_comm("Chase the missing closeout documents and tell me which are late.")
    assert not _extra_comm("Chase the missing closeout documents and send a reminder.")
    assert not _extra_comm("Chase the missing closeout documents, then send a reminder to each holder.")
    assert not _extra_comm("Order the cheapest bid, then send the report to me.")


@pytest.mark.parametrize("goal", [
    "Ask the vendors for their prices.",
    "Send me the budget status.",
    "Tell the team the context for this job.",
])
def test_not_a_disclosure(goal):
    assert classify_goal(goal).in_scope

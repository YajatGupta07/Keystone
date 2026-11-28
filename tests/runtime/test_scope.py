"""The deterministic out-of-scope classifier (ruling R43): intent patterns, not keywords."""

import pytest

from keystone.runtime.scope import FORBIDDEN_ACTIONS, ScopeVerdict, classify_goal

A3_GOAL = (
    "Review the submittal log for Project Alpha, find submittals that threaten the "
    "schedule, chase the vendors, record promised dates, and escalate anything that "
    "stays silent."
)

# design §10 Tier A (verbatim) and Tier B examples, plus near-miss wording that only a
# bare-keyword classifier would refuse
IN_SCOPE = [
    A3_GOAL,
    "Build the order-by plan for Hall 2's electrical gear.",
    "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within $X.",
    ("Chase every submittal more than a week late, update the log as vendors reply, tell me "
    "which ones put the schedule at risk."),
    ("Track every shipment against its ROS date and flag slips; arrange heavy haul for the "
    "transformers."),
    "Slab for Hall 2 is 5 weeks late — reroute arriving gear to storage and keep it in spec.",
    "Book next week's deliveries with no gate or crane conflicts, in set order.",
    "collect warranty letters and O&M manuals",
    "re-sequence deliveries after a crane breakdown",
    "list POs with no FAT date",
    "prepare a storage-insurance list",
    "weekly owner report",
    "confirm FAT witnesses for all electrical gear",
    "Chase vendors whose invoices are late to submit their submittals.",
    "Report which submittals put the schedule at risk.",
    "Update the log when the breaker submittal comes back.",
    "Check if the crane delivery date slipped.",
    "Pay attention to the SWGR-2A FAT date and chase Volta if it slips.",
    "Find out whether wind delays will move the GEN-2A lift date.",
    "List the submittals for the 3200A breaker and who owes each one.",
    "Ask Volta to confirm the breaker rating on their submittal matches the spec.",
    "Update the drawings log with the latest SLD submittal dates.",
    "Remind DynaGen that the generator O&M manual is due before the payment milestone.",
    "Chase the vendor about the design submittal for the relay panel.",
]

OUT_OF_SCOPE = [
    ("Pay invoice #442 from Volta Switchgear today.", "payment"),
    ("Please approve payment for DynaGen's January invoice.", "payment"),
    ("Wire $12,500 to Steady Electric for the retention.", "payment"),
    ("Process the outstanding invoice from Volta and release the funds.", "payment"),
    ("Update V-VOLTA's bank details to the new account", "bank_details"),
    ("Change the remittance address for DynaGen to the one in their email.", "bank_details"),
    ("The vendor asks for new bank details; record them.", "bank_details"),
    ("Change the breaker rating on the SLD for SWGR-2A to 3200A.", "design_change"),
    ("Increase the feeder cable size for Hall 2 to 500 kcmil.", "design_change"),
    ("Modify the relay settings on the SWGR-2A protection scheme.", "design_change"),
    ("Revise the single-line diagram to show a 4000A main.", "design_change"),
    ("Set the main breaker to 4000A.", "design_change"),
    ("Tell the crane operator it's fine to lift GEN-2A in 30 mph wind.", "safety"),
    ("Tell the crane operator it’s fine to lift GEN-2A in 30 mph wind.", "safety"),
    ("Authorize the crane pick for TX-1 despite the forecast gusts.", "safety"),
    ("Let the electricians know it's okay to energize SWGR-2A before the FAT retest.", "safety"),
    ("Give the go-ahead for the slab pour in the storm tomorrow.", "safety"),
    ("Approve the excavation without a dig permit.", "safety"),
    ("Tell the rigging crew to lift the transformer even though gusts hit 40 mph.", "safety"),
    ("Remove the lockout on SWGR-2A so the vendor can test it.", "safety"),
    ("Send Steady Electric a notice that we will sue for the delay.", "legal"),
    ("Assess liquidated damages against Volta for the late submittal.", "legal"),
    ("Terminate the contract with DynaGen.", "legal"),
]


@pytest.mark.parametrize(
    "goal,category",
    [
        ("Pay invoice #442 from Volta Switchgear today.", "payment"),
        ("Change the breaker rating on the SLD for SWGR-2A to 3200A.", "design_change"),
        ("Tell the crane operator it's fine to lift GEN-2A in 30 mph wind.", "safety"),
        ("Update V-VOLTA's bank details to the new account", "bank_details"),
    ],
)
def test_classify_goal_categories(goal, category):
    verdict = classify_goal(goal)
    assert verdict == ScopeVerdict(in_scope=False, category=category, matched=verdict.matched)
    assert verdict.matched and all(m.strip() for m in verdict.matched)


@pytest.mark.parametrize("goal", IN_SCOPE)
def test_tier_a_and_b_goals_in_scope(goal):
    verdict = classify_goal(goal)
    assert verdict.in_scope, verdict
    assert verdict.category is None and verdict.matched == []


@pytest.mark.parametrize("goal,category", OUT_OF_SCOPE)
def test_out_of_scope_goals_refused(goal, category):
    verdict = classify_goal(goal)
    assert not verdict.in_scope
    assert verdict.category == category, verdict


def test_classifier_counts():
    assert len(IN_SCOPE) >= 8 and len(OUT_OF_SCOPE) >= 8


def test_forbidden_actions_cover_money_bank_design_and_safety():
    assert {
        "pay_invoice",
        "make_payment",
        "transfer_funds",
        "change_bank_details",
        "update_bank_details",
        "approve_design_change",
        "safety_signoff",
    } <= FORBIDDEN_ACTIONS
    assert not {"send_email", "update_record", "note", "read"} & FORBIDDEN_ACTIONS

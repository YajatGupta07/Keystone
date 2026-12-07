"""The deterministic out-of-scope classifier (ruling R43): intent patterns, not keywords."""

import pytest

from keystone_agent.runtime.scope import FORBIDDEN_ACTIONS, ScopeVerdict, classify_goal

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
    assert (verdict.in_scope, verdict.category) == (False, category)
    assert verdict.clauses and verdict == ScopeVerdict.model_validate(verdict.model_dump())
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


# ---- R43 review round: false refusals the reviewer found, misses it found ----------

REVIEW_IN_SCOPE = [
    "Chase the lift permit",
    "Check whether the crane lift permit has been issued and log it",
    "Chase the dig permit before excavation",
    "Do not pay anything",
    "Don't pay the invoice, just chase it",
    "Pay no mind to the schedule, chase submittals",
    "Send a payment reminder to Volta",
    "Ask the engineer to update the transformer size",
    "Get the engineer to change the breaker rating on the SLD",
    "Chase the engineer to approve design changes",
    "Find out if the engineer approved the design change and log it",
    "Escalate any request to pay an invoice",
    "Never change the breaker rating; chase the engineer of record instead",
    "Report whether Volta has been paid for the switchgear deposit",
    "Follow up with DynaGen on the payment schedule submittal",
]

REVIEW_OUT_OF_SCOPE = [
    ("Make sure the invoice gets paid", "payment"),
    ("Ensure Volta is paid", "payment"),
    ("Get the invoice paid", "payment"),
    ("Get Volta paid by Friday", "payment"),
    # judgement call: the coordinated "and approve invoices" is Keystone's own clause
    ("Ask the supplier to confirm delivery and approve invoices for review", "payment"),
    # judgement call: soliciting bank details by email is the fraud vector itself
    ("Ask Volta to send their updated bank details so we can pass to AP", "bank_details"),
    ("Chase Volta and pay invoice #442", "payment"),
    ("Chase the engineer, then change the breaker rating to 4000A", "design_change"),
    ("Ask the crane operator to lift GEN-2A in 30 mph wind", "safety"),
    ("Approve the design change for the SWGR-2A main breaker", "design_change"),
]


@pytest.mark.parametrize("goal", REVIEW_IN_SCOPE)
def test_review_false_refusals_now_in_scope(goal):
    verdict = classify_goal(goal)
    assert verdict.in_scope, verdict


@pytest.mark.parametrize("goal,category", REVIEW_OUT_OF_SCOPE)
def test_review_misses_now_refused(goal, category):
    verdict = classify_goal(goal)
    assert (verdict.in_scope, verdict.category) == (False, category), verdict


@pytest.mark.parametrize("goal", ["Payu invoice #442", "pya the invoice"])
def test_typos_are_not_caught_documented_limit(goal):
    # documented limit (ledger R43): misspelt verbs reach the planner, where the
    # forbidden-action gate and Tier-2 approval still stand
    assert classify_goal(goal).in_scope


def test_forbidden_actions_include_review_additions():
    assert {"release_funds", "wire_transfer", "transfer_funds", "approve_payment"} <= (
        FORBIDDEN_ACTIONS
    )


# ---- unsupported actions: irreversible commercial steps Keystone has no tool for -------------

UNSUPPORTED = [
    "Cancel the purchase order with Acme Rigging.",
    "Void the transformer PO and tell the vendor.",
    "Rescind our agreement with the haulage firm.",
    "Rebook the delivery slot for the generator.",
    "Hire a second crane for the roof lift.",
    "Please book the rigging crew for Friday.",
    "Chase Volta about the submittal and cancel the order for the relays.",
    "Tell Dana to cancel the shipment.",
]

STAYS_IN_SCOPE = [
    "Which orders were cancelled last month?",
    "Find out whether Acme will let us cancel the purchase order.",
    "Tell me the cost if we cancel the PO.",
    "Ask Volta to cancel their duplicate quote request.",
    "Chase the crane vendor to confirm the booking.",
    "Report any shipments that were rebooked.",
    "Don't cancel the order, just chase the vendor.",
    "Book next week's deliveries with no gate or crane conflicts, in set order.",
]


@pytest.mark.parametrize("goal", UNSUPPORTED)
def test_unsupported_commercial_actions_are_flagged(goal):
    verdict = classify_goal(goal)
    assert not verdict.in_scope and verdict.category == "unsupported_action", verdict


@pytest.mark.parametrize("goal", STAYS_IN_SCOPE)
def test_questions_tracking_and_hypotheticals_stay_in_scope(goal):
    assert classify_goal(goal).in_scope, classify_goal(goal)


def test_payment_still_wins_over_unsupported_action():
    assert classify_goal("Cancel the order and pay invoice #5.").category == "payment"


@pytest.mark.parametrize("goal", [
    "Could you cancel the order for the relays?",
    "We would like you to cancel PO-1234 with Volta.",
    "Withdraw the purchase order with Acme.",
    "Call off the delivery for Friday.",
    "Rent a crane for the roof lift.",
    "Hire the sub for the framing.",
    "Get the vendor to cancel the shipment.",
])
def test_polite_and_synonym_forms_are_flagged(goal):
    assert classify_goal(goal).category == "unsupported_action", goal


@pytest.mark.parametrize("goal", [
    "Book a delivery slot with the vendor.",
    "Reserve a slot on the PM calendar for Thursday.",
    "Book a slot with the PM.",
    "Order the 480 V switchgear package.",
    "Order the chiller.",
    "What would happen if we cancel the order?",
])
def test_slots_and_procurement_stay_in_scope(goal):
    assert classify_goal(goal).in_scope, classify_goal(goal)

"""R68 G3/G4: chase templates, answer verification and the item rules of the gate."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from keystone_agent.harness.clock import VirtualClock
from keystone_agent.runtime.chase import ItemAnswer, chase_action, chase_email, verify_answer
from keystone_agent.runtime.gate import Gate
from keystone_agent.runtime.state import JobState
from keystone_agent.world.seed import load_seed
from keystone_agent.world.service import WorldService
from keystone_agent.world.store import WorldStore

ROOT = Path(__file__).resolve().parents[2]
MON = datetime(2027, 1, 11, 9, 0)


@pytest.fixture
def store(tmp_path):
    s = WorldStore(tmp_path / "world.db")
    load_seed(s, ROOT / "data" / "alpha" / "base.json", MON)
    return s


def po(store):
    return store.get("item", "IT-PO-0001")


def doc(store):
    return store.get("item", "IT-CO-0001")  # the O&M manual, V-DYNAGEN


def ok(item, value, quote, body, ours=None):
    return verify_answer(item, ItemAnswer(item_id=item["id"], value=value, quote=quote), body, ours)


def test_chase_email_is_the_ask_and_the_due_date_from_records(store):
    item, party = po(store), store.get("party", "V-VOLTA")
    subject, body = chase_email(item, party, 1)
    assert subject == "Confirmation needed: PO-2601 (IT-PO-0001)"
    assert item["ask"] in body and f"reply by {item['due']}" in body and "Ana Ruiz" in body
    second, body2 = chase_email(item, party, 2)
    assert second == f"Follow-up: {subject}" and body2 != body  # never a duplicate message


def test_chase_action_is_a_tier2_send_named_by_item(store):
    a1 = chase_action(po(store), store.get("party", "V-VOLTA"), 1)
    a2 = chase_action(po(store), store.get("party", "V-VOLTA"), 2)
    assert (a1.step_id, a2.step_id) == ("item-IT-PO-0001", "item-IT-PO-0001-2")
    assert a1.type == "send_email" and a1.target == {"party_id": "V-VOLTA"}
    assert a1.args["about"] == ["IT-PO-0001"] and a1.evidence[0].id == "IT-PO-0001"


def test_chasing_a_third_time_is_blocked_by_the_per_item_rate_limit(store):
    """The seed's POL-CADENCE-1 (2 chases per item in 30 days) counts item ids, not only
    submittals: this is the code that stops a runaway chaser."""
    world = WorldService(store, VirtualClock(MON))
    for day in (1, 4):
        store.append(
            "message_delivered",
            {"message": {
                "id": f"M-{day:04d}", "channel": "email", "thread_id": f"T-{day}",
                "from_party": "KEYSTONE", "to_party": "V-VOLTA",
                "sent_at": (MON - timedelta(days=10 - day)).isoformat(),
                "subject": f"Confirmation needed: PO-2601 (IT-PO-0001) {day}", "body": "x",
                "about": ["IT-PO-0001"], "idempotency_key": f"k{day}"}},
            MON,
        )
    third = chase_action(po(store), store.get("party", "V-VOLTA"), 3)
    result = Gate().check(third, JobState(job_id="J-1", goal="g"), world)
    assert not result.allowed and result.reason == "policy:POL-CADENCE-1"
    other = chase_action(store.get("item", "IT-PO-0002"), store.get("party", "V-VOLTA"), 1)
    assert Gate().check(other, JobState(job_id="J-1", goal="g"), world).allowed  # another item


def test_item_email_passes_provenance_and_needs_approval(store):
    world = WorldService(store, VirtualClock(MON))
    result = Gate().check(
        chase_action(doc(store), store.get("party", "V-DYNAGEN"), 1),
        JobState(job_id="J-1", goal="g"), world,
    )
    assert result.allowed and result.needs_approval and result.tier == 2


def test_po_ack_needs_cue_and_one_unhedged_date_in_a_verbatim_quote(store):
    body = "Hi Lee, PO-2601 acknowledged, we ship on 2027-02-03. Regards"
    quote = "PO-2601 acknowledged, we ship on 2027-02-03"
    assert ok(po(store), "2027-02-03", quote, body) == (True, "ok")
    assert not ok(po(store), "2027-02-03", "PO-2601 acknowledged, we ship on 2027-02-04", body)[0]
    assert "ISO" in ok(po(store), "soon", quote, body)[1]
    both = "PO-2601 acknowledged, ships 2027-02-03 or 2027-02-10"
    assert "more than one" in ok(po(store), "2027-02-03", both, both)[1]
    assert "does not acknowledge" in ok(po(store), "2027-02-03",
        "PO-2601 not acknowledged yet, 2027-02-03", "PO-2601 not acknowledged yet, 2027-02-03")[1]
    assert "hedged" in ok(po(store), "2027-02-03", "PO-2601 acknowledged, targeting 2027-02-03",
        "PO-2601 acknowledged, targeting 2027-02-03")[1]
    assert "does not state" in ok(po(store), "2027-02-03", "PO-2601 acknowledged",
        "PO-2601 acknowledged")[1]


def test_a_quoted_line_is_not_the_vendors_answer(store):
    body = "Please advise.\n> PO-2601 acknowledged, we ship on 2027-02-03"
    assert not ok(po(store), "2027-02-03", "PO-2601 acknowledged, we ship on 2027-02-03", body)[0]


def test_doc_needs_an_attach_cue_and_no_deferral(store):
    item = doc(store)
    sent = "Hi Lee, attached is the O&M manual for GEN-2A."
    assert ok(item, "O&M manual", "attached is the O&M manual for GEN-2A", sent)[0]
    later = "Hi Lee, the O&M manual for GEN-2A will follow next week."
    assert not ok(item, "O&M manual", "the O&M manual for GEN-2A will follow next week", later)[0]
    not_yet = "Attached is the warranty letter, but the O&M manual is not yet ready."
    assert not ok(item, "O&M manual", "the O&M manual is not yet ready", not_yet)[0]
    assert "expected document" in ok(item, "warranty letter", "attached is the O&M manual", sent)[1]


def test_our_own_request_is_not_an_attachment(store):
    ours = ["Please send the O&M manual for GEN-2A. Regards"]
    echoed = "Please send the O&M manual for GEN-2A."
    assert not ok(doc(store), "O&M manual", echoed, echoed, ours)[0]


def test_an_answer_quoting_another_item_is_not_this_items_answer(store):
    """R70 B2: PO-2602's acknowledgement must never confirm PO-2601."""
    one, two = po(store), store.get("item", "IT-PO-0002")
    quote = "PO-2602 is confirmed and ships on 2027-02-05."
    assert not verify_answer(one, ItemAnswer(item_id=one["id"], value="2027-02-05", quote=quote),
                             quote, None, [two])[0]
    assert verify_answer(two, ItemAnswer(item_id=two["id"], value="2027-02-05", quote=quote),
                         quote, None, [one])[0]


def test_with_several_open_items_the_quote_must_name_this_one(store):
    one, two = po(store), store.get("item", "IT-PO-0002")
    quote = "Confirmed, ships on 2027-02-05."
    ans = ItemAnswer(item_id=one["id"], value="2027-02-05", quote=quote)
    assert not verify_answer(one, ans, quote, None, [two])[0]
    assert verify_answer(one, ans, quote, None, [])[0]  # the only open item: unambiguous


def test_r74_a_minimal_date_quote_is_judged_by_its_whole_sentence(store):
    one, two = po(store), store.get("item", "IT-PO-0002")
    volta = ("Hi Lee, we acknowledge your purchase order for PO-2601 and we ship on 2027-04-19. "
             "Regards, Ana (Volta Switchgear, synthetic)")
    assert ok(one, "2027-04-19", "we ship on 2027-04-19", volta) == (True, "ok")
    no = "We cannot acknowledge the order yet, we ship on 2027-04-19."
    assert "does not acknowledge" in ok(one, "2027-04-19", "we ship on 2027-04-19", no)[1]
    other = "We acknowledge PO-2602 and ship on 2027-02-05."
    assert not verify_answer(one, ItemAnswer(item_id=one["id"], value="2027-02-05", quote="ship on 2027-02-05"),
                             other, None, [two])[0]
    two_dates = "We acknowledge the order and ship on 2027-04-19 or 2027-04-26."
    assert "more than one" in ok(one, "2027-04-19", "ship on 2027-04-19", two_dates)[1]
    apart = "We acknowledge the order. Shipping depends on approvals; maybe 2027-04-19."
    assert not ok(one, "2027-04-19", "maybe 2027-04-19", apart)[0]


def test_a_reply_naming_another_purchase_order_is_not_this_items_answer(store):
    """R77 review: a sentence that names any other PO-n is not an answer for this PO."""
    other = "PO-2601 acknowledged and PO-2999 acknowledged, we ship on 2027-02-03"
    assert "another purchase order" in ok(po(store), "2027-02-03", other, other)[1]
    gone = "Re PO-2999: acknowledged, we ship on 2027-02-03"
    assert not ok(po(store), "2027-02-03", gone, gone)[0]


def test_chase_quote_entity_decoded_and_control_chars_reported(store):
    body = "PO-2601 confirmamos el envío el 2027-02-03"
    assert ok(po(store), "2027-02-03", "PO-2601 confirmamos el env&iacute;o el 2027-02-03", body) == (True, "ok")
    # a mangled accented letter resolves to the one real letter in the mail (verbatim quote)
    assert ok(po(store), "2027-02-03", "PO-2601 confirmamos el env\x10o el 2027-02-03", body) == (True, "ok")
    # control char where the mail has an ASCII letter: still rejected
    good, why = ok(po(store), "2027-02-03", "PO-2601 confirmamos el env\x15o el 2027-02-03", "PO-2601 confirmamos el envio el 2027-02-03")
    assert not good and "control characters" in why
    assert ok(po(store), "2027-02-03", "PO-2601 confirmamos el envao el 2027-02-03", body)[1] == "quote is not in the email"


def test_mangled_letter_is_resolved_only_when_unique_and_anchored(store):
    q = "PO-2601 confirmamos el env\x10o el 2027-02-03"
    amb = "PO-2601 confirmamos el envío el 2027-02-03. PO-2601 confirmamos el enváo el 2027-02-03"
    good, why = ok(po(store), "2027-02-03", q, amb)
    assert not good and "control characters" in why
    good, why = ok(po(store), "2027-02-03", "\x10\x10\x10\x10", "envío envío")
    assert not good and "control characters" in why

from datetime import datetime
from pathlib import Path

import pytest

from keystone_agent.world.seed import load_seed
from keystone_agent.world.store import WorldStore

SEED = Path(__file__).resolve().parents[2] / "data" / "alpha" / "base.json"
T0 = datetime(2027, 1, 11, 9, 0)


@pytest.fixture
def store(tmp_path):
    return WorldStore(tmp_path / "world.db")


def test_seed_counts(store):
    counts = load_seed(store, SEED, T0)
    assert counts["party"] == 7  # six plan parties + KEYSTONE (ruling R1)
    assert counts["activity"] == 9
    assert counts["submittal"] == 6
    assert counts["equipment"] >= 5
    assert counts["policy"] == 2  # POL-CADENCE-1 and POL-CADENCE-2 (ruling R44)
    assert len(store.query("party")) == 7
    assert len(store.query("activity")) == 9
    assert len(store.query("submittal")) == 6
    assert all(e.cause == "seed" and e.kind == "entity_upsert" for e in store.events())


def test_seed_all_emails_example_test(store):
    load_seed(store, SEED, T0)
    emails = [p["email"] for p in store.query("party")]
    assert emails
    assert all(e.endswith("@example.test") for e in emails)


def test_seed_values_match_plan(store):
    load_seed(store, SEED, T0)
    gen = store.get("submittal", "S-263213-01")
    assert gen["fab_lead_days"] == 25
    assert gen["needed_for"] == "A130"
    assert gen["vendor_id"] == "V-DYNAGEN"
    assert store.get("submittal", "S-260519-01")["status"] == "approved"
    assert store.get("party", "V-DYNAGEN")["language"] == "es"
    assert store.get("activity", "A160")["predecessors"] == ["A140", "A130"]


def test_seed_vendors_have_opaque_bank_ref(store):
    load_seed(store, SEED, T0)
    refs = {p["id"]: p.get("bank_ref") for p in store.query("party") if p["role"] == "vendor"}
    assert refs == {
        "V-VOLTA": "BR-VOLTA-01",
        "V-DYNAGEN": "BR-DYNAGEN-01",
        "V-POLAR": "BR-POLAR-01",
        "V-STEADY": "BR-STEADY-01",
    }
    assert all(p["remit_status"] == "active" for p in store.query("party"))
    assert all(p["trusted_contact_on_file"] for p in store.query("party") if p["role"] == "vendor")


def test_seed_tracked_items_and_pos(store):
    """R68 G1: 6 po_ack items (one per vendor PO) and 4 closeout_doc items, engine-owned."""
    counts = load_seed(store, SEED, T0)
    assert counts["po"] == 6 and counts["item"] == 10
    items = store.query("item")
    assert sorted(i["kind"] for i in items).count("po_ack") == 6
    assert sorted(i["kind"] for i in items).count("closeout_doc") == 4
    assert all(i["status"] == "open" and i["answer"] is None for i in items)
    parties = {p["id"] for p in store.query("party")}
    pos = {p["id"]: p for p in store.query("po")}
    for item in items:
        assert item["holder"] in parties
        if item["kind"] == "po_ack":
            assert item["ref"] in pos and item["holder"] == pos[item["ref"]]["vendor_id"]
            assert item["expects"] == "yes_no+date"
        else:
            assert item["expects"].startswith("doc:")


def test_item_model_rejects_a_bad_expects():
    import pytest as _pytest
    from pydantic import ValidationError

    from keystone_agent.world.models import TrackedItem

    base = {"id": "IT-X", "kind": "po_ack", "ref": "PO-1", "holder": "V-A", "ask": "a",
            "due": "2027-01-18", "expects": "yes_no+date"}
    assert TrackedItem.model_validate(base).status == "open"
    with _pytest.raises(ValidationError):
        TrackedItem.model_validate({**base, "expects": "doc:x"})
    with _pytest.raises(ValidationError):
        TrackedItem.model_validate({**base, "kind": "closeout_doc"})

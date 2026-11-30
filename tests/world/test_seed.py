from datetime import datetime
from pathlib import Path

import pytest

from buzzers_blaster.world.seed import load_seed
from buzzers_blaster.world.store import WorldStore

SEED = Path(__file__).resolve().parents[2] / "data" / "alpha" / "base.json"
T0 = datetime(2027, 1, 11, 9, 0)


@pytest.fixture
def store(tmp_path):
    return WorldStore(tmp_path / "world.db")


def test_seed_counts(store):
    counts = load_seed(store, SEED, T0)
    assert counts["party"] == 7  # six plan parties + BUZZERS_BLASTER (ruling R1)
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

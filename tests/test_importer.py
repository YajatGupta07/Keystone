from pathlib import Path

import pytest

from keystone_agent.importer import ImportErrors, import_table
from keystone_agent.world.seed import load_seed
from keystone_agent.world.store import WorldStore

EX = Path(__file__).resolve().parents[1] / "examples" / "project.csv"


def test_example_round_trips_into_load_seed(tmp_path):
    import json
    from datetime import datetime

    seed = import_table(EX)
    out = tmp_path / "seed.json"
    out.write_text(json.dumps(seed))
    counts = load_seed(WorldStore(tmp_path / "w.db"), out, datetime(2027, 1, 11, 9, 0))
    assert counts["party"] == 3 and counts["submittal"] == 1 and counts["po"] == 1
    assert seed["activity"][1]["predecessors"] == ["A100"]


def test_bad_input_lists_every_problem(tmp_path):
    bad = tmp_path / "b.csv"
    bad.write_text(
        "table,id,org,name,role,email,timezone,language,colour\n"
        "party,P1,O,N,vendor,not-an-email,UTC,en,\n"
        "party,P2,O,N,vendor,a@example.test,UTC,en,red\n"
    )
    with pytest.raises(ImportErrors) as e:
        import_table(bad)
    text = str(e.value)
    assert "unknown column(s) colour" in text and "does not look like an address" in text
    assert "KEYSTONE" in text


def test_non_iso_date_and_dangling_vendor(tmp_path):
    bad = tmp_path / "b.json"
    bad.write_text(
        '{"party":[{"id":"KEYSTONE","org":"K","name":"K","role":"agent","email":"k@example.test",'
        '"timezone":"UTC","language":"en"}],'
        '"po":[{"id":"PO","vendor_id":"NOPE","equipment_id":"E","issued":"2027-01-02"},'
        '{"id":"PO2","vendor_id":"KEYSTONE","equipment_id":"E","issued":"01/02/2027"}]}'
    )
    with pytest.raises(ImportErrors) as e:
        import_table(bad)
    assert "not an ISO date" in str(e.value) and "matches no party" in str(e.value)

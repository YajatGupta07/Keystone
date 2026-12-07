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


AGENT = ('{"id":"KEYSTONE","org":"K","name":"K","role":"agent","email":"k@example.test",'
         '"timezone":"UTC","language":"en"}')


def _err(tmp_path, name, text):
    f = tmp_path / name
    f.write_text(text)
    with pytest.raises(ImportErrors) as e:
        import_table(f)
    return str(e.value)


def test_duplicate_ids_in_a_kind_are_an_error(tmp_path):
    msg = _err(tmp_path, "d.json", '{"party":[' + AGENT + "," + AGENT + "]}")
    assert "party: duplicate id 'KEYSTONE'" in msg


def test_csv_row_with_extra_cells_is_rejected(tmp_path):
    msg = _err(tmp_path, "x.csv", "table,id\nparty,P1,surplus\n")
    assert "more cells than the header" in msg


def test_json_tables_must_be_lists_of_objects(tmp_path):
    assert "party: must be a list of objects" in _err(tmp_path, "a.json", '{"party": {"id": "x"}}')
    assert "po: must be a list of objects" in _err(tmp_path, "b.json", '{"po": ["PO-1"]}')


def test_semicolon_list_items_are_stripped(tmp_path):
    f = tmp_path / "a.csv"
    f.write_text(
        "table,id,name,duration_days,predecessors,org,role,email,timezone,language\n"
        "activity,A2,Set,5, A1 ; A0 ;,,,,,\n"
        "party,KEYSTONE,K,,,K,agent,k@example.test,UTC,en\n")
    assert import_table(f)["activity"][0]["predecessors"] == ["A1", "A0"]


def test_unreadable_input_is_an_import_error_the_cli_reports_cleanly(tmp_path):
    from typer.testing import CliRunner

    from keystone_agent.cli import app

    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    res = CliRunner().invoke(app, ["import", str(bad), "--out", str(tmp_path / "o.json")])
    assert res.exit_code == 2 and "Traceback" not in res.output
    binary = tmp_path / "bin.csv"
    binary.write_bytes(b"\xff\xfe\x00table\x00")
    res = CliRunner().invoke(app, ["import", str(binary), "--out", str(tmp_path / "o.json")])
    assert res.exit_code == 2 and "Traceback" not in res.output

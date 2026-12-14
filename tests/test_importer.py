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


LOG = EX.with_name("submittal_log.csv")


def test_a_plain_log_is_read_by_its_headings():
    seed = import_table(LOG)
    assert seed["_columns"]["vendor"] == "Responsible Contractor" and seed["_columns"]["due"] == "Due Date"
    assert [(s["id"], s["status"], s["needed_for"]) for s in seed["submittal"]] == [
        ("SW-001", "pending", ""), ("CH-002", "pending", ""), ("GN-003", "approved", ""), ("UP-004", "pending", "")]
    assert len(seed["party"]) == 4  # one vendor holds two rows, plus Keystone itself
    assert seed["submittal"][0]["vendor_id"] == seed["submittal"][3]["vendor_id"]


def test_a_heading_it_cannot_tell_is_asked_for_never_guessed(tmp_path):
    f = tmp_path / "log.csv"
    f.write_text("No,Supplier,Company,Email,Needed\nA-1,Volt,Acme,a@example.test,03/04/2027\n")
    text = _err(tmp_path, "log.csv", f.read_text())
    assert "'Supplier' or 'Company'" in text and "holds: due" in text and "Needed" in text
    with pytest.raises(ImportErrors, match="give its format"):
        import_table(f, {"vendor": "Supplier", "due": "Needed"})
    seed = import_table(f, {"vendor": "Supplier", "due": "Needed"}, "%d/%m/%Y")
    assert seed["submittal"][0]["due"] == "2027-04-03" and seed["party"][0]["org"] == "Volt"
    with pytest.raises(ImportErrors, match="unknown field 'colour'"):
        import_table(f, {"colour": "No"})


def test_two_contacts_at_one_company_stay_two(tmp_path):
    f = tmp_path / "log.csv"
    f.write_text("No,Vendor,Email,Due\nA,Volt Co,a@example.test,2027-01-01\nB,Volt Co,b@example.test,2027-01-01\n")
    seed = import_table(f)
    assert {p["email"] for p in seed["party"]} == {"a@example.test", "b@example.test", "keystone@example.test"}
    assert seed["submittal"][0]["vendor_id"] != seed["submittal"][1]["vendor_id"]


def test_a_log_row_without_a_number_or_vendor_is_refused_and_unused_headings_are_named(tmp_path):
    text = _err(tmp_path, "log.csv", "No,Vendor,Email,Due\n,Volt,a@example.test,2027-01-01\nB,,b@example.test,2027-01-01\n")
    assert "row 2: no id" in text and "row 3: no vendor" in text
    assert "more cells" in _err(tmp_path, "log.csv", "No,Vendor,Email,Due\nA,Volt,a@example.test,2027-01-01,x\n")
    f = tmp_path / "ok.csv"
    f.write_text("No,Vendor,Email,Due,Priority\nA,Volt,a@example.test,2027-01-01,high\n")
    assert import_table(f)["_ignored"] == "Priority"

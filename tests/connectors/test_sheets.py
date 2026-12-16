"""Google Sheets: the client over MockTransport, the import path, and the write-back diff."""
import csv
import json
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from keystone_agent import cli
from keystone_agent.connectors import auth
from keystone_agent.connectors.base import ConnectorAuthError
from keystone_agent.connectors.sheets import SheetsClient
from keystone_agent.harness.faults import ToolUnavailable
from keystone_agent.importer import ImportErrors, import_sheet, import_table
from keystone_agent.sheet_sync import plan_sync

runner = CliRunner()
LOG = Path(__file__).resolve().parents[2] / "examples" / "submittal_log.csv"


def _rows() -> list[list[str]]:
    return list(csv.reader(LOG.read_text(encoding="utf-8").splitlines()))


def _client(handler) -> SheetsClient:
    return SheetsClient(lambda: "tok", httpx.Client(transport=httpx.MockTransport(handler)))


def test_read_returns_text_rows_and_sends_the_token():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"], seen["auth"] = str(req.url), req.headers["authorization"]
        return httpx.Response(200, json={"values": [["a", "b"], ["1"]]})

    assert _client(handler).read("sid", "Submittals!A1:Z") == [["a", "b"], ["1"]]
    assert seen["auth"] == "Bearer tok"
    assert seen["url"].endswith("/spreadsheets/sid/values/Submittals%21A1%3AZ")


def test_read_of_an_empty_range_is_no_rows():
    assert _client(lambda r: httpx.Response(200, json={"range": "A1"})).read("s", "A1") == []


def test_update_cells_is_one_raw_batch():
    got = {}

    def handler(req: httpx.Request) -> httpx.Response:
        got["body"], got["url"] = json.loads(req.content), str(req.url)
        return httpx.Response(200, json={})

    _client(handler).update_cells("sid", [("H1", "Keystone status"), ("H2", "=1+1")])
    assert got["url"].endswith("/spreadsheets/sid/values:batchUpdate")
    assert got["body"] == {"valueInputOption": "RAW", "data": [
        {"range": "H1", "values": [["Keystone status"]]}, {"range": "H2", "values": [["=1+1"]]}]}


def test_no_updates_makes_no_request():
    _client(lambda r: pytest.fail("called")).update_cells("sid", [])


def test_auth_and_server_errors_map_to_the_house_errors():
    with pytest.raises(ConnectorAuthError):
        _client(lambda r: httpx.Response(403, json={})).read("s", "A1")
    with pytest.raises(ToolUnavailable):
        _client(lambda r: httpx.Response(400, json={})).read("s", "A1")


def test_sheet_import_equals_csv_import():
    assert import_sheet(_rows()) == import_table(LOG)


def test_sheet_import_errors_match_the_csv_ones(tmp_path):
    ragged = [["No", "Vendor", "Email", "Due"], ["A", "Volt", "a@example.test", "2027-01-01"], ["B", "Volt"]]
    f = tmp_path / "r.csv"
    f.write_text("No,Vendor,Email,Due\nA,Volt,a@example.test,2027-01-01\nB,Volt\n")  # Google drops trailing empty cells
    with pytest.raises(ImportErrors) as csv_err:
        import_table(f)
    with pytest.raises(ImportErrors) as sheet_err:
        import_sheet(ragged)
    assert str(sheet_err.value) == str(csv_err.value) and "not an ISO date" in str(sheet_err.value)
    with pytest.raises(ImportErrors, match="cannot tell which column holds"):
        import_sheet([["Title", "Foo"], ["x", "y"]])
    with pytest.raises(ImportErrors, match="empty"):
        import_sheet([])
    long = [["No", "Vendor", "Email", "Due"], ["A", "V", "a@example.test", "2027-01-01", "extra"]]
    with pytest.raises(ImportErrors, match="more cells than the header"):
        import_sheet(long)


# ---- sync

FACTS = {"SW-001": {"promised_date": ("2027-01-15", 41), "status": ("resubmit_promised", 41)},
         "CH-002": {"status": ("submitted", 52)}, "ZZ-9": {"status": ("submitted", 60)}}


def test_dry_run_diff_creates_headings_at_the_first_free_columns():
    changes, notes = plan_sync(_rows(), "Submittals!A1:Z", FACTS)
    cells = {c.cell: c.value for c in changes}
    assert cells == {"Submittals!I1": "Keystone promised date", "Submittals!J1": "Keystone status",
                     "Submittals!I2": "2027-01-15", "Submittals!J2": "resubmit_promised",
                     "Submittals!J3": "submitted"}
    assert notes == ["ZZ-9: recorded by the run but not in the sheet"]
    assert all("ledger seq" in c.why for c in changes[2:])


def test_second_run_writes_nothing_and_user_columns_are_never_touched():
    rows = _rows()
    changes, _ = plan_sync(rows, "A1:Z", FACTS)
    for c in changes:  # apply them to the grid
        col = ord(c.cell[0]) - 65
        r = int(c.cell[1:]) - 1
        rows[r] += [""] * (col + 1 - len(rows[r]))
        rows[r][col] = c.value
    assert plan_sync(rows, "A1:Z", FACTS)[0] == []
    assert all(ord(c.cell[0]) - 65 >= 8 for c in changes)


def test_a_changed_fact_rewrites_only_that_cell():
    rows = _rows()
    rows[0] += ["Keystone promised date", "Keystone status"]
    rows[1] += ["2027-01-15", "submitted"]
    changes, _ = plan_sync(rows, "A1:Z", {"SW-001": {"promised_date": ("2027-01-15", 1), "status": ("resubmit_promised", 2)}})
    assert [(c.cell, c.value) for c in changes] == [("J2", "resubmit_promised")]


def test_range_offset_and_duplicate_ids():
    rows = [["No", "Vendor"], ["A", "V"], ["A", "W"], ["B", "V"]]
    changes, notes = plan_sync(rows, "Log!C5:F", {"A": {"status": ("submitted", 1)}, "B": {"status": ("submitted", 2)}})
    assert {c.cell for c in changes} == {"Log!E5", "Log!F5", "Log!F8"}  # free column after Vendor
    assert notes == ["A: appears in rows 6, 7; skipped"]


def test_data_wider_than_the_header_is_not_overwritten():
    rows = [["No"], ["A", "", "", "note"]]
    changes, _ = plan_sync(rows, "A1:Z", {"A": {"status": ("submitted", 1)}})
    assert {c.cell for c in changes} == {"E1", "F1", "F2"}


# ---- CLI and auth

def _fake_sheet(monkeypatch, rows, writes):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET":
            return httpx.Response(200, json={"values": rows})
        writes.append(json.loads(req.content))
        return httpx.Response(200, json={})

    monkeypatch.setattr(cli, "_sheets", lambda: _client(handler))


def test_cli_import_sheet_matches_csv_import(tmp_path, monkeypatch):
    _fake_sheet(monkeypatch, _rows(), [])
    out = tmp_path / "s.json"
    r = runner.invoke(cli.app, ["import", "--sheet", "sid", "--out", str(out)])
    assert r.exit_code == 0, r.output
    assert json.loads(out.read_text()) == import_table(LOG)


def test_cli_import_needs_exactly_one_source(tmp_path):
    assert runner.invoke(cli.app, ["import", "--out", str(tmp_path / "x.json")]).exit_code != 0
    assert runner.invoke(cli.app, ["import", str(LOG), "--sheet", "s", "--out", str(tmp_path / "x.json")]).exit_code != 0


def test_cli_import_validation_error_names_the_sheet(tmp_path, monkeypatch):
    _fake_sheet(monkeypatch, [["Title"], ["x"]], [])
    r = runner.invoke(cli.app, ["import", "--sheet", "sid", "--out", str(tmp_path / "s.json")])
    assert r.exit_code == 2 and "sheet sid: cannot import" in r.output and "cannot tell which column" in r.output


def test_cli_sheet_sync_dry_run_then_apply(tmp_path, monkeypatch):
    writes: list = []
    _fake_sheet(monkeypatch, _rows(), writes)
    monkeypatch.setattr("keystone_agent.sheet_sync.recorded_facts", lambda d: FACTS)
    r = runner.invoke(cli.app, ["sheet-sync", "--sheet", "sid", "--workdir", str(tmp_path)])
    assert r.exit_code == 0 and "I2 <- 2027-01-15" in r.output and "dry run" in r.output and not writes
    r = runner.invoke(cli.app, ["sheet-sync", "--sheet", "sid", "--workdir", str(tmp_path), "--apply"])
    assert r.exit_code == 0 and len(writes[0]["data"]) == 5


def test_cli_auth_error_says_which_command_to_run(tmp_path, monkeypatch):
    def deny():
        raise ConnectorAuthError("sheets 403", "sheets")

    monkeypatch.setattr(cli, "_sheets", lambda: SheetsClient(deny))
    r = runner.invoke(cli.app, ["import", "--sheet", "sid", "--out", str(tmp_path / "s.json")])
    assert r.exit_code == 2 and "keystone connect google --client-secrets" in r.output


def test_old_token_without_sheets_scope_gets_exact_instruction(tmp_path):
    from tests.connectors.test_auth import _creds

    tok = tmp_path / "t.json"
    creds = _creds(False)
    creds._scopes = [s for s in auth.GOOGLE_SCOPES if s != auth.SHEETS_SCOPE]
    auth._write_secret(tok, creds.to_json())
    assert auth.google_access_token(tok) == "tok-old"  # Gmail and Calendar keep working
    with pytest.raises(ConnectorAuthError, match="keystone connect google --client-secrets"):
        auth.google_access_token(tok, channel="sheets")

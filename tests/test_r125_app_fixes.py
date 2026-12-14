"""R125: defects a whole-repo review found in the importer, the web upload and the example client."""

from pathlib import Path

import pytest

from keystone_agent.importer import ImportErrors, import_table
from keystone_agent.runtime.late import chase_text
from tests.test_ui import make  # noqa: F401

REPO = Path(__file__).resolve().parents[1]
LOG = "Number,Vendor,Email,Due\nSW-1,Northwind Switchgear,omar@example.test,{}\n"


def read(tmp_path, text, **kw):
    path = tmp_path / "log.csv"
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return import_table(path, **kw)


@pytest.mark.parametrize("kind,n", [("first_chase", 1), ("follow_up", 2)])
def test_a_vendor_is_never_told_the_spec_section_was_not_given(tmp_path, kind, n):
    sub = read(tmp_path, LOG.format("2026-12-01"))["submittal"][0]
    for subs in ([sub], [sub, {**sub, "spec_section": "26 13 00"}]):
        _, body = chase_text(kind, "Omar", n, ["SW-1", "SW-2"][: len(subs)], subs)
        assert "not given" not in body and "SW-1" in body
    assert "SW-2 (spec section 26 13 00)" in body


@pytest.mark.parametrize("sep", [";", "\t"])
def test_other_separators_are_read(tmp_path, sep):
    assert read(tmp_path, LOG.format("2026-12-01").replace(",", sep))["submittal"][0]["due"] == "2026-12-01"


def test_a_comma_inside_a_quoted_heading_is_not_a_separator(tmp_path):
    text = 'ID;Vendor;Email;Due;"Spec, section, title";"Notes, a, b, c, d"\nSW-1;Northwind;omar@example.test;2026-12-01;x;y\n'
    assert read(tmp_path, text)["submittal"][0]["id"] == "SW-1"


@pytest.mark.parametrize("due,fmt", [
    ("2026-12-21 00:00:00", None), ("2026-12-21T00:00:00Z", None), ("2026-12-21 00:00:00.000", None), ("12/21/2026 0:00", "%m/%d/%Y")])
def test_a_date_with_an_empty_time_is_read(tmp_path, due, fmt):
    assert read(tmp_path, LOG.format(due), date_format=fmt)["submittal"][0]["due"] == "2026-12-21"


def test_a_blank_row_in_a_project_table_is_skipped(tmp_path):
    text = (REPO / "examples" / "project.csv").read_text(encoding="utf-8")
    blank = "," * text.split("\n", 1)[0].count(",") + "\n"
    assert read(tmp_path, text.rstrip("\n") + "\n" + blank) == read(tmp_path, text)


def test_a_log_with_no_rows_is_refused(tmp_path):
    with pytest.raises(ImportErrors, match="no rows"):
        read(tmp_path, LOG.split("\n")[0] + "\n")


def test_a_file_in_another_encoding_says_how_to_save_it(tmp_path):
    with pytest.raises(ImportErrors, match="CSV UTF-8"):
        read(tmp_path, LOG.replace("Northwind", "Müller").format("2026-12-01").encode("cp1252"))


def test_the_page_can_add_a_log_with_its_own_dates_and_says_what_to_do(make):  # noqa: F811
    page = make(fake=True)
    text = LOG.format("12/04/2026")
    said = page.refused("project", filename="us.csv", text=text)["message"]
    assert "%m" not in said and "Dates in the file" in said
    page.http.post("/api/project", json={"filename": "us.csv", "text": text, "date_format": "%d/%m/%Y"}).raise_for_status()
    assert '"2026-04-12"' in (page.ui.workdir / "projects" / "us.json").read_text(encoding="utf-8")
    said = page.refused("project", filename="x.csv", text="ID," + text.replace("\nSW-1,", "\nx,SW-1,"))["message"]
    assert "Rename" in said
    assert "CSV UTF-8" in page.refused("project", filename="m.csv", text=text.replace("North", "M\ufffd"))["message"]


def test_the_example_client_can_be_run_again_after_it_was_stopped():
    assert "force=True" in (REPO / "examples" / "amber_client.py").read_text(encoding="utf-8")

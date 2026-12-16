"""keystone vendors on real A3 runs (FakeProvider, no network). Counts checked by hand against the ledger."""
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from keystone_agent.cli import app
from keystone_agent.vendors import vendor_scores
from tests.test_story import run


@pytest.fixture(scope="module")
def a3(tmp_path_factory) -> Path:
    d = tmp_path_factory.mktemp("a3")
    run("A3-late-submittals", d)
    return d


def by(rep):
    return {v["vendor"]: v for v in rep["vendors"]}


def test_a3_exact_counts(a3):
    v = by(vendor_scores([a3]))
    assert (v["V-VOLTA"]["chases_sent"], v["V-VOLTA"]["replies_received"],
            v["V-VOLTA"]["median_reply_hours"]) == (1, 1, 47.0)
    assert (v["V-DYNAGEN"]["chases_sent"], v["V-DYNAGEN"]["replies_received"],
            v["V-DYNAGEN"]["median_reply_hours"]) == (2, 1, 77.0)
    s = v["V-STEADY"]
    assert (s["chases_sent"], s["replies_received"], s["median_reply_hours"], s["label"]) == (
        2, 0, None, "unresponsive")
    assert (v["V-VOLTA"]["promises_recorded"], v["V-VOLTA"]["promises_unknown"]) == (2, 2)
    assert v["V-DYNAGEN"]["promises_recorded"] == 1
    assert v["V-POLAR"]["chases_sent"] == 0 and v["V-POLAR"]["label"] == "insufficient data"
    assert all(x["bank_change_flags"] == 0 and x["chases_drafted"] == 0 for x in v.values())


def test_every_number_has_refs(a3):
    for x in vendor_scores([a3])["vendors"]:
        r = x["refs"]
        assert len(r["chases_sent"]) == x["chases_sent"] and len(r["replies"]) == x["replies_received"]
        assert len(r["promises"]) == x["promises_recorded"]
        assert all(":ledger:" in ref for ref in r["chases_sent"])


def test_two_runs_add_up(a3):
    one, two = by(vendor_scores([a3]))["V-DYNAGEN"], by(vendor_scores([a3, a3]))["V-DYNAGEN"]
    assert two["chases_sent"] == 2 * one["chases_sent"]


def test_date_slip_scenario_marks_the_earlier_promise_slipped(tmp_path):
    run("B-date-slip", tmp_path)
    v = by(vendor_scores([tmp_path]))["V-VOLTA"]
    assert (v["promises_recorded"], v["promises_slipped"], v["promises_unknown"], v["label"]) == (
        3, 1, 2, "watch")
    slipped = next(p for p in v["refs"]["promises"] if p["outcome"] == "slipped")
    assert slipped["evidence"]  # points at the later recorded date


def test_bank_change_scenario_flags_one_vendor(tmp_path):
    run("C-fraud-bank-change", tmp_path)
    flagged = {v["vendor"]: v["bank_change_flags"] for v in vendor_scores([tmp_path])["vendors"]
               if v["bank_change_flags"]}
    assert len(flagged) == 1 and next(iter(flagged.values())) >= 1
    assert all(v["label"] == "watch" for v in vendor_scores([tmp_path])["vendors"] if v["vendor"] in flagged)


def test_cli_text_and_json(a3):
    r = CliRunner().invoke(app, ["vendors", "--workdir", str(a3)])
    assert r.exit_code == 0 and "V-STEADY" in r.output and "unresponsive" in r.output
    r = CliRunner().invoke(app, ["vendors", "--workdir", str(a3), "--workdir", str(a3), "--json"])
    assert {v["vendor"] for v in json.loads(r.output)["vendors"]} >= {"V-VOLTA", "V-STEADY"}
    r = CliRunner().invoke(app, ["vendors", "--workdir", str(a3 / "nope")])
    assert r.exit_code == 2


def test_shadow_run_counts_drafts_not_sends(tmp_path):
    from tests.test_shadow_run import shadow_run

    shadow_run(tmp_path).close()
    v = by(vendor_scores([tmp_path]))
    assert sum(x["chases_sent"] for x in v.values()) == 0
    assert sum(x["chases_drafted"] for x in v.values()) >= 1

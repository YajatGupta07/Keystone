"""keystone story: a run's ledger as a step-through HTML page. FakeProvider only, no network."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from keystone_agent.cli import app
from keystone_agent.harness.runner import run_scenario
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.story import load_run, render_story
from keystone_agent.testing.fake_policy import a3_fake_responder

SCENARIOS = Path(__file__).resolve().parents[1] / "scenarios"


def run(name: str, workdir: Path, crash_at: str | None = None) -> None:
    def gw() -> Gateway:
        return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})

    run_scenario(load_scenario(SCENARIOS / f"{name}.yaml"), workdir=workdir,
                 planner=gw(), extractor=gw(), crash_at=crash_at)


def page(workdir: Path, name: str) -> str:
    return render_story(name, load_run(workdir))


@pytest.fixture(scope="module")
def a3(tmp_path_factory) -> str:
    d = tmp_path_factory.mktemp("a3")
    run("A3-late-submittals", d)
    return page(d, "A3-late-submittals")


def test_a3_page_has_goal_email_escalation_report(a3):
    assert "Review the submittal log" in a3
    assert "M-0001" in a3 and 'class="card email' in a3
    assert 'class="card escalation' in a3
    assert 'class="card report' in a3
    assert "<mark>" in a3  # a verified quote highlighted in a reply
    assert "S-262300-01" in a3


def test_page_is_offline(a3):
    assert "<script src=" not in a3 and "http://" not in a3 and "https://" not in a3


def test_crash_run_shows_restart_band(tmp_path):
    run("A3-late-submittals", tmp_path, crash_at="after_execute:send_email#2")
    html = page(tmp_path, "A3-late-submittals")
    assert 'class="band restart' in html
    assert "reconciled 1 outbox" in html


def test_procure_cards(tmp_path):
    run("C2-procure-disagreement", tmp_path)
    html = page(tmp_path, "C2-procure-disagreement")
    assert 'class="card escalation disagree' in html
    assert "DOC-Q-VOLTA" in html and "min_ka" in html  # bid table + spec ticks


def test_escapes_data_and_survives_unknown_kinds():
    data = {
        "events": [
            {"seq": 1, "kind": "job_created", "sim_time": "2027-01-11T09:00:00", "parent_seq": None,
             "payload": {"goal": "<script>alert(1)</script>"}},
            {"seq": 2, "kind": "from_the_future", "sim_time": "2027-01-11T09:00:00",
             "parent_seq": None, "payload": {"x": "<img src=x onerror=y>"}},
            {"seq": 3, "kind": "observation", "sim_time": "2027-01-11T10:00:00", "parent_seq": None,
             "payload": {"from_party": "V-X", "message_id": "M-1", "facts": {
                 "message_id": "M-1", "quotes": [{"field": "d", "text": "<b>2027</b>"}]}}},
        ],
        "messages": {"M-1": {"id": "M-1", "from_party": "V-X", "body": "ok <b>2027</b> <i>x</i>"}},
        "parties": {},
    }
    html = render_story("X", data)
    assert "<script>alert" not in html and "&lt;script&gt;alert(1)" in html
    assert "<img src=x" not in html and "from_the_future" in html
    assert "<mark>&lt;b&gt;2027&lt;/b&gt;</mark>" in html


def test_cli_missing_run_dir_hints(tmp_path):
    r = CliRunner().invoke(app, ["story", "A3", "--run-dir", str(tmp_path / "nope")])
    assert r.exit_code != 0
    assert "run it first: keystone run" in r.output.replace("\n", " ")


def test_cli_writes_story(tmp_path):
    run("A3-late-submittals", tmp_path)
    out = tmp_path / "s.html"
    r = CliRunner().invoke(app, ["story", "A3", "--run-dir", str(tmp_path), "--out", str(out)])
    assert r.exit_code == 0, r.output
    assert out.read_text(encoding="utf-8").startswith("<!doctype html>")

"""A whole A3 run in shadow mode: drafts only, still shadow after a crash or an approve (fakes only)."""
import json
from pathlib import Path

from keystone_agent.harness.scenario import load_scenario
from keystone_agent.harness.simulation import Simulation
from keystone_agent.llm.gateway import FakeProvider, Gateway
from keystone_agent.runtime.ledger import EventKind
from keystone_agent.testing.fake_policy import a3_fake_responder
from keystone_agent.world.service import AGENT_ID

ROOT = Path(__file__).resolve().parents[1]
SC = load_scenario(ROOT / "scenarios" / "A3-late-submittals.yaml")


def gw() -> Gateway:
    return Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})


def shadow_run(d, **kw):
    sim = Simulation(SC, d, gw(), gw(), shadow=True, **kw)
    sim.start_job()
    sim.step_until()
    return sim


def drafts(sim):
    return [e for e in sim.ledger.events(sim.job_id) if e.kind is EventKind.effect_executed
            and e.payload["result"].get("shadow")]


def test_a3_in_shadow_sends_nothing(tmp_path):
    sim = shadow_run(tmp_path)
    try:
        assert sim.shadow and sim.store.query("message", from_party=AGENT_ID) == []
        assert drafts(sim), "the chase must have been drafted"
        assert json.loads((tmp_path / "run.json").read_text())["shadow"] is True
        approvals = [e for e in sim.ledger.events(sim.job_id) if e.kind is EventKind.approval_granted]
        assert approvals and all("shadow" in e.payload["by"] for e in approvals)
    finally:
        sim.close()


def test_stays_shadow_after_crash_and_restart(tmp_path):
    sim = shadow_run(tmp_path, crash_at="after_execute:send_email#2")
    try:
        assert sim.restarts >= 1 and sim.shadow
        assert sim.store.query("message", from_party=AGENT_ID) == []
        assert len(drafts(sim)) == len({e.payload["key"] for e in drafts(sim)})  # never drafted twice
    finally:
        sim.close()


def test_resume_cannot_leave_shadow(tmp_path):
    shadow_run(tmp_path).close()
    # a plain resume (what `keystone approve` and the daemon do) passes no shadow flag
    sim = Simulation.resume(tmp_path, gw(), gw(), scenario=SC, recover=False, shadow=False)
    try:
        assert sim.shadow and sim.auto_approve
        assert sim.engine.outbox.shadow
    finally:
        sim.close()


def test_normal_run_is_not_shadow(tmp_path):
    sim = Simulation(SC, tmp_path, gw(), gw())
    try:
        assert not sim.shadow and "shadow" not in json.loads((tmp_path / "run.json").read_text())
    finally:
        sim.close()


def test_mapped_real_parties_get_nothing_in_shadow(tmp_path):
    from keystone_agent.connectors.config import ConnectorConfig, PartyMap
    from keystone_agent.testing.fake_connectors import FakeAdapter

    probe = shadow_run(tmp_path / "probe")
    vendors = sorted({e.payload["result"]["target"]["party_id"] for e in drafts(probe)})
    probe.close()
    cfg = ConnectorConfig(enabled={"gmail"}, parties={v: PartyMap(email=f"{v.lower()}@example.test")
                                                      for v in vendors})
    gmail = FakeAdapter("gmail")
    sim = Simulation(SC, tmp_path / "live", gw(), gw(), shadow=True,
                     connectors=(cfg, {"gmail": gmail}))
    try:
        sim.start_job()
        sim.step_until()
        assert drafts(sim) and not gmail.delivered and gmail.lookups == 0
    finally:
        sim.close()


def test_receipt_and_story_label_shadow(tmp_path):
    from keystone_agent.receipt import receipt
    from keystone_agent.story import load_run, render_story

    shadow_run(tmp_path).close()
    r = receipt(tmp_path)
    assert r["ok"], r["checks"]
    assert r["shadow"] is True and r["did"]["messages_sent_outside"] == 0
    assert r["did"]["shadow_drafts"] >= 1
    page = render_story("A3-late-submittals", load_run(tmp_path))
    assert "SHADOW: nothing was sent" in page


def test_shadow_report_from_ledger_only(tmp_path):
    import pytest

    from keystone_agent.shadow import render_markdown, shadow_report
    from keystone_agent.story import RunMissing

    sim = shadow_run(tmp_path)
    n = len(drafts(sim))
    sim.close()
    rep = shadow_report(tmp_path)
    assert rep["label"].startswith("SHADOW: nothing was sent")
    assert rep["totals"]["drafts"] == n
    first = next(i for i in rep["items"] if i["first_chase_at"])
    assert first["days_late_at_first_chase"] is not None and first["drafts"][0]["evidence"]
    md = render_markdown(rep)
    assert "SHADOW: nothing was sent" in md and first["submittal"] in md and "saved" not in md.lower()
    normal = tmp_path / "normal"
    Simulation(SC, normal, gw(), gw()).close()
    with pytest.raises(RunMissing):
        shadow_report(normal)


def test_cli_shadow_report(tmp_path):
    from typer.testing import CliRunner

    from keystone_agent.cli import app

    shadow_run(tmp_path).close()
    r = CliRunner().invoke(app, ["shadow-report", "--workdir", str(tmp_path), "--out", str(tmp_path / "r.md")])
    assert r.exit_code == 0, r.output
    assert "SHADOW: nothing was sent" in (tmp_path / "r.md").read_text()
    r = CliRunner().invoke(app, ["shadow-report", "--workdir", str(tmp_path), "--json"])
    assert json.loads(r.output)["totals"]["drafts"] >= 1
    r = CliRunner().invoke(app, ["receipt", str(tmp_path)])
    assert r.exit_code == 0 and "ok" in r.output


def test_export_and_receipt_cli_say_shadow(tmp_path):
    from typer.testing import CliRunner

    from keystone_agent.cli import app
    from keystone_agent.export import records_for

    shadow_run(tmp_path).close()
    assert records_for(tmp_path)[0] == {"record": "run", "shadow": True, "label": "SHADOW: nothing was sent"}
    assert "SHADOW: nothing was sent" in CliRunner().invoke(app, ["receipt", str(tmp_path)]).output


def test_host_shadow_survives_resume(tmp_path):
    from keystone_agent.host import Host
    from tests.mcp.test_servers import REPO, fake_config

    h = Host(fake_config(tmp_path), tmp_path / "runs", mode="live", repo_root=REPO)
    try:
        assert h.load_scenario("A3", shadow=True)["shadow"] is True
        h.start_job()
        assert h.advance()["awaiting_approvals"] == []  # approvals were automatic
        assert not h.world.store.query("message", from_party=AGENT_ID)
        h.resume("A3")  # as after a killed server
        assert h.sim.shadow and h.sim.engine.outbox.shadow
    finally:
        h.close()

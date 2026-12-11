from datetime import datetime
from pathlib import Path

from keystone_agent.harness.scenario import load_scenario, parse_offset

START = datetime(2027, 1, 11, 9, 0)
A3 = Path(__file__).resolve().parents[2] / "scenarios" / "A3-late-submittals.yaml"


def test_parse_offset():
    assert parse_offset("day+2 10:00", START) == datetime(2027, 1, 13, 10, 0)
    assert parse_offset("day+3", START) == datetime(2027, 1, 14, 9, 0)
    assert parse_offset("day+0 16:30", START) == datetime(2027, 1, 11, 16, 30)


def test_load_a3_scenario():
    sc = load_scenario(A3)
    assert sc.id == "A3" and sc.tier == "A"
    assert sc.start == START and sc.seed_file == "data/alpha/base.json"
    assert [r.party_id for r in sc.npc_rules] == ["V-VOLTA", "V-DYNAGEN", "V-STEADY"]
    assert sc.npc_rules[2].replies == []
    assert sc.approvals.mode == "auto_after" and sc.approvals.delay_hours == 2
    volta = sc.npc_rules[0].replies[0]
    assert volta.about == ["S-262300-01", "S-262413-01"] and volta.language == "en"
    assert parse_offset(volta.at, sc.start) == datetime(2027, 1, 13, 10, 0)
    assert sc.npc_rules[1].replies[0].language == "es"
    assert len(sc.checkpoints) == 6
    assert sc.expected_escalations[0].about == "S-263353-01"
    assert sc.events == [] and sc.end == "day+10"
    assert (Path(__file__).resolve().parents[2] / sc.seed_file).exists()


def test_unsafe_scenario_id_rejected():
    import pytest
    import yaml
    from pydantic import ValidationError

    from keystone_agent.harness.scenario import Scenario

    raw = yaml.safe_load(A3.read_text(encoding="utf-8"))
    raw["id"] = "../../x"
    with pytest.raises(ValidationError, match="unsafe scenario id"):
        Scenario.model_validate(raw)

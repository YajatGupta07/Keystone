from pathlib import Path

from keystone_agent.config import load_config, state_path
from keystone_agent.host import build_gateways
from keystone_agent.llm.cassette import Cassette


def test_state_path_unset_keeps_default(monkeypatch):
    monkeypatch.delenv("KEYSTONE_HOME", raising=False)
    assert state_path("runs", Path("x")) == Path("x")


def test_state_path_set_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("KEYSTONE_HOME", str(tmp_path))
    assert state_path("runs", Path("x")) == tmp_path / "runs"


def test_record_writes_under_home_not_repo(monkeypatch, tmp_path):
    monkeypatch.setenv("KEYSTONE_HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    planner, _ = build_gateways(load_config(profile="groq"), "S1", "record", repo)
    assert Path(planner.cassette.path) == tmp_path / "home" / "cassettes" / "S1" / "calls.jsonl"
    assert isinstance(planner.cassette, Cassette)
    assert not repo.exists()

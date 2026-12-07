"""The router has no project name hard-coded: "Project <Name>" is a label for any name, and plural
class words resolve a package. Extra work after the name still compiles (the model decides)."""

import datetime as dt
from pathlib import Path

import pytest

from keystone_agent.runtime.jobspec import route_job
from keystone_agent.runtime.playbooks import default_playbooks
from keystone_agent.world.seed import load_seed
from keystone_agent.world.store import WorldStore

DATA = Path(__file__).resolve().parents[2] / "data"


@pytest.fixture
def store(tmp_path):
    s = WorldStore(tmp_path / "w.db")
    load_seed(s, DATA / "beta" / "base.json", dt.datetime(2027, 6, 21, 9))
    yield s
    s.close()


@pytest.mark.parametrize("name", ["Beta", "Alpha", "Gamma", "Orion-2"])
def test_any_project_name_is_a_label_not_extra_work(store, name):
    goal = f"Make sure every purchase order on Project {name} is acknowledged."
    assert route_job(goal, store, default_playbooks()).route == "rule"


def test_extra_work_after_a_project_name_still_compiles(store):
    goal = "Make sure every purchase order on Project Beta is acknowledged and buy the cheapest spare."
    assert route_job(goal, store, default_playbooks()).route == "compile"


def test_a_lowercase_word_after_project_is_not_a_name(store):
    goal = "Make sure every purchase order on project zebra is acknowledged."
    assert route_job(goal, store, default_playbooks()).route == "compile"


def test_alpha_is_no_longer_special():
    import keystone_agent.runtime.jobspec as j
    assert "alpha" not in j._BENIGN


@pytest.mark.parametrize("goal", [
    "Make sure every purchase order is acknowledged, then Project Expedite.",
    "Make sure every purchase order is acknowledged project Prepay.",
    "Make sure every purchase order is acknowledged and project Escalate.",
    "Make sure every purchase order on Project Beta is acknowledged and Project Reorder.",
    "Make sure every purchase order is acknowledged; Project Rush vendors."])
def test_a_project_word_not_after_a_preposition_is_extra_work(store, goal):
    assert route_job(goal, store, default_playbooks()).route == "compile"


@pytest.mark.parametrize("goal", [
    "Get the POs acknowledged for Project Reorder and reorder them",
    "Get the POs acknowledged on Project Expedite, expedite every one",
])
def test_the_label_word_elsewhere_in_the_goal_is_still_extra_work(store, goal):
    assert route_job(goal, store, default_playbooks()).route == "compile"

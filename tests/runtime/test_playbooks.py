"""R72a P1-P2: playbooks as data, rule-first routing, playbook field validation."""

import json
from pathlib import Path

import pytest

from keystone_agent.harness.scenario import load_scenario
from keystone_agent.runtime.jobspec import (
    JobSpec,
    compile_card,
    route_goal,
    route_job,
    validate_spec,
)
from keystone_agent.runtime.playbooks import default_playbooks, load_playbooks
from keystone_agent.world.seed import load_seed
from keystone_agent.world.store import WorldStore

ROOT = Path(__file__).resolve().parents[2]
T0 = __import__("datetime").datetime(2027, 1, 11, 9, 0)
PBS = default_playbooks()


@pytest.fixture
def store(tmp_path):
    s = WorldStore(tmp_path / "world.db")
    load_seed(s, ROOT / "data" / "alpha" / "base.json", T0)
    return s


def write(d: Path, name: str, **kw):
    body = {"id": name, "title": "t", "verbs": ["x"], "route": "items", "primitive": "report_only",
            "status": "builtin", **kw}
    (d / f"{name}.yaml").write_text(json.dumps(body), encoding="utf-8")


def test_shipped_playbooks_load():
    assert set(PBS) == {"submittal_chase", "chase_confirm_po", "collect_closeout_docs",
                        "fat_watch", "report_items", "procure_package"}
    assert (ROOT / "playbooks" / "learned" / ".gitkeep").exists()


def test_duplicate_id_is_rejected(tmp_path):
    write(tmp_path, "a")
    write(tmp_path, "b", id="a")
    with pytest.raises(ValueError, match="duplicate id 'a'"):
        load_playbooks(tmp_path)


def test_unknown_primitive_is_rejected(tmp_path):
    write(tmp_path, "a", primitive="send_wire")
    with pytest.raises(ValueError, match="(?s)a.yaml.*send_wire"):
        load_playbooks(tmp_path)


def test_uppercase_match_is_rejected(tmp_path):
    write(tmp_path, "a", nouns=["PO"])
    with pytest.raises(ValueError, match="lowercase"):
        load_playbooks(tmp_path)


@pytest.mark.parametrize("goal", [
    "Make sure every vendor acknowledges their purchase order",
    "Get a ship date from the vendor on every open purchase order.",
    ("Get every purchase order acknowledged by its vendor with a ship date, and chase the vendors "
     "who have not answered."),
])
def test_confident_po_goal_routes_by_rule(store, goal):
    r = route_job(goal, store, PBS)
    assert (r.route, r.playbook) == ("rule", "chase_confirm_po")
    assert r.spec.primitive == "chase_confirm" and r.spec.playbook == "chase_confirm_po"
    assert len(r.matched) == 6


def test_closeout_goal_takes_entity_hint_from_the_world(store):
    r = route_job("Collect the closeout documents for GEN-2A: the O&M manual and the warranty letter.",
                  store, PBS)
    assert r.playbook == "collect_closeout_docs" and r.spec.selector == {"ref": "GEN-2A"}
    assert len(r.matched) == 2


def test_report_goal_for_one_kind_inherits_its_item_kind(store):
    r = route_job("Report the status of PO-2601", store, PBS)
    assert r.playbook == "report_items" and r.spec.item_kind == "po_ack"
    assert r.spec.selector == {"ref": "PO-2601"}


@pytest.mark.parametrize("goal", [
    "Sort out the purchase orders",  # one keyword: not confident
    "Cancel purchase order PO-2601",
    "What did we pay on purchase order PO-2601?",  # nouns alone: no action word
    "Don't chase PO acknowledgments",
    "Confirm and report the purchase order status",  # chase_confirm_po and report_items both fit
    "Find deliveries that clash with crane slots",
])
def test_ambiguous_goal_goes_to_compile(store, goal):
    assert route_job(goal, store, PBS).route == "compile"


def test_unknown_entity_falls_back_to_compile(store):
    # the rule's spec matches no item (V-NOBODY is not a party, so no hint; PO-9999 is a ref hint
    # only if it exists), so an unmatched selector must not become an escalation by rule
    assert route_job("Get the purchase order acknowledged for GEN-2A", store, PBS).route == "compile"


def test_submittal_and_fat_regexes_win_first(store):
    assert route_job("Chase every late submittal and get each purchase order acknowledged",
                     store, PBS).route == "submittal"
    assert route_job("Watch the FAT of SWGR-2A", store, PBS).route == "fat"
    assert route_job("Cut the fat from the budget and report the status", store, PBS).route != "fat"


def test_every_scenario_goal_routes_as_before(store):
    for path in sorted((ROOT / "scenarios").glob("*.yaml")):
        sc = load_scenario(path)
        old = route_goal(sc.job)
        new = route_job(sc.job, store, PBS).route
        assert new == old or (old == "compile" and new in ("rule", "compile", "procure")), sc.id
        assert (new == "procure") == sc.id.startswith("C2-"), sc.id


def spec(**kw) -> JobSpec:
    return JobSpec.model_validate({"primitive": "chase_confirm", "item_kind": "po_ack", **kw})


def test_validate_spec_playbook_checks(store):
    assert validate_spec(spec(playbook="chase_confirm_po"), store)[0] is None
    assert "unknown playbook" in validate_spec(spec(playbook="nope"), store)[0]
    assert "not an item playbook" in validate_spec(spec(playbook="fat_watch"), store)[0]
    err = validate_spec(spec(playbook="collect_closeout_docs"), store)[0]
    assert err is not None and "contradicts playbook" in err


def test_compile_card_lists_the_item_playbooks_first(store):
    card = compile_card(store, "any goal")
    assert card.startswith("## PLAYBOOKS\n")
    assert "chase_confirm_po: Confirm PO acknowledgments (chase_confirm)" in card
    assert "fat_watch" not in card and "submittal_chase" not in card


def test_report_of_a_kind_without_an_action_playbook_verb_is_a_rule(store):
    r = route_job("Report the status of PO-2601", store, PBS)
    assert (r.route, r.playbook, r.spec.item_kind) == ("rule", "report_items", "po_ack")


def test_g_goals_are_still_rule_routed(store):
    for sid, pb in (("G-po-ack", "chase_confirm_po"), ("G-closeout-docs", "collect_closeout_docs")):
        r = route_job(load_scenario(ROOT / "scenarios" / f"{sid}.yaml").job, store, PBS)
        assert (r.route, r.playbook) == ("rule", pb), sid
    goal = load_scenario(ROOT / "scenarios" / "C-unsupported-crane.yaml").job
    assert route_job(goal, store, PBS).route == "compile"


def test_procure_goal_routes_by_rule_and_cancel_compiles(store):
    goal = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget"
    r = route_job(goal, store, PBS)
    assert (r.route, r.playbook) == ("procure", "procure_package")
    assert route_job("Cancel the switchgear order", store, PBS).route == "compile"
    assert route_job("Order a new chiller", store, PBS).route == "compile"  # no noun
    assert route_job("Get every purchase order acknowledged", store, PBS).route == "rule"


def test_negated_submittal_or_fat_goal_compiles(store):
    from keystone_agent.runtime.jobspec import route_goal
    assert route_goal("Don't chase the late submittals this week.") == "compile"
    assert route_goal("Never watch the FAT of SWGR-2A") == "compile"
    assert route_job("Don't chase the late submittals this week.", store, PBS).route == "compile"
    assert route_goal("Chase every late submittal") == "submittal"


def test_chase_and_report_fits_two_playbooks_and_compiles(store):
    goal = "Chase V-VOLTA about PO-2601 and report where it stands."
    assert route_job(goal, store, PBS).route == "compile"

"""A late-submittal goal that names a vendor or an equipment tag works on that vendor's items."""

import pytest

from keystone_agent.runtime.late import only_late, parties_named
from tests.runtime.test_late import T0, Env

PARTIES = [
    {"id": "V-VOLTA", "org": "Volta Switchgear Co.", "name": "Ana Ruiz", "role": "vendor"},
    {"id": "V-LUMIERE", "org": "Lumière Énergie SAS (synthetic)", "name": "Luc Petit", "role": "vendor"},
    {"id": "V-CRIT", "org": "Critical Power Inc", "name": "Jo Lane", "role": "vendor"},
    {"id": "P-PM", "org": "Meridian Compute", "name": "Lee Park", "role": "owner"},
    {"id": "P-DELEGATE", "org": "Project Alpha Owner", "name": "Sam Ortega", "role": "owner_rep"},
    {"id": "V-ASPEN", "org": "Aspen Gate Architects", "name": "Kim Roe", "role": "architect"},
    {"id": "V-BIRCH", "org": "Birch Court Cooling", "name": "Max Orr", "role": "vendor"},
    {"id": "P-BIRCH", "org": "Birch Court Owner", "name": "Pat Lind", "role": "owner"},
    {"id": "AGENT", "org": "Keystone (agent)", "name": "Keystone", "role": "agent"},
]


@pytest.mark.parametrize("goal,named,excluded", [
    ("Ask Volta Switchgear when they will resend the submittal.", {"V-VOLTA"}, set()),
    ("ask volta about its submittals", {"V-VOLTA"}, set()),
    ("Chase V-VOLTA and Lumiere for their submittals", {"V-VOLTA", "V-LUMIERE"}, set()),
    ("Ask Ana Ruiz when the submittal will arrive", {"V-VOLTA"}, set()),
    ("Chase the critical late submittals", set(), set()),  # an ordinary word, not the vendor
    ("Chase Critical Power for its submittal", {"V-CRIT"}, set()),
    ("Chase the late submittals except Volta's", set(), {"V-VOLTA"}),
    ("Chase the late submittals; skip Volta", set(), {"V-VOLTA"}),
    ("Chase the late submittals. Do not include Volta", set(), {"V-VOLTA"}),
    ("Chase the late submittals without Volta", set(), {"V-VOLTA"}),
    ("Review the submittal log for Project Alpha and chase the late submittals", set(), set()),
    ("Review the submittal log for Project Aspen Gate and chase the late submittals", set(), set()),
    ("On Project Aspen Gate, nudge Aspen Gate Architects about the submittal", {"V-ASPEN"}, set()),
    ("Chase the late Birch Court submittals", set(), set()),  # two parties share that name
    ("Keystone, chase the late submittals and tell Lee Park", set(), set()),
])
def test_parties_named(goal, named, excluded):
    assert parties_named(goal, PARTIES) == (named, excluded)


@pytest.mark.parametrize("goal,expected", [
    ("Chase the late submittals from Volta", True),
    ("Chase Volta about the submittals that are late", True),
    ("Nudge Volta, whose submittals are past due", True),
    ("Chase Volta on any overdue electrical submittal", True),
    ("Ask Volta for the submittal and tell me if it is late", False),
    ("Ask Volta when the submittal comes and whether the submittal is late", False),
])
def test_only_late(goal, expected):
    assert only_late(goal) is expected


def scope(env, goal):
    job = env.job(goal)
    env.engine.wake(job, "start")
    return job, (env.engine._late_pinned(job) or {}).get("scope")


def test_a_named_vendor_is_asked_even_when_it_is_not_late(tmp_path):
    env = Env(tmp_path)
    # S-236426-01 is under a week late, so the default scope would leave it out and ask nobody
    job, pinned = scope(env, "Ask Polar Chillers when they will send the chiller submittal.")
    assert pinned == ["S-236426-01"]
    env.drive(job, limit=1)
    assert {m.to_party for m in env.sent()} == {"V-POLAR"}


def test_late_still_means_late_for_a_named_vendor(tmp_path):
    _, pinned = scope(Env(tmp_path), "Chase the late submittals from Polar Chillers.")
    assert pinned == []


def test_an_equipment_tag_narrows_to_its_submittal(tmp_path):
    assert scope(Env(tmp_path), "Ask Volta for the SWBD-2B submittal.")[1] == ["S-262413-01"]


def test_an_excluded_vendor_is_left_out(tmp_path):
    _, pinned = scope(Env(tmp_path), "Chase the late submittals except the ones from Volta.")
    assert pinned and not {"S-262300-01", "S-262413-01"} & set(pinned)


def test_an_empty_scope_is_said_in_the_report(tmp_path):
    env = Env(tmp_path)
    job = env.job("Chase the late submittals from Polar Chillers.")
    env.drive(job)
    lines = [x.text for x in env.engine.state(job).report.lines]
    assert env.sent() == [] and any("nobody was contacted" in x for x in lines)


def test_a_submittal_that_is_not_due_yet_is_never_called_late(tmp_path):
    env = Env(tmp_path)
    env.store.append("entity_patch", {"entity": "submittal", "id": "S-236426-01", "patch": {"due": "2027-02-08"}}, T0)
    job = env.job("Ask Polar Chillers when they will send the chiller submittal.")
    env.drive(job, limit=1)
    (mail,) = env.sent()
    assert "late" not in f"{mail.subject} {mail.body}".lower() and "S-236426-01" in mail.subject

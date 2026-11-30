"""CPM and submittal schedule risk, checked against the Project Alpha seed."""

import json
from datetime import date
from pathlib import Path

import pytest

from buzzers_blaster.runtime.decisions import EvidenceRef
from buzzers_blaster.world.models import Activity, Submittal

SEED = Path(__file__).resolve().parents[2] / "data" / "alpha" / "base.json"
DAY0 = date(2027, 1, 11)  # Day 0 = 2027-01-11 (Monday), per the seed section.


@pytest.fixture(scope="module")
def seed() -> dict:
    return json.loads(SEED.read_text(encoding="utf-8"))


@pytest.fixture
def activities(seed) -> list[Activity]:
    return [Activity(**row) for row in seed["activity"]]


@pytest.fixture
def submittals(seed) -> list[Submittal]:
    return [Submittal(**row) for row in seed["submittal"]]


def test_cpm_seed_network(activities):
    from buzzers_blaster.specialists.cpm import compute

    result = compute(activities)

    assert result.finish == 68
    assert result.ls == {
        "A100": 0,
        "A110": 30,
        "A120": 35,
        "A130": 37,
        "A140": 39,
        "A150": 41,
        "A160": 43,
        "A170": 48,
        "A180": 58,
    }
    assert result.total_float["A130"] == 7
    assert result.total_float["A150"] == 11
    assert result.total_float["A170"] == 11
    assert {k for k, v in result.total_float.items() if v != 0} == {"A130", "A150", "A170"}
    assert result.critical == {"A100", "A110", "A120", "A140", "A160", "A180"}


def test_cycle_raises(activities):
    from buzzers_blaster.specialists.cpm import compute

    activities[0] = Activity(id="A100", name="x", duration_days=30, predecessors=["A180"])
    with pytest.raises(ValueError):
        compute(activities)


def test_unknown_predecessor_raises(activities):
    from buzzers_blaster.specialists.cpm import compute

    activities.append(Activity(id="A190", name="x", duration_days=1, predecessors=["NOPE"]))
    with pytest.raises(ValueError):
        compute(activities)


def test_slip_impact_a110_3_days_delays_finish_3(activities):
    from buzzers_blaster.specialists.cpm import slip_impact

    impact = slip_impact(activities, "A110", 3)

    assert impact.new_finish == 71
    assert impact.delay_days == 3
    # A110 is critical (float 0), so no float is absorbed.
    assert impact.float_consumed == 0


def test_slip_impact_a130_absorbs_float(activities):
    from buzzers_blaster.specialists.cpm import slip_impact

    impact = slip_impact(activities, "A130", 3)

    # A130 has 7 days of float: the finish does not move.
    assert impact.delay_days == 0
    assert impact.float_consumed == 3


def test_risk_matches_expected(activities, submittals):
    from buzzers_blaster.specialists.cpm import compute, submittal_schedule_risk

    cpm = compute(activities)
    promised = {
        "S-262300-01": date(2027, 1, 15),  # V-VOLTA resubmit
        "S-262413-01": date(2027, 1, 15),  # V-VOLTA resubmit
        "S-263213-01": date(2027, 1, 20),  # V-DYNAGEN reply
    }
    items = submittal_schedule_risk(submittals, cpm, DAY0, promised)
    by_id = {item.submittal_id: item for item in items}

    assert [item.submittal_id for item in items] == [s.id for s in submittals]
    at_risk = {sid for sid, item in by_id.items() if item.at_risk is True}
    assert at_risk == {"S-262300-01", "S-263213-01"}
    assert by_id["S-262413-01"].at_risk is False

    assert by_id["S-262300-01"].arrival_day == 34
    assert by_id["S-262300-01"].late_start_day == 30
    assert by_id["S-262300-01"].margin_days == -4
    assert by_id["S-262413-01"].arrival_day == 29
    assert by_id["S-262413-01"].margin_days == 6
    assert by_id["S-263213-01"].arrival_day == 44
    assert by_id["S-263213-01"].late_start_day == 37

    unpromised = by_id["S-263353-01"]
    assert unpromised.basis == "no_vendor_date"
    assert unpromised.at_risk is None
    assert unpromised.arrival_day is None
    assert unpromised.margin_days is None


def test_risk_evidence_has_computation_and_activity(activities, submittals):
    from buzzers_blaster.specialists.cpm import compute, submittal_schedule_risk

    cpm = compute(activities)
    items = submittal_schedule_risk(
        submittals, cpm, DAY0, {"S-262300-01": date(2027, 1, 15)}
    )
    item = next(i for i in items if i.submittal_id == "S-262300-01")

    assert item.evidence[0] == EvidenceRef(
        kind="computation",
        id="cpm-risk:S-262300-01",
        quote=item.evidence[0].quote,
    )
    assert "day 4" in item.evidence[0].quote
    assert "34 > day 30" in item.evidence[0].quote or "34 > late start day 30" in item.evidence[0].quote
    assert item.evidence[1] == EvidenceRef(kind="activity", id="A110")


def test_risk_uses_promised_date_field_when_no_override(activities, submittals):
    from buzzers_blaster.specialists.cpm import compute, submittal_schedule_risk

    cpm = compute(activities)
    submittals[0] = submittals[0].model_copy(update={"promised_date": date(2027, 1, 15)})
    items = submittal_schedule_risk(submittals, cpm, DAY0, {})
    assert items[0].basis == "vendor_date"
    assert items[0].at_risk is True


def test_risk_unknown_needed_for_raises(activities, submittals):
    from buzzers_blaster.specialists.cpm import compute, submittal_schedule_risk

    cpm = compute(activities)
    submittals[0] = submittals[0].model_copy(update={"needed_for": "A999"})
    with pytest.raises(ValueError):
        submittal_schedule_risk(submittals, cpm, DAY0, {})


def test_tentative_date_never_clears_risk():
    from datetime import date

    from buzzers_blaster.specialists.cpm import compute, reconfirm_date, submittal_schedule_risk
    from buzzers_blaster.world.models import Activity, Submittal

    acts = [Activity(id="A", name="a", duration_days=40, predecessors=[]),
            Activity(id="B", name="b", duration_days=5, predecessors=["A"])]
    day0 = date(2027, 1, 11)

    def sub(sid, promised, firm):
        return Submittal(id=sid, spec_section="x", equipment_id="E", vendor_id="V",
                         status="resubmit_promised", due=date(2026, 12, 1), review_days=10,
                         fab_lead_days=5, needed_for="B", promised_date=promised,
                         promised_firm=firm)

    subs = [sub("S-1", date(2027, 1, 13), False), sub("S-2", date(2027, 2, 20), False),
            sub("S-3", date(2027, 1, 13), True)]
    risk = {r.submittal_id: r for r in submittal_schedule_risk(subs, compute(acts), day0, {})}
    assert (risk["S-1"].basis, risk["S-1"].at_risk) == ("hedged_vendor_date", None)  # not "ok"
    assert (risk["S-2"].basis, risk["S-2"].at_risk) == ("hedged_vendor_date", True)  # late
    assert (risk["S-3"].basis, risk["S-3"].at_risk) == ("vendor_date", False)
    assert "tentative" in risk["S-1"].evidence[0].quote
    assert reconfirm_date(date(2027, 1, 18)) == date(2027, 1, 14)  # skips the weekend
    assert reconfirm_date(date(2027, 1, 15)) == date(2027, 1, 13)

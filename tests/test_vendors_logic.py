"""Kept / slipped / unknown for recorded promises, on plain data (no run needed)."""
from datetime import date, datetime

from keystone_agent.vendors import judge_promises, label_for, median


def P(sid, d, at, ref):
    return {"submittal": sid, "date": date.fromisoformat(d), "at": datetime.fromisoformat(at), "ref": ref}


def test_later_different_date_for_same_submittal_is_slipped():
    out = judge_promises([P("S1", "2027-01-20", "2027-01-12T09:00", "a"),
                          P("S1", "2027-01-27", "2027-01-19T09:00", "b")], {})
    assert [o["outcome"] for o in out] == ["slipped", "unknown"]
    assert out[0]["evidence"] == ["b"]


def test_delivered_on_or_before_promise_is_kept():
    d = {"S1": [(datetime(2027, 1, 20, 16), "x")]}
    out = judge_promises([P("S1", "2027-01-20", "2027-01-12T09:00", "a")], d)
    assert out[0]["outcome"] == "kept" and out[0]["evidence"] == ["x"]


def test_delivered_after_promise_is_slipped():
    d = {"S1": [(datetime(2027, 1, 21, 8), "x")]}
    assert judge_promises([P("S1", "2027-01-20", "2027-01-12T09:00", "a")], d)[0]["outcome"] == "slipped"


def test_no_outcome_is_unknown_and_other_submittals_do_not_mix():
    out = judge_promises([P("S1", "2027-01-20", "2027-01-12T09:00", "a"),
                          P("S2", "2027-01-22", "2027-01-12T09:00", "b")],
                         {"S2": [(datetime(2027, 1, 21), "y")]})
    assert [o["outcome"] for o in out] == ["unknown", "kept"]


def test_delivery_before_the_promise_was_made_does_not_count():
    d = {"S1": [(datetime(2027, 1, 5), "old")]}
    assert judge_promises([P("S1", "2027-01-20", "2027-01-12T09:00", "a")], d)[0]["outcome"] == "unknown"


def test_median_and_labels():
    assert median([]) is None and median([4, 2, 10]) == 4 and median([1, 3]) == 2
    base = {"chases_sent": 0, "replies": 0, "kept": 0, "slipped": 0, "silence": 0, "bank": 0}
    assert label_for(**{**base, "chases_sent": 2}) == "unresponsive"
    assert label_for(**{**base, "chases_sent": 2, "replies": 1, "kept": 2}) == "reliable"
    assert label_for(**{**base, "chases_sent": 2, "replies": 1, "kept": 2, "slipped": 1}) == "watch"
    assert label_for(**{**base, "bank": 1}) == "watch"
    assert label_for(**{**base, "chases_sent": 1}) == "insufficient data"

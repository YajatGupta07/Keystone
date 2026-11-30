from datetime import date, datetime

import pytest

from buzzers_blaster.harness.clock import Timer, VirtualClock, add_business_days


def test_add_business_days_skips_weekend():
    # 2027-01-15 is a Friday; one business day later is Monday 2027-01-18.
    start = datetime(2027, 1, 15, 9, 0)
    assert add_business_days(start, 1) == datetime(2027, 1, 18, 9, 0)


def test_add_business_days_skips_holidays():
    start = datetime(2027, 1, 14, 9, 0)  # Thursday
    holidays = {date(2027, 1, 15)}  # Friday is a holiday
    assert add_business_days(start, 1, holidays) == datetime(2027, 1, 18, 9, 0)


def test_add_business_days_zero_returns_start_unchanged():
    start = datetime(2027, 1, 16, 9, 0)  # Saturday, n=0 must not move it
    assert add_business_days(start, 0) == start


def test_add_business_days_from_weekend_counts_from_next_business_day():
    start = datetime(2027, 1, 16, 9, 0)  # Saturday
    assert add_business_days(start, 1) == datetime(2027, 1, 18, 9, 0)


def test_pop_due_orders_ties_by_id():
    t = datetime(2027, 1, 18, 9, 0)
    clock = VirtualClock(datetime(2027, 1, 15, 9, 0))
    first = clock.schedule(t, {"name": "a"})
    second = clock.schedule(t, {"name": "b"})
    later = clock.schedule(datetime(2027, 1, 25, 9, 0), {"name": "c"})

    assert (first, second, later) == (1, 2, 3)
    due = clock.pop_due(t)
    assert due == [
        Timer(timer_id=1, at=t, payload={"name": "a"}),
        Timer(timer_id=2, at=t, payload={"name": "b"}),
    ]
    assert clock.next_at() == datetime(2027, 1, 25, 9, 0)
    assert clock.pop_due(t) == []


def test_pop_due_orders_by_time_before_id():
    clock = VirtualClock(datetime(2027, 1, 15, 9, 0))
    clock.schedule(datetime(2027, 1, 20, 9, 0), {"name": "late"})  # id 1
    clock.schedule(datetime(2027, 1, 16, 9, 0), {"name": "early"})  # id 2
    due = clock.pop_due(datetime(2027, 1, 21, 9, 0))
    assert [t.payload["name"] for t in due] == ["early", "late"]


def test_advance_to_moves_now_forward():
    clock = VirtualClock(datetime(2027, 1, 15, 9, 0))
    clock.advance_to(datetime(2027, 1, 18, 9, 0))
    assert clock.now() == datetime(2027, 1, 18, 9, 0)


def test_advance_backwards_raises():
    clock = VirtualClock(datetime(2027, 1, 15, 9, 0))
    with pytest.raises(ValueError):
        clock.advance_to(datetime(2027, 1, 14, 9, 0))


def test_next_at_is_none_when_empty():
    clock = VirtualClock(datetime(2027, 1, 15, 9, 0))
    assert clock.next_at() is None

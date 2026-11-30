from datetime import datetime, timedelta

import pytest

from buzzers_blaster.harness.faults import FaultInjector, FaultRule, SimulatedCrash, ToolUnavailable

T0 = datetime(2027, 1, 11, 9, 0)


def test_rule_window_and_count():
    rule = FaultRule(tool="mail_send", start=T0, end=T0 + timedelta(hours=1), count=2)
    inj = FaultInjector([rule])
    inj.before_tool("mail_send", T0 - timedelta(minutes=1))  # before window
    inj.before_tool("records_get", T0)  # other tool
    for _ in range(2):
        with pytest.raises(ToolUnavailable):
            inj.before_tool("mail_send", T0)
    inj.before_tool("mail_send", T0)  # count exhausted


def test_end_is_exclusive_and_open_ended():
    inj = FaultInjector(
        [
            FaultRule(tool="a", start=T0, end=T0 + timedelta(hours=1), count=5),
            FaultRule(tool="b", start=T0, end=None, count=1),
        ]
    )
    inj.before_tool("a", T0 + timedelta(hours=1))
    with pytest.raises(ToolUnavailable):
        inj.before_tool("b", T0 + timedelta(days=30))


def test_simulated_crash_carries_point():
    exc = SimulatedCrash("after_message")
    assert exc.point == "after_message"
    assert "after_message" in str(exc)

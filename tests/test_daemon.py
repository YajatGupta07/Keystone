import threading
from datetime import datetime

from keystone_agent.daemon import run_loop


class FakeSim:
    def __init__(self, fail_first=False):
        self.calls, self.fail_first = [], fail_first

    def step_until(self, t):
        self.calls.append(t)
        if self.fail_first and len(self.calls) == 1:
            raise RuntimeError("boom api_key=sekret123")
        return {"stopped": "idle"}

    def awaiting_approvals(self):
        return []


def test_runs_max_iterations_and_a_failed_tick_is_not_fatal():
    sim, t = FakeSim(fail_first=True), datetime(2027, 1, 1)
    assert run_loop(sim, 0, threading.Event(), max_iterations=3, now=lambda: t) == 3
    assert sim.calls == [t, t, t]


def test_stop_event_ends_the_loop_before_the_next_tick():
    stop = threading.Event()
    stop.set()
    assert run_loop(FakeSim(), 0, stop) == 0

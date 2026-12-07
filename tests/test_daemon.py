import threading

from keystone_agent import daemon
from keystone_agent.lock import LockHeld


def _loop(ticks, interval=10, n=None, monkeypatch=None):
    waits = []
    monkeypatch.setattr(daemon, "_wait", lambda stop, s: waits.append(s))
    it = iter(ticks)

    def tick():
        r = next(it)
        if isinstance(r, Exception):
            raise r
        return r

    return daemon.run_loop(tick, interval, threading.Event(), max_iterations=n or len(ticks)), waits


def test_runs_max_iterations(monkeypatch):
    n, waits = _loop(["a", "b", "c"], monkeypatch=monkeypatch)
    assert n == 3 and waits == [10, 10]


def test_failures_back_off_exponentially_cap_and_log_error_once(monkeypatch, caplog):
    import logging

    monkeypatch.setattr(daemon, "MAX_BACKOFF_S", 35)
    boom = RuntimeError("boom api_key=sekret123")
    with caplog.at_level(logging.INFO, logger="keystone"):
        monkeypatch.setattr(daemon.log, "propagate", True)
        _n, waits = _loop([boom, boom, boom, boom, "ok", "ok"], monkeypatch=monkeypatch)
    assert waits == [20, 35, 35, 35, 10]  # doubled, capped, reset after a good tick
    assert len({r.getMessage() for r in caplog.records if r.levelno == logging.ERROR}) == 1  # one tick logged


def test_a_locked_run_is_skipped_without_backoff(monkeypatch):
    _n, waits = _loop([LockHeld("x"), "ok"], monkeypatch=monkeypatch)
    assert waits == [10]


def test_stop_event_ends_the_loop_before_the_next_tick():
    stop = threading.Event()
    stop.set()
    assert daemon.run_loop(lambda: "x", 0, stop) == 0

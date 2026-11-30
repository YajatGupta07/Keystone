from datetime import datetime, timedelta

import pytest
from pydantic import ValidationError

from buzzers_blaster.runtime.decisions import Decision, Escalation
from buzzers_blaster.runtime.ledger import EventKind, Ledger

T0 = datetime(2026, 1, 5, 9, 0)


def t(n: int) -> datetime:
    return T0 + timedelta(hours=n)


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path / "ledger.db")


def test_ledger_append_monotonic_seq(ledger):
    s1 = ledger.append("j1", EventKind.job_created, {"goal": "g"}, t(0))
    s2 = ledger.append("j2", EventKind.job_created, {"goal": "h"}, t(1))
    s3 = ledger.append("j1", EventKind.wake, {"reason": "r"}, t(2), parent_seq=s1)
    assert (s1, s2, s3) == (1, 2, 3)
    assert [e.seq for e in ledger.events()] == [1, 2, 3]
    assert [e.seq for e in ledger.events(job_id="j1")] == [1, 3]
    assert [e.seq for e in ledger.events(upto_seq=2)] == [1, 2]
    last = ledger.events()[-1]
    assert last.parent_seq == 1
    assert last.kind is EventKind.wake
    assert last.sim_time == t(2)
    assert last.wall_time.tzinfo is not None


def test_ledger_fork(ledger):
    for n in range(3):
        ledger.append("j1", EventKind.wake, {"reason": str(n)}, t(n))
    forked = ledger.fork("alt", upto_seq=2)
    assert forked.branch_id == "alt"
    assert [e.seq for e in forked.events()] == [1, 2]
    assert forked.append("j1", EventKind.wake, {"reason": "x"}, t(5)) == 3
    assert len(ledger.events()) == 3
    assert [e.payload["reason"] for e in ledger.events()] == ["0", "1", "2"]
    with pytest.raises(ValueError):
        ledger.fork("alt", upto_seq=1)


def test_decision_rejects_confidence_above_1():
    with pytest.raises(ValidationError):
        Escalation(
            about="a", question="q", options=[], evidence=[], confidence=1.5, reason="r"
        )
    with pytest.raises(ValidationError):
        Escalation(
            about="a", question="q", options=[], evidence=[], confidence=-0.1, reason="r"
        )
    d = Decision(
        actions=[], waits=[], escalations=[], plan_diff=None, done=False, report=None
    )
    assert d.done is False


def test_durable_wal_journal(ledger):
    # one fsync per commit, and still full durability for every committed event
    assert ledger._conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert ledger._conn.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL


def test_events_see_appends_from_another_connection(ledger, tmp_path):
    ledger.append("j1", EventKind.job_created, {"goal": "g"}, t(0))
    assert [e.seq for e in ledger.events()] == [1]
    other = Ledger(tmp_path / "ledger.db")  # e.g. a restarted process on the same file
    other.append("j2", EventKind.job_created, {"goal": "h"}, t(1))
    ledger.append("j1", EventKind.wake, {"reason": "r"}, t(2))
    assert [e.seq for e in ledger.events()] == [1, 2, 3]
    assert [e.seq for e in ledger.events("j1")] == [1, 3]
    assert [e.seq for e in ledger.events("j1", upto_seq=2)] == [1]
    assert [e.seq for e in other.events("j1")] == [1, 3]
    other.close()


def test_ledger_has_engine_note_kind(ledger):
    ledger.append("j1", EventKind.engine_note, {"wake_end": True}, t(0))
    assert ledger.events(job_id="j1")[-1].kind is EventKind.engine_note

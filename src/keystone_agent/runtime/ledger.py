"""Append-only agent ledger backed by SQLite.

The ledger is the agent's only memory; job state is a pure fold over it (see
``state.fold``). One database file holds many branches; ``seq`` is numbered per
branch from 1. ``wall_time`` is recorded for humans and never used for logic.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel

from keystone_agent.dbversion import open_schema

SCHEMA_VERSION = 1
_MIGRATIONS: dict = {}  # {n: fn(conn)} upgrades a version-n file to n+1 (none yet)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger_events (
    branch_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    job_id TEXT NOT NULL,
    sim_time TEXT NOT NULL,
    wall_time TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    parent_seq INTEGER,
    PRIMARY KEY (branch_id, seq)
);
CREATE INDEX IF NOT EXISTS ledger_events_job ON ledger_events (branch_id, job_id, seq);
"""


def _tune(conn: sqlite3.Connection) -> None:
    """WAL journal: one fsync per commit instead of several, and readers never block the
    writer. ``synchronous`` stays FULL, so every committed event survives a crash."""
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")


INTAKE_JOB = "INTAKE"  # the ledger job that carries channel-request acknowledgements


class EventKind(StrEnum):
    job_created = "job_created"
    plan_proposed = "plan_proposed"
    plan_approved = "plan_approved"
    plan_diff = "plan_diff"
    plan_approval_requested = "plan_approval_requested"  # R72d: a composed plan awaits a human
    playbook_learned = "playbook_learned"  # R72d: an approved, finished composition was saved
    wake = "wake"
    observation = "observation"
    decision = "decision"
    intent = "intent"
    approval_requested = "approval_requested"
    approval_granted = "approval_granted"
    approval_denied = "approval_denied"
    effect_executed = "effect_executed"
    effect_confirmed = "effect_confirmed"
    effect_failed = "effect_failed"
    reconcile = "reconcile"
    specialist_call = "specialist_call"
    escalation = "escalation"
    report = "report"
    memory_write = "memory_write"
    policy_eval = "policy_eval"  # a real policy-rule evaluation (Phase 2 Task 7)
    engine_note = "engine_note"  # engine bookkeeping; fold ignores it (ruling R38)
    restart = "restart"


class LedgerEvent(BaseModel):
    seq: int
    branch_id: str
    job_id: str
    sim_time: datetime
    wall_time: datetime
    kind: EventKind
    payload: dict
    parent_seq: int | None = None


def _json_default(value: object) -> str:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


class Ledger:
    def __init__(self, db_path: Path, branch_id: str = "main") -> None:
        self.db_path = Path(db_path)
        self.branch_id = branch_id
        self._cache: list[LedgerEvent] = []  # every event read so far, in seq order
        self._by_job: dict[str, list[LedgerEvent]] = {}  # the same events, per job (B8)
        # isolation_level=None: we issue BEGIN/COMMIT ourselves.
        self._conn = sqlite3.connect(self.db_path, isolation_level=None)
        _tune(self._conn)
        try:
            open_schema(self._conn, _SCHEMA, SCHEMA_VERSION, _MIGRATIONS)
        except BaseException:
            self._conn.close()
            raise

    def close(self) -> None:
        self._conn.close()

    def append(
        self,
        job_id: str,
        kind: EventKind,
        payload: dict,
        sim_time: datetime,
        parent_seq: int | None = None,
    ) -> int:
        """Append one event and return its per-branch seq."""
        kind = EventKind(kind)
        payload_json = json.dumps(payload, default=_json_default, sort_keys=True)
        wall = datetime.now(UTC).isoformat()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            seq = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM ledger_events WHERE branch_id = ?",
                (self.branch_id,),
            ).fetchone()[0]
            self._conn.execute(
                "INSERT INTO ledger_events (branch_id, seq, job_id, sim_time, wall_time, kind,"
                " payload, parent_seq) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self.branch_id, seq, job_id, sim_time.isoformat(), wall, kind.value,
                    payload_json, parent_seq,
                ),
            )
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        return seq

    def events(self, job_id: str | None = None, upto_seq: int | None = None) -> list[LedgerEvent]:
        """This branch's events in seq order, optionally one job's and/or up to a seq.

        The log is append-only, so parsed events are cached and each call reads only the
        rows appended since the last one (by any connection). Treat the returned events as
        read-only: they are shared between calls.
        """
        self._read_new()
        source = self._cache if job_id is None else self._by_job.get(job_id, [])
        if upto_seq is None:
            return list(source)
        return [e for e in source if e.seq <= upto_seq]

    def _read_new(self) -> None:
        last = self._cache[-1].seq if self._cache else 0
        rows = self._conn.execute(
            "SELECT seq, branch_id, job_id, sim_time, wall_time, kind, payload, parent_seq"
            " FROM ledger_events WHERE branch_id = ? AND seq > ? ORDER BY seq",
            (self.branch_id, last),
        ).fetchall()
        new = [
            LedgerEvent(
                seq=seq,
                branch_id=branch,
                job_id=job,
                sim_time=datetime.fromisoformat(sim),
                wall_time=datetime.fromisoformat(wall),
                kind=EventKind(kind),
                payload=json.loads(payload),
                parent_seq=parent,
            )
            for seq, branch, job, sim, wall, kind, payload, parent in rows
        ]
        self._cache.extend(new)
        for e in new:
            self._by_job.setdefault(e.job_id, []).append(e)

    def fork(self, new_branch_id: str, upto_seq: int) -> Ledger:
        """Copy events 1..upto_seq into a new branch (same seqs) and return its ledger."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            exists = self._conn.execute(
                "SELECT 1 FROM ledger_events WHERE branch_id = ? LIMIT 1", (new_branch_id,)
            ).fetchone()
            if exists:
                raise ValueError(f"branch {new_branch_id!r} already exists")
            self._conn.execute(
                "INSERT INTO ledger_events (branch_id, seq, job_id, sim_time, wall_time, kind,"
                " payload, parent_seq) SELECT ?, seq, job_id, sim_time, wall_time, kind, payload,"
                " parent_seq FROM ledger_events WHERE branch_id = ? AND seq <= ?",
                (new_branch_id, self.branch_id, upto_seq),
            )
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        return Ledger(self.db_path, branch_id=new_branch_id)

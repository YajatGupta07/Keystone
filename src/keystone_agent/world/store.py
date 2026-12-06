"""Append-only, event-sourced world store backed by SQLite.

Every change is an event in ``world_events``. The ``entities`` and ``effects``
tables are a projection of that log, updated in the same transaction as each
append. One database file can hold many branches; a branch is a (branch_id)
slice of every table, and ``seq`` is numbered per branch starting at 1.

Time travel: ``rebuild(upto_seq=n)`` replaces this branch's projection with
the state after event ``n``. The store is then *rewound* and refuses appends
until ``rebuild()`` (no argument) returns it to head.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path

from pydantic import BaseModel

from keystone_agent.dbversion import open_schema
from keystone_agent.world.models import EffectRecord

ENTITIES = frozenset(
    {
        "party", "equipment", "submittal", "activity", "message", "policy", "po", "item",
        "package", "spec", "doc", "meeting", "job_request",
    }
)
# ``sim_event``: an outside-world event with no projection (an injected tool outage or
# restart, ruling R46), kept in the log so the world's history shows it.
EVENT_KINDS = frozenset(
    {"entity_upsert", "entity_patch", "message_delivered", "effect_recorded", "sim_event"}
)
_FIELD = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

SCHEMA_VERSION = 1
_MIGRATIONS: dict = {}  # {n: fn(conn)} upgrades a version-n file to n+1 (none yet)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS world_events (
    branch_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    sim_time TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    cause TEXT,
    PRIMARY KEY (branch_id, seq)
);
CREATE TABLE IF NOT EXISTS entities (
    branch_id TEXT NOT NULL,
    entity TEXT NOT NULL,
    id TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (branch_id, entity, id)
);
CREATE TABLE IF NOT EXISTS effects (
    branch_id TEXT NOT NULL,
    key TEXT NOT NULL,
    kind TEXT NOT NULL,
    result TEXT NOT NULL,
    at TEXT NOT NULL,
    PRIMARY KEY (branch_id, key)
);
"""


def _tune(conn: sqlite3.Connection) -> None:
    """WAL journal: one fsync per commit instead of several, and readers never block the
    writer. ``synchronous`` stays FULL, so every committed event survives a crash."""
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")


class WorldEvent(BaseModel):
    seq: int
    branch_id: str
    sim_time: datetime
    kind: str
    payload: dict
    cause: str | None = None


def _json_default(value: object) -> str:
    # Only dates/datetimes may appear un-serialised inside payloads.
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


def _dumps(value: object) -> str:
    return json.dumps(value, default=_json_default, sort_keys=True)


def _check_entity(entity: str) -> None:
    if entity not in ENTITIES:
        raise ValueError(f"unknown entity {entity!r}; expected one of {sorted(ENTITIES)}")


class WorldStore:
    def __init__(self, db_path: Path, branch_id: str = "main") -> None:
        self.db_path = Path(db_path)
        self.branch_id = branch_id
        self._rewound = False
        # isolation_level=None: we issue BEGIN/COMMIT ourselves so each append
        # (event row + projection) is one explicit transaction.
        self._conn = sqlite3.connect(self.db_path, isolation_level=None)
        _tune(self._conn)
        try:
            open_schema(self._conn, _SCHEMA, SCHEMA_VERSION, _MIGRATIONS)
        except BaseException:
            self._conn.close()
            raise

    def close(self) -> None:
        self._conn.close()

    # ---- writes -------------------------------------------------------

    def append(self, kind: str, payload: dict, sim_time: datetime, cause: str | None = None) -> int:
        """Append one event and update the projection atomically; return its seq."""
        if kind not in EVENT_KINDS:
            raise ValueError(f"unknown event kind {kind!r}")
        if self._rewound:
            raise RuntimeError("store is rewound by rebuild(upto_seq=...); call rebuild() first")
        payload_json = _dumps(payload)
        payload = json.loads(payload_json)  # normalise dates exactly as rebuild will see them
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM world_events WHERE branch_id = ?",
                (self.branch_id,),
            ).fetchone()
            seq = row[0]
            self._conn.execute(
                "INSERT INTO world_events (branch_id, seq, sim_time, kind, payload, cause)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (self.branch_id, seq, sim_time.isoformat(), kind, payload_json, cause),
            )
            self._apply(kind, payload, sim_time.isoformat())
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        return seq

    def _apply(self, kind: str, payload: dict, sim_time: str) -> None:
        """Fold one event into this branch's projection (inside a transaction)."""
        b = self.branch_id
        if kind == "entity_upsert":
            self._upsert(payload["entity"], payload["id"], payload["data"])
        elif kind == "message_delivered":
            message = payload["message"]
            self._upsert("message", message["id"], message)
        elif kind == "entity_patch":
            entity, id_ = payload["entity"], payload["id"]
            _check_entity(entity)
            row = self._conn.execute(
                "SELECT data FROM entities WHERE branch_id = ? AND entity = ? AND id = ?",
                (b, entity, id_),
            ).fetchone()
            if row is None:
                raise KeyError(f"{entity} {id_!r} does not exist")
            merged = {**json.loads(row[0]), **payload["patch"]}
            self._conn.execute(
                "UPDATE entities SET data = ? WHERE branch_id = ? AND entity = ? AND id = ?",
                (_dumps(merged), b, entity, id_),
            )
        elif kind == "effect_recorded":
            exists = self._conn.execute(
                "SELECT 1 FROM effects WHERE branch_id = ? AND key = ?", (b, payload["key"])
            ).fetchone()
            if exists:
                raise ValueError(f"effect {payload['key']!r} already recorded on branch {b!r}")
            self._conn.execute(
                "INSERT INTO effects (branch_id, key, kind, result, at) VALUES (?, ?, ?, ?, ?)",
                (b, payload["key"], payload["kind"], _dumps(payload["result"]), sim_time),
            )

    def _upsert(self, entity: str, id_: str, data: dict) -> None:
        _check_entity(entity)
        self._conn.execute(
            "INSERT INTO entities (branch_id, entity, id, data) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (branch_id, entity, id) DO UPDATE SET data = excluded.data",
            (self.branch_id, entity, id_, _dumps(data)),
        )

    def rebuild(self, upto_seq: int | None = None) -> None:
        """Replace this branch's projection with the fold of events 1..upto_seq.

        ``None`` folds the whole log (back to head). A bounded rebuild is time
        travel: the store is left rewound and appends raise until ``rebuild()``
        is called again with no argument.
        """
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            for table in ("entities", "effects"):
                self._conn.execute(f"DELETE FROM {table} WHERE branch_id = ?", (self.branch_id,))
            sql = "SELECT sim_time, kind, payload FROM world_events WHERE branch_id = ?"
            args: list = [self.branch_id]
            if upto_seq is not None:
                sql += " AND seq <= ?"
                args.append(upto_seq)
            for sim_time, kind, payload in self._conn.execute(
                sql + " ORDER BY seq", args
            ).fetchall():
                self._apply(kind, json.loads(payload), sim_time)
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._rewound = upto_seq is not None

    def fork(self, new_branch_id: str, upto_seq: int) -> WorldStore:
        """Copy events 1..upto_seq into a new branch (same seq numbers) and return its store."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            exists = self._conn.execute(
                "SELECT 1 FROM world_events WHERE branch_id = ? LIMIT 1", (new_branch_id,)
            ).fetchone()
            if exists:
                raise ValueError(f"branch {new_branch_id!r} already exists")
            self._conn.execute(
                "INSERT INTO world_events (branch_id, seq, sim_time, kind, payload, cause)"
                " SELECT ?, seq, sim_time, kind, payload, cause FROM world_events"
                " WHERE branch_id = ? AND seq <= ?",
                (new_branch_id, self.branch_id, upto_seq),
            )
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        forked = WorldStore(self.db_path, branch_id=new_branch_id)
        forked.rebuild()
        return forked

    # ---- reads --------------------------------------------------------

    def events(self, upto_seq: int | None = None) -> list[WorldEvent]:
        sql = (
            "SELECT seq, branch_id, sim_time, kind, payload, cause FROM world_events"
            " WHERE branch_id = ?"
        )
        args: list = [self.branch_id]
        if upto_seq is not None:
            sql += " AND seq <= ?"
            args.append(upto_seq)
        rows = self._conn.execute(sql + " ORDER BY seq", args).fetchall()
        return [
            WorldEvent(
                seq=seq,
                branch_id=branch,
                sim_time=datetime.fromisoformat(sim_time),
                kind=kind,
                payload=json.loads(payload),
                cause=cause,
            )
            for seq, branch, sim_time, kind, payload, cause in rows
        ]

    def get(self, entity: str, id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT data FROM entities WHERE branch_id = ? AND entity = ? AND id = ?",
            (self.branch_id, entity, id),
        ).fetchone()
        return json.loads(row[0]) if row else None

    def query(self, entity: str, **eq_filters: object) -> list[dict]:
        """Entities of one type whose top-level fields equal the filters, ordered by id."""
        sql = "SELECT data FROM entities WHERE branch_id = ? AND entity = ?"
        args: list = [self.branch_id, entity]
        for field, value in eq_filters.items():
            if not _FIELD.match(field):
                raise ValueError(f"invalid filter field {field!r}")
            if isinstance(value, (date, datetime)):
                value = value.isoformat()
            if value is None:
                sql += f" AND json_extract(data, '$.{field}') IS NULL"
            else:
                sql += f" AND json_extract(data, '$.{field}') = ?"
                args.append(value)
        rows = self._conn.execute(sql + " ORDER BY id", args).fetchall()
        return [json.loads(r[0]) for r in rows]

    def effect(self, key: str) -> EffectRecord | None:
        row = self._conn.execute(
            "SELECT key, kind, result, at FROM effects WHERE branch_id = ? AND key = ?",
            (self.branch_id, key),
        ).fetchone()
        if row is None:
            return None
        return EffectRecord(
            key=row[0], kind=row[1], result=json.loads(row[2]), at=datetime.fromisoformat(row[3])
        )

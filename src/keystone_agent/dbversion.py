"""SQLite schema versioning via ``PRAGMA user_version`` (shared by the ledger and the world).

0 means "never stamped": a fresh file or one made before versioning (its schema is version 1).
A file newer than this code is refused, never opened and possibly corrupted.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping

__all__ = ["SchemaVersionError", "open_schema"]


class SchemaVersionError(ValueError):
    """The database was written by a newer Keystone."""


def open_schema(
    conn: sqlite3.Connection, schema: str, current: int,
    migrations: Mapping[int, Callable[[sqlite3.Connection], None]] | None = None,
) -> None:
    """Check the file's version, run ``migrations[v]`` (v -> v+1) in order for an older one,
    create missing tables from ``schema`` and stamp ``current``."""
    found = conn.execute("PRAGMA user_version").fetchone()[0]
    if found > current:
        raise SchemaVersionError(
            f"this database has schema version {found}, newer than the {current} this Keystone "
            "supports; upgrade Keystone"
        )
    if found == 0:  # unstamped: ours from before versioning, or someone else's database
        names = "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        have = {r[0] for r in conn.execute(names)}
        mine = sqlite3.connect(":memory:")
        try:
            mine.executescript(schema)
            ours = {r[0] for r in mine.execute(names)}
        finally:
            mine.close()
        if have and not have & ours:
            raise SchemaVersionError("not a Keystone database: it has tables but none of ours")
    for version in range(max(found, 1), current):  # the migration hook
        (migrations or {})[version](conn)
    conn.executescript(schema)
    if found != current:
        conn.execute(f"PRAGMA user_version = {int(current)}")

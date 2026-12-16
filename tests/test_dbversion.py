import sqlite3

import pytest

from keystone_agent import dbversion
from keystone_agent.dbversion import SchemaVersionError
from keystone_agent.runtime.ledger import Ledger
from keystone_agent.world.store import WorldStore


def _version(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


@pytest.mark.parametrize("make", [Ledger, WorldStore])
def test_new_db_is_stamped_and_reopens(tmp_path, make):
    db = tmp_path / "x.db"
    make(db).close()
    assert _version(db) == 1
    make(db).close()


@pytest.mark.parametrize("make", [Ledger, WorldStore])
def test_newer_db_is_refused_clearly(tmp_path, make):
    db = tmp_path / "x.db"
    make(db).close()
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA user_version = 99")
    conn.close()
    with pytest.raises(SchemaVersionError, match="version 99.*upgrade Keystone"):
        make(db)


def test_unstamped_legacy_db_is_adopted(tmp_path):
    db = tmp_path / "old.db"
    Ledger(db).close()
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA user_version = 0")
    conn.close()
    Ledger(db).close()
    assert _version(db) == 1


def test_migration_hook_runs_in_order(tmp_path):
    conn = sqlite3.connect(tmp_path / "m.db")
    seen = []
    mig = {1: lambda c: seen.append(1), 2: lambda c: seen.append(2)}
    dbversion.open_schema(conn, "CREATE TABLE IF NOT EXISTS t (a)", 1, mig)
    assert seen == []
    conn.execute("PRAGMA user_version = 1")
    dbversion.open_schema(conn, "CREATE TABLE IF NOT EXISTS t (a)", 3, mig)
    assert seen == [1, 2]
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 3


@pytest.mark.parametrize("make", [Ledger, WorldStore])
def test_foreign_unstamped_db_is_refused_and_left_alone(tmp_path, make):
    db = tmp_path / "other.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE users (id)")
    conn.commit()
    conn.close()
    with pytest.raises(SchemaVersionError, match="not a Keystone database"):
        make(db)
    assert _version(db) == 0

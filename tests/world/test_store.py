import random
from datetime import datetime, timedelta

import pytest

from buzzers_blaster.world.models import EffectRecord
from buzzers_blaster.world.store import WorldEvent, WorldStore

T0 = datetime(2026, 1, 5, 9, 0)


def t(n: int) -> datetime:
    return T0 + timedelta(hours=n)


@pytest.fixture
def store(tmp_path):
    return WorldStore(tmp_path / "world.db")


def upsert(store, entity, id_, data, n=0):
    return store.append("entity_upsert", {"entity": entity, "id": id_, "data": data}, t(n))


def test_append_then_get(store):
    seq = upsert(store, "party", "p1", {"id": "p1", "name": "Ada", "role": "vendor"})
    assert seq == 1
    assert store.get("party", "p1") == {"id": "p1", "name": "Ada", "role": "vendor"}
    assert store.get("party", "nope") is None
    ev = store.events()
    assert ev == [
        WorldEvent(
            seq=1,
            branch_id="main",
            sim_time=T0,
            kind="entity_upsert",
            payload={"entity": "party", "id": "p1", "data": ev[0].payload["data"]},
            cause=None,
        )
    ]
    assert (
        store.append(
            "entity_upsert",
            {"entity": "party", "id": "p2", "data": {"id": "p2"}},
            t(1),
            cause="step-1",
        )
        == 2
    )
    assert store.events()[1].cause == "step-1"


def test_patch_merges_fields(store):
    upsert(store, "submittal", "s1", {"id": "s1", "status": "pending", "due": "2026-02-01"})
    store.append(
        "entity_patch",
        {"entity": "submittal", "id": "s1", "patch": {"status": "submitted"}},
        t(1),
    )
    assert store.get("submittal", "s1") == {"id": "s1", "status": "submitted", "due": "2026-02-01"}


def test_patch_missing_entity_raises_and_appends_nothing(store):
    with pytest.raises(KeyError):
        store.append(
            "entity_patch", {"entity": "submittal", "id": "ghost", "patch": {"a": 1}}, t(0)
        )
    assert store.events() == []
    assert upsert(store, "party", "p1", {"id": "p1"}) == 1


def test_unknown_kind_and_entity_rejected(store):
    with pytest.raises(ValueError):
        store.append("bogus", {}, t(0))
    with pytest.raises(ValueError):
        upsert(store, "widget", "w1", {"id": "w1"})
    assert store.events() == []


def test_message_delivered_upserts_message_once(store):
    msg = {
        "id": "m1",
        "thread_id": "th1",
        "from_party": "a",
        "to_party": "b",
        "sent_at": t(2),
        "subject": "Hi",
        "body": "x",
    }
    store.append("message_delivered", {"message": msg}, t(2))
    assert len(store.events()) == 1
    got = store.get("message", "m1")
    assert got["subject"] == "Hi"
    assert got["sent_at"] == t(2).isoformat()
    assert [m["id"] for m in store.query("message", thread_id="th1")] == ["m1"]


def test_query_filters_and_orders_by_id(store):
    for i, status in [(3, "pending"), (1, "approved"), (2, "pending")]:
        upsert(store, "submittal", f"s{i}", {"id": f"s{i}", "status": status, "n": i})
    assert [r["id"] for r in store.query("submittal")] == ["s1", "s2", "s3"]
    assert [r["id"] for r in store.query("submittal", status="pending")] == ["s2", "s3"]
    assert [r["id"] for r in store.query("submittal", status="pending", n=3)] == ["s3"]
    assert store.query("party") == []


def _random_events(store, rng, count=20):
    ids = []
    for n in range(count):
        if not ids or rng.random() < 0.5:
            id_ = f"s{rng.randint(0, 5)}"
            ids.append(id_)
            upsert(
                store,
                "submittal",
                id_,
                {"id": id_, "status": rng.choice(["pending", "approved"]), "n": rng.randint(0, 9)},
                n,
            )
        elif rng.random() < 0.7:
            store.append(
                "entity_patch",
                {"entity": "submittal", "id": rng.choice(ids), "patch": {"n": rng.randint(0, 9)}},
                t(n),
            )
        else:
            store.append(
                "effect_recorded",
                {"key": f"k{n}", "kind": "email", "result": {"n": n}},
                t(n),
            )


def _snapshot(store):
    return (
        store.query("submittal"),
        [store.effect(f"k{n}") for n in range(20)],
    )


def test_rebuild_equals_live_projection(store):
    _random_events(store, random.Random(1234))
    live = _snapshot(store)
    assert live[0]  # the scenario actually produced entities
    store.rebuild()
    assert _snapshot(store) == live


def test_rebuild_upto_seq_time_travel(store):
    upsert(store, "submittal", "s1", {"id": "s1", "status": "pending"}, 0)
    store.append(
        "entity_patch", {"entity": "submittal", "id": "s1", "patch": {"status": "submitted"}}, t(1)
    )
    store.append("effect_recorded", {"key": "k", "kind": "email", "result": {}}, t(2))
    store.rebuild(upto_seq=1)
    assert store.get("submittal", "s1")["status"] == "pending"
    assert store.effect("k") is None
    assert len(store.events()) == 3  # the log is untouched
    with pytest.raises(RuntimeError):
        upsert(store, "party", "p", {"id": "p"})
    store.rebuild()
    assert store.get("submittal", "s1")["status"] == "submitted"
    assert store.effect("k") is not None
    assert upsert(store, "party", "p", {"id": "p"}) == 4


def test_events_upto_seq(store):
    for i in range(4):
        upsert(store, "party", f"p{i}", {"id": f"p{i}"}, i)
    assert [e.seq for e in store.events(upto_seq=2)] == [1, 2]


def test_fork_copies_prefix_and_diverges(store):
    for i in range(3):
        upsert(store, "party", f"p{i}", {"id": f"p{i}"}, i)
    store.append("effect_recorded", {"key": "k", "kind": "email", "result": {}}, t(5))
    fork = store.fork("what-if", upto_seq=2)
    assert fork.branch_id == "what-if"
    assert [e.seq for e in fork.events()] == [1, 2]
    assert [p["id"] for p in fork.query("party")] == ["p0", "p1"]
    assert fork.effect("k") is None
    assert upsert(fork, "party", "fx", {"id": "fx"}, 9) == 3
    assert store.get("party", "fx") is None
    assert fork.get("party", "fx") is not None
    upsert(store, "party", "mx", {"id": "mx"}, 9)
    assert fork.get("party", "mx") is None
    assert [e.kind for e in store.events()][3] == "effect_recorded"
    with pytest.raises(ValueError):
        store.fork("what-if", upto_seq=1)
    with pytest.raises(ValueError):
        store.fork("main", upto_seq=1)
    # a reopened store on the same file sees the fork branch
    again = WorldStore(store.db_path, branch_id="what-if")
    assert [e.seq for e in again.events()] == [1, 2, 3]
    assert again.get("party", "fx") is not None


def test_effect_recorded_lookup(store):
    assert store.effect("k1") is None
    store.append("effect_recorded", {"key": "k1", "kind": "email", "result": {"msg": "m1"}}, t(3))
    assert store.effect("k1") == EffectRecord(key="k1", kind="email", result={"msg": "m1"}, at=t(3))
    n = len(store.events())
    with pytest.raises(ValueError):
        store.append("effect_recorded", {"key": "k1", "kind": "email", "result": {}}, t(4))
    assert len(store.events()) == n
    assert store.effect("k1").result == {"msg": "m1"}


def test_durable_wal_journal(store):
    # one fsync per commit, and still full durability for every committed event
    assert store._conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert store._conn.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL

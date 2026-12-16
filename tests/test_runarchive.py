"""Runs are archived, never deleted; an old run with unconfirmed intents blocks a reload."""

from datetime import datetime
from pathlib import Path

import pytest

from keystone_agent import runarchive
from keystone_agent.host import Host
from keystone_agent.runarchive import archive_run, unconfirmed_intents
from tests.mcp.test_servers import REPO, fake_config


@pytest.fixture
def host(tmp_path):
    h = Host(fake_config(tmp_path), tmp_path / "runs", mode="live", repo_root=REPO)
    yield h
    h.close()


def _pending_run(host):
    host.load_scenario("A3")
    host.start_job()
    assert host.advance(until_quiet=True)["awaiting_approvals"]


def test_reload_with_unconfirmed_intents_is_refused_and_changes_nothing(host, tmp_path):
    _pending_run(host)
    with pytest.raises(ValueError, match="unconfirmed outbox intent"):
        host.load_scenario("A3")
    assert host.approvals()  # the refused reload left the live session usable
    assert (tmp_path / "runs" / "A3" / "ledger.db").is_file()
    assert not (tmp_path / "runs" / "archive").exists()


def test_force_moves_the_old_run_to_a_timestamped_archive(host, tmp_path):
    _pending_run(host)
    host.load_scenario("A3", force=True)
    archived = list((tmp_path / "runs" / "archive").glob("*/A3/ledger.db"))
    assert len(archived) == 1
    assert unconfirmed_intents(archived[0].parent)  # the audit trail is intact


def test_settled_run_is_archived_without_force(host, tmp_path):
    host.load_scenario("A3", auto_approve=True)
    host.start_job()
    host.advance(until_quiet=False)
    host.load_scenario("A3")
    assert list((tmp_path / "runs" / "archive").glob("*/A3/ledger.db"))


def test_no_run_means_nothing_to_archive(tmp_path):
    assert archive_run(tmp_path / "nope") is None


def _fake_run(root, name):
    (root / name).mkdir(parents=True, exist_ok=True)
    (root / name / "run.json").write_text("{}", encoding="utf-8")


def test_archive_keeps_only_the_newest_n_per_name(tmp_path):
    for i in range(5):
        _fake_run(tmp_path, "X")
        archive_run(tmp_path / "X", keep=2)
    _fake_run(tmp_path, "Y")
    archive_run(tmp_path / "Y", keep=2)
    assert len(list((tmp_path / "archive").glob("*/X"))) == 2
    assert len(list((tmp_path / "archive").glob("*/Y"))) == 1  # another name is untouched
    assert all(p.is_dir() and any(p.iterdir()) for p in (tmp_path / "archive").iterdir())  # no empty stamp dirs


def test_runs_archived_in_the_same_instant_are_kept_in_order(tmp_path, monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 14, 8, 7, 23, 888858, tzinfo=tz)

    monkeypatch.setattr(runarchive, "datetime", Frozen)
    (tmp_path / "archive" / "by-hand" / "X").mkdir(parents=True)  # not one of our stamps
    for i in range(5):
        _fake_run(tmp_path, "X")
        (tmp_path / "X" / "run.json").write_text(str(i))
        archive_run(tmp_path / "X", keep=3)
    kept = [p.read_text() for p in sorted((tmp_path / "archive").glob("2*/X/run.json"))]
    assert kept[-1] == "4" and kept == sorted(kept)  # the newest run is never the one pruned


def test_prune_never_removes_an_archive_with_unconfirmed_intents(host, tmp_path):
    _pending_run(host)
    host.load_scenario("A3", force=True)  # archives a run that still has unconfirmed intents
    host.close()  # Windows: the new run's databases must not be open
    [pending] = (tmp_path / "runs" / "archive").glob("*/A3")
    for _ in range(3):
        _fake_run(tmp_path / "runs", "A3")
        archive_run(tmp_path / "runs" / "A3", keep=1)
    assert pending.is_dir() and unconfirmed_intents(pending)  # kept past keep=1
    assert len(list((tmp_path / "runs" / "archive").glob("*/A3"))) == 2  # it plus the newest one


def test_only_run_artifacts_move_and_dot_workdir_works(tmp_path, monkeypatch):
    run = tmp_path / "work"
    _fake_run(tmp_path, "work")
    (run / "world.db-wal").write_text("x")
    (run / "playbooks" / "learned").mkdir(parents=True)
    (run / "notes.txt").write_text("mine")
    monkeypatch.chdir(run)
    dest = archive_run(Path("."), keep=5)
    assert dest is not None and (dest / "run.json").is_file() and (dest / "world.db-wal").is_file()
    assert (dest / "playbooks" / "learned").is_dir()
    assert (run / "notes.txt").read_text() == "mine" and not (run / "run.json").exists()
    assert run.is_dir()  # the workdir itself is never moved


def test_unreadable_ledger_counts_as_pending(tmp_path):
    _fake_run(tmp_path, "X")
    (tmp_path / "X" / "ledger.db").write_bytes(b"not a database at all" * 50)
    assert unconfirmed_intents(tmp_path / "X")
    with pytest.raises(ValueError, match="unconfirmed"):
        archive_run(tmp_path / "X", keep=1)
    archive_run(tmp_path / "X", force=True, keep=1)
    for _ in range(3):  # prune never deletes it
        _fake_run(tmp_path, "X")
        archive_run(tmp_path / "X", keep=1)
    assert any(p.joinpath("ledger.db").is_file() for p in (tmp_path / "archive").glob("*/X"))


def test_failed_move_rolls_back_and_names_the_dir(tmp_path, monkeypatch):
    import os

    _fake_run(tmp_path, "X")
    (tmp_path / "X" / "world.db").write_text("w")
    real = os.replace

    def flaky(a, b):
        if str(a).endswith("world.db"):
            raise PermissionError("locked")
        return real(a, b)

    monkeypatch.setattr(os, "replace", flaky)
    with pytest.raises(ValueError, match="close other Keystone processes"):
        archive_run(tmp_path / "X", keep=5)
    assert (tmp_path / "X" / "run.json").is_file() and (tmp_path / "X" / "world.db").is_file()
    assert not (tmp_path / "archive").exists()


def test_slack_and_webhook_state_move_with_the_run():
    assert {"slack_approvals.json", "webhooks.json"} <= set(runarchive._ARTIFACTS)

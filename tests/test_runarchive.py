"""Runs are archived, never deleted; an old run with unconfirmed intents blocks a reload."""

import pytest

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

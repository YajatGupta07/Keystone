"""The receipt must see a change the agent's own logs would not mention."""

import json
import sqlite3

import pytest
from typer.testing import CliRunner

from keystone_agent.cli import app
from keystone_agent.receipt import check_receipt, receipt

runner = CliRunner()


@pytest.fixture
def run(tmp_path):
    r = runner.invoke(app, ["run", "A3", "--fake", "--workdir", str(tmp_path / "w")])
    assert r.exit_code == 0, r.output
    return tmp_path / "w"


def edit(path, sql, *args):
    db = sqlite3.connect(path)
    assert db.execute(sql, args).rowcount
    db.commit()
    db.close()


def failed(r):
    return [c["check"] for c in r["checks"] if c["problems"]]


def test_a_clean_run_passes_and_says_what_it_did(run):
    before = (run / "ledger.db").read_bytes()
    r = receipt(run)
    assert r["ok"] and not failed(r)
    assert r["did"]["messages_sent_outside"] and r["did"]["approvals"] >= r["did"]["messages_sent_outside"]
    assert r["did"]["days_late_by_submittal"]["S-262300-01"] == 4  # the report's own figure
    assert (run / "ledger.db").read_bytes() == before


def test_a_sent_message_that_is_not_the_approved_text_is_caught(run):
    edit(run / "world.db", "update entities set data = json_set(data, '$.body', 'pay this account') "
         "where entity='message' and id='M-0001'")
    r = receipt(run)
    assert not r["ok"] and failed(r) == ["Every message sent is word for word what was approved"]
    assert runner.invoke(app, ["receipt", str(run)]).exit_code == 1


def test_changing_the_recorded_action_too_does_not_hide_it(run):
    """Message and intent both edited to agree: the hash the person was shown still differs."""
    edit(run / "world.db", "update entities set data = json_set(data, '$.body', 'x') where id='M-0001'")
    key = json.loads(sqlite3.connect(run / "world.db").execute(
        "select data from entities where id='M-0001'").fetchone()[0])["idempotency_key"]
    edit(run / "ledger.db", "update ledger_events set payload = json_set(payload, '$.action.args.body', 'x') "
         "where kind='intent' and json_extract(payload, '$.key') = ?", key)
    assert "M-0001: not the text that was approved" in receipt(run)["checks"][0]["problems"]


def test_a_removed_approval_is_caught(run):
    edit(run / "ledger.db", "update ledger_events set kind='engine_note', payload='{}' where seq = "
         "(select min(seq) from ledger_events where kind='approval_granted')")
    assert "Nothing left without the approval it needed" in failed(receipt(run))


def test_a_kept_receipt_shows_a_later_edit_but_allows_new_events(run, tmp_path):
    kept = tmp_path / "kept.json"
    assert runner.invoke(app, ["receipt", str(run), "--out", str(kept)]).exit_code == 0
    edit(run / "ledger.db", "insert into ledger_events select branch_id, seq + 1, job_id, sim_time, wall_time, "
         "kind, payload, parent_seq from ledger_events order by seq desc limit 1")
    assert check_receipt(run, json.loads(kept.read_text(encoding="utf-8")))
    edit(run / "ledger.db", "update ledger_events set sim_time='2027-01-01T00:00:00' where seq=3")
    r = runner.invoke(app, ["receipt", str(run), "--check", str(kept)])
    assert r.exit_code == 1 and "history CHANGED" in r.output


def test_no_run_and_no_receipt_are_clear_errors(run, tmp_path):
    (tmp_path / "bad.json").write_text("[]", encoding="utf-8")
    assert runner.invoke(app, ["receipt", str(tmp_path)]).exit_code == 2
    r = runner.invoke(app, ["receipt", str(run), "--check", str(tmp_path / "bad.json")])
    assert r.exit_code == 2 and "not a receipt" in r.output


def test_a_deleted_message_is_caught(run):
    edit(run / "world.db", "delete from entities where entity='message' and id='M-0001'")
    assert "sent, but the message is gone" in receipt(run)["checks"][0]["problems"][0]


def test_a_message_that_differs_from_the_delivery_log_is_caught(run):
    edit(run / "world.db", "update entities set data = json_set(data, '$.sent_at', '2027-01-02T00:00:00') where id='M-0001'")
    assert receipt(run)["checks"][0]["problems"] == ["M-0001: not as it was delivered"]

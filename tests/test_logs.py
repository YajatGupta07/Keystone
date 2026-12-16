import logging

from keystone_agent import logs
from keystone_agent.host import Host
from tests.mcp.test_servers import REPO, fake_config


def _lines(tmp_home):
    return (tmp_home / "logs" / "keystone.log").read_text(encoding="utf-8").splitlines()


def test_log_file_has_run_id_and_never_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("KEYSTONE_HOME", str(tmp_path))
    assert logs.setup_logging() == tmp_path / "logs" / "keystone.log"
    logs.set_run("run-123")
    logs.log.warning("provider error: key gsk_abcdef123456 Bearer tok-999 AIzaSyABCDEFG1234")
    for h in logs.log.handlers:
        h.flush()
    (line,) = _lines(tmp_path)
    assert "run=run-123" in line and "[redacted]" in line
    for secret in ("gsk_abcdef", "tok-999", "AIzaSy"):
        assert secret not in line
    assert logs.setup_logging() is not None  # idempotent
    assert sum(isinstance(h, logging.Handler) and hasattr(h, "baseFilename")
               for h in logs.log.handlers) == 1


def test_approvals_are_logged_with_the_approver(tmp_path, monkeypatch, capsys):
    home = tmp_path / "ks"
    monkeypatch.setenv("KEYSTONE_HOME", str(home))
    logs.setup_logging()
    host = Host(fake_config(tmp_path), tmp_path / "runs", mode="live", repo_root=REPO,
                approver="Priya")
    try:
        host.load_scenario("A3")
        host.start_job()
        host.approve(host.advance(until_quiet=True)["awaiting_approvals"][0])
    finally:
        host.close()
    for h in logs.log.handlers:
        h.flush()
    text = "\n".join(_lines(home))
    assert "approval granted" in text and "by=Priya" in text
    out = capsys.readouterr()
    assert out.out == "" and out.err == ""  # stdout/stderr unchanged


def test_unwritable_home_disables_logging_quietly(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("KEYSTONE_HOME", str(blocker))
    assert logs.setup_logging() is None


def test_tracebacks_and_key_value_secrets_are_scrubbed(tmp_path, monkeypatch):
    monkeypatch.setenv("KEYSTONE_HOME", str(tmp_path))
    logs.setup_logging()
    try:
        raise RuntimeError("GET /x?api_key=hunter2zz failed, Authorization: Bearer abc123")
    except RuntimeError:
        logs.log.exception("boom token=s3cr3tval key=plainkey9")
    for h in logs.log.handlers:
        h.flush()
    text = (tmp_path / "logs" / "keystone.log").read_text(encoding="utf-8")
    for secret in ("hunter2zz", "abc123", "s3cr3tval", "plainkey9"):
        assert secret not in text
    assert "RuntimeError" in text

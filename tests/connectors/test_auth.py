import datetime as dt
import json
import stat
import sys
import types

import pytest
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from typer.testing import CliRunner

from keystone_agent import cli
from keystone_agent.connectors import auth, config
from keystone_agent.connectors.base import ConnectorAuthError

runner = CliRunner()


def _creds(expired: bool, token="tok-old") -> Credentials:
    delta = dt.timedelta(hours=-1 if expired else 1)
    return Credentials(
        token=token, refresh_token="r", token_uri="https://oauth2.example.test/token",
        client_id="cid", client_secret="sec", scopes=auth.GOOGLE_SCOPES,
        expiry=dt.datetime.now(dt.UTC).replace(tzinfo=None) + delta,
    )


def _mode(p):
    return stat.S_IMODE(p.stat().st_mode)


def _assert_mode(p, want):
    """POSIX permission bits mean nothing on Windows (see the ACL tests for that side)."""
    if sys.platform != "win32":
        assert _mode(p) == want


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "DEFAULT_DIR", tmp_path / "ks")
    monkeypatch.setattr(config, "DEFAULT_DIR", tmp_path / "ks")
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    return tmp_path / "ks"


def test_token_file_written_0600(tmp_path, monkeypatch):
    class Flow:
        def run_local_server(self, port):
            return _creds(False)

    monkeypatch.setattr(auth.InstalledAppFlow, "from_client_secrets_file",
                        lambda path, scopes: Flow())
    tok = tmp_path / "new" / "google_token.json"
    auth.google_login(tmp_path / "client.json", tok)
    _assert_mode(tok, 0o600)
    _assert_mode(tok.parent, 0o700)
    assert json.loads(tok.read_text())["refresh_token"] == "r"


def test_expired_token_refreshed_and_persisted(tmp_path, monkeypatch):
    tok = tmp_path / "t.json"
    auth._write_secret(tok, _creds(True).to_json())

    def fake_refresh(self, request):
        self.token = "tok-new"
        self.expiry = dt.datetime.now(dt.UTC).replace(tzinfo=None) + dt.timedelta(hours=1)

    monkeypatch.setattr(Credentials, "refresh", fake_refresh)
    assert auth.google_access_token(tok) == "tok-new"
    assert json.loads(tok.read_text())["token"] == "tok-new"
    _assert_mode(tok, 0o600)


def test_valid_token_not_refreshed(tmp_path, monkeypatch):
    tok = tmp_path / "t.json"
    auth._write_secret(tok, _creds(False).to_json())
    monkeypatch.setattr(Credentials, "refresh", lambda *a: pytest.fail("refreshed"))
    assert auth.google_access_token(tok) == "tok-old"


def test_refresh_failure_raises_auth_error(tmp_path, monkeypatch):
    tok = tmp_path / "t.json"
    auth._write_secret(tok, _creds(True).to_json())

    def boom(self, request):
        raise RefreshError("invalid_grant")

    monkeypatch.setattr(Credentials, "refresh", boom)
    with pytest.raises(ConnectorAuthError):
        auth.google_access_token(tok)


def test_missing_or_garbled_token_raises_auth_error(tmp_path):
    with pytest.raises(ConnectorAuthError):
        auth.google_access_token(tmp_path / "none.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    with pytest.raises(ConnectorAuthError):
        auth.google_access_token(bad)


def test_slack_env_wins_over_file(home, monkeypatch):
    assert auth.slack_token() is None
    auth.slack_save("file-token")
    _assert_mode(home / "slack_token", 0o600)
    assert auth.slack_token() == "file-token"
    monkeypatch.setenv("SLACK_BOT_TOKEN", "env-token")
    assert auth.slack_token() == "env-token"


def test_connect_slack_reads_getpass_not_argv(home, monkeypatch):
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: " xoxb-fake \n")
    r = runner.invoke(cli.app, ["connect", "slack"])
    assert r.exit_code == 0
    assert "xoxb" not in r.output
    assert (home / "slack_token").read_text() == "xoxb-fake"


def test_status_off_without_config(home):
    r = runner.invoke(cli.app, ["connectors", "status"])
    assert r.exit_code == 0
    assert "connectors: off (no ~/.config/keystone/connectors.toml)" in r.output


def test_status_prints_no_addresses(home, monkeypatch):
    home.mkdir()
    (home / "connectors.toml").write_text(
        'enabled = ["gmail", "slack"]\n'
        '[parties.V-VOLTA]\nemail = "volta@example.test"\n'
        '[parties.P-PM]\nemail = "pm@example.test"\nslack_user = "U123ABC"\n'
    )
    auth._write_secret(home / "google_token.json", _creds(True).to_json())
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake")
    r = runner.invoke(cli.app, ["connectors", "status"])
    assert r.exit_code == 0
    assert "V-VOLTA: gmail" in r.output
    assert "P-PM: gmail, slack" in r.output
    assert "expired, will refresh" in r.output
    assert "slack credential: present" in r.output
    for secret in ("@", "U123ABC", "xoxb", "tok-old"):
        assert secret not in r.output


@pytest.mark.parametrize("content", ["[]", "null", '"x"', "{}"])
def test_non_object_token_file_raises_auth_error_and_status_is_invalid(home, content):
    home.mkdir()
    (home / "google_token.json").write_text(content)
    with pytest.raises(ConnectorAuthError):
        auth.google_access_token(home / "google_token.json")
    (home / "connectors.toml").write_text('enabled = ["gmail"]\n')
    r = runner.invoke(cli.app, ["connectors", "status"])
    assert r.exit_code == 0
    assert "google credential: invalid" in r.output


def test_status_missing_token(home):
    home.mkdir()
    (home / "connectors.toml").write_text('enabled = ["gmail"]\n')
    assert "google credential: missing" in runner.invoke(cli.app, ["connectors", "status"]).output


def test_persist_failure_raises_auth_error(tmp_path, monkeypatch):
    tok = tmp_path / "t.json"
    auth._write_secret(tok, _creds(True).to_json())
    monkeypatch.setattr(Credentials, "refresh", lambda self, r: setattr(self, "expiry", None))

    def boom(*a):
        raise OSError("disk full")

    monkeypatch.setattr(auth, "_write_secret", boom)
    with pytest.raises(ConnectorAuthError):
        auth.google_access_token(tok)


def test_rewrite_tightens_existing_0644_file(tmp_path):
    tok = tmp_path / "t.json"
    tok.write_text("old")
    tok.chmod(0o644)
    auth._write_secret(tok, "new")
    _assert_mode(tok, 0o600)
    assert tok.read_text() == "new"


def test_failed_replace_keeps_original_and_leaves_no_temp(tmp_path, monkeypatch):
    tok = tmp_path / "google_token.json"
    tok.write_text("original")

    def boom(*a):
        raise OSError("nope")

    monkeypatch.setattr(auth.os, "replace", boom)
    with pytest.raises(OSError):
        auth._write_secret(tok, "new")
    assert tok.read_text() == "original"
    assert list(tmp_path.glob(".google_token.json.*")) == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_temp_file_is_0600_before_any_write(tmp_path, monkeypatch):
    modes = []
    real = auth.tempfile.mkstemp

    def spy(*a, **k):
        fd, name = real(*a, **k)
        modes.append(_mode(type(tmp_path)(name)))
        return fd, name

    monkeypatch.setattr(auth.tempfile, "mkstemp", spy)
    auth._write_secret(tmp_path / "t.json", "x")
    assert modes == [0o600]


def test_existing_loose_dir_tightened_to_0700(home):
    home.mkdir()
    home.chmod(0o755)
    auth.slack_save("t")
    _assert_mode(home, 0o700)


def test_fsync_before_replace(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(auth.os, "fsync", lambda fd: calls.append("fsync"))
    real = auth.os.replace
    monkeypatch.setattr(auth.os, "replace", lambda a, b: (calls.append("replace"), real(a, b)))
    auth._write_secret(tmp_path / "t.json", "x")
    assert calls == ["fsync", "replace"]


def test_error_names_channel(tmp_path):
    with pytest.raises(ConnectorAuthError) as e:
        auth.google_access_token(tmp_path / "none.json", channel="calendar")
    assert e.value.channel == "calendar"


def test_connect_slack_warns_when_env_set(home, monkeypatch):
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: "xoxb-fake")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-env")
    r = runner.invoke(cli.app, ["connect", "slack"])
    assert "env SLACK_BOT_TOKEN overrides the stored file" in r.output
    assert "xoxb" not in r.output.replace("env SLACK_BOT_TOKEN", "")


@pytest.mark.parametrize("mode", [0o600, 0o000])
def test_unreadable_slack_token_file_is_an_auth_error(home, mode):
    from keystone_agent.connectors import build_adapters
    from keystone_agent.connectors.config import ConnectorConfig
    home.mkdir()
    f = home / "slack_token"
    f.write_bytes(b"xoxb-\xff\xfe")  # not UTF-8
    f.chmod(mode)  # 0o000: not readable at all
    with pytest.raises(ConnectorAuthError):
        auth.slack_token(f)
    adapter = build_adapters(ConnectorConfig(enabled={"slack"}, slack_team_channel="C0000000001"))["slack"]
    with pytest.raises(ConnectorAuthError):
        adapter._token()


def test_unreadable_slack_token_is_its_own_state_in_every_status(home):
    home.mkdir()
    (home / "slack_token").write_bytes(b"xoxb-\xff\xfe")
    (home / "connectors.toml").write_text('enabled = ["slack"]\nslack_team_channel = "C0000000000"\n')
    assert auth.slack_state() == "unreadable"
    r = runner.invoke(cli.app, ["connectors", "status"])
    assert "slack credential: unreadable" in r.output
    assert str(home) not in r.output and "xoxb" not in r.output
    from keystone_agent.config import Config
    from keystone_agent.connectors.config import load_config
    from keystone_agent.host import Host
    host = Host(Config.model_construct(), home, "replay", connectors=(load_config(), {}))
    assert host.connectors_status()["channels"]["slack"] == "unreadable"
    (home / "slack_token").unlink()
    assert auth.slack_state() == "missing"


class _Done:
    def __init__(self, rc, stdout=""):
        self.returncode = rc
        self.stdout = stdout


def test_windows_acl_runs_icacls_without_a_shell(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(auth, "sys", types.SimpleNamespace(platform="win32"))
    monkeypatch.setenv("USERNAME", "ana")
    monkeypatch.setenv("USERDOMAIN", "CORP")
    sid = '"CORP\\ana","S-1-5-21-1-2-3-1001"'
    monkeypatch.setattr(auth.subprocess, "run", lambda cmd, **kw: calls.append((cmd, kw)) or (
        _Done(0, sid) if cmd[0] == "whoami" else _Done(0)))
    assert auth._write_secret(tmp_path / "t.json", "secret") is True
    cmd, kw = calls[-1]
    assert cmd[0] == "icacls" and cmd[2:] == ["/inheritance:r", "/grant:r", "*S-1-5-21-1-2-3-1001:F"]
    calls.clear()  # no SID available: DOMAIN\USER
    monkeypatch.setattr(auth.subprocess, "run", lambda cmd, **kw: calls.append((cmd, kw)) or _Done(0))
    assert auth._write_secret(tmp_path / "u.json", "secret") is True
    assert calls[-1][0][-1] == "CORP\\ana:F"
    assert not kw.get("shell") and (tmp_path / "t.json").read_text() == "secret"


@pytest.mark.parametrize("failure", ["rc", "missing"])
def test_windows_acl_failure_is_reported_not_hidden(tmp_path, monkeypatch, failure):
    def run(cmd, **kw):
        if failure == "missing":
            raise FileNotFoundError("icacls")
        return _Done(5)

    monkeypatch.setattr(auth, "sys", types.SimpleNamespace(platform="win32"))
    monkeypatch.setenv("USERNAME", "ana")
    monkeypatch.setattr(auth.subprocess, "run", run)
    assert auth._write_secret(tmp_path / "t.json", "secret") is False
    assert "WARNING" in auth.protection_note(False)


def test_protection_note_per_platform(monkeypatch):
    monkeypatch.setattr(auth, "sys", types.SimpleNamespace(platform="linux"))
    assert auth.protection_note(True) == "mode 0600"
    monkeypatch.setattr(auth, "sys", types.SimpleNamespace(platform="win32"))
    assert auth.protection_note(True) == "user-only ACL"


def test_webhook_secret_round_trip_is_owner_only(tmp_path):
    import os
    import sys

    p = tmp_path / "webhook_secret"
    assert auth.webhook_secret(p) is None
    auth.webhook_save("  abc  ", p)
    assert auth.webhook_secret(p) == "abc"
    if sys.platform != "win32":
        assert os.stat(p).st_mode & 0o777 == 0o600

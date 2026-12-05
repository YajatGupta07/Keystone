import datetime as dt
import json
import stat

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
    assert _mode(tok) == 0o600
    assert _mode(tok.parent) == 0o700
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
    assert _mode(tok) == 0o600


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
    assert _mode(home / "slack_token") == 0o600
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

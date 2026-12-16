"""Keep every test off the real home: saved keys, ./.env and connector files go to a tmp dir."""
import os

import pytest
import typer.rich_utils

from keystone_agent import setup as ks_setup
from keystone_agent.connectors import auth, config


@pytest.fixture(autouse=True)
def _restore_environ():
    """The CLI's root callback loads saved keys and the profile into os.environ; undo that."""
    saved = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved)


@pytest.fixture(autouse=True)
def _isolated_key_files(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    keys = home / ".config" / "keystone"
    monkeypatch.setattr(ks_setup, "KEYS_DIR", keys)
    monkeypatch.setattr(ks_setup, "DOTENV_DIR", home)
    monkeypatch.setattr(config, "DEFAULT_DIR", keys)
    monkeypatch.setattr(auth, "DEFAULT_DIR", keys)


@pytest.fixture(autouse=True)
def _no_ambient_operator_env(monkeypatch):
    monkeypatch.delenv("KEYSTONE_APPROVER", raising=False)
    monkeypatch.delenv("KEYSTONE_HTTP_TOKEN", raising=False)


@pytest.fixture(autouse=True)
def _keystone_home(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("KEYSTONE_HOME", str(tmp_path_factory.mktemp("kshome")))


@pytest.fixture(autouse=True)
def _plain_cli_output(monkeypatch):
    """Typer forces colour when GITHUB_ACTIONS is set; ANSI codes split the text tests look for."""
    monkeypatch.setattr(typer.rich_utils, "FORCE_TERMINAL", False)

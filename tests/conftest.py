"""Keep every test off the real home: saved keys, ./.env and connector files go to a tmp dir."""
import pytest

from keystone_agent import setup as ks_setup
from keystone_agent.connectors import auth, config


@pytest.fixture(autouse=True)
def _isolated_key_files(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    keys = home / ".config" / "keystone"
    monkeypatch.setattr(ks_setup, "KEYS_DIR", keys)
    monkeypatch.setattr(ks_setup, "DOTENV_DIR", home)
    monkeypatch.setattr(config, "DEFAULT_DIR", keys)
    monkeypatch.setattr(auth, "DEFAULT_DIR", keys)

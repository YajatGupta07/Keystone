"""Keep every test off the real home: saved keys and ./.env are redirected to a tmp dir."""
import pytest

from keystone_agent import setup as ks_setup


@pytest.fixture(autouse=True)
def _isolated_key_files(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setattr(ks_setup, "KEYS_DIR", home / ".config" / "keystone")
    monkeypatch.setattr(ks_setup, "DOTENV_DIR", home)

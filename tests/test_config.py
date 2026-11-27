from pathlib import Path

import pytest
from pydantic import ValidationError

from keystone.config import Config, ProviderConfig, load_config


def test_load_default_config():
    cfg = load_config()
    assert cfg.llm.planner.kind == "openai_compat"
    assert cfg.llm.planner.base_url == "http://localhost:11434/v1"
    assert cfg.llm.planner.model == "qwen3:14b"
    assert cfg.llm.extractor.model == "qwen3:8b"
    assert cfg.pricing == {}
    assert cfg.paths.data_dir == Path("data")


def test_load_config_from_path_with_pricing(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text(
        """
[llm.planner]
kind = "fake"
base_url = "x"
model = "m"
[llm.extractor]
kind = "fake"
base_url = "x"
model = "m"
[pricing.m]
input_per_mtok = 1.5
output_per_mtok = 3.0
source = "https://example.com/pricing"
"""
    )
    cfg = load_config(f)
    assert cfg.llm.planner.kind == "fake"
    assert cfg.llm.planner.api_key_env is None
    assert cfg.pricing["m"].output_per_mtok == 3.0
    assert isinstance(cfg, Config)


def test_invalid_provider_kind_rejected():
    with pytest.raises(ValidationError):
        ProviderConfig(kind="bogus", base_url="x", model="m")

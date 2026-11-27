"""Typed configuration loaded from keystone.toml."""

import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

DEFAULT_CONFIG_NAME = "keystone.toml"
_REPO_ROOT = Path(__file__).resolve().parents[2]


class ProviderConfig(BaseModel):
    kind: Literal["openai_compat", "fake"]
    base_url: str
    model: str
    api_key_env: str | None = None


class LLMConfig(BaseModel):
    planner: ProviderConfig
    extractor: ProviderConfig


class Price(BaseModel):
    input_per_mtok: float
    output_per_mtok: float
    source: str


class PathsConfig(BaseModel):
    data_dir: Path = Path("data")
    cassette_dir: Path = Path("tests/cassettes")
    run_dir: Path = Path("runs")


class Config(BaseModel):
    llm: LLMConfig
    pricing: dict[str, Price] = Field(default_factory=dict)
    paths: PathsConfig = Field(default_factory=PathsConfig)


def _default_path() -> Path:
    cwd_file = Path.cwd() / DEFAULT_CONFIG_NAME
    return cwd_file if cwd_file.exists() else _REPO_ROOT / DEFAULT_CONFIG_NAME


def load_config(path: Path | None = None) -> Config:
    """Load config from `path`, or keystone.toml in the cwd (falling back to the repo root)."""
    path = Path(path) if path is not None else _default_path()
    with path.open("rb") as f:
        return Config.model_validate(tomllib.load(f))

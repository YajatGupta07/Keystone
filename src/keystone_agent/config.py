"""Typed configuration loaded from keystone.toml."""

import os
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

DEFAULT_CONFIG_NAME = "keystone.toml"
_REPO_ROOT = Path(__file__).resolve().parents[2]
HOME_ENV = "KEYSTONE_HOME"


def state_path(sub: str, default: Path) -> Path:
    """Where runtime state ``sub`` (runs, cassettes, config, logs) lives: ``$KEYSTONE_HOME/<sub>``
    when that variable is set, else ``default`` (today's location, so unset changes nothing)."""
    home = os.environ.get(HOME_ENV)
    return Path(home) / sub if home else default


class ProviderConfig(BaseModel):
    kind: Literal["openai_compat", "fake"]
    base_url: str
    model: str
    api_key_env: str | None = None  # also reads <api_key_env>S, comma-separated (key rotation)
    reasoning_effort: Literal["low", "medium", "high"] | None = None  # gpt-oss on Groq
    send_seed: bool = True  # False for providers that reject the "seed" field (Gemini)
    max_retry_wait_s: float = Field(300, ge=0)  # elapsed time spent waiting out HTTP 429/503 per call
    max_retry_attempts: int = Field(20, ge=0)  # and the most retries per call
    call_deadline_s: float = Field(600, gt=0)  # hard wall-clock cap per call (requests plus waits), any retry budget
    fallback: "ProviderConfig | None" = None  # tried once for a call this provider refuses on quota


ProviderConfig.model_rebuild()


class LLMConfig(BaseModel):
    planner: ProviderConfig
    extractor: ProviderConfig


class Price(BaseModel):
    input_per_mtok: float
    output_per_mtok: float
    source: str


class PathsConfig(BaseModel):
    data_dir: Path = Path("data")
    cassette_dir: Path = Path("cassettes")
    run_dir: Path = Path("runs")


class Config(BaseModel):
    llm: LLMConfig
    pricing: dict[str, Price] = Field(default_factory=dict)
    paths: PathsConfig = Field(default_factory=PathsConfig)
    # late-submittal jobs: "hybrid" (code proposes, the model picks send/wait/flag_pm) or the
    # open "planner"; a scenario's own ``late_submittals_mode`` overrides it
    late_submittals_mode: Literal["hybrid", "planner"] = "hybrid"
    # business days a Tier-2 approval may wait before ``approval_overdue`` is escalated
    approval_overdue_business_days: int = Field(2, ge=1)
    archive_keep: int = Field(10, ge=1)  # newest run archives kept per name
    profile: str | None = None  # the named profile this config was loaded with, if any
    profile_from_env: bool = False  # True when it came from $KEYSTONE_PROFILE, not --profile

    def cassette_path(self, scenario_id: str) -> Path:
        """``<cassette_dir>/<scenario>/calls.jsonl`` for the groq family (and no profile), so the
        committed cassettes load unchanged; any other profile records under ``<scenario>/<profile>/``."""
        sub = Path(scenario_id)
        if self.profile not in (None, "groq", "groq+gemini"):
            sub = sub / self.profile
        return Path(self.paths.cassette_dir) / sub / "calls.jsonl"


PROFILE_ENV = "KEYSTONE_PROFILE"


def active_profile(profile: str | None = None) -> str:
    """The profile name for hints: the given one, else $KEYSTONE_PROFILE, else groq."""
    return profile or os.environ.get(PROFILE_ENV) or "groq"

# Named model profiles. ``load_config(profile=...)`` (or KEYSTONE_PROFILE) replaces the
# planner and extractor providers; everything else in keystone.toml stays.
PROFILES: dict[str, dict[str, dict]] = {
    "groq": {  # free tier: 30 requests/min and 8K tokens/min per model
        "planner": {
            "kind": "openai_compat",
            "base_url": "https://api.groq.com/openai/v1",
            "model": "openai/gpt-oss-120b",
            "api_key_env": "GROQ_API_KEY",
        },
        "extractor": {
            "kind": "openai_compat",
            "base_url": "https://api.groq.com/openai/v1",
            "model": "openai/gpt-oss-20b",
            "api_key_env": "GROQ_API_KEY",
            "reasoning_effort": "low",
        },
    },
    # backup to groq; free tier is capped per day and per minute. Live bench 2026-12-03 (10 planner
    # decisions + 10 extractions; 33 routing goals): 3.5-flash-lite decide 7/10, extract 10/10, p50 1.7 s,
    # routing 30/33; gemini-3-flash-preview decide 1/10, extract 5/10, 6/20 unavailable -> dropped.
    # groq gpt-oss-120b: decide 7/10, extract 10/10, routing 33/33 (slow under rate limits); 20b: 4/10, 10/10.
    "gemini": {
        "planner": {
            "kind": "openai_compat",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "model": "gemini-3.5-flash-lite",
            "api_key_env": "GEMINI_API_KEY",
            "send_seed": False,
        },
        "extractor": {
            "kind": "openai_compat",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "model": "gemini-3.5-flash-lite",
            "api_key_env": "GEMINI_API_KEY",
            "send_seed": False,
        },
    },
}
# Fallback is per role (ProviderConfig.fallback): a call a role's provider refuses on quota is retried
# once on that role's own fallback; a fallback whose key variable is unset is skipped (warned once).
PROFILES["groq+gemini"] = {
    role: {**PROFILES["groq"][role], "fallback": PROFILES["gemini"][role]} for role in ("planner", "extractor")
}
# mix: groq plans (needs GROQ_API_KEY), gemini extracts (needs GEMINI_API_KEY); each role falls back to the other vendor
PROFILES["mix"] = {
    "planner": {**PROFILES["groq"]["planner"], "fallback": PROFILES["gemini"]["extractor"]},
    "extractor": {**PROFILES["gemini"]["extractor"], "fallback": PROFILES["groq"]["extractor"]},
}


def _default_path() -> Path:
    cwd_file = Path.cwd() / DEFAULT_CONFIG_NAME
    return cwd_file if cwd_file.exists() else _REPO_ROOT / DEFAULT_CONFIG_NAME


def load_config(path: Path | None = None, profile: str | None = None) -> Config:
    """Load config from `path`, or keystone.toml in the cwd (falling back to the repo root).

    `profile` (default: the KEYSTONE_PROFILE environment variable, if set) names an entry of
    ``PROFILES`` whose planner/extractor replace the file's; unknown names raise ValueError.
    """
    path = Path(path) if path is not None else _default_path()
    with path.open("rb") as f:
        data = tomllib.load(f)
    from_env = profile is None and bool(os.environ.get(PROFILE_ENV))
    profile = profile or os.environ.get(PROFILE_ENV) or None
    if profile is not None:
        if profile not in PROFILES:
            raise ValueError(f"unknown profile {profile!r}; known: {', '.join(PROFILES)}")
        data["llm"] = PROFILES[profile]
        data["profile"] = profile
        data["profile_from_env"] = from_env
    return Config.model_validate(data)

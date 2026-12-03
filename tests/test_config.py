from pathlib import Path

import pytest
from pydantic import ValidationError

from keystone_agent.config import Config, ProviderConfig, load_config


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
""",
        encoding="utf-8",
    )
    cfg = load_config(f)
    assert cfg.llm.planner.kind == "fake"
    assert cfg.llm.planner.api_key_env is None
    assert cfg.pricing["m"].output_per_mtok == 3.0
    assert isinstance(cfg, Config)


def test_invalid_provider_kind_rejected():
    with pytest.raises(ValidationError):
        ProviderConfig(kind="bogus", base_url="x", model="m")


def test_groq_profile_replaces_providers_only(monkeypatch):
    monkeypatch.delenv("KEYSTONE_PROFILE", raising=False)
    cfg = load_config(profile="groq")
    assert cfg.llm.planner.model == "openai/gpt-oss-120b"
    assert cfg.llm.extractor.model == "openai/gpt-oss-20b"
    for p in (cfg.llm.planner, cfg.llm.extractor):
        assert p.kind == "openai_compat"
        assert p.base_url == "https://api.groq.com/openai/v1"
        assert p.api_key_env == "GROQ_API_KEY"
    assert cfg.paths.cassette_dir == Path("cassettes")


def test_gemini_profile(monkeypatch):
    monkeypatch.delenv("KEYSTONE_PROFILE", raising=False)
    cfg = load_config(profile="gemini")
    assert cfg.llm.planner.model == "gemini-3.5-flash-lite"
    assert cfg.llm.extractor.model == "gemini-3.5-flash-lite"
    for p in (cfg.llm.planner, cfg.llm.extractor):
        assert p.kind == "openai_compat"
        assert p.base_url == "https://generativelanguage.googleapis.com/v1beta/openai"
        assert p.api_key_env == "GEMINI_API_KEY"


def test_profile_from_environment_and_unknown_profile(monkeypatch):
    monkeypatch.setenv("KEYSTONE_PROFILE", "groq")
    assert load_config().llm.planner.api_key_env == "GROQ_API_KEY"
    assert load_config(profile="groq").llm.planner.api_key_env == "GROQ_API_KEY"
    with pytest.raises(ValueError, match="unknown profile 'nope'"):
        load_config(profile="nope")


def test_default_profile_is_local_ollama(monkeypatch):
    monkeypatch.delenv("KEYSTONE_PROFILE", raising=False)
    assert load_config().llm.planner.api_key_env is None
    assert load_config().llm.planner.max_retry_wait_s == 300


@pytest.mark.parametrize("field,bad", [("call_deadline_s", 0), ("call_deadline_s", -5),
                                       ("max_retry_wait_s", -1), ("max_retry_attempts", -1)])
def test_provider_config_rejects_bad_retry_and_deadline_values(field, bad):
    with pytest.raises(ValidationError, match=field):
        ProviderConfig(kind="openai_compat", base_url="http://x.test", model="m", **{field: bad})


def test_cassette_path_keeps_groq_layout_and_splits_other_profiles():
    from pathlib import Path

    from keystone_agent.config import load_config

    p = {n: load_config(profile=n).cassette_path("A3") for n in ("groq", "groq+gemini", "gemini")}
    assert p["groq"] == p["groq+gemini"] == Path("cassettes/A3/calls.jsonl")
    assert p["gemini"] == Path("cassettes/A3/gemini/calls.jsonl")
    assert load_config().cassette_path("A3") == Path("cassettes/A3/calls.jsonl")


def test_active_profile_prefers_arg_then_env_then_groq(monkeypatch):
    from keystone_agent.config import active_profile

    monkeypatch.delenv("KEYSTONE_PROFILE", raising=False)
    assert active_profile() == "groq" and active_profile("x") == "x"
    monkeypatch.setenv("KEYSTONE_PROFILE", "gemini")
    assert active_profile() == "gemini"


def test_mix_profile_per_role_fallbacks_and_cassette_path(monkeypatch, capsys):
    from pathlib import Path

    from keystone_agent.llm.gateway import make_fallback

    monkeypatch.delenv("KEYSTONE_PROFILE", raising=False)
    cfg = load_config(profile="mix")
    pl, ex = cfg.llm.planner, cfg.llm.extractor
    assert (pl.model, pl.api_key_env) == ("openai/gpt-oss-120b", "GROQ_API_KEY")
    assert (ex.model, ex.api_key_env, ex.send_seed) == ("gemini-3.5-flash-lite", "GEMINI_API_KEY", False)
    assert pl.fallback.model == "gemini-3.5-flash-lite" and ex.fallback.model == "openai/gpt-oss-20b"
    assert cfg.cassette_path("A3") == Path("cassettes/A3/mix/calls.jsonl")
    both = load_config(profile="groq+gemini").llm
    assert both.planner.fallback.model == both.extractor.fallback.model == "gemini-3.5-flash-lite"
    # a missing fallback key disables only that fallback
    for v in ("GROQ_API_KEY", "GROQ_API_KEYS"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert make_fallback(pl).model == "gemini-3.5-flash-lite" and make_fallback(ex) is None
    assert "GROQ_API_KEY is not set" in capsys.readouterr().err

import datetime
import json
import os
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from keystone_agent import cli
from keystone_agent.cli import NEEDS_KEY, app, build_servers
from keystone_agent.config import load_config
from keystone_agent.host import Host
from keystone_agent.llm.bench import BenchRow

runner = CliRunner()
REPO = Path(__file__).resolve().parents[1]

FAKE_TOML = """
[llm.planner]
kind = "fake"
base_url = ""
model = "fake"

[llm.extractor]
kind = "fake"
base_url = ""
model = "fake"

[paths]
cassette_dir = "{cassettes}"
"""

REAL_TOML = FAKE_TOML.replace('"fake"', '"openai_compat"').replace(
    'base_url = ""', 'base_url = "http://model.test/v1"'
)
OLLAMA_TOML = REAL_TOML.replace("http://model.test/v1", cli.DEFAULT_BASE_URL)


def _refused(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Rule 9: every real provider built in these tests talks to a MockTransport that refuses
    the connection, so no test can open a socket."""
    from keystone_agent.llm import gateway

    real_init = gateway.OpenAICompatProvider.__init__

    def init(self, *args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(_refused)
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(gateway.OpenAICompatProvider, "__init__", init)


def write_config(tmp_path: Path, toml: str = FAKE_TOML) -> Path:
    path = tmp_path / "keystone.toml"
    path.write_text(toml.format(cassettes=(tmp_path / "cassettes").as_posix()), encoding="utf-8")
    return path


def test_cli_help_lists_commands_and_options():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for cmd in ("run", "demo", "serve", "serve-world", "bench-models"):
        assert cmd in result.output
    serve_help = runner.invoke(app, ["serve", "--help"]).output
    for opt in ("--http", "--port", "--mode"):
        assert opt in serve_help
    assert "--world-writes" in runner.invoke(app, ["serve-world", "--help"]).output
    run_help = runner.invoke(app, ["run", "--help"]).output
    for opt in ("--mode", "--crash-at", "--workdir", "--config"):
        assert opt in run_help
    assert "--client-secrets" in runner.invoke(app, ["connect", "google", "--help"]).output
    assert "status" in runner.invoke(app, ["connectors", "--help"]).output
    bench_help = runner.invoke(app, ["bench-models", "--help"]).output
    for opt in ("--models", "--base-url", "--cases"):
        assert opt in bench_help


def test_cli_replay_miss_exits_2(tmp_path, monkeypatch):
    def never(self, *args, **kwargs):
        raise AssertionError("replay mode must not call the provider")

    monkeypatch.setattr("keystone_agent.llm.gateway.OpenAICompatProvider.complete", never)
    config = write_config(tmp_path, REAL_TOML)  # empty cassette dir, no network is reachable
    result = runner.invoke(
        app,
        [
            "run",
            "A3",
            "--mode",
            "replay",
            "--workdir",
            str(tmp_path / "w"),
            "--config",
            str(config),
        ],
    )
    assert result.exit_code == 2
    lines = result.output.splitlines()
    assert lines[0] == (  # --config, no profile: the hint names the config, not a default profile
        f"cassette missing or out of date for A3: re-record with --mode record --config {config}"
    )
    assert NEEDS_KEY not in result.output and "KEYSTONE_API_KEY" not in result.output
    assert "no recording for this scenario" in lines[1]  # the underlying cause


def test_cli_corrupt_cassette_exits_2(tmp_path):
    cassette = tmp_path / "cassettes" / "A3" / "calls.jsonl"
    cassette.parent.mkdir(parents=True)
    cassette.write_text('{"key": "a"}\nnot json\n{"key": "b"}\n', encoding="utf-8")
    result = runner.invoke(
        app,
        ["run", "A3", "--mode", "replay", "--workdir", str(tmp_path / "w"),
         "--config", str(write_config(tmp_path, REAL_TOML))],
    )  # fmt: skip
    assert result.exit_code == 2
    assert "cassette is damaged" in result.output and "line 2" in result.output


def test_default_cassette_dir_is_repo_root_cassettes():
    assert load_config(REPO / "keystone.toml").paths.cassette_dir == Path("cassettes")


def test_cli_demo_without_cassette_exits_2(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from keystone_agent import cli

    real_run = cli.run  # keep the run out of the repo's runs/ folder
    monkeypatch.setattr(cli, "run", lambda *a, **k: real_run(*a, **{**k, "workdir": tmp_path / "run"}))
    result = runner.invoke(app, ["demo", "--config", str(write_config(tmp_path, REAL_TOML))])
    assert result.exit_code == 2
    assert "cassette missing or out of date for" in result.output  # a replay miss (R67 F2b)


def test_cli_run_fake_mode_exit_0(tmp_path):
    workdir = tmp_path / "w"
    result = runner.invoke(
        app,
        [
            "run",
            "A3",
            "--mode",
            "live",
            "--workdir",
            str(workdir),
            "--config",
            str(write_config(tmp_path)),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "checkpoints: 7/7 passed (score 1.00)" in result.output
    assert "invariants: 0 violation(s)" in result.output
    assert "restarts: 0" in result.output
    assert "cost n/a (unpriced)" in result.output
    assert "llm calls:" in result.output
    assert (workdir / "world.db").exists()


def test_cli_run_accepts_file_stem_and_is_repeatable(tmp_path):
    args = ["run", "A3-late-submittals", "--mode", "live", "--workdir", str(tmp_path / "w"),
            "--config", str(write_config(tmp_path))]  # fmt: skip
    assert runner.invoke(app, args).exit_code == 0
    assert runner.invoke(app, args).exit_code == 0  # a stale run directory is reset


def test_cli_run_with_crash_reports_one_restart(tmp_path):
    result = runner.invoke(
        app,
        ["run", "A3", "--mode", "live", "--crash-at", "after_execute:send_email#2",
         "--workdir", str(tmp_path / "w"), "--config", str(write_config(tmp_path))],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert "restarts: 1" in result.output


def test_cli_run_exit_1_when_a_checkpoint_fails(tmp_path, monkeypatch):
    real = cli.run_scenario

    def failing(*args, **kwargs):
        result = real(*args, **kwargs)
        cp = result.checkpoints.model_copy(
            update={"failed": ["record_field_equals:x"], "score": 0.5}
        )
        return result.model_copy(update={"checkpoints": cp})

    monkeypatch.setattr(cli, "run_scenario", failing)
    result = runner.invoke(
        app,
        ["run", "A3", "--mode", "live", "--workdir", str(tmp_path / "w"),
         "--config", str(write_config(tmp_path))],
    )  # fmt: skip
    assert result.exit_code == 1
    assert "FAILED record_field_equals:x" in result.output


def test_cli_run_rejects_unknown_scenario_and_bad_crash_spec(tmp_path):
    config = str(write_config(tmp_path))
    unknown = runner.invoke(app, ["run", "Z9", "--config", config])
    assert unknown.exit_code == 2 and "unknown scenario" in unknown.output
    bad = runner.invoke(app, ["run", "A3", "--crash-at", "nonsense", "--config", config])
    assert bad.exit_code == 2 and "bad crash_at" in bad.output


def test_build_servers_builds_both_without_a_transport(tmp_path):
    host = Host(
        load_config(write_config(tmp_path)),
        tmp_path / "serve",
        "live",
        repo_root=REPO,
    )
    try:
        servers = build_servers(host)
        assert set(servers) == {"keystone", "alpha-world"}
        assert servers["keystone"].name == "keystone"
        assert servers["alpha-world"].name == "alpha-world"
    finally:
        host.close()


def test_bench_models_prints_table_and_writes_json(tmp_path, monkeypatch):
    seen = {}

    def fake_bench(models, cases_dir, base_url, **kw):
        seen["api_key"] = kw.get("api_key")
        seen.update(models=models, base_url=base_url, cases=cases_dir)
        return [BenchRow(model=m, cases=20, valid_json_rate=0.95, field_accuracy=0.9,
                         p50_latency_ms=1234.0) for m in models]  # fmt: skip

    monkeypatch.setattr(cli.bench, "bench_models", fake_bench)
    out = tmp_path / "out"
    result = runner.invoke(
        app,
        [
            "bench-models",
            "--models",
            "a:1b, b:2b",
            "--out-dir",
            str(out),
            "--base-url",
            "http://x.test/v1",
        ],
    )
    assert result.exit_code == 0, result.output
    assert seen["models"] == ["a:1b", "b:2b"] and seen["base_url"] == "http://x.test/v1"
    assert "a:1b" in result.output and "0.95" in result.output and "1234" in result.output
    (written,) = out.glob("*.json")
    assert [r["model"] for r in json.loads(written.read_text(encoding="utf-8"))] == ["a:1b", "b:2b"]


def test_bench_models_exits_1_when_no_model_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cli.bench,
        "bench_models",
        lambda models, cases_dir, base_url, **kw: [
            BenchRow(model=m, cases=20, valid_json_rate=0.0, field_accuracy=0.0,
                     p50_latency_ms=0.0, unavailable=20) for m in models
        ],
    )  # fmt: skip
    result = runner.invoke(app, ["bench-models", "--models", "a", "--out-dir", str(tmp_path)])
    assert result.exit_code == 1
    assert "no model answered" in result.output


def test_committed_bench_cases_exist():
    cases = sorted((REPO / "bench" / "prompts").glob("*.json"))
    kinds = [json.loads(p.read_text(encoding="utf-8"))["kind"] for p in cases]
    assert kinds.count("extract") == 10 and kinds.count("decide") == 10


def test_run_with_groq_profile_and_no_key_exits_2_before_any_call(tmp_path, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEYS", raising=False)

    def never(self, *args, **kwargs):
        raise AssertionError("no call may be made without a key")

    monkeypatch.setattr("keystone_agent.llm.gateway.OpenAICompatProvider.complete", never)
    result = runner.invoke(
        app, ["run", "A3", "--profile", "groq", "--workdir", str(tmp_path / "w")]
    )
    assert result.exit_code == 2
    assert "set GROQ_API_KEY" in result.output


def test_run_with_gemini_profile_and_no_key_exits_2(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)
    result = runner.invoke(
        app, ["run", "A3", "--profile", "gemini", "--workdir", str(tmp_path / "w")]
    )
    assert result.exit_code == 2
    assert "set GEMINI_API_KEY" in result.output


def test_run_with_groq_profile_and_key_reaches_the_provider(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.delenv("GROQ_API_KEYS", raising=False)
    seen = {}

    def fake_complete(self, messages, schema, temperature, **_):
        seen["model"], seen["base_url"], seen["key"] = self.model, self.base_url, self.api_key
        raise cli.LLMUnavailable("stop here")

    monkeypatch.setattr("keystone_agent.llm.gateway.OpenAICompatProvider.complete", fake_complete)
    result = runner.invoke(
        app, ["run", "A3", "--profile", "groq", "--workdir", str(tmp_path / "w")]
    )
    assert result.exit_code == 2 and NEEDS_KEY in result.output
    assert seen == {
        "model": "openai/gpt-oss-120b",
        "base_url": "https://api.groq.com/openai/v1",
        "key": "test-key",
    }


def test_replay_with_groq_profile_needs_no_key(tmp_path, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEYS", raising=False)
    result = runner.invoke(
        app, ["run", "A3", "--profile", "groq", "--mode", "replay",
              "--workdir", str(tmp_path / "w"), "--config", str(write_config(tmp_path, REAL_TOML))],
    )  # fmt: skip
    # a replay miss, not a key error (R67 F2b)
    assert result.exit_code == 2 and NEEDS_KEY not in result.output
    assert (
        "cassette missing or out of date for A3: "
        "re-record with --mode record --profile groq"
    ) in result.output


def test_unknown_profile_is_a_usage_error():
    result = runner.invoke(app, ["run", "A3", "--profile", "nope"])
    assert result.exit_code == 2 and "unknown profile" in result.output


def test_bench_models_with_groq_profile(tmp_path, monkeypatch):
    seen = {}

    def fake_bench(models, cases_dir, base_url, **kw):
        seen.update(models=models, base_url=base_url, api_key=kw.get("api_key"))
        return [BenchRow(model=m, cases=20, valid_json_rate=1.0, field_accuracy=1.0,
                         p50_latency_ms=1.0) for m in models]  # fmt: skip

    monkeypatch.setattr(cli.bench, "bench_models", fake_bench)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEYS", raising=False)
    args = ["bench-models", "--profile", "groq", "--out-dir", str(tmp_path)]
    missing = runner.invoke(app, args)
    assert missing.exit_code == 2 and "set GROQ_API_KEY" in missing.output
    assert seen == {}
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.delenv("GROQ_API_KEYS", raising=False)
    ok = runner.invoke(app, args)
    assert ok.exit_code == 0, ok.output
    assert seen == {
        "models": ["openai/gpt-oss-120b", "openai/gpt-oss-20b"],
        "base_url": "https://api.groq.com/openai/v1",
        "api_key": "test-key",
    }


def test_bench_models_bad_cases_dir_is_a_usage_error(tmp_path):
    missing = runner.invoke(
        app, ["bench-models", "--models", "m", "--cases", str(tmp_path / "nope")]
    )
    assert missing.exit_code == 2 and "no bench cases" in missing.output
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    broken = runner.invoke(app, ["bench-models", "--models", "m", "--cases", str(tmp_path)])
    assert broken.exit_code == 2 and "bad.json" in broken.output
    (tmp_path / "bad.json").write_text(
        '{"kind": "decide", "name": "x", "expect": {}}', encoding="utf-8"
    )
    partial = runner.invoke(app, ["bench-models", "--models", "m", "--cases", str(tmp_path)])
    assert partial.exit_code == 2 and "missing" in partial.output


def test_typer_app_hides_locals_in_tracebacks():
    assert app.pretty_exceptions_show_locals is False


def test_no_local_ollama_prints_a_hint(tmp_path):
    result = runner.invoke(
        app, ["run", "A3", "--mode", "live", "--workdir", str(tmp_path / "w"),
              "--config", str(write_config(tmp_path, OLLAMA_TOML))],
    )  # fmt: skip
    assert result.exit_code == 2
    assert NEEDS_KEY in result.output and "ConnectError" in result.output
    assert f"no local Ollama at {cli.DEFAULT_BASE_URL}; use --profile groq" in result.output


def test_unreachable_remote_endpoint_gets_no_ollama_hint(tmp_path):
    result = runner.invoke(
        app, ["run", "A3", "--mode", "live", "--workdir", str(tmp_path / "w"),
              "--config", str(write_config(tmp_path, REAL_TOML))],
    )  # fmt: skip
    assert result.exit_code == 2 and "no local Ollama" not in result.output


def test_cli_demo_defaults_to_the_groq_cassette(monkeypatch):
    """With no --config/--profile, demo replays the groq-recorded cassette (needs no key)."""
    seen = {}
    from keystone_agent import cli

    monkeypatch.setattr(cli, "run", lambda *a, **k: seen.update(k))
    runner.invoke(app, ["demo"])
    assert seen["profile"] == "groq" and seen["mode"] == "replay"


def test_bench_models_mix_uses_each_models_own_endpoint_and_key(tmp_path, monkeypatch):
    seen = {}

    def fake_bench(models, cases_dir, base_url, **kw):
        seen.update(kw["provider_kwargs"])
        return []

    monkeypatch.setattr(cli.bench, "bench_models", fake_bench)
    monkeypatch.setenv("GROQ_API_KEY", "gq")
    monkeypatch.delenv("GROQ_API_KEYS", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "gm")
    runner.invoke(app, ["bench-models", "--profile", "mix", "--out-dir", str(tmp_path)])
    cfg = load_config(None, "mix")
    ext = seen[cfg.llm.extractor.model]
    assert ext["base_url"] == cfg.llm.extractor.base_url != cfg.llm.planner.base_url
    assert ext["api_key"] == ["gm"] and seen[cfg.llm.planner.model]["api_key"] == ["gq"]


def test_bench_models_config_without_profile_is_loaded(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.delenv("KEYSTONE_PROFILE", raising=False)
    monkeypatch.setattr(cli.bench, "bench_models", lambda models, cases_dir, base_url, **kw: seen.update(models=models) or [])
    toml = tmp_path / "c.toml"
    toml.write_text(FAKE_TOML.format(cassettes=tmp_path.as_posix()))
    runner.invoke(app, ["bench-models", "--config", str(toml), "--out-dir", str(tmp_path)])
    assert seen["models"] == ["fake"]


def _spy_load(monkeypatch):
    seen = {}

    def fake(config, profile, mode="live"):
        seen.update(profile=profile, mode=mode)
        raise cli.typer.Exit(0)

    monkeypatch.setattr(cli, "_load", fake)
    return seen


def test_serve_world_skips_the_live_key_check(monkeypatch):
    seen = _spy_load(monkeypatch)
    runner.invoke(app, ["serve-world"])
    assert seen["mode"] == "replay"


def test_cli_job_runs_an_unseen_goal_through_the_general_agent(tmp_path):
    # R78: any goal, no scenario file; the test-only model lists what it finds on file
    result = runner.invoke(app, ["job", "Summarise the factory test of SWGR-2A",
                                 "--workdir", str(tmp_path / "w"), "--config", str(write_config(tmp_path))])
    assert result.exit_code == 0, result.output
    assert "route: general agent" in result.output and "read: search" in result.output
    assert "status: done" in result.output and "SWGR-2A is on file" in result.output


def test_cli_job_gives_up_honestly_when_nothing_is_on_file(tmp_path):
    result = runner.invoke(app, ["job", "Find deliveries that clash with crane slots",
                                 "--workdir", str(tmp_path / "w"), "--config", str(write_config(tmp_path))])
    assert result.exit_code == 0, result.output
    assert "[cannot_do]" in result.output and "status: blocked_on_human" in result.output


def test_cli_job_reads_a_users_own_seed(tmp_path):
    seed = json.loads((REPO / "data" / "alpha" / "base.json").read_text(encoding="utf-8"))
    seed["equipment"].append({"id": "CHLR-9", "kind": "chiller", "rating": "500 TR", "location": "Roof"})
    path = tmp_path / "mine.json"
    path.write_text(json.dumps(seed), encoding="utf-8")
    result = runner.invoke(app, ["job", "List the chiller CHLR-9", "--seed", str(path),
                                 "--workdir", str(tmp_path / "w"), "--config", str(write_config(tmp_path))])
    assert result.exit_code == 0, result.output
    assert "CHLR-9 is on file" in result.output


def test_cli_eval_general_scores_goals_offline(tmp_path):
    # R79: the harness end to end on the test-only model (its scores mean nothing; the wiring does)
    out = tmp_path / "ge.md"
    result = runner.invoke(app, ["eval-general", "--config", str(write_config(tmp_path)), "--mode", "live",
                                 "--only", "cant-clash,refuse-bank", "--out", str(out)])
    assert result.exit_code == 0, result.output
    text = out.read_text(encoding="utf-8")
    assert "**Passed 2/2**" in text and "| cant-clash | cannot_do | general | PASS |" in text


def test_eval_generated_rejects_an_empty_seed_range():
    res = runner.invoke(app, ["eval-generated", "--seeds", "5-1", "--fake"])
    assert res.exit_code != 0


def test_eval_general_exits_1_on_no_selection_without_writing_the_report(tmp_path):
    out = tmp_path / "ge.md"
    res = runner.invoke(app, ["eval-general", "--config", str(write_config(tmp_path)), "--mode", "live",
                              "--only", "nope", "--out", str(out)])
    assert res.exit_code == 1 and not out.exists()


def test_eval_general_exits_1_when_a_goal_fails(tmp_path, monkeypatch):
    from keystone_agent.llm import general_eval

    row = general_eval.EvalRow("x", "answer", "general", False, "bad")
    monkeypatch.setattr(general_eval, "run_goal", lambda *a, **k: row)
    res = runner.invoke(app, ["eval-general", "--config", str(write_config(tmp_path)), "--mode", "live",
                              "--only", "cant-clash", "--out", str(tmp_path / "ge.md")])
    assert res.exit_code == 1


def test_stdout_is_utf8_even_when_redirected(tmp_path):
    import subprocess
    import sys

    out = tmp_path / "o.txt"
    with out.open("wb") as f:
        p = subprocess.run([sys.executable, "-c", "from keystone_agent.cli import app; app()", "job",
                            "Compare the switchgear bids (納期 確認)", "--config",
                            str(write_config(tmp_path)), "--workdir", str(tmp_path / "w")],
                           check=False, stdout=f, stderr=subprocess.PIPE, env={**os.environ, "PYTHONIOENCODING": "cp1252"})
    assert b"UnicodeEncodeError" not in p.stderr, p.stderr[-300:]


def test_serve_world_accepts_a_scenario_path(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(Host, "load_scenario", lambda self, sid, *a, **k: seen.setdefault("sid", sid) or {})
    monkeypatch.setattr(cli, "build_servers", lambda host, allow_writes=False: {"alpha-world": type("S", (), {"run": lambda s, *a, **k: None})()})
    path = REPO / "scenarios" / "A3-late-submittals.yaml"
    runner.invoke(app, ["serve-world", "--scenario", str(path), "--config", str(write_config(tmp_path))])
    assert seen["sid"] == str(path)


def test_cli_job_twice_archives_the_first_run(tmp_path):
    args = ["job", "Summarise the factory test of SWGR-2A", "--workdir", str(tmp_path / "w"),
            "--config", str(write_config(tmp_path))]
    assert runner.invoke(app, args).exit_code == 0
    assert runner.invoke(app, args).exit_code == 0
    assert len(list(tmp_path.glob("archive/*/w/ledger.db"))) == 1
    assert (tmp_path / "w" / "ledger.db").is_file()


def _approved_run(tmp_path):
    from keystone_agent.host import Host
    from tests.mcp.test_servers import fake_config

    host = Host(fake_config(tmp_path), tmp_path / "runs", mode="live", repo_root=REPO,
                approver="Priya")
    try:
        host.load_scenario("A3")
        host.start_job()
        for aid in host.advance(until_quiet=True)["awaiting_approvals"]:
            host.approve(aid)
        host.advance(hours=1)
    finally:
        host.close()
    return tmp_path / "runs" / "A3"


def test_export_jsonl_and_csv_carry_the_approver_and_change_nothing(tmp_path):
    import csv as csvlib

    run = _approved_run(tmp_path)
    before = (run / "ledger.db").read_bytes()
    j, c = tmp_path / "a.jsonl", tmp_path / "a.csv"
    assert runner.invoke(app, ["export", str(run), "--out", str(j)]).exit_code == 0
    assert runner.invoke(app, ["export", str(run), "--format", "csv", "--out", str(c)]).exit_code == 0
    recs = [json.loads(line) for line in j.read_text(encoding="utf-8").splitlines()]
    kinds = {r["record"] for r in recs}
    assert kinds == {"ledger_event", "approval", "outbound_message"}
    assert {r["approver"] for r in recs if r["record"] == "approval"} == {"Priya"}
    assert {r["approver"] for r in recs if r["record"] == "outbound_message"} == {"Priya"}
    with c.open(encoding="utf-8", newline="") as f:
        rows = list(csvlib.DictReader(f))
    assert len(rows) == len(recs) and {r["approver"] for r in rows} >= {"Priya"}
    assert (run / "ledger.db").read_bytes() == before


def test_export_missing_run_is_a_clear_error(tmp_path):
    r = runner.invoke(app, ["export", str(tmp_path), "--out", str(tmp_path / "x.jsonl")])
    assert r.exit_code == 2


def test_version_flag_reports_the_installed_version():
    from importlib.metadata import version

    r = runner.invoke(app, ["--version"])
    assert r.exit_code == 0 and r.output.strip() == f"keystone {version('keystone-agent')}"


def test_run_fake_plays_a_scenario_offline_with_a_banner(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", {"KEYSTONE_PROFILE": "groq"})  # a profile that needs a key
    r = runner.invoke(app, ["run", "B-approver-on-leave", "--fake", "--workdir", str(tmp_path / "w")])
    assert r.exit_code == 0, r.output
    assert r.output.splitlines()[0] == "TEST-ONLY scripted policy \u2014 not a real model"
    assert "(fake, test-only)" in r.output and "4/4 passed" in r.output


def test_run_fake_refuses_a_recording_mode(tmp_path):
    r = runner.invoke(app, ["run", "A3", "--fake", "--mode", "replay", "--workdir", str(tmp_path / "w")])
    assert r.exit_code != 0 and "--fake" in r.output


def test_serve_fake_builds_a_host_on_the_scripted_policy(tmp_path, monkeypatch):
    seen = {}

    class Stop(Exception):
        pass

    def fake_build(host, allow_writes=False):
        seen["kind"] = host.config.llm.planner.kind
        raise Stop

    monkeypatch.setattr(cli, "build_servers", fake_build)
    r = runner.invoke(app, ["serve", "--fake"])
    assert isinstance(r.exception, Stop) and seen["kind"] == "fake"
    assert "TEST-ONLY scripted policy" in r.output  # stderr is mixed into output by CliRunner


def test_cli_job_clock_real_starts_now_and_refuses_start(tmp_path, monkeypatch):
    base = ["job", "Summarise the factory test of SWGR-2A", "--workdir", str(tmp_path / "w"),
            "--config", str(write_config(tmp_path))]
    assert runner.invoke(app, [*base, "--clock", "real", "--start", "2027-01-11T09:00:00"]).exit_code != 0
    assert runner.invoke(app, [*base, "--clock", "wall"]).exit_code != 0
    seen = {}
    real = cli.Scenario.model_validate
    monkeypatch.setattr(cli.Scenario, "model_validate", lambda d: seen.update(d) or real(d))
    res = runner.invoke(app, [*base, "--clock", "real"])
    assert res.exit_code == 0, res.output
    assert seen["start"][:10] == datetime.datetime.now(datetime.UTC).date().isoformat()


A3_GOAL = "Review the submittal log for Project Alpha, find submittals that threaten the schedule, chase the vendors, record promised dates, and escalate anything that stays silent."


def test_daemon_resumes_with_the_same_start_and_end_and_refuses_a_second_holder(tmp_path):
    from keystone_agent.lock import single_writer

    wd = tmp_path / "d"
    base = ["daemon", "--workdir", str(wd), "--config", str(write_config(tmp_path)),
            "--interval", "0", "--max-iterations", "1"]
    res = runner.invoke(app, [*base, "Summarise the factory test of SWGR-2A", "--start", "2020-03-02T09:00:00"])
    assert res.exit_code == 0 and "stopped after 1 tick" in res.output, res.output
    first = cli._daemon_scenario(wd)
    res = runner.invoke(app, base)  # no goal: resumes the run on disk
    assert res.exit_code == 0 and "stopped after 1 tick" in res.output, res.output
    again = cli._daemon_scenario(wd)  # a restart does not slide the window
    assert (again.start, again.end) == (first.start, first.end) == (
        datetime.datetime(2020, 3, 2, 9), "day+365")
    assert runner.invoke(app, [*base, "another goal"]).exit_code != 0  # run exists
    with single_writer(wd):
        res = runner.invoke(app, base)
    assert res.exit_code == 2 and "another keystone process" in res.output
    assert runner.invoke(app, ["daemon", "--workdir", str(tmp_path / "new")]).exit_code != 0  # no goal


def test_daemon_tick_then_approve_on_the_same_workdir(tmp_path, monkeypatch):
    from keystone_agent.lock import single_writer

    monkeypatch.setenv("KEYSTONE_APPROVER", "Priya")
    wd = tmp_path / "d"
    cfg = ["--config", str(write_config(tmp_path))]
    res = runner.invoke(app, ["daemon", A3_GOAL, "--workdir", str(wd), *cfg, "--start", "2027-01-11T09:00:00",
                              "--interval", "0", "--max-iterations", "1"])
    assert res.exit_code == 0, res.output
    listed = runner.invoke(app, ["approvals", "--workdir", str(wd)])
    ids = [line.split()[0] for line in listed.output.splitlines() if line.strip() != "nothing waiting"]
    assert ids, listed.output
    with single_writer(wd):  # a tick (or another approver) is mid-write: refused, nothing changes
        busy = runner.invoke(app, ["approve", ids[0], "--workdir", str(wd), *cfg, "--wait", "0"])
    assert busy.exit_code == 2 and "another keystone process" in busy.output
    res = runner.invoke(app, ["approve", ids[0], "--workdir", str(wd), *cfg])
    assert res.exit_code == 0 and "approved" in res.output and "as Priya" in res.output, res.output
    assert ids[0] not in runner.invoke(app, ["approvals", "--workdir", str(wd)]).output
    assert runner.invoke(app, ["approve", ids[0], "--workdir", str(wd), *cfg]).exit_code == 2  # not waiting now
    res = runner.invoke(app, ["daemon", "--workdir", str(wd), *cfg, "--interval", "0", "--max-iterations", "1"])
    assert res.exit_code == 0, res.output  # the next tick carries on


def test_quiet_daemon_ticks_add_no_ledger_events_and_call_no_model(tmp_path):
    from keystone_agent.export import records_for

    wd = tmp_path / "d"
    cfg = ["--config", str(write_config(tmp_path))]

    def stats():
        ev = [r for r in records_for(wd) if r["record"] == "ledger_event"]
        return len(ev), sum(len(e["payload"].get("llm", [])) for e in ev)

    def ticks(n):
        res = runner.invoke(app, ["daemon", "--workdir", str(wd), *cfg, "--interval", "0", "--max-iterations", str(n)])
        assert res.exit_code == 0, res.output
        return stats()

    assert runner.invoke(app, ["daemon", A3_GOAL, "--workdir", str(wd), *cfg, "--start", "2027-01-11T09:00:00",
                               "--interval", "0", "--max-iterations", "1"]).exit_code == 0
    start = stats()
    one = ticks(1)  # a process's first tick still recovers: it adds its restart events
    four = ticks(4)  # ...and the three quiet ticks after it add nothing
    assert one[0] > start[0] and four[0] - one[0] == one[0] - start[0]
    assert four[1] == one[1] == start[1]  # no model call


def test_cli_run_and_resume_take_the_writer_lock(tmp_path):
    from keystone_agent.lock import single_writer

    workdir = tmp_path / "w"
    with single_writer(workdir):
        for cmd in ("run", "resume"):
            result = runner.invoke(app, [cmd, "A3", "--workdir", str(workdir),
                                         "--config", str(write_config(tmp_path))])
            assert result.exit_code == 2, (cmd, result.output)


def test_serve_world_uses_its_own_locked_workdir(tmp_path, monkeypatch):
    monkeypatch.setenv("KEYSTONE_HOME", str(tmp_path))
    from keystone_agent.lock import single_writer

    with single_writer(cli._runs() / "serve-world"):
        result = runner.invoke(app, ["serve-world", "--config", str(write_config(tmp_path))])
    assert result.exit_code == 2

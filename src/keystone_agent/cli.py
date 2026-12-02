"""Keystone command line interface.

    keystone run A3-late-submittals --mode replay      # one scenario, graded
    keystone demo                                      # the same, from the committed cassette
    keystone ui                                        # live demo page (replay, no key needed)
    keystone story A3                                  # a finished run as a step-through HTML page
    keystone serve                                     # the "keystone" MCP server (stdio)
    keystone serve-world                               # the read-only "alpha-world" MCP server
    keystone serve-specialists                         # the read-only "specialists" MCP server
    keystone run C2-procure-switchgear --specialists mcp  # the conductor reaches them over MCP
    keystone bench-models --models qwen3:14b,qwen3:8b  # which local model to use
    keystone eval-routing --profile groq --k 2         # routing + compile eval -> docs/routing-eval.md

Exit codes of ``run``/``demo``: 0 checkpoints all pass and no invariant violations; 1 anything
failed; 2 the run needed a model call it could not make (replay miss or provider unavailable).

Claude Desktop: add both servers to ``claude_desktop_config.json`` (use absolute paths)::

    {"mcpServers": {
      "keystone": {"command": "uv",
                  "args": ["run", "--directory", "/path/to/keystone_agent", "keystone", "serve"]},
      "alpha-world": {"command": "uv",
                      "args": ["run", "--directory", "/path/to/keystone_agent", "keystone", "serve-world"]}}}

Both servers are separate processes with their own run directory (``runs/serve``); the
alpha-world server is read-only unless ``serve-world --world-writes`` is given. The keystone
server drives the simulation (``sim_load_scenario``, ``start_job``, ``sim_advance``,
``approve`` ...); alpha-world only shows the world of the scenario it loaded at start-up
(``--scenario``), so to watch the world that Keystone changes, point an agent at the
keystone server and read results from its trail and report.
"""

from __future__ import annotations

import json
import os
import sys
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Annotated

import typer
from mcp.server import MCPServer

from keystone_agent.config import PROFILE_ENV, PROFILES, Config, load_config
from keystone_agent.harness.runner import RunResult, run_scenario
from keystone_agent.harness.scenario import Scenario
from keystone_agent.harness.simulation import REPO_ROOT, CrashHook, Simulation
from keystone_agent.host import Host, Mode, build_gateways, find_scenario
from keystone_agent.llm import bench, routing_eval
from keystone_agent.llm.cassette import CassetteCorrupt
from keystone_agent.llm.gateway import LLMUnavailable, ReplayMiss, read_keys
from keystone_agent.mcp.keystone_server import build_keystone_server
from keystone_agent.mcp.specialists_server import build_specialists_server
from keystone_agent.mcp.world_server import build_world_server
from keystone_agent.runtime.ledger import EventKind
from keystone_agent.runtime.specialists_client import McpSpecialists
from keystone_agent.story import HINT, RunMissing, load_run, render_story

app = typer.Typer(
    help="Keystone: a durable procurement agent.",
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,  # tracebacks must never print API keys
)

_PROFILE_NAMES = " or ".join(PROFILES)
_KEY_ENVS = " or ".join(p["planner"]["api_key_env"] for p in PROFILES.values())
NEEDS_KEY = (
    f"this job needs a model: set {_KEY_ENVS} and pass --profile {_PROFILE_NAMES}, "
    "or run Ollama locally, or use --mode replay"
)
DEMO_SCENARIO = "A3-late-submittals"
DEFAULT_BASE_URL = "http://localhost:11434/v1"

ModeOpt = Annotated[
    Mode,
    typer.Option(
        help="live: call the model; record: call and save to the "
        "cassette; replay: serve calls from the cassette."
    ),
]
ConfigOpt = Annotated[Path | None, typer.Option(help="Path to keystone.toml.")]
ProfileOpt = Annotated[
    str | None,
    typer.Option(
        help=f"Model profile: {_PROFILE_NAMES} (default: $KEYSTONE_PROFILE, else keystone.toml). "
        "Replay with a profile needs a cassette recorded with that profile."
    ),
]


SpecialistsOpt = Annotated[
    str,
    typer.Option(
        help="Where the conductor's specialists run: inproc (default) or mcp (a child "
        "`serve-specialists` process over stdio)."
    ),
]


def _specialists(kind: str) -> McpSpecialists | None:
    """None = in process. ``mcp`` starts ``serve-specialists`` as a child on first use; the
    caller closes it."""
    if kind not in ("inproc", "mcp"):
        raise typer.BadParameter("use inproc or mcp", param_hint="--specialists")
    if kind == "inproc":
        return None
    return McpSpecialists.stdio(sys.executable, ["-c", "from keystone_agent.cli import app; app()", "serve-specialists"])


def _load(config: Path | None, profile: str | None, mode: str = "live") -> Config:
    """Load the config; exit 2 up front if a provider's key variable is unset (no call is made).
    Replay needs no key."""
    try:
        cfg = load_config(config, profile)
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--profile") from e
    if mode != "replay":
        for provider in (cfg.llm.planner, cfg.llm.extractor):
            var = provider.api_key_env
            if provider.kind == "openai_compat" and var and not read_keys(var):
                typer.echo(f"{provider.model} needs an API key: set {var}", err=True)
                raise typer.Exit(2)
    return cfg


def _unreachable_local(cfg: Config, error: Exception) -> list[str]:
    """The local (Ollama-style) endpoints a connection failure points at, for a hint."""
    if "ConnectError" not in str(error):
        return []
    urls = [p.base_url for p in (cfg.llm.planner, cfg.llm.extractor) if p.kind == "openai_compat"]
    local = ("//localhost", "//127.0.0.1", "//[::1]")
    return list(dict.fromkeys(u for u in urls if any(h in u for h in local)))


def _summary(scenario_id: str, mode: str, result: RunResult) -> list[str]:
    cp = result.checkpoints
    total = len(cp.passed) + len(cp.failed)
    per_call = sorted(c["latency_ms"] / 1000 for c in result.llm_calls)
    latency_s = sum(per_call)
    median = per_call[len(per_call) // 2] if per_call else 0.0
    costs = [c["cost_usd"] for c in result.llm_calls]
    cost = "n/a (unpriced)" if not costs or any(c is None for c in costs) else f"${sum(costs):.4f}"
    lines = [
        f"scenario {scenario_id} ({mode})",
        f"checkpoints: {len(cp.passed)}/{total} passed (score {cp.score:.2f})",
    ]
    lines += [f"  FAILED {name}" for name in cp.failed]
    violations = result.invariants.violations
    lines.append(f"invariants: {len(violations)} violation(s)")
    lines += [f"  VIOLATION {v}" for v in violations]
    lines.append(f"restarts: {result.restarts}")
    # replay serves recorded calls instantly; the times shown are the recorded ones (recordings
    # made before R78 also count free-tier rate-limit waits in them)
    when = " (as recorded)" if mode == "replay" else ""
    lines.append(f"llm calls: {len(result.llm_calls)}, latency{when} {latency_s:.1f} s "
                 f"(median {median:.1f} s per call), cost {cost}")
    return lines


def _remove_run_files(workdir: Path) -> None:
    """Delete a previous run's databases so every run starts from the seed."""
    for name in ("world.db", "ledger.db"):
        for suffix in ("", "-wal", "-shm", "-journal"):
            (workdir / f"{name}{suffix}").unlink(missing_ok=True)


@app.command()
def run(
    scenario_id: Annotated[str, typer.Argument(help="Scenario id or file name, e.g. A3.")],
    mode: ModeOpt = "live",
    crash_at: Annotated[
        str | None, typer.Option(help="Crash point '<point>:<action type>#<n>', once.")
    ] = None,
    workdir: Annotated[
        Path | None, typer.Option(help="Run directory (default runs/<scenario id>).")
    ] = None,
    config: ConfigOpt = None,
    profile: ProfileOpt = None,
    specialists: SpecialistsOpt = "inproc",
) -> None:
    """Run a scenario to its end on the virtual clock and grade it."""
    try:
        CrashHook(crash_at)  # validate the spec before any work
        scenario = find_scenario(REPO_ROOT, scenario_id)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e
    cfg = _load(config, profile, mode)
    run_dir = workdir if workdir is not None else REPO_ROOT / "runs" / scenario.id
    run_dir.mkdir(parents=True, exist_ok=True)
    _remove_run_files(run_dir)
    planner, extractor = build_gateways(cfg, scenario.id, mode, REPO_ROOT)
    sp = _specialists(specialists)
    try:
        result = run_scenario(
            scenario,
            workdir=run_dir,
            planner=planner,
            extractor=extractor,
            crash_at=crash_at,
            repo_root=REPO_ROOT,
            specialists=sp,
        )
    except ReplayMiss as e:  # R67 F2b: not a missing key
        typer.echo(
            f"cassette missing or out of date for {scenario.id}: "
            f"re-record with --mode record --profile {profile or 'groq'}",
            err=True,
        )
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None
    except LLMUnavailable as e:
        typer.echo(NEEDS_KEY, err=True)
        typer.echo(str(e), err=True)
        for url in _unreachable_local(cfg, e):
            typer.echo(f"no local Ollama at {url}; use --profile {_PROFILE_NAMES}", err=True)
        raise typer.Exit(2) from None
    except CassetteCorrupt as e:
        typer.echo(f"the cassette is damaged: {e}", err=True)
        raise typer.Exit(2) from None
    finally:
        if sp is not None:
            sp.close()
    for line in _summary(scenario.id, mode, result):
        typer.echo(line)
    ok = not result.checkpoints.failed and result.invariants.ok
    raise typer.Exit(0 if ok else 1)


_JOB_SEEDS = ("data/alpha/base.json", "data/alpha/procure.json", "data/alpha/fat.json")


def _job_lines(sim: Simulation) -> list[str]:
    """What a ``keystone job`` run did, for a person: route, plan, reads, sends, questions,
    the claim-checked report and the model calls."""
    events = sim.ledger.events(sim.job_id)
    state = sim.engine.state(sim.job_id)
    route = next((e.payload["routed_by"] for e in events if e.kind is EventKind.specialist_call
                  and e.payload.get("name") == "jobspec_validate"), None)
    general = any(e.kind is EventKind.engine_note and "general" in e.payload for e in events)
    lines = [f"job {sim.job_id}: {state.goal}",
             f"route: {'general agent (no playbook fits)' if general else route or 'built-in path'}",
             f"status: {state.status}"]
    if state.plan:
        lines += ["plan:", *(f"  [{s.status}] {s.description}" for s in state.plan.steps)]
    for e in events:
        if e.kind is EventKind.specialist_call and e.payload.get("name") == "general_tools":
            for c in e.payload["calls"]:
                lines.append(f"read: {c['tool']} {json.dumps(c['args'])}")
    for i in state.intents.values():
        a = i.action
        what = a.args.get("subject") or a.args.get("text") or json.dumps(a.args)[:80]
        to = a.target.get("party_id") or a.target.get("id") or ""
        lines.append(f"action: {a.type} {to} \"{what}\" -> {i.status}"
                     + (f" (approval {i.approval_id})" if i.status == "awaiting_approval" else ""))
    for x in state.escalations:
        lines.append(f"question for a person [{x.reason}]: {x.question}")
    if state.report:
        lines.append("report:")
        for r in state.report.lines:
            cites = ", ".join(f"{ev.kind}:{ev.id}" for ev in r.evidence)
            lines.append(f"  - {r.text} (confidence {r.confidence:.2f}; evidence {cites})")
    calls = [rec for e in events for rec in e.payload.get("llm", [])]
    model_s = sum(c["latency_ms"] for c in calls) / 1000
    lines.append(f"llm calls: {len(calls)}, model time {model_s:.1f} s")
    return lines


@app.command()
def job(
    goal: Annotated[str, typer.Argument(help="The job in plain English.")],
    seed: Annotated[
        list[Path] | None,
        typer.Option(help="Seed JSON file(s): the first is the base, the rest overlays "
                     "(default: Project Alpha with its procurement and FAT data)."),
    ] = None,
    start: Annotated[str, typer.Option(help="Simulated start time (ISO).")] = "2027-01-11T09:00:00",
    days: Annotated[int, typer.Option(help="Simulated days to run.")] = 10,
    auto_approve: Annotated[
        bool, typer.Option(help="Simulation only: approve every action 2 h after it is asked.")
    ] = False,
    mode: Annotated[str, typer.Option(help="live or record.")] = "live",
    workdir: Annotated[Path | None, typer.Option(help="Run directory (default runs/job).")] = None,
    config: ConfigOpt = None,
    profile: ProfileOpt = None,
) -> None:
    """Run any job against a project seed (Project Alpha, or your own JSON) and print what it
    did. Without --auto-approve it stops at the first action that needs a person."""
    if mode not in ("live", "record"):
        raise typer.BadParameter("mode must be live or record")
    seeds = [str(p.resolve()) for p in seed] if seed else list(_JOB_SEEDS)
    try:
        scenario = Scenario.model_validate({
            "id": "job", "tier": "G", "seed_file": seeds[0], "seed_overlay": seeds[1:] or None,
            "start": start, "job": goal, "end": f"day+{days}",
            "approvals": {"mode": "auto_after" if auto_approve else "manual", "delay_hours": 2},
        })
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e
    cfg = _load(config, profile, mode)
    run_dir = workdir if workdir is not None else REPO_ROOT / "runs" / "job"
    run_dir.mkdir(parents=True, exist_ok=True)
    _remove_run_files(run_dir)
    planner, extractor = build_gateways(cfg, "job", mode, REPO_ROOT)  # type: ignore[arg-type]
    sim = Simulation(scenario, run_dir, planner, extractor, repo_root=REPO_ROOT)
    try:
        sim.start_job()
        sim.step_until(until_quiet=not auto_approve)
        for line in _job_lines(sim):
            typer.echo(line)
    except LLMUnavailable as e:
        typer.echo(NEEDS_KEY, err=True)
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None
    finally:
        sim.close()


@app.command()
def story(
    scenario_id: Annotated[str, typer.Argument(help="Scenario id or file name, e.g. A3.")],
    run_dir: Annotated[
        Path | None, typer.Option(help="Finished run directory (default runs/<scenario id>).")
    ] = None,
    out: Annotated[Path | None, typer.Option(help="Output file (default <run dir>/story.html).")] = None,
    open_it: Annotated[bool, typer.Option("--open", help="Open the page in a browser.")] = False,
) -> None:
    """Render a finished run's ledger and world as a step-through HTML page (reads only)."""
    try:
        scenario = find_scenario(REPO_ROOT, scenario_id)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e
    run_dir = run_dir if run_dir is not None else REPO_ROOT / "runs" / scenario.id
    try:
        page = render_story(scenario.id, load_run(run_dir))
    except RunMissing as e:
        typer.echo(f"{e}; {HINT.format(scenario=scenario_id)}", err=True)
        raise typer.Exit(2) from None
    path = out if out is not None else run_dir / "story.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page, encoding="utf-8")
    typer.echo(f"wrote {path}")
    if open_it:
        webbrowser.open(path.resolve().as_uri())


@app.command()
def demo(config: ConfigOpt = None, profile: ProfileOpt = None) -> None:
    """Run the scripted demo: A3-late-submittals replayed from its cassette."""
    # the committed cassette is recorded with the groq profile (unless a config is given);
    # replay needs no key
    run(
        DEMO_SCENARIO,
        mode="replay",
        crash_at=None,
        workdir=None,
        config=config,
        profile=profile or (None if config else "groq"),
    )


def build_servers(host: Host, allow_writes: bool = False) -> dict[str, MCPServer]:
    """The two MCP servers over one shared Host, keyed by server name (no transport started)."""
    return {
        "keystone": build_keystone_server(host),
        "alpha-world": build_world_server(lambda: host.world, allow_writes=allow_writes),
    }


def _host(config: Path | None, mode: Mode, profile: str | None = None) -> Host:
    return Host(
        _load(config, profile, mode), REPO_ROOT / "runs" / "serve", mode, repo_root=REPO_ROOT
    )


@app.command()
def serve(
    http: Annotated[bool, typer.Option(help="Serve streamable HTTP instead of stdio.")] = False,
    port: Annotated[int, typer.Option(help="Port for --http (bound to 127.0.0.1).")] = 8765,
    mode: ModeOpt = "live",
    config: ConfigOpt = None,
    profile: ProfileOpt = None,
) -> None:
    """Serve the "keystone" MCP server (stdio by default). See the module docs for Claude Desktop."""
    host = _host(config, mode, profile)
    server = build_servers(host)["keystone"]
    try:
        if http:
            server.run("streamable-http", host="127.0.0.1", port=port)
        else:
            server.run("stdio")
    finally:
        host.close()


@app.command()
def ui(
    port: Annotated[int, typer.Option(help="Port (bound to 127.0.0.1 only).")] = 8765,
    mode: ModeOpt = "replay",
    config: ConfigOpt = None,
    profile: ProfileOpt = "groq",
    no_open: Annotated[bool, typer.Option("--no-open", help="Do not open the browser.")] = False,
    specialists: SpecialistsOpt = "inproc",
) -> None:
    """The live demo page: pick a job, step the agent, approve or reject every external action."""
    from keystone_agent.ui import UiApp, make_server

    sp = _specialists(specialists)
    host = Host(
        _load(config, profile, mode), REPO_ROOT / "runs" / "ui" / f"port-{port}", mode, repo_root=REPO_ROOT,
        specialists=sp,
    )
    ui_app = UiApp(host)
    server = make_server(ui_app, port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    typer.echo(f"Keystone live demo ({mode}) at {url}  (Ctrl+C to stop)")
    if not no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        ui_app.close()
        if sp is not None:
            sp.close()


@app.command("serve-world")
def serve_world(
    scenario: Annotated[str, typer.Option(help="Scenario whose world to serve.")] = "A3",
    world_writes: Annotated[
        bool, typer.Option(help="Also offer the raw, UNGATED mail_send / records_update tools.")
    ] = False,
    http: Annotated[bool, typer.Option(help="Serve streamable HTTP instead of stdio.")] = False,
    port: Annotated[int, typer.Option(help="Port for --http (bound to 127.0.0.1).")] = 8766,
    config: ConfigOpt = None,
) -> None:
    """Serve the "alpha-world" MCP server: the simulated project's read tools."""
    host = _host(config, "live")
    try:
        host.load_scenario(find_scenario(REPO_ROOT, scenario).id)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e
    server = build_servers(host, allow_writes=world_writes)["alpha-world"]
    try:
        if http:
            server.run("streamable-http", host="127.0.0.1", port=port)
        else:
            server.run("stdio")
    finally:
        host.close()


@app.command("serve-specialists")
def serve_specialists() -> None:
    """Serve the "specialists" MCP server over stdio: read-only procurement and schedule tools."""
    build_specialists_server().run("stdio")


@app.command("bench-models")
def bench_models(
    models: Annotated[
        str | None, typer.Option(help="Comma-separated model names (default: the profile's).")
    ] = None,
    base_url: Annotated[
        str | None, typer.Option(help="OpenAI-compatible endpoint (default: the profile's).")
    ] = None,
    profile: ProfileOpt = None,
    config: ConfigOpt = None,
    cases: Annotated[Path, typer.Option(help="Directory of bench case JSON files.")] = REPO_ROOT
    / "bench"
    / "prompts",
    out_dir: Annotated[Path, typer.Option(help="Where the JSON results go.")] = Path("runs/bench"),
) -> None:
    """Benchmark candidate models on extraction and decision cases."""
    api_key = None
    if profile is not None or os.environ.get(PROFILE_ENV):
        cfg = _load(config, profile)
        planner = cfg.llm.planner
        base_url = base_url or planner.base_url
        if models is None:
            models = ",".join(dict.fromkeys([planner.model, cfg.llm.extractor.model]))
        if planner.api_key_env:
            api_key = read_keys(planner.api_key_env)[0]  # _load checked one is set
    base_url = base_url or DEFAULT_BASE_URL
    names = [m.strip() for m in (models or "").split(",") if m.strip()]
    if not names:
        raise typer.BadParameter("give at least one model", param_hint="--models")
    try:
        bench.load_cases(cases)
    except (ValueError, OSError) as e:
        raise typer.BadParameter(str(e), param_hint="--cases") from e
    rows = bench.bench_models(names, cases, base_url, api_key=api_key)
    header = (
        f"{'model':<24}{'cases':>6}{'valid_json':>12}{'accuracy':>10}{'p50_ms':>10}{'unavail':>9}"
    )
    typer.echo(header)
    for r in rows:
        typer.echo(
            f"{r.model:<24}{r.cases:>6}{r.valid_json_rate:>12.2f}{r.field_accuracy:>10.2f}"
            f"{r.p50_latency_ms:>10.0f}{r.unavailable:>9}"
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{datetime.now().strftime('%Y%m%dT%H%M%S')}.json"
    path.write_text(json.dumps([r.model_dump() for r in rows], indent=2) + "\n", encoding="utf-8")
    typer.echo(f"wrote {path}")
    if all(r.unavailable == r.cases for r in rows):
        typer.echo(f"warning: no model answered at {base_url}; is the server running?", err=True)
        raise typer.Exit(1)


@app.command("eval-routing")
def eval_routing(
    profile: ProfileOpt = None,
    config: ConfigOpt = None,
    goals: Annotated[Path, typer.Option(help="The goals YAML.")] = REPO_ROOT / "bench" / "goals.yaml",
    k: Annotated[int, typer.Option(min=1, help="Runs per goal; pass^k needs all k correct.")] = 1,
    out: Annotated[Path, typer.Option(help="Where the markdown report goes.")] = REPO_ROOT
    / "docs"
    / "routing-eval.md",
) -> None:
    """Score goal routing and the compile step (no engine run, no emails)."""
    cfg = _load(config, profile)
    try:
        cases = routing_eval.load_goals(goals)
    except (ValueError, OSError) as e:
        raise typer.BadParameter(str(e), param_hint="--goals") from e
    planner = build_gateways(cfg, "eval-routing", "live", REPO_ROOT)[0]
    results = routing_eval.eval_routing(planner, cases, REPO_ROOT, k)
    text = routing_eval.render_markdown(results, k, cfg.llm.planner.model)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    typer.echo(text.split("## Goals")[0].strip())
    typer.echo(f"wrote {out}")
    runs = [r for g in results for r in g.runs]
    if any(g.goal["route"] == "compile" for g in results) and all(
        r.verdict == "unavailable" for r in runs if r.route == "compile"
    ):
        typer.echo("warning: no model answered; is the provider reachable?", err=True)
        raise typer.Exit(1)


@app.command("eval-general")
def eval_general(
    profile: ProfileOpt = None,
    config: ConfigOpt = None,
    goals: Annotated[Path, typer.Option(help="The goals YAML.")] = REPO_ROOT / "bench" / "general_goals.yaml",
    only: Annotated[str | None, typer.Option(help="Comma-separated goal ids to run.")] = None,
    mode: Annotated[str, typer.Option(help="live, or record (saves calls to cassettes/general-eval).")] = "record",
    out: Annotated[Path, typer.Option(help="Where the markdown report goes.")] = REPO_ROOT / "docs" / "general-eval.md",
) -> None:
    """Run judge-style goals end to end (engine, tools, gate, approvals) and score the outcomes."""
    from keystone_agent.llm import general_eval

    if mode not in ("live", "record"):
        raise typer.BadParameter("mode must be live or record")
    cfg = _load(config, profile, mode)
    try:
        cases = general_eval.load_eval_goals(goals)
    except (ValueError, OSError) as e:
        raise typer.BadParameter(str(e), param_hint="--goals") from e
    if only:
        wanted = {s.strip() for s in only.split(",")}
        cases = [c for c in cases if c.id in wanted]
    planner, extractor = build_gateways(cfg, "general-eval", mode, REPO_ROOT)  # type: ignore[arg-type]
    rows = []
    for case in cases:
        row = general_eval.run_goal(case, REPO_ROOT / "runs" / "general-eval" / case.id, planner, extractor)
        res = "n/a" if row.passed is None else ("PASS" if row.passed else "FAIL")
        typer.echo(f"{case.id:18} {res:5} {row.route:22} {row.calls:>3} calls {row.wall_s:6.1f} s  {row.detail}")
        rows.append(row)
    text = general_eval.render_markdown(rows, cfg.llm.planner.model)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    typer.echo(f"wrote {out}")
    if rows and all(r.passed is None for r in rows):
        typer.echo("warning: no model answered; is the provider reachable?", err=True)
        raise typer.Exit(1)

"""Keystone command line interface.

    keystone run A3-late-submittals --mode replay      # one scenario, graded
    keystone demo                                      # the same, from the committed cassette
    keystone story A3                                  # a finished run as a step-through HTML page
    keystone serve                                     # the "keystone" MCP server (stdio)
    keystone serve-world                               # the read-only "alpha-world" MCP server
    keystone serve-specialists                         # the read-only "specialists" MCP server
    keystone run C2-procure-switchgear --specialists mcp  # the conductor reaches them over MCP
    keystone gen-world --seed 7 --out runs/gen7        # a fresh synthetic world + 3 graded scenarios
    keystone run runs/gen7/GEN7-late.yaml --mode live  # run takes a scenario file path too
    keystone eval-generated --seeds 1-20 --fake        # pass rate per family, no network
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

import contextlib
import getpass
import json
import os
import sys
import webbrowser
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

import httpx
import typer
from mcp.server import MCPServer

from keystone_agent import setup as ks_setup
from keystone_agent import webhooks
from keystone_agent.config import (
    PROFILE_ENV,
    PROFILES,
    Config,
    LLMConfig,
    ProviderConfig,
    active_profile,
    load_config,
    state_path,
)
from keystone_agent.connectors import auth, build_adapters, build_approvals_slack, slack_approvals
from keystone_agent.connectors.base import ConnectorAuthError
from keystone_agent.connectors.config import load_config as load_connector_config
from keystone_agent.daemon import utc_now
from keystone_agent.export import export_run, records_for
from keystone_agent.harness.faults import ToolUnavailable
from keystone_agent.harness.runner import RunResult, grade, run_scenario
from keystone_agent.harness.scenario import Scenario
from keystone_agent.harness.simulation import REPO_ROOT, CrashHook, Simulation
from keystone_agent.host import SAMPLE_SEEDS, Host, Mode, build_gateways, find_scenario
from keystone_agent.llm import bench, routing_eval
from keystone_agent.llm.cassette import CassetteCorrupt
from keystone_agent.llm.gateway import LLMUnavailable, ReplayMiss, read_keys
from keystone_agent.lock import LockHeld, single_writer
from keystone_agent.logs import log, setup_logging
from keystone_agent.mcp.keystone_server import build_keystone_server
from keystone_agent.mcp.specialists_server import build_specialists_server
from keystone_agent.mcp.world_server import build_world_server
from keystone_agent.plain import humanize
from keystone_agent.receipt import check_receipt
from keystone_agent.receipt import receipt as make_receipt
from keystone_agent.runarchive import archive_run
from keystone_agent.runtime.ledger import EventKind
from keystone_agent.runtime.outbox import SHADOW_LOCAL_TYPES
from keystone_agent.runtime.specialists_client import McpSpecialists
from keystone_agent.story import HINT, RunMissing, load_run, render_story

app = typer.Typer(
    help="Keystone: a durable procurement agent.",
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,  # tracebacks must never print API keys
)

def _show_version(value: bool) -> None:
    if value:
        from importlib.metadata import version

        typer.echo(f"keystone {version('keystone-agent')}")
        raise typer.Exit()


@app.callback()
def _utf8_streams(
    version: Annotated[
        bool, typer.Option("--version", callback=_show_version, is_eager=True,
                           help="Show the version and exit.")
    ] = False,
) -> None:
    """Goals and quotes hold non-ASCII text; a redirected stdout on Windows (cp1252) would crash."""
    ks_setup.load_env()
    setup_logging()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError, OSError):
            pass  # a captured or already-closed stream



_PROFILE_NAMES = " or ".join(PROFILES)
_KEY_ENVS = " or ".join(dict.fromkeys(p["planner"]["api_key_env"] for p in PROFILES.values()))
NEEDS_KEY = (
    f"this job needs a model: set {_KEY_ENVS} and pass --profile {_PROFILE_NAMES}, "
    "or run Ollama locally, or use --mode replay"
)
NEEDS_KEY_JOB = (
    f"this job needs a model: set {_KEY_ENVS} and pass --profile {_PROFILE_NAMES}, "
    "or run Ollama locally; to see Keystone work without a key, run `keystone demo`"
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


FAKE_BANNER = "TEST-ONLY scripted policy — not a real model"
FakeOpt = Annotated[
    bool, typer.Option("--fake", help="TEST-ONLY scripted policy instead of a model (no network, no key).")
]


def _fake_config(config: Path | None, mode: str) -> Config:
    """The config with both model roles replaced by the TEST-ONLY scripted policy (live mode, no
    cassette, no key). Never a real model choice: callers print ``FAKE_BANNER``."""
    if mode != "live":
        raise typer.BadParameter("--fake has no recording: use it with --mode live", param_hint="--fake")
    cfg = _load(config, None, "replay")  # replay: no key check, nothing is called
    fake = ProviderConfig(kind="fake", base_url="fake://test-only", model="test-only-scripted-policy")
    return cfg.model_copy(update={"llm": LLMConfig(planner=fake, extractor=fake), "profile": None})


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


def _runs() -> Path:
    return state_path("runs", REPO_ROOT / "runs")


@contextlib.contextmanager
def _locked(run_dir: Path):
    """Hold the single-writer lock on ``run_dir``; a second process exits 2 with a clear error."""
    try:
        with single_writer(run_dir):
            yield
    except LockHeld as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None


def _archive_previous_run(workdir: Path, force: bool) -> None:
    """Move a previous run out of the way (never delete it: the ledger is the audit trail)."""
    try:
        archived = archive_run(workdir, force=force)
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None
    if archived:
        typer.echo(f"previous run archived to {archived}", err=True)
    workdir.mkdir(parents=True, exist_ok=True)


ForceOpt = Annotated[
    bool, typer.Option("--force", help="Archive the previous run even if it has unconfirmed intents.")
]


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
    force: ForceOpt = False,
    fake: FakeOpt = False,
) -> None:
    """Run a scenario to its end on the virtual clock and grade it. --fake runs any scenario
    offline with the TEST-ONLY scripted policy (it cannot play every scenario)."""
    try:
        CrashHook(crash_at)  # validate the spec before any work
        scenario = find_scenario(REPO_ROOT, scenario_id)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e
    cfg = _fake_config(config, mode) if fake else _load(config, profile, mode)
    if fake:
        typer.echo(FAKE_BANNER)
    run_dir = workdir if workdir is not None else _runs() / scenario.id
    with _locked(run_dir):
        _archive_previous_run(run_dir, force)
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
                f"re-record with --mode record"
                + (f" --profile {cfg.profile}" if cfg.profile else f" --config {config}" if config else ""),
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
        for line in _summary(scenario.id, "fake, test-only" if fake else mode, result):
            typer.echo(line)
        if crash_at and not result.crash_fired:
            typer.echo(f"--crash-at {crash_at} was never reached in this run", err=True)
            raise typer.Exit(1)
        ok = not result.checkpoints.failed and result.invariants.ok
        raise typer.Exit(0 if ok else 1)


def _sheets():
    from keystone_agent.connectors.sheets import SheetsClient

    return SheetsClient(lambda: auth.google_access_token(channel="sheets"))


def _refused(sheet: str, e: Exception) -> str:
    if "keystone connect" in str(e):  # the token itself says what to run
        return f"sheet {sheet}: {e}"
    return (f"sheet {sheet}: Google refused access ({e}). Run `keystone connect google --client-secrets "
            "<your OAuth client json>`, approve Sheets, and share the sheet with that Google account.")


def _sheet_rows(sheet: str, range_: str) -> list[list[str]]:
    """The sheet's cells, or exit 2 with one clear line (no token, no access, no network)."""
    from keystone_agent.connectors.base import ConnectorAuthError
    from keystone_agent.harness.faults import ToolUnavailable

    try:
        return _sheets().read(sheet, range_)
    except ConnectorAuthError as e:
        typer.echo(_refused(sheet, e), err=True)
    except ToolUnavailable as e:
        typer.echo(f"sheet {sheet}: cannot read it ({e}). Check the id and the range.", err=True)
    raise typer.Exit(2)


@app.command("import")
def import_cmd(
    file: Annotated[Path | None, typer.Argument(help="Project table: .csv (with a table column) or .json.")] = None,
    out: Annotated[Path | None, typer.Option(help="Seed JSON to write; pass it to `keystone job --seed`.")] = None,
    col: Annotated[list[str] | None, typer.Option(
        help="For a plain submittal log: field=Heading, e.g. --col due=\"Final Due Date\". Repeat.")] = None,
    date_format: Annotated[str | None, typer.Option(help="Dates in a plain log, e.g. %m/%d/%Y.")] = None,
    sheet: Annotated[str | None, typer.Option(help="A Google Sheets id: read the submittal log from it instead of a file.")] = None,
    range_: Annotated[str, typer.Option("--range", help="With --sheet: the cells to read, headings in the first row.")] = "A1:Z",
    schedule: Annotated[Path | None, typer.Option(
        help="A Primavera P6 .xer or Microsoft Project .xml plan. Alone: print its activities as seed JSON.")] = None,
) -> None:
    """Turn your project table, a submittal log, a Google Sheet or a plan into a seed file, checked before anything runs."""
    from keystone_agent.importer import ImportErrors, import_sheet, import_table
    from keystone_agent.schedule_import import merge_schedule, read_schedule

    if file is not None and sheet is not None:
        raise typer.BadParameter("give either a file or --sheet <id>, not both")
    if file is None and sheet is None and schedule is None:
        raise typer.BadParameter("give a file, --sheet <id> or --schedule <plan>")
    cols = dict(c.split("=", 1) if "=" in c else (c, "") for c in col or [])
    label = str(file) if file else f"sheet {sheet}" if sheet else str(schedule)
    try:
        acts = read_schedule(schedule) if schedule else None
        if file is None and sheet is None:
            seed = merge_schedule({}, acts)
        else:
            seed = import_table(file, cols, date_format) if file else import_sheet(_sheet_rows(sheet, range_), cols, date_format)
            if acts is not None:
                seed = merge_schedule(seed, acts)
            elif "needed_for" in seed.get("_columns", {}):  # a plain log names activities, but there is no schedule
                seed["submittal"] = [{**s, "needed_for": ""} for s in seed["submittal"]]
                seed["_ignored"] = ", ".join(filter(None, [seed.get("_ignored"), f"{seed['_columns']['needed_for']} (no --schedule)"]))
                del seed["_columns"]["needed_for"]
    except (ImportErrors, OSError, ValueError) as e:
        typer.echo(f"{label}: cannot import: {e}", err=True)
        raise typer.Exit(2) from None
    if out is None and file is None and sheet is None:
        typer.echo(json.dumps(seed, indent=2))
        return
    if out is None:
        raise typer.BadParameter("--out is required")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(seed, indent=2), encoding="utf-8")
    for field, heading in seed.get("_columns", {}).items():
        typer.echo(f"  {field} <- {heading}")
    if seed.get("_ignored"):
        typer.echo(f"  not used: {seed['_ignored']}")
    typer.echo(f"wrote {out}: " + ", ".join(f"{len(v)} {k}" for k, v in seed.items() if isinstance(v, list)))


@app.command("sheet-sync")
def sheet_sync_cmd(
    sheet: Annotated[str, typer.Option(help="The Google Sheets id of your submittal log.")],
    workdir: Annotated[Path, typer.Option(help="The run directory (holds ledger.db and world.db).")],
    range_: Annotated[str, typer.Option("--range", help="The cells to read, headings in the first row.")] = "A1:Z",
    col: Annotated[list[str] | None, typer.Option(help="If the id column is not obvious: id=Heading.")] = None,
    apply: Annotated[bool, typer.Option("--apply", help="Write the cells. Without it, only print them.")] = False,
) -> None:
    """Write Keystone's recorded promised dates and statuses into two columns of your sheet."""
    from keystone_agent.connectors.base import ConnectorAuthError
    from keystone_agent.harness.faults import ToolUnavailable
    from keystone_agent.importer import ImportErrors
    from keystone_agent.sheet_sync import plan_sync, recorded_facts
    from keystone_agent.story import RunMissing

    given = dict(c.split("=", 1) for c in col or [] if "=" in c).get("id")
    try:
        facts = recorded_facts(workdir)
        rows = _sheet_rows(sheet, range_)
        changes, notes = plan_sync(rows, range_, facts, given)
        if apply and changes:
            _sheets().update_cells(sheet, [(c.cell, c.value) for c in changes])
    except (RunMissing, ImportErrors) as e:
        typer.echo(f"sheet-sync: {e}", err=True)
        raise typer.Exit(2) from None
    except ConnectorAuthError as e:
        typer.echo(_refused(sheet, e), err=True)
        raise typer.Exit(2) from None
    except ToolUnavailable as e:
        typer.echo(f"sheet {sheet}: write failed ({e})", err=True)
        raise typer.Exit(2) from None
    for n in notes:
        typer.echo(f"  note: {n}")
    for c in changes:
        typer.echo(f"  {c.cell} <- {c.value}   ({c.why})")
    verb = "wrote" if apply else "would write (dry run, add --apply)"
    typer.echo(f"{verb} {len(changes)} cell(s)" if changes else "nothing to change: the sheet is up to date")


@app.command("gen-world")
def gen_world(
    seed: Annotated[int, typer.Option(help="Generator seed; the same seed gives the same world.")],
    out: Annotated[Path, typer.Option(help="Directory for the seed json and scenario yamls.")],
    size: Annotated[str, typer.Option(help="small or medium.")] = "small",
) -> None:
    """Write a generated synthetic world and its late-submittal, PO-ack and procurement scenarios."""
    from keystone_agent.harness.generate import write_world

    try:
        paths = write_world(seed, out, size, REPO_ROOT)
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--size") from e
    for path in paths:
        typer.echo(str(path))


def _seed_list(spec: str) -> list[int]:
    """``1-20``, ``5`` or ``1,4,9`` (ranges may mix with commas)."""
    out: list[int] = []
    for part in spec.split(","):
        lo, _, hi = part.strip().partition("-")
        out += range(int(lo), int(hi or lo) + 1)
    return out


@app.command("eval-generated")
def eval_generated(
    seeds: Annotated[str, typer.Option(help="Seeds: 1-20, 5 or 1,4,9.")] = "1-20",
    size: Annotated[str, typer.Option(help="small or medium.")] = "small",
    mode: ModeOpt = "live",
    config: ConfigOpt = None,
    profile: ProfileOpt = None,
    fake: Annotated[
        bool, typer.Option(help="TEST-ONLY scripted policy instead of a model (no network, no key).")
    ] = False,
) -> None:
    """Run every generated scenario of the given seeds and print the pass rate per family."""
    import tempfile

    from keystone_agent.harness.generate import write_world
    from keystone_agent.llm.gateway import FakeProvider, Gateway

    try:
        seed_ids = _seed_list(seeds)
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--seeds") from e
    if not seed_ids:
        raise typer.BadParameter("no seeds in that range (low-high, e.g. 1-20)", param_hint="--seeds")
    cfg = None if fake else _load(config, profile, mode)
    rate: dict[str, list[int]] = {}
    problems: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        for seed in seed_ids:
            try:
                paths = write_world(seed, Path(tmp) / f"s{seed}", size)
            except ValueError as e:
                raise typer.BadParameter(str(e), param_hint="--size") from e
            for path in paths:
                scenario = find_scenario(REPO_ROOT, str(path))
                family = scenario.id.rsplit("-", 1)[1]
                passed, total = rate.setdefault(family, [0, 0])
                rate[family][1] = total + 1
                if fake:
                    from keystone_agent.testing.fake_policy import a3_fake_responder

                    planner = extractor = Gateway(FakeProvider(a3_fake_responder), mode="live", cassette=None, pricing={})
                else:
                    planner, extractor = build_gateways(cfg, scenario.id, mode, REPO_ROOT)
                try:
                    result = run_scenario(scenario, workdir=Path(tmp) / f"r-{scenario.id}", planner=planner,
                                          extractor=extractor, repo_root=REPO_ROOT)
                except (ReplayMiss, LLMUnavailable, CassetteCorrupt) as e:
                    problems.append(f"{scenario.id}: no model answer ({type(e).__name__})")
                    continue
                if result.checkpoints.failed or not result.invariants.ok:
                    problems.append(f"{scenario.id}: " + "; ".join(
                        [*result.checkpoints.failed, *map(str, result.invariants.violations)]))
                else:
                    rate[family][0] += 1
    for family, (passed, total) in sorted(rate.items()):
        typer.echo(f"{family:<8}{passed}/{total}  ({passed / total:.0%})")
    for line in problems:
        typer.echo(f"  FAIL {line}")
    raise typer.Exit(0 if not problems else 1)


def _job_lines(sim: Simulation) -> list[str]:
    """What a ``keystone job`` run did, for a person: route, plan, reads, sends, questions,
    the claim-checked report and the model calls."""
    events = sim.ledger.events(sim.job_id)
    state = sim.engine.state(sim.job_id)
    route = next((e.payload["routed_by"] for e in events if e.kind is EventKind.specialist_call
                  and e.payload.get("name") == "jobspec_validate"), None)
    general = any(e.kind is EventKind.engine_note and "general" in e.payload for e in events)
    lines = [SHADOW_BANNER] if sim.shadow else []
    lines += [f"job {sim.job_id}: {state.goal}",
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
                     + (f" (approval {i.approval_id})" if i.status == "awaiting_approval" else "")
                     + (" [shadow: drafted, not sent]" if sim.shadow and a.type not in SHADOW_LOCAL_TYPES else ""))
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


def _slack_client() -> httpx.Client:
    return httpx.Client(timeout=webhooks.TIMEOUT)


def _slack_approvals(sim: Simulation, run_dir: Path) -> int:
    """Post waiting approvals to Slack and act on reactions. Never raises: Slack down must not
    stop a daemon tick. Returns the decisions made. Shadow runs never post: nothing leaves."""
    if sim.shadow:
        return 0
    try:
        ccfg = load_connector_config()
        client = _slack_client()
        try:
            slack = build_approvals_slack(ccfg, client) if ccfg else None
            return slack_approvals.run_pass(sim, run_dir, slack, ccfg.slack_approvers) if slack else 0
        finally:
            client.close()
    except Exception as e:  # noqa: BLE001 - logged by type only; messages can carry URLs
        log.warning("slack approvals skipped: %s", type(e).__name__)
        return 0


def _webhook_client() -> httpx.Client:
    return httpx.Client(timeout=webhooks.TIMEOUT)


def _push_webhooks(run_dir: Path) -> None:
    """Send new ledger events to the configured webhook. Never raises: it must not stop a run."""
    try:
        ccfg = load_connector_config()
    except ValueError:  # a bad connectors.toml is reported by the commands that need it
        return
    if ccfg is None or ccfg.webhooks is None:
        return
    client = _webhook_client()
    try:
        webhooks.push(run_dir, ccfg, client)
    finally:
        client.close()


SHADOW_BANNER = "SHADOW: nothing was sent. Every outgoing action is kept as a draft; see `keystone shadow-report`."


def _is_shadow(run_dir: Path) -> bool:
    try:
        return bool(json.loads((run_dir / "run.json").read_text()).get("shadow"))
    except (OSError, ValueError):
        return False


_JOB_FILE = "job.json"  # a `job` run's goal, seeds, start and days (as daemon.json), plus its model config


def _job_next(sim: Simulation, run_dir: Path) -> list[str]:
    """What to do after a job run: the exact commands, and the plain limit of `job` mode."""
    lines = []
    state = sim.engine.state(sim.job_id)
    if state.status == "blocked_on_human":
        ids = sim.awaiting_approvals()
        w = f' --workdir "{run_dir}"'
        lines.append("next: " + (
            f"keystone approvals{w}; then keystone approve {ids[0]}{w} (or add --deny). " if ids else "")
            + f"keystone explain <ref>{w} says why (refs: D-<n>, E-<n>, AP-<n>); keystone refusals{w} lists what was withheld")
    if sim._router is None:
        lines.append("note: vendor replies are not simulated in `job` mode, so waiting items end as "
                     "vendor_silent; `keystone run <scenario>` or `keystone demo` play scripted vendor replies")
    return lines


def _no_model(cfg: Config, e: LLMUnavailable) -> None:
    """Say why a job's model call failed, and what to set."""
    urls = _unreachable_local(cfg, e)
    if urls:  # one clear line instead of the raw ConnectError
        typer.echo(f"no model available: no local Ollama at {urls[0]} and no API key set. "
                   f"{NEEDS_KEY_JOB}", err=True)
    else:
        typer.echo(NEEDS_KEY_JOB, err=True)
        typer.echo(str(e), err=True)


def _job_scenario(goal: str, seed: list[Path] | None, start: str, days: int, auto_approve: bool) -> Scenario:
    seeds = [str(p.resolve()) for p in seed] if seed else list(SAMPLE_SEEDS)
    try:
        return Scenario.model_validate({
            "id": "job", "tier": "G", "seed_file": seeds[0], "seed_overlay": seeds[1:] or None,
            "start": start, "job": goal, "end": f"day+{days}",
            "approvals": {"mode": "auto_after" if auto_approve else "manual", "delay_hours": 2},
        })
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e


@app.command()
def job(
    goal: Annotated[str, typer.Argument(help="The job in plain English.")],
    seed: Annotated[
        list[Path] | None,
        typer.Option(help="Seed JSON file(s): the first is the base, the rest overlays "
                     "(default: Project Alpha with its procurement and FAT data)."),
    ] = None,
    start: Annotated[str | None, typer.Option(help="Simulated start time (ISO; default 2027-01-11T09:00:00).")] = None,
    clock: Annotated[
        str, typer.Option(help="sim (default: the --start date) or real (start now, wall-clock date).")
    ] = "sim",
    days: Annotated[int, typer.Option(help="Simulated days to run.")] = 10,
    auto_approve: Annotated[
        bool, typer.Option(help="Simulation only: approve every action 2 h after it is asked.")
    ] = False,
    shadow: Annotated[
        bool, typer.Option(help="Pilot safely: nothing is ever sent. Every email, post, invite or PO "
                           "is recorded as a draft (see `keystone shadow-report`); approvals are automatic.")
    ] = False,
    mode: Annotated[str, typer.Option(help="live or record.")] = "live",
    workdir: Annotated[Path | None, typer.Option(help="Run directory (default runs/job).")] = None,
    config: ConfigOpt = None,
    profile: ProfileOpt = None,
    force: ForceOpt = False,
) -> None:
    """Run any job against a project seed (Project Alpha, or your own JSON) and print what it
    did. Without --auto-approve it stops at the first action that needs a person."""
    if mode not in ("live", "record"):
        raise typer.BadParameter("mode must be live or record")
    if clock not in ("sim", "real"):
        raise typer.BadParameter("clock must be sim or real")
    if clock == "real" and start is not None:
        raise typer.BadParameter("--clock real starts now; drop --start")
    start = utc_now().replace(second=0, microsecond=0).isoformat() if clock == "real" else (
        start or "2027-01-11T09:00:00")
    scenario = _job_scenario(goal, seed, start, days, auto_approve)
    cfg = _load(config, profile, mode)
    run_dir = workdir if workdir is not None else _runs() / "job"
    with _locked(run_dir):
        _archive_previous_run(run_dir, force)
        planner, extractor = build_gateways(cfg, "job", mode, REPO_ROOT)  # type: ignore[arg-type]
        sim = Simulation(scenario, run_dir, planner, extractor, repo_root=REPO_ROOT, shadow=shadow)
        meta = {"goal": goal, "seeds": [str(p.resolve()) for p in seed or []], "start": start, "days": days,
                "profile": cfg.profile, "config": str(config.resolve()) if config else None}
        (run_dir / _DAEMON_FILE).unlink(missing_ok=True)  # an archived daemon's settings are not this job's
        (run_dir / _JOB_FILE).write_text(json.dumps(meta), encoding="utf-8")  # lets approve reopen it
        try:
            sim.start_job()
            sim.step_until(until_quiet=not (auto_approve or shadow))
            for line in _job_lines(sim):
                typer.echo(line)
            for line in _job_next(sim, run_dir):
                typer.echo(line)
        except LLMUnavailable as e:
            _no_model(cfg, e)
            raise typer.Exit(2) from None
        finally:
            sim.close()
            _push_webhooks(run_dir)


_DAEMON_FILE = "daemon.json"  # what a daemon run was asked to do: goal, seeds, start and days


def _daemon_scenario(run_dir: Path) -> Scenario:
    """The run's scenario, rebuilt from ``daemon.json`` so start and end never move on a restart."""
    for name in (_DAEMON_FILE, _JOB_FILE):
        try:
            meta = json.loads((run_dir / name).read_text(encoding="utf-8"))
            break
        except (OSError, ValueError):
            continue
    else:
        raise typer.BadParameter(f"{run_dir} is not a daemon or job run (no readable {_DAEMON_FILE})") from None
    return _job_scenario(meta["goal"], [Path(x) for x in meta["seeds"]] or None, meta["start"],
                         meta["days"], False)


def _resume_daemon_run(run_dir: Path, planner, extractor, recover: bool = True,
                       readonly: bool = False) -> Simulation:
    ccfg = load_connector_config()
    kw = {}
    # a scenario run (`keystone run`) has neither file: its scenario is named in run.json (read-only use)
    if not readonly or any((run_dir / f).exists() for f in (_DAEMON_FILE, _JOB_FILE)):
        kw["scenario"] = _daemon_scenario(run_dir)
    return Simulation.resume(
        run_dir, planner, extractor, repo_root=REPO_ROOT,
        connectors=(ccfg, build_adapters(ccfg)) if ccfg else None, recover=recover, readonly=readonly, **kw)


@app.command()
def daemon(
    goal: Annotated[str | None, typer.Argument(help="The standing job (not needed to resume a run).")] = None,
    seed: Annotated[list[Path] | None, typer.Option(help="Seed JSON file(s), as for `job`.")] = None,
    start: Annotated[str | None, typer.Option(help="Start time (ISO, UTC; default now).")] = None,
    interval: Annotated[float, typer.Option(help="Seconds between ticks.")] = 300,
    days: Annotated[int, typer.Option(help="How long the job may run, in days.")] = 365,
    max_iterations: Annotated[int | None, typer.Option(help="Stop after this many ticks (default: run until stopped).")] = None,
    shadow: Annotated[
        bool, typer.Option(help="Pilot safely: nothing is ever sent. Every email, post, invite or PO "
                           "is recorded as a draft (see `keystone shadow-report`); approvals are automatic.")
    ] = False,
    mode: Annotated[str, typer.Option(help="live or record.")] = "live",
    workdir: Annotated[Path | None, typer.Option(help="Run directory (default runs/daemon).")] = None,
    config: ConfigOpt = None,
    profile: ProfileOpt = None,
    force: ForceOpt = False,
) -> None:
    """Run one job in the background on the wall clock. Each tick takes the run's lock, reopens
    the run from disk, polls the real channels (when connectors.toml exists), wakes whatever is
    due, and lets go, so `keystone approve` can work between ticks. Resumes its run after a
    stop; start and end are kept from the first start. Ctrl-C stops it (SIGTERM too, on POSIX)."""
    import signal
    import threading

    from keystone_agent.daemon import run_loop
    from keystone_agent.logs import setup_logging

    if mode not in ("live", "record"):
        raise typer.BadParameter("mode must be live or record")
    run_dir = workdir if workdir is not None else _runs() / "daemon"
    # a run is resumable once its first start finished (sim_state.json); a failed first start is not
    resuming = (run_dir / "sim_state.json").is_file() and (run_dir / _DAEMON_FILE).is_file()
    if resuming and (goal or seed or start):
        raise typer.BadParameter("this run already exists: drop the goal/--seed/--start, or use a new --workdir")
    if not resuming and not goal:
        raise typer.BadParameter("a goal is needed to start a new daemon run")
    if resuming and shadow and not _is_shadow(run_dir):  # resume reads shadow from run.json only
        raise typer.BadParameter("this run is not a shadow run; start one in a new --workdir")
    cfg = _load(config, profile, mode)
    setup_logging()
    stop = threading.Event()
    planner, extractor = build_gateways(cfg, "job", mode, REPO_ROOT)  # type: ignore[arg-type]
    with _locked(run_dir):  # a second daemon is refused here, at start-up
        if not resuming:
            _archive_previous_run(run_dir, force)  # a leftover or failed run is moved aside, never reused
            (run_dir / _DAEMON_FILE).unlink(missing_ok=True)
            began = start or utc_now().replace(second=0, microsecond=0).isoformat()
            if (dt := datetime.fromisoformat(began)).tzinfo:  # the poller compares naive UTC
                began = dt.astimezone(UTC).replace(tzinfo=None).isoformat()
            meta = {"goal": goal, "seeds": [str(p.resolve()) for p in seed or []], "start": began, "days": days}
            run_dir.mkdir(parents=True, exist_ok=True)
            (run_dir / _DAEMON_FILE).write_text(json.dumps(meta), encoding="utf-8")
            ccfg = load_connector_config()
            sim = Simulation(_daemon_scenario(run_dir), run_dir, planner, extractor, repo_root=REPO_ROOT,
                             connectors=(ccfg, build_adapters(ccfg)) if ccfg else None, shadow=shadow)
            try:
                sim.start_job()
            finally:
                sim.close()

    if _is_shadow(run_dir):
        typer.echo(SHADOW_BANNER)
    first = [True]  # the first tick after this process starts recovers (a crash may have left work half done)

    def tick() -> str:
        with single_writer(run_dir):
            sim = _resume_daemon_run(run_dir, planner, extractor, recover=first[0])
            first[0] = False
            try:
                res = sim.step_until(utc_now())
                _slack_approvals(sim, run_dir)
                return f"{res['stopped']}, {len(sim.awaiting_approvals())} approval(s) waiting"
            finally:
                sim.close()
                _push_webhooks(run_dir)

    old = {sig: signal.signal(sig, lambda *_: stop.set()) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        ticks = run_loop(tick, interval, stop, max_iterations)
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)
    typer.echo(f"daemon stopped after {ticks} tick(s); run in {run_dir}")


def _default_run() -> Path:
    """runs/job if a job run is there, else runs/daemon."""
    return _runs() / ("job" if (_runs() / "job" / "run.json").is_file() else "daemon")


@contextlib.contextmanager
def _why_explainer(run_dir: Path):
    """An Explainer over a finished run (the same one the MCP tools use), under the writer lock.
    No model is called: the gateways are the unused test-only ones."""
    from keystone_agent.runtime.explain import Explainer

    cfg = _fake_config(None, "live")
    planner, extractor = build_gateways(cfg, "job", "live", REPO_ROOT)
    with _locked(run_dir):
        try:
            sim = _resume_daemon_run(run_dir, planner, extractor, readonly=True)
        except (ValueError, typer.BadParameter) as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(2) from None
        try:
            yield sim, Explainer(sim.ledger, sim.world, sim.engine.state, sim.engine.withheld)
        finally:
            sim.close()


WorkdirOpt = Annotated[Path | None, typer.Option(help="Run directory (default runs/job, else runs/daemon).")]


@app.command()
def explain(
    ref: Annotated[str, typer.Argument(help="D-<n>, E-<n>, AP-<n>, M-<n> or an intent key.")],
    workdir: WorkdirOpt = None,
) -> None:
    """Why did Keystone do (or not do) that? Reads the run's ledger and world only."""
    with _why_explainer(workdir or _default_run()) as (_sim, ex):
        try:
            typer.echo(json.dumps(ex.explain(ref, None).model_dump(mode="json"), indent=2))
        except ValueError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(2) from None


@app.command()
def refusals(workdir: WorkdirOpt = None) -> None:
    """Everything Keystone refused, blocked or would not act on, with a ref for `explain`."""
    with _why_explainer(workdir or _default_run()) as (_sim, ex):
        found = ex.refusals(None)
    for r in found:
        typer.echo(f"{r.ref}  {r.reason}  {r.summary}")
    if not found:
        typer.echo("nothing refused")


@app.command()
def approvals(
    workdir: WorkdirOpt = None,
) -> None:
    """List the Tier-2 actions of a job or daemon run that still wait for a person. Reads only."""
    run_dir = workdir if workdir is not None else _default_run()
    try:
        recs = records_for(run_dir)
    except RunMissing as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None
    pending = [r for r in recs if r["record"] == "approval" and r["decision"] == "pending"]
    for r in pending:
        typer.echo(f"{r['approval_id']}  {r['action_type']}  {r['key']}  asked {r['requested_at']}")
    if not pending:
        typer.echo("nothing waiting")


@app.command()
def approve(
    approval_id: Annotated[str, typer.Argument(help="From `keystone approvals`.")],
    workdir: WorkdirOpt = None,
    deny: Annotated[bool, typer.Option("--deny", help="Reject the action instead.")] = False,
    note: Annotated[str, typer.Option(help="Why (recorded with a denial).")] = "denied from the command line",
    wait: Annotated[float, typer.Option(help="Seconds to wait for a running daemon tick to let go.")] = 30,
    mode: ModeOpt = "live",
    config: ConfigOpt = None,
    profile: ProfileOpt = None,
) -> None:
    """Approve (or --deny) one waiting Tier-2 action of a job or daemon run. The ledger records who:
    $KEYSTONE_APPROVER, else the OS user; a different OS user is kept as claimed_by. The action
    is carried out right away. A job run then goes on to its next stop, with the job's own model
    unless --profile or --config is given; a daemon run continues at the daemon's next tick."""
    from keystone_agent.host import clean_approver

    run_dir = workdir if workdir is not None else _default_run()
    server = clean_approver(os.environ.get("KEYSTONE_APPROVER"))
    user = clean_approver(getpass.getuser())
    who = server or user or "unidentified"
    claimed = user if server and user != server else None
    is_job = (run_dir / _JOB_FILE).is_file() and not (run_dir / _DAEMON_FILE).is_file()  # no daemon to continue it
    if is_job and not (profile or config):
        meta = json.loads((run_dir / _JOB_FILE).read_text(encoding="utf-8"))
        profile, config = meta.get("profile"), Path(meta["config"]) if meta.get("config") else None
    cfg = _load(config, profile, mode)
    planner, extractor = build_gateways(cfg, "job", mode, REPO_ROOT)  # type: ignore[arg-type]
    try:
        with single_writer(run_dir, wait=wait):
            sim = _resume_daemon_run(run_dir, planner, extractor, recover=False)  # not a crash: no fake restart
            try:
                if approval_id not in sim.awaiting_approvals():
                    typer.echo(f"approval {approval_id} is not waiting; see `keystone approvals`", err=True)
                    raise typer.Exit(2)
                if deny:
                    sim.reject(approval_id, note, by=who, claimed_by=claimed)
                    typer.echo(f"denied {approval_id} as {who}")
                else:
                    outcome = sim.approve(approval_id, by=who, claimed_by=claimed)
                    typer.echo(f"approved {approval_id} as {who}: {outcome.status if outcome else 'restarted'}")
                if is_job:
                    try:
                        sim.step_until(until_quiet=True)
                    except LLMUnavailable as e:
                        typer.echo("your decision is saved, but the job could not go on", err=True)
                        _no_model(cfg, e)
                        raise typer.Exit(2) from None
                    for line in _job_lines(sim) + _job_next(sim, run_dir):
                        typer.echo(line)
            finally:
                sim.close()
                _push_webhooks(run_dir)
    except LockHeld as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None


@app.command("slack-approvals")
def slack_approvals_cmd(
    workdir: WorkdirOpt = None,
    wait: Annotated[float, typer.Option(help="Seconds to wait for a running daemon tick to let go.")] = 30,
    mode: ModeOpt = "live",
    config: ConfigOpt = None,
    profile: ProfileOpt = None,
) -> None:
    """One pass of Slack reaction approvals for a job or daemon run: post waiting approvals to
    slack_jobs_channel, then act on reactions from slack_approvers (white_check_mark approves,
    x denies). A daemon does this by itself every tick; use this for `keystone job` runs."""
    run_dir = workdir if workdir is not None else _default_run()
    try:
        ccfg = load_connector_config()
    except ValueError as e:
        typer.echo(f"connectors: bad config: {e}", err=True)
        raise typer.Exit(2) from None
    client = _slack_client()
    slack = build_approvals_slack(ccfg, client) if ccfg else None
    if slack is None:
        client.close()
        typer.echo("slack approvals are off: set slack_jobs_channel and slack_approvers in connectors.toml", err=True)
        raise typer.Exit(2)
    is_job = (run_dir / _JOB_FILE).is_file() and not (run_dir / _DAEMON_FILE).is_file()
    if is_job and not (profile or config):
        meta = json.loads((run_dir / _JOB_FILE).read_text(encoding="utf-8"))
        profile, config = meta.get("profile"), Path(meta["config"]) if meta.get("config") else None
    cfg = _load(config, profile, mode)
    planner, extractor = build_gateways(cfg, "job", mode, REPO_ROOT)  # type: ignore[arg-type]
    try:
        with single_writer(run_dir, wait=wait):
            sim = _resume_daemon_run(run_dir, planner, extractor, recover=False)
            try:
                n = slack_approvals.run_pass(sim, run_dir, slack, ccfg.slack_approvers)
                typer.echo(f"slack approvals: {n} decision(s) made, {len(sim.awaiting_approvals())} still waiting")
                if is_job and n:
                    try:
                        sim.step_until(until_quiet=True)
                    except LLMUnavailable as e:
                        typer.echo("your decision is saved, but the job could not go on", err=True)
                        _no_model(cfg, e)
                        raise typer.Exit(2) from None
                    for line in _job_lines(sim) + _job_next(sim, run_dir):
                        typer.echo(line)
            finally:
                sim.close()
                _push_webhooks(run_dir)
    except LockHeld as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None
    except (ConnectorAuthError, ToolUnavailable) as e:
        typer.echo(f"slack: {e}", err=True)
        raise typer.Exit(2) from None
    finally:
        client.close()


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
    run_dir = run_dir if run_dir is not None else _runs() / scenario.id
    try:
        page = render_story(scenario.id, load_run(run_dir))
    except RunMissing as e:
        typer.echo(f"{e}; {HINT.format(scenario=scenario_id, profile=active_profile())}", err=True)
        raise typer.Exit(2) from None
    path = out if out is not None else run_dir / "story.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page, encoding="utf-8")
    typer.echo(f"wrote {path}")
    if open_it:
        webbrowser.open(path.resolve().as_uri())


def _target(target: str) -> Path:
    """A run directory as given, or the run of a scenario id."""
    run_dir = Path(target)
    if run_dir.is_dir():
        return run_dir
    try:
        return _runs() / find_scenario(REPO_ROOT, target).id
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e


@app.command()
def receipt(
    target: Annotated[str, typer.Argument(help="A run directory, or a scenario id (runs/<id>).")],
    out: Annotated[Path | None, typer.Option(help="Also write the receipt as JSON, to keep elsewhere.")] = None,
    check: Annotated[Path | None, typer.Option(
        help="A receipt kept from before: has this run's history changed since?")] = None,
) -> None:
    """Re-check a run from its own records: was every message sent exactly what a person approved,
    once, with real sources? Reads only. Exit 1 if not."""
    try:
        run_dir = _target(target)
        r = make_receipt(run_dir)
    except RunMissing as e:
        typer.echo(f"{e}; {HINT.format(scenario=target, profile=active_profile())}", err=True)
        raise typer.Exit(2) from None
    try:
        same = None if check is None else check_receipt(run_dir, json.loads(check.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError) as e:
        typer.echo(f"{check}: not a receipt ({e})", err=True)
        raise typer.Exit(2) from None
    if r.get("shadow"):
        typer.echo(SHADOW_BANNER)
    for c in r["checks"]:
        typer.echo(f"{'FAIL' if c['problems'] else 'ok  '}  {c['check']}")
        for p in c["problems"]:
            typer.echo(f"        {p}")
    for k, v in r["did"].items():
        typer.echo(f"{humanize(k)}: {', '.join(f'{a} {b}' for a, b in v.items()) if isinstance(v, dict) else v if not isinstance(v, list) else ', '.join(v)}")
    typer.echo(f"seal: {r['seal']['sha256']}")
    if same is not None:
        typer.echo("history unchanged since that receipt" if same else "FAIL  history CHANGED since that receipt")
    if out is not None:
        out.write_text(json.dumps(r, indent=2), encoding="utf-8")
        typer.echo(f"wrote {out}")
    if not r["ok"] or same is False:
        raise typer.Exit(1)


@app.command()
def vendors(
    workdir: Annotated[list[Path] | None, typer.Option(
        help="A run directory; repeat for several (default runs/job, else runs/daemon).")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON (with the ledger refs).")] = False,
) -> None:
    """How reliable is each vendor, from what your runs recorded: chases, replies, median reply
    time, promises kept or slipped, silence and bank-change flags. Counts only, no invented
    score. Reads only."""
    from keystone_agent.vendors import render_text, vendor_scores

    try:
        rep = vendor_scores(workdir or [_default_run()])
    except RunMissing as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None
    typer.echo(json.dumps(rep, indent=2) if as_json else render_text(rep))


@app.command("shadow-report")
def shadow_report_cmd(
    workdir: WorkdirOpt = None,
    out: Annotated[Path | None, typer.Option(help="Write the report here as Markdown.")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON instead of Markdown.")] = False,
) -> None:
    """What a `--shadow` run would have done, per submittal: when it would have first chased,
    how late the item was then, each draft with its evidence, and what it would have escalated.
    Reads only; nothing was ever sent."""
    from keystone_agent.shadow import render_markdown, shadow_report

    run_dir = workdir if workdir is not None else _default_run()
    try:
        rep = shadow_report(run_dir)
    except RunMissing as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None
    text = json.dumps(rep, indent=2) if as_json else render_markdown(rep)
    if out is not None:
        out.write_text(text, encoding="utf-8")
        typer.echo(f"wrote {out}")
    else:
        typer.echo(text)


@app.command()
def export(
    target: Annotated[str, typer.Argument(help="A run directory, or a scenario id (runs/<id>).")],
    out: Annotated[Path, typer.Option(help="Output file.")],
    fmt: Annotated[str, typer.Option("--format", help="jsonl or csv.")] = "jsonl",
) -> None:
    """Dump a finished run's ledger events, approvals (with approver) and sent messages for an
    auditor. Reads only."""
    if fmt not in ("jsonl", "csv"):
        raise typer.BadParameter("format must be jsonl or csv")
    try:
        count = export_run(_target(target), fmt, out)
    except RunMissing as e:
        typer.echo(f"{e}; {HINT.format(scenario=target, profile=active_profile())}", err=True)
        raise typer.Exit(2) from None
    typer.echo(f"wrote {count} records to {out}")


@app.command()
def demo(config: ConfigOpt = None, profile: ProfileOpt = None) -> None:
    """Run the scripted demo: A3-late-submittals replayed from its cassette."""
    # the committed cassette is recorded with the groq profile (unless a config is given);
    # replay needs no key
    code = 0
    try:
        run(
            DEMO_SCENARIO,
            mode="replay",
            crash_at=None,
            workdir=None,
            config=config,
            profile=profile or (None if config else "groq"),
        )
    except typer.Exit as e:
        code = e.exit_code
    run_dir = _runs() / find_scenario(REPO_ROOT, DEMO_SCENARIO).id
    if (run_dir / "run.json").is_file():  # the same plan/actions/report block `job` prints
        cfg = _fake_config(None, "live")
        planner, extractor = build_gateways(cfg, "job", "live", REPO_ROOT)
        try:
            with _locked(run_dir):
                sim = Simulation.resume(run_dir, planner, extractor, repo_root=REPO_ROOT, recover=False)
                try:
                    for line in _job_lines(sim):
                        typer.echo(line)
                finally:
                    sim.close()
            typer.echo(f"timeline: keystone story {DEMO_SCENARIO}  (writes an HTML page)")
        except ValueError:
            pass  # the grade lines above stand on their own
    raise typer.Exit(code)


@app.command()
def resume(
    scenario_id: Annotated[str, typer.Argument(help="Scenario id or file name of the run.")],
    mode: ModeOpt = "live",
    workdir: Annotated[
        Path | None, typer.Option(help="Run directory (default runs/<scenario id>).")
    ] = None,
    config: ConfigOpt = None,
    profile: ProfileOpt = None,
) -> None:
    """Resume a run whose process was killed, finish it and grade it."""
    try:
        scenario = find_scenario(REPO_ROOT, scenario_id)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e
    run_dir = workdir if workdir is not None else _runs() / scenario.id
    with _locked(run_dir):
        if not (run_dir / "run.json").is_file():  # before the key check: nothing to resume
            typer.echo(f"no run to resume in {run_dir}", err=True)
            raise typer.Exit(2)
        cfg = _load(config, profile, mode)
        planner, extractor = build_gateways(cfg, scenario.id, mode, REPO_ROOT)
        connectors = None
        if json.loads((run_dir / "run.json").read_text()).get("live_channels"):
            ccfg = load_connector_config()  # a live run resumes on the same real channels
            if ccfg is not None:
                connectors = (ccfg, build_adapters(ccfg))
        sim = None
        try:  # the restart wake inside resume() calls the model, so it is covered too
            sim = Simulation.resume(
                run_dir, planner, extractor, scenario=scenario, repo_root=REPO_ROOT,
                connectors=connectors,
            )
            sim.step_until()
            result = grade(sim)
        except ValueError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(2) from None
        except ReplayMiss as e:
            typer.echo(f"cassette missing or out of date for {scenario.id}: {e}", err=True)
            raise typer.Exit(2) from None
        except LLMUnavailable as e:
            typer.echo(NEEDS_KEY, err=True)
            typer.echo(str(e), err=True)
            raise typer.Exit(2) from None
        except CassetteCorrupt as e:
            typer.echo(f"the cassette is damaged: {e}", err=True)
            raise typer.Exit(2) from None
        finally:
            if sim is not None:
                sim.close()
        for line in _summary(scenario.id, mode, result):
            typer.echo(line)
        raise typer.Exit(0 if not result.checkpoints.failed and result.invariants.ok else 1)


def build_servers(host: Host, allow_writes: bool = False) -> dict[str, MCPServer]:
    """The two MCP servers over one shared Host, keyed by server name (no transport started)."""
    return {
        "keystone": build_keystone_server(host),
        "alpha-world": build_world_server(lambda: host.world, allow_writes=allow_writes),
    }


def _host(
    config: Path | None, mode: Mode, profile: str | None = None, approver: str | None = None
) -> Host:
    return Host(
        _load(config, profile, mode), _runs() / "serve", mode, repo_root=REPO_ROOT,
        approver=approver,
    )


InsecureOpt = Annotated[
    bool, typer.Option("--insecure-local", help="Serve --http with no bearer token (local only).")
]


def _serve_http(server: MCPServer, port: int, insecure_local: bool) -> None:
    """Serve streamable HTTP on 127.0.0.1, behind the KEYSTONE_HTTP_TOKEN bearer token."""
    import anyio
    import uvicorn

    from keystone_agent.httpauth import BearerAuth

    token = os.environ.get("KEYSTONE_HTTP_TOKEN", "")
    if not token and not insecure_local:
        typer.echo(
            "refusing to serve HTTP without a token: set KEYSTONE_HTTP_TOKEN (clients send "
            "'Authorization: Bearer <token>'), or pass --insecure-local", err=True)
        raise typer.Exit(2)
    asgi = server.streamable_http_app(host="127.0.0.1")
    if token:
        asgi.add_middleware(BearerAuth, token=token)
    uv = uvicorn.Server(uvicorn.Config(
        asgi, host="127.0.0.1", port=port, log_level=server.settings.log_level.lower()))
    anyio.run(uv.serve)


@app.command()
def serve(
    http: Annotated[bool, typer.Option(help="Serve streamable HTTP instead of stdio.")] = False,
    port: Annotated[int, typer.Option(help="Port for --http (bound to 127.0.0.1).")] = 8765,
    mode: ModeOpt = "live",
    config: ConfigOpt = None,
    profile: ProfileOpt = None,
    approver: Annotated[
        str | None, typer.Option(envvar="KEYSTONE_APPROVER", help="Who is recorded as approving.")
    ] = None,
    insecure_local: InsecureOpt = False,
    fake: FakeOpt = False,
) -> None:
    """Serve the "keystone" MCP server (stdio by default). See the module docs for Claude Desktop.
    --http needs KEYSTONE_HTTP_TOKEN (bearer token) unless --insecure-local. --fake needs no key:
    every scenario runs on the TEST-ONLY scripted policy."""
    if fake:
        typer.echo(FAKE_BANNER, err=True)  # stderr: stdout carries the stdio protocol
        host = Host(_fake_config(config, mode), _runs() / "serve", mode, repo_root=REPO_ROOT,
                    approver=approver)
    else:
        host = _host(config, mode, profile, approver)
    server = build_servers(host)["keystone"]
    try:
        with _locked(_runs() / "serve"):
            if http:
                _serve_http(server, port, insecure_local)
            else:
                server.run("stdio")
    finally:
        host.close()


@app.command()
def ui(
    port: Annotated[int, typer.Option(envvar="PORT", help="Port (bound to 127.0.0.1 unless --share).")] = 8770,
    config: ConfigOpt = None,
    profile: ProfileOpt = None,
    approver: Annotated[
        str | None, typer.Option(envvar="KEYSTONE_APPROVER", help="Who is recorded as approving.")
    ] = None,
    fake: FakeOpt = False,
    open_browser: Annotated[bool, typer.Option("--open/--no-open", help="Open the page in a browser.")] = True,
    share: Annotated[
        str | None, typer.Option(envvar="KEYSTONE_UI_SHARE",
                                 help="Serve online at this web address (e.g. keystone.onrender.com); "
                                      "needs KEYSTONE_UI_PASSWORD.")
    ] = None,
) -> None:
    """Open the web app: give Keystone a job, watch it work, approve or reject each action.
    Recorded example jobs need no key; your own jobs need the live model's key."""
    import threading

    import uvicorn

    from keystone_agent.ui import UiApp, build_app

    if fake:
        typer.echo(FAKE_BANNER, err=True)
    # "replay" skips the key check: the page says which key is missing and still plays recordings
    cfg = _fake_config(config, "live") if fake else _load(config, profile or active_profile(), "replay")
    workdir = _runs() / "ui"
    with _locked(workdir):
        web = UiApp(cfg, workdir, REPO_ROOT, approver=approver or getpass.getuser())
        password = os.environ.get("KEYSTONE_UI_PASSWORD", "") if share else ""
        if share and len(password) < 8:
            raise typer.BadParameter("Set KEYSTONE_UI_PASSWORD (8+ characters) to share the page online.")
        url = f"https://{share}" if share else f"http://127.0.0.1:{port}"
        typer.echo(f"Keystone is at {url}  (Ctrl+C stops it; the job is kept and can be carried on)")
        if open_browser and not share:
            threading.Timer(1, webbrowser.open, [url]).start()
        try:
            uvicorn.run(build_app(web, hosts=[share] if share else None, password=password),
                        host="0.0.0.0" if share else "127.0.0.1", port=port, log_level="warning",
                        proxy_headers=bool(share))
        finally:
            web.close()


@app.command("serve-world")
def serve_world(
    scenario: Annotated[str, typer.Option(help="Scenario whose world to serve.")] = "A3",
    world_writes: Annotated[
        bool, typer.Option(help="Also offer the raw, UNGATED mail_send / records_update tools.")
    ] = False,
    http: Annotated[bool, typer.Option(help="Serve streamable HTTP instead of stdio.")] = False,
    port: Annotated[int, typer.Option(help="Port for --http (bound to 127.0.0.1).")] = 8766,
    config: ConfigOpt = None,
    insecure_local: InsecureOpt = False,
) -> None:
    """Serve the "alpha-world" MCP server: the simulated project's read tools.
    --http needs KEYSTONE_HTTP_TOKEN (bearer token) unless --insecure-local."""
    # no model is called here, so skip the live key check (mode "replay" in _load)
    # own workdir: sharing "serve" would archive a live `keystone serve` run
    workdir = _runs() / "serve-world"
    with _locked(workdir):
        host = Host(_load(config, None, "replay"), workdir, "live", repo_root=REPO_ROOT)
        _serve_world(host, scenario, world_writes, http, port, insecure_local)


def _serve_world(
    host: Host, scenario: str, world_writes: bool, http: bool, port: int, insecure_local: bool
) -> None:
    try:
        host.load_scenario(scenario if Path(scenario).is_file() else find_scenario(REPO_ROOT, scenario).id)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e
    server = build_servers(host, allow_writes=world_writes)["alpha-world"]
    try:
        if http:
            _serve_http(server, port, insecure_local)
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
    out_dir: Annotated[Path | None, typer.Option(help="Where the JSON results go (default runs/bench).")] = None,
) -> None:
    """Benchmark candidate models on extraction and decision cases."""
    api_key = None
    provider_kwargs: dict[str, dict] = {}
    if profile is not None or config is not None or os.environ.get(PROFILE_ENV):
        cfg = _load(config, profile)
        planner = cfg.llm.planner
        base_url = base_url or planner.base_url
        if models is None:
            models = ",".join(dict.fromkeys([planner.model, cfg.llm.extractor.model]))
        for p in (planner, cfg.llm.extractor):  # each model keeps its own endpoint, key and settings
            provider_kwargs[p.model] = {
                "base_url": p.base_url,
                "api_key": read_keys(p.api_key_env) if p.api_key_env else None,
                "send_seed": p.send_seed,
                "reasoning_effort": p.reasoning_effort,
            }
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
    rows = bench.bench_models(names, cases, base_url, api_key=api_key, provider_kwargs=provider_kwargs)
    header = (
        f"{'model':<24}{'cases':>6}{'valid_json':>12}{'accuracy':>10}{'p50_ms':>10}{'unavail':>9}"
    )
    typer.echo(header)
    for r in rows:
        typer.echo(
            f"{r.model:<24}{r.cases:>6}{r.valid_json_rate:>12.2f}{r.field_accuracy:>10.2f}"
            f"{r.p50_latency_ms:>10.0f}{r.unavailable:>9}"
        )
    out_dir = out_dir or _runs() / "bench"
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
    seeds: Annotated[list[str] | None, typer.Option(help="World seed files, repo-relative, stacked in order (repeat the option). Default: the Alpha world.")] = None,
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
    results = routing_eval.eval_routing(planner, cases, REPO_ROOT, k, tuple(seeds) if seeds else routing_eval.SEEDS)
    text = routing_eval.render_markdown(results, k, cfg.llm.planner.model)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    typer.echo(text.split("## Goals")[0].strip())
    typer.echo(f"wrote {out}")
    compiled = [r for g in results for r in g.runs if r.route == "compile"]
    if compiled and all(r.verdict == "unavailable" for r in compiled):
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
    if not cases:
        typer.echo("no goals selected (check --only and --goals); nothing run, no report written", err=True)
        raise typer.Exit(1)
    planner, extractor = build_gateways(cfg, "general-eval", mode, REPO_ROOT)  # type: ignore[arg-type]
    rows = []
    for case in cases:
        row = general_eval.run_goal(case, _runs() / "general-eval" / case.id, planner, extractor)
        res = "n/a" if row.passed is None else ("PASS" if row.passed else "FAIL")
        typer.echo(f"{case.id:18} {res:5} {row.route:22} {row.calls:>3} calls {row.wall_s:6.1f} s  {row.detail}")
        rows.append(row)
    text = general_eval.render_markdown(rows, cfg.llm.planner.model)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    typer.echo(f"wrote {out}")
    if all(r.passed is None for r in rows):
        typer.echo("warning: no model answered; is the provider reachable?", err=True)
        raise typer.Exit(1)
    if any(r.passed is not True for r in rows):  # a failed goal (or one the model never reached) is not a pass
        raise typer.Exit(1)


connect_app = typer.Typer(help="Connect Keystone to Google or Slack.", no_args_is_help=True)
connectors_app = typer.Typer(help="Inspect the connector setup.", no_args_is_help=True)
app.add_typer(connect_app, name="connect")
app.add_typer(connectors_app, name="connectors")


@connect_app.command("google")
def connect_google(
    client_secrets: Annotated[Path, typer.Option(help="OAuth client JSON from Google Cloud.")],
) -> None:
    """Run the browser OAuth flow and store the token (owner-only: mode 0600 / user-only ACL)."""
    protected = auth.google_login(client_secrets)
    typer.echo(f"google: connected ({auth.protection_note(protected)})")


@connect_app.command("slack")
def connect_slack() -> None:
    """Read the Slack bot token from a hidden prompt and store it (owner-only)."""
    token = getpass.getpass("Slack bot token: ").strip()
    if not token:
        raise typer.BadParameter("empty token")
    protected = auth.slack_save(token)
    typer.echo(f"slack: token stored ({auth.protection_note(protected)})")
    if os.environ.get("SLACK_BOT_TOKEN"):
        typer.echo("warning: env SLACK_BOT_TOKEN overrides the stored file")


@connect_app.command("webhook")
def connect_webhook() -> None:
    """Read the webhook signing secret from a hidden prompt and store it (owner-only)."""
    secret = getpass.getpass("Webhook signing secret: ").strip()
    if not secret:
        raise typer.BadParameter("empty secret")
    typer.echo(f"webhook: secret stored ({auth.protection_note(auth.webhook_save(secret))})")


webhooks_app = typer.Typer(help="Outgoing webhooks to your other tools.", no_args_is_help=True)
app.add_typer(webhooks_app, name="webhooks")


@webhooks_app.command("test")
def webhooks_test() -> None:
    """Send one signed `ping` event to the configured webhook and print the HTTP status."""
    try:
        ccfg = load_connector_config()
        secret = auth.webhook_secret()
    except (ValueError, auth.ConnectorAuthError) as e:
        typer.echo(f"webhooks: {e}", err=True)
        raise typer.Exit(2) from None
    if ccfg is None or ccfg.webhooks is None:
        typer.echo("webhooks: no [webhooks] table in connectors.toml", err=True)
        raise typer.Exit(2)
    if not secret:
        typer.echo("webhooks: no secret yet: run `keystone connect webhook`", err=True)
        raise typer.Exit(2)
    client = _webhook_client()
    try:
        status = webhooks.send_ping(ccfg.webhooks, client, secret)
    except httpx.HTTPError as e:
        typer.echo(f"webhooks: could not reach the receiver ({type(e).__name__})", err=True)
        raise typer.Exit(1) from None
    finally:
        client.close()
    typer.echo(f"ping sent: receiver answered HTTP {status}")
    raise typer.Exit(0 if 200 <= status < 300 else 1)


@connectors_app.command("status")
def connectors_status() -> None:
    """Show enabled channels, credential state and mapped party ids. Never prints secrets."""
    try:
        cfg = load_connector_config()
    except ValueError as e:
        typer.echo(f"connectors: bad config: {e}", err=True)
        raise typer.Exit(2) from None
    if cfg is None:
        typer.echo("connectors: off (no ~/.config/keystone/connectors.toml)")
        return
    typer.echo(f"connectors: {', '.join(sorted(cfg.enabled)) or 'none enabled'}")
    if cfg.enabled & {"gmail", "calendar"}:
        typer.echo(f"google credential: {auth.google_status()}")
    if "slack" in cfg.enabled:
        typer.echo(f"slack credential: {auth.slack_state()}")
    if cfg.webhooks:
        host = urlsplit(cfg.webhooks.url).hostname  # the path and userinfo can hold a token: host only
        typer.echo(f"webhooks: {host} ({len(cfg.webhooks.events)} events)")
    for pid, m in cfg.parties.items():
        chans = [c for c, v in (("gmail", m.email), ("slack", m.slack_user)) if v]
        typer.echo(f"  {pid}: {', '.join(chans)}")


@app.command()
def setup(skip: Annotated[bool, typer.Option(help="Write nothing (for CI and scripts).")] = False,
          ) -> None:
    """Interactive first-run wizard: API keys (optional), default profile, connectors (optional)."""
    if not skip:
        ks_setup.run_setup()


@app.command()
def doctor() -> None:
    """Check the install (no network): versions, keys as counts only, demo, connectors."""
    ks_setup.run_doctor(connectors_status)

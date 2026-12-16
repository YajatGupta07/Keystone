"""Host: the one object an outside agent (Amber, Claude Desktop, a judge) drives.

The Host holds ALL state behind the MCP servers: the MCP protocol this project speaks
(2026-07-28) is stateless, so no session ever carries any. It loads a scenario into a
fresh run directory, builds the model gateways from ``keystone.toml``, and drives one
``Simulation``, the same stepping loop the scenario runner and the tests use.

Model gateways: a provider kind ``fake`` maps to the scripted A3 responder in
``keystone_agent.testing.fake_policy``. That is TEST-ONLY (it is how the MCP tests run with no
network); it is never shipped as a model choice. In ``record``/``replay`` mode both
gateways share the cassette ``<paths.cassette_dir>/<scenario_id>/calls.jsonl``.

Phase-1 limits: ``kill_and_restart`` rebuilds the Keystone process in-process from the
same database files (a real subprocess kill is Phase 5); ``load_scenario``'s ``seed`` is
recorded but unused (scenarios are fully scripted).

Errors a caller can fix (no scenario loaded, no job, unknown or settled approval id,
unknown scenario) raise ``ValueError`` with a clear message. ``ReplayMiss`` and
``LLMUnavailable`` propagate. The Host is not thread-safe: call it from one thread.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from keystone_agent.config import HOME_ENV, PROFILES, Config, LLMConfig, ProviderConfig, state_path
from keystone_agent.connectors import build_adapters
from keystone_agent.connectors.config import CHANNELS
from keystone_agent.connectors.config import load_config as load_connector_config
from keystone_agent.harness.scenario import Scenario, load_scenario
from keystone_agent.harness.simulation import REPO_ROOT, Simulation
from keystone_agent.importer import import_table
from keystone_agent.llm.cassette import Cassette
from keystone_agent.llm.gateway import Gateway, make_fallback, make_provider
from keystone_agent.receipt import receipt
from keystone_agent.runarchive import archive_run, check_archivable
from keystone_agent.runtime.explain import Explainer, policy_records
from keystone_agent.runtime.gate import INTERNAL_ROLES, TIER_BY_ACTION
from keystone_agent.runtime.lastsafe import last_safe
from keystone_agent.runtime.ledger import EventKind
from keystone_agent.runtime.playbooks import default_playbooks
from keystone_agent.runtime.policy import PolicyRecord, RateLimit, RequireBefore, action_items
from keystone_agent.runtime.state import IntentRecord
from keystone_agent.specialists.extract import has_id
from keystone_agent.vendors import vendor_scores
from keystone_agent.world.service import WorldService
from keystone_agent.world.store import ENTITIES

__all__ = ["SAMPLE_SEEDS", "Host", "build_gateways", "clean_approver", "find_scenario"]

Mode = Literal["live", "record", "replay"]
# Project Alpha with its procurement and factory-test data: the world of a job with no seed of its own
SAMPLE_SEEDS = ("data/alpha/base.json", "data/alpha/procure.json", "data/alpha/fat.json")

PROJECT_RUN = "project"  # the run of a project the caller handed over


def clean_approver(name: str | None) -> str:
    """A ledger-safe approver name: trimmed, one line, at most 80 characters ('' if empty)."""
    return " ".join((name or "").split())[:80]


def find_scenario(repo_root: Path, ident: str) -> Scenario:
    """The scenario under ``<repo_root>/scenarios`` whose id (``A3``) or file name stem
    (``A3-late-submittals``) is ``ident``. Raises ``ValueError`` naming the known ids."""
    if ident.endswith((".yaml", ".yml")) and Path(ident).is_file():  # a generated scenario file
        return load_scenario(Path(ident))
    scenarios = {}
    for path in sorted((Path(repo_root) / "scenarios").glob("*.yaml")):
        scenario = load_scenario(path)
        scenarios[scenario.id] = scenario
        if ident in (scenario.id, path.stem):
            return scenario
    raise ValueError(f"unknown scenario {ident!r}; known: {', '.join(scenarios)}")


def build_gateways(
    config: Config, scenario_id: str, mode: Mode, repo_root: Path
) -> tuple[Gateway, Gateway]:
    """The (planner, extractor) gateways for one scenario run.

    In ``record``/``replay`` mode both share the cassette
    ``<paths.cassette_dir>/<scenario_id>/calls.jsonl``. A provider kind ``fake`` maps to the
    scripted A3 responder (test-only).
    """
    cassette = None
    if mode == "replay" and config.profile_from_env:
        probe = config.cassette_path(scenario_id)
        if not (probe if probe.is_absolute() else Path(repo_root) / probe).is_file():
            # an env-chosen profile (saved by setup) with no recording: replay the default
            # (groq) cassette as if no profile was set; an explicit --profile never does this
            print(f"no {config.profile} recording for {scenario_id}; replaying the default one",
                  file=sys.stderr)
            config = config.model_copy(update={
                "llm": LLMConfig.model_validate(PROFILES["groq"]), "profile": "groq",
                "profile_from_env": False})
    if mode != "live":
        path = config.cassette_path(scenario_id)
        path = path if path.is_absolute() else Path(repo_root) / path
        if os.environ.get(HOME_ENV) and not config.cassette_path(scenario_id).is_absolute():
            # record writes under $KEYSTONE_HOME; replay prefers a recording there
            home = state_path("cassettes", path) / config.cassette_path(scenario_id).relative_to(
                config.paths.cassette_dir)
            if mode == "record" or home.is_file():
                path = home
        cassette = Cassette(path)

    def gateway(cfg: ProviderConfig) -> Gateway:
        responder = None
        if cfg.kind == "fake":  # test-only scripted policy, imported only when asked for
            from keystone_agent.testing import fake_policy

            responder = fake_policy.a3_fake_responder
        provider = make_provider(cfg, responder=responder)
        if mode == "replay" and cfg.fallback is None and config.profile in (None, "groq"):
            # groq and groq+gemini share a cassette: a gemini-answered call recorded under
            # groq+gemini must replay under groq too (replay never calls the network)
            both = next((v for v in PROFILES["groq+gemini"].values() if v["model"] == cfg.model), None)
            if both is not None:
                cfg = cfg.model_copy(update={"fallback": ProviderConfig.model_validate(both["fallback"])})
        return Gateway(provider, mode, cassette, config.pricing, make_fallback(cfg, need_key=mode != "replay"))

    return gateway(config.llm.planner), gateway(config.llm.extractor)


class Host:
    _approver: str | None = None

    def __init__(
        self, config: Config, workdir: Path, mode: Mode, repo_root: Path | None = None,
        specialists=None, connectors=None, approver: str | None = None,
    ) -> None:
        self._approver = approver
        self.connectors = connectors  # (ConnectorConfig, adapters) or None: simulated only
        self.specialists = specialists  # R77a: None = in process; the creator closes an MCP client
        self.config = config
        self.workdir = Path(workdir)
        self.mode: Mode = mode
        self.repo_root = Path(repo_root) if repo_root is not None else REPO_ROOT
        self._sim: Simulation | None = None
        self._scenario_id = ""
        self._seed: int | None = None

    @property
    def fake(self) -> bool:
        """True when either model gateway is the test-only scripted policy."""
        return "fake" in (self.config.llm.planner.kind, self.config.llm.extractor.kind)

    @property
    def approver(self) -> str:
        """Who is recorded as the human on approvals: ``--approver``, else KEYSTONE_APPROVER,
        else "unidentified"."""
        return clean_approver(self._approver) or clean_approver(
            os.environ.get("KEYSTONE_APPROVER")) or "unidentified"

    def _who(self, by: str | None) -> tuple[str, str | None]:
        """(recorded approver, claimed_by). A server-set approver (--approver or
        KEYSTONE_APPROVER) wins; a different client-supplied name is kept apart as claimed_by."""
        asked = clean_approver(by)
        server = clean_approver(self._approver) or clean_approver(os.environ.get("KEYSTONE_APPROVER"))
        if server:
            return server, (asked if asked and asked != server else None)
        return asked or self.approver, None

    # ---- scenarios -----------------------------------------------------------

    def _scenarios(self) -> dict[str, Path]:
        found: dict[str, Path] = {}
        for path in sorted((self.repo_root / "scenarios").glob("*.yaml")):
            found[load_scenario(path).id] = path
        return found

    def list_scenarios(self) -> list[str]:
        return list(self._scenarios())

    def load_scenario(
        self, scenario_id: str, seed: int | None = None, auto_approve: bool = False,
        live_channels: bool = False, force: bool = False, shadow: bool = False,
    ) -> dict:
        """Load ``scenarios/<id>`` into a fresh run directory (any previous run there is moved
        to ``<workdir>/archive/<UTC time>/``; a ValueError if it has unconfirmed outbox intents
        and ``force`` is False). ``auto_approve=False`` (the default) leaves every Tier-2 approval to
        the caller; True approves after the scenario's delay. ``live_channels=True`` wires the
        real Gmail/Calendar/Slack channels from ``connectors.toml`` (mapped parties become real
        people); it is a ValueError when there is no config. ``shadow=True`` is a zero-risk pilot: nothing is
        ever sent, every outgoing action is kept as a draft, approvals are automatic (the run
        stays shadow across restarts)."""
        connectors = None
        if live_channels:
            if self.fake and self.connectors is None:  # no real mail, calendar or Slack from a scripted policy (injected adapters are the caller's)
                raise ValueError("live_channels is refused: a --fake (scripted) policy must not "
                                 "drive real channels")
            cfg = self.connectors[0] if self.connectors else load_connector_config()
            if cfg is None:
                raise ValueError("live_channels needs ~/.config/keystone/connectors.toml")
            # the Simulation owns the run id and builds its router around these adapters
            connectors = (cfg, self.connectors[1] if self.connectors else build_adapters(cfg))
        path = self._scenarios().get(scenario_id)
        if path is None and Path(scenario_id).is_file():  # a scenario YAML given by path
            path = Path(scenario_id)
        if path is None:
            raise ValueError(
                f"unknown scenario {scenario_id!r}; known: {', '.join(self.list_scenarios())}"
            )
        scenario = load_scenario(path)
        run_dir = self.workdir / scenario.id
        check_archivable(run_dir, force)  # refuse before closing: a refusal keeps the session usable
        self.close()
        archive_run(run_dir, force=force)
        planner, extractor = self._gateways(scenario)
        self._sim = Simulation(
            scenario,
            run_dir,
            planner,
            extractor,
            auto_approve=auto_approve,
            repo_root=self.repo_root,
            specialists=self.specialists,
            connectors=connectors,
            shadow=shadow,
        )
        self._scenario_id, self._seed = scenario.id, seed
        return {
            "scenario_id": scenario.id,
            "start": self._sim.start.isoformat(),
            "end": self._sim.end.isoformat(),
            "job_text": scenario.job,
            "auto_approve": self._sim.auto_approve,
            "seed": seed,
            "fake": self.fake,
            "shadow": self._sim.shadow,
        }

    def load_project(
        self, project: str, goal: str, start: str | None = None, days: int = 30,
        columns: dict[str, str] | None = None, date_format: str | None = None, force: bool = False,
    ) -> dict:
        """Load the caller's own project (CSV or JSON text, see ``importer``) instead of a scenario.
        Every Tier-2 action waits for approval and every channel is simulated. The scenario made
        here is kept in the run directory, so a killed server can resume it."""
        if not 1 <= days <= 365:
            raise ValueError("days must be between 1 and 365")
        folder = self.workdir / "projects"
        folder.mkdir(parents=True, exist_ok=True)
        project = project.removeprefix("\ufeff")
        raw = folder / f"{PROJECT_RUN}{'.json' if project.lstrip().startswith('{') else '.csv'}"
        raw.write_text(project, encoding="utf-8", newline="")
        data = import_table(raw, columns, date_format)
        check_archivable(self.workdir / PROJECT_RUN, force)  # before the seed of an unfinished run is replaced
        seed = folder / f"{PROJECT_RUN}.seed.json"
        scenario = Scenario.model_validate({
            "id": PROJECT_RUN, "tier": "G", "job": goal, "end": f"day+{days}", "seed_file": str(seed.resolve()),
            "start": start or f"{datetime.now():%Y-%m-%d}T09:00:00", "approvals": {"mode": "manual"}})
        seed.write_text(json.dumps(data, indent=2), encoding="utf-8")
        path = folder / f"{PROJECT_RUN}.scenario.yaml"  # JSON is YAML
        path.write_text(json.dumps(scenario.model_dump(mode="json")), encoding="utf-8")
        loaded = self.load_scenario(str(path), force=force)
        return loaded | {"columns": data.get("_columns", {}), "ignored": data.get("_ignored", ""),
                         "records": {k: len(v) for k, v in data.items() if isinstance(v, list)}}

    def resume(self, scenario_id: str | None = None, scenario: Scenario | None = None) -> dict:
        """Reopen a run whose process died (``Simulation.resume``): the newest run directory
        under the workdir, or ``<workdir>/<scenario_id>``. Needs ``connectors.toml`` when the
        run used live channels. A ValueError ``no run to resume in <dir>`` when there is none.
        ``scenario``: the run's own, for one that is not a file under ``scenarios/``."""
        if scenario is not None:
            run_dir = self.workdir / scenario.id
        elif scenario_id == PROJECT_RUN:
            run_dir = self.workdir / PROJECT_RUN
        elif scenario_id is not None:  # validated first: never join an arbitrary path
            run_dir = self.workdir / find_scenario(self.repo_root, scenario_id).id
        else:  # the run that stepped last
            runs = sorted(
                self.workdir.glob("*/sim_state.json"), key=lambda p: p.stat().st_mtime
            ) or sorted(self.workdir.glob("*/run.json"), key=lambda p: p.stat().st_mtime)
            run_dir = runs[-1].parent if runs else self.workdir
        try:
            meta = json.loads((run_dir / "run.json").read_text())
        except (OSError, ValueError):
            raise ValueError(f"no run to resume in {run_dir}") from None
        connectors = None
        if meta.get("live_channels"):
            cfg = self.connectors[0] if self.connectors else load_connector_config()
            if cfg is not None:
                connectors = (cfg, self.connectors[1] if self.connectors else build_adapters(cfg))
        if scenario is None and meta["scenario"] == PROJECT_RUN:
            scenario = load_scenario(self.workdir / "projects" / f"{PROJECT_RUN}.scenario.yaml")
        scenario = scenario or find_scenario(self.repo_root, meta["scenario"])
        self.close()
        planner, extractor = self._gateways(scenario)
        self._sim = Simulation.resume(
            run_dir, planner, extractor, scenario=scenario, repo_root=self.repo_root,
            specialists=self.specialists, connectors=connectors,
        )
        self._scenario_id, self._seed = scenario.id, None
        return self.status()

    def _gateways(self, scenario: Scenario) -> tuple[Gateway, Gateway]:
        return build_gateways(self.config, scenario.id, self.mode, self.repo_root)

    @property
    def sim(self) -> Simulation:
        if self._sim is None:
            raise ValueError("no scenario loaded: call sim_load_scenario first")
        return self._sim

    @property
    def world(self) -> WorldService:
        """The current world service (a new object after every restart)."""
        return self.sim.world

    def close(self) -> None:
        if self._sim is not None:
            self._sim.close()
            self._sim = None

    # ---- the job ---------------------------------------------------------------

    def _job(self, job_id: str | None) -> str:
        sim = self.sim
        if not sim.job_id:
            raise ValueError("no job started: call start_job first")
        if job_id is not None and job_id != sim.job_id:
            raise ValueError(f"unknown job {job_id!r}; the current job is {sim.job_id}")
        return sim.job_id

    def start_job(self, goal: str | None = None) -> str:
        """Start the job (the scenario's own goal by default) and run its first wake."""
        return self.sim.start_job(goal)

    def advance(self, hours: float | None = None, until_quiet: bool = False) -> dict:
        """Fast-forward simulated time by ``hours``, and/or until the job needs a human
        (``until_quiet``); with neither, run to the scenario end. Returns ``status()``."""
        sim = self.sim
        if not sim.live:  # a live run may have no job yet: the poll can start one
            self._job(None)
        if hours is not None and hours < 0:
            raise ValueError("hours must be >= 0")
        t = sim.clock.now() + timedelta(hours=hours) if hours is not None else None
        sim.step_until(t, until_quiet=until_quiet)
        return self.status()

    def step(self) -> dict:
        """One instant of events: the clock jumps to the next timer and handles what is due
        then. Does nothing when no timer is left. Returns ``status()``."""
        sim = self.sim
        if not sim.live:
            self._job(None)
        at = sim.clock.next_at()
        if at is not None or sim.live:
            sim.step_until(at)
        return self.status()

    def poll_now(self) -> dict:
        """Poll every enabled real channel once (a ValueError in a run without live channels)."""
        return self.sim.poll_now()

    def connectors_status(self) -> dict:
        """Local view only, no network call: per channel ok / auth_error / unreachable / disabled,
        from the config, credential presence and the latest errors of the live run. Never
        addresses, Slack ids or tokens: mapped parties are listed by id."""
        from keystone_agent.connectors import auth  # lazy: the Google libraries are heavy

        cfg = self.connectors[0] if self.connectors else load_connector_config()
        live = self._sim is not None and self._sim.live
        if cfg is None:
            return {"configured": False, "channels": {}, "mapped_parties": [], "warnings": [],
                    "live_run": live}
        google = auth.google_status() in ("valid", "expired, will refresh")
        slack = auth.slack_state()
        creds = {"gmail": google, "calendar": google, "slack": slack == "present"}
        errors = self._sim.channel_errors() if live else {}
        channels = {
            c: "disabled" if c not in cfg.enabled
            else ("unreadable" if c == "slack" and slack == "unreadable" else "auth_error")
            if not creds[c] else errors.get(c, "ok")
            for c in CHANNELS
        }
        warnings = [  # ids only: a mapped party none of whose channels is on stays simulated
            f"{pid} has no enabled channel and stays simulated"
            for pid, m in cfg.parties.items()
            if not ((m.email and cfg.enabled & {"gmail", "calendar"})
                    or (m.slack_user and "slack" in cfg.enabled))
        ]
        return {"configured": True, "channels": channels, "mapped_parties": list(cfg.parties),
                "warnings": warnings, "live_run": live}

    def status(self) -> dict:
        sim = self.sim
        state = sim.engine.state(sim.job_id) if sim.job_id else None
        return {
            "scenario_id": self._scenario_id,
            "sim_time": sim.clock.now().isoformat(),
            "job_id": sim.job_id or None,
            "job_state": state.status if state else None,
            "pending_timers": sim.pending_timers,
            "awaiting_approvals": sim.awaiting_approvals(),
            "escalations": len(state.escalations) if state else 0,
            "done": bool(state and state.status == "done"),
            "restarts": sim.restarts,
            "stopped": sim.last_stop,
            "unobserved_messages": self._unobserved_messages(),
            "fake": self.fake,
        }

    def _unobserved_messages(self) -> list[str]:
        """Ids of real (connector) inbound messages no job has observed, e.g. one that arrived
        after its job was done. Live runs only. Ids, never content."""
        sim = self.sim
        if not sim.live:
            return []
        seen = {e.payload.get("message_id") for e in sim.ledger.events()
                if e.kind is EventKind.observation}
        return sorted(sim.world.connector_message_ids() - seen)

    def job(self, job_id: str | None = None) -> dict:
        state = self.sim.engine.state(self._job(job_id))
        safe = self._last_safe()
        return {
            "job_id": state.job_id,
            "goal": state.goal,
            "status": "cancelled" if state.cancelled else state.status,
            "plan": [s.model_dump() for s in state.plan.steps] if state.plan else [],
            "waits": [w.model_dump(mode="json") for w in state.waits],
            "awaiting_approvals": self.sim.awaiting_approvals(),
            "escalations": [
                {**e.model_dump(mode="json"), "ref": ref, "answer": state.answers.get(ref),
                 "acts": self.sim.engine.acts_on(state.job_id, ref),
                 "last_safe": [] if state.answers.get(ref) else
                 [x for x in safe if has_id(x["submittal_id"], f"{e.about} {e.question}")]}
                for e, ref in zip(state.escalations, state.escalation_refs, strict=True)
            ],
            "report_ready": state.report is not None,
            "pm_messages": self._pm_messages(),
            "queue": [
                {k: r.get(k) for k in ("id", "goal", "from_party", "channel", "status", "job_id", "reason")}
                for r in self.sim.store.query("job_request")
            ],
        }

    def _pm_messages(self) -> list[dict]:
        """Real messages from internal parties (the PM): shown, quotable, never acted on."""
        sim = self.sim
        ids = sim.world.connector_message_ids()
        out = []
        for m in sim.store.query("message"):
            party = sim.store.get("party", m["from_party"])
            if m["id"] in ids and party and party.get("role") in INTERNAL_ROLES:
                out.append({k: m[k] for k in ("id", "from_party", "channel", "thread_id", "sent_at", "subject", "body")})
        return out

    # ---- approvals -------------------------------------------------------------

    def _last_safe(self) -> list[dict]:
        """R126: the last safe day of each open submittal, the soonest first."""
        sim = self.sim
        return sorted(last_safe(sim.store, sim.engine.day0, sim.clock.now().date()).values(), key=lambda x: x["date"])

    @staticmethod
    def _approval_view(intent: IntentRecord) -> dict:
        action = intent.action
        view = {
            "approval_id": intent.approval_id,
            "key": intent.key,
            "type": action.type,
            "target": dict(action.target),
            "step_id": action.step_id,
            "status": intent.status,
            "rationale": action.rationale,
            "digest": intent.digest,  # R45: what the approval is bound to
        }
        if action.type in ("send_email", "issue_po"):
            view["subject"] = action.args.get("subject")
            view["body"] = action.args.get("body")
            view["about"] = list(action.args.get("about", []))
        if action.type == "issue_po":  # the PO body stays visible; these are the summary fields
            view["party_id"] = action.target.get("party_id")
            view["package"] = action.target.get("package")
            view["total"] = action.args.get("total")
        elif action.type == "schedule_meeting":
            a = action.args
            view.update(title=a.get("title"), start=a.get("start"), end=a.get("end"),
                        attendees=list(a.get("attendees", [])), about=list(a.get("about", [])),
                        agenda=a.get("agenda"))
        elif action.type != "send_email":
            view["args"] = dict(action.args)
        return view

    def approvals(self, job_id: str | None = None) -> list[dict]:
        """The Tier-2 actions awaiting a human decision (a composed plan shows its text), the one
        with the soonest last safe day first; those without one keep their order, at the end.
        A recording keeps its own order: it has no model answer for another one."""
        job = self._job(job_id)
        state = self.sim.engine.state(job)
        plans = {
            e.payload["key"]: e.payload["plan"]
            for e in self.sim.ledger.events(job)
            if e.kind is EventKind.plan_approval_requested
        }
        routed = {  # approval_overdue: the delegate the request was routed to
            aid: n["to"]
            for e in self.sim.ledger.events(job) if e.kind is EventKind.engine_note
            if (n := e.payload.get("approval_overdue")) and "to" in n
            for aid in n["approvals"]
        }
        safe = self._last_safe()
        ids = {x["submittal_id"] for x in safe}
        views = [
            {**self._approval_view(i), "last_safe": [x for x in safe if x["submittal_id"] in action_items(i.action, ids)],
             **({"plan": plans[i.key]} if i.key in plans else {}),
             **({"routed_to": routed[i.approval_id]} if i.approval_id in routed else {})}
            for i in state.intents.values()
            if i.status == "awaiting_approval" and i.approval_id
        ]
        return views if self.mode != "live" else sorted(views, key=lambda v: v["last_safe"][0]["date"] if v["last_safe"] else "9")

    # ---- playbooks and composed plans (R72d) ---------------------------------------------

    def list_playbooks(self) -> list[dict]:
        """Builtin and learned playbooks: id, title, route, status and steps."""
        pbs = self.sim.engine.playbooks() if self._sim is not None else default_playbooks()
        return [
            {"id": p.id, "title": p.title, "route": p.route, "status": p.status,
             "steps": [s.model_dump(exclude_defaults=True) for s in p.steps]}
            for p in pbs.values()
        ]

    def _plan_approval(self, job_id: str | None) -> str:
        job = self._job(job_id)
        for i in self.sim.engine.state(job).intents.values():
            if i.action.type == "approve_plan" and i.status == "awaiting_approval" and i.approval_id:
                return i.approval_id
        raise ValueError(f"job {job} has no composed plan awaiting approval")

    def approve_plan(self, job_id: str | None = None) -> dict:
        """Approve the job's composed plan (the approve_plan approval); its steps then run."""
        return self.approve(self._plan_approval(job_id))

    def reject_plan(self, job_id: str | None, note: str) -> dict:
        """Reject the job's composed plan: no step runs and the job ends with the note."""
        return self.reject(self._plan_approval(job_id), note)

    def _intent(self, approval_id: str) -> IntentRecord:
        state = self.sim.engine.state(self._job(None))
        for intent in state.intents.values():
            if intent.approval_id == approval_id:
                return intent
        raise ValueError(f"unknown approval id {approval_id!r}")

    def approve(self, approval_id: str, digest: str | None = None, by: str | None = None) -> dict:
        """``by``: who approved, as written in the ledger (default: ``self.approver``; the live
        UI passes ``presenter``).
        ``digest`` (optional, R45): the digest shown by ``approvals``; a mismatch is
        refused and nothing is approved. The outcome is ``stale`` when the world changed
        since the approval was asked (nothing sent; Keystone re-plans)."""
        intent = self._intent(approval_id)
        if intent.status != "awaiting_approval":
            raise ValueError(f"approval {approval_id} is {intent.status}, not awaiting")
        who, claimed = self._who(by)
        outcome = self.sim.approve(approval_id, by=who, digest=digest, claimed_by=claimed)
        return {
            "approval_id": approval_id,
            "status": outcome.status if outcome else "restarted",
            "key": intent.key,
        }

    def reject(self, approval_id: str, note: str, by: str | None = None) -> dict:
        intent = self._intent(approval_id)
        if intent.status not in ("awaiting_approval", "failed"):
            raise ValueError(f"approval {approval_id} is {intent.status}; cannot reject")
        who, claimed = self._who(by)
        msg = self.sim.reject(approval_id, note, by=who, claimed_by=claimed)
        status = "cancel_pending" if msg else "rejected"
        return {"approval_id": approval_id, "status": status, "key": intent.key,
                **({"message": msg} if msg else {})}

    def answer(self, ref: str, text: str, by: str | None = None) -> dict:
        """A person answers the question ``ref`` (see ``job()["escalations"]``). ``acts``: the job
        uses the answer at the next step; else it is only kept on record."""
        self._job(None)
        who, claimed = self._who(by)
        return {"ref": ref, "acts": self.sim.answer(ref, text, by=who, claimed_by=claimed)}

    @property
    def cancelled(self) -> bool:
        return self.sim.engine.state(self._job(None)).cancelled

    def cancel(self, by: str | None = None) -> dict:
        """Stop the job: what waits for approval is rejected, nothing more is planned or sent."""
        job = self._job(None)
        for aid in self.sim.awaiting_approvals():
            self.reject(aid, "the job was cancelled", by=by)
        self.sim.cancel(by=self._who(by)[0])
        return {"job_id": job, "status": "cancelled"}

    def override_scope(self, job_id: str | None, note: str) -> dict:
        """A human lifts the scope refusal of a refused job (R43 review): the job wakes at
        the next step and plans normally; forbidden action types stay blocked by the gate.
        Raises ``ValueError`` for a job that was never refused."""
        job = self._job(job_id)
        self.sim.override_scope(note, by=self.approver)
        return {"job_id": job, "status": "overridden"}

    # ---- the record ------------------------------------------------------------

    def trail(
        self, job_id: str | None = None, from_seq: int | None = None, to_seq: int | None = None
    ) -> list[dict]:
        """The job's ledger events (inclusive seq window)."""
        events = self.sim.ledger.events(self._job(job_id))
        return [
            {
                "seq": e.seq,
                "sim_time": e.sim_time.isoformat(),
                "kind": str(e.kind),
                "payload": e.payload,
            }
            for e in events
            if (from_seq is None or e.seq >= from_seq) and (to_seq is None or e.seq <= to_seq)
        ]

    def report(self, job_id: str | None = None) -> dict | None:
        state = self.sim.engine.state(self._job(job_id))
        return state.report.model_dump(mode="json") if state.report else None

    def receipt(self) -> dict:
        return receipt(self.sim.workdir)

    def vendor_scores(self, runs: list[str] | None = None) -> dict:
        """Per-vendor reliability counts (``vendors.py``) from the loaded run, or from the named
        run folders. A name is a folder under the workdir: nothing outside it is ever read."""
        root = self.workdir.resolve()
        if not runs:
            dirs = [self.sim.workdir]
        else:
            dirs = [(root / r).resolve() for r in runs]
            for d in dirs:
                if root not in d.parents or not (d / "ledger.db").is_file():
                    raise ValueError(f"no run {d.name!r} under the workdir")
        return vendor_scores(dirs)

    # ---- why: explain and refusals (R49) -------------------------------------------

    def _explainer(self) -> Explainer:
        sim = self.sim
        return Explainer(sim.ledger, sim.world, sim.engine.state, sim.engine.withheld)

    def explain(self, ref: str, job_id: str | None = None) -> dict:
        """Answer "why did you do that?" for ``ref``: ``D-<seq>`` (a decision), ``E-<seq>``
        (an escalation), an ``AP-`` approval id, or an intent key (or a unique prefix of at
        least 8 characters). Only ledger and world facts; an unknown ref is a ValueError."""
        self._job(job_id)
        return self._explainer().explain(ref, job_id).model_dump(mode="json")

    def refusals(self, job_id: str | None = None) -> list[dict]:
        """Every refusal or block of the job (or of every job when ``job_id`` is None)."""
        if job_id is not None:
            self._job(job_id)
        found = [r.model_dump(mode="json") for r in self._explainer().refusals(job_id)]
        if job_id is not None:
            return found
        for e in self.sim.store.events():  # senders the poller did not map (hashed, never raw)
            if e.kind == "sim_event" and e.payload.get("type") == "inbound_unmapped":
                found.append({
                    "ref": f"U-{e.seq}", "job_id": None, "seq": e.seq,
                    "sim_time": e.sim_time.isoformat(), "category": "inbound_unmapped",
                    "reason": "inbound_unmapped", "about": e.payload["channel"],
                    "summary": f"{e.payload['channel']} message from an unmapped sender "
                    f"(sha256 {e.payload['sender_sha256'][:12]}) was ignored",
                })
        return found

    # ---- site policies (R44 rules, human-managed, R49) ------------------------------

    def list_policies(self) -> list[dict]:
        """Every stored policy rule (seed, scenario and human; any status), by id."""
        return [p.model_dump(mode="json") for p in policy_records(self.sim.world)]

    def set_policy(self, rule: dict | None = None, text: str | None = None) -> dict:
        """Store a human rule as a DRAFT policy ``POL-H-<nnn>`` (not enforced until
        ``confirm_policy``). ``rule`` is a ``rate_limit`` or ``require_before`` rule; its id
        is assigned here, and its ``text`` defaults to ``text``. A party it names must be on
        file. English-only drafting is Task 12: without ``rule`` this raises ValueError."""
        if rule is None:
            raise ValueError("rule JSON required (drafting a rule from English is not built)")
        sim = self.sim
        existing = {p.id for p in policy_records(sim.world)}
        n = 1
        while f"POL-H-{n:03d}" in existing:
            n += 1
        pid = f"POL-H-{n:03d}"
        data = {**rule, "id": pid}
        if text is not None and not data.get("text"):
            data["text"] = text
        kind = data.get("kind")
        model = {"rate_limit": RateLimit, "require_before": RequireBefore}.get(kind)
        if model is None:
            raise ValueError(f"rule kind must be rate_limit or require_before, not {kind!r}")
        parsed = model.model_validate(data)
        if not parsed.text.strip():
            raise ValueError("rule text is required: the rule's plain-English wording")
        if parsed.action not in TIER_BY_ACTION:
            raise ValueError(
                f"unknown action type {parsed.action!r}; known: {', '.join(sorted(TIER_BY_ACTION))}"
            )
        if parsed.party is not None and sim.store.get("party", parsed.party) is None:
            raise ValueError(f"unknown party {parsed.party!r}: a rule may only name a party on file")
        if isinstance(parsed, RequireBefore):
            self._check_prerequisite(parsed)
        record = PolicyRecord(
            id=pid, status="draft", source="human", text=parsed.text, rule=parsed
        )
        sim.store.append(
            "entity_upsert",
            {"entity": "policy", "id": pid, "data": record.model_dump(mode="json")},
            sim.clock.now(),
            cause="human",
        )
        return record.model_dump(mode="json")

    def _check_prerequisite(self, rule: RequireBefore) -> None:
        """A require_before rule must name a world entity, a field its records carry, and
        (for a literal id) a record that exists, else it could never pass or fail sensibly."""
        pre, store = rule.prerequisite, self.sim.store
        if pre.entity not in ENTITIES or pre.entity == "policy":
            known = ", ".join(sorted(ENTITIES - {"policy"}))
            raise ValueError(f"unknown entity {pre.entity!r}; known: {known}")
        records = store.query(pre.entity)
        if not any(pre.field in r for r in records):
            raise ValueError(f"no {pre.entity} record has a field {pre.field!r}")
        if not pre.id.startswith("$") and store.get(pre.entity, pre.id) is None:
            raise ValueError(f"unknown {pre.entity} {pre.id!r}")
        if pre.id.startswith("$") and pre.id not in ("$about", "$target.id"):
            raise ValueError(f"prerequisite id {pre.id!r}: use an id, $about or $target.id")

    def _draft(self, policy_id: str) -> dict:
        data = self.sim.store.get("policy", policy_id)
        if data is None:
            raise ValueError(f"unknown policy {policy_id!r}")
        if data.get("status") != "draft":
            raise ValueError(f"policy {policy_id} is {data.get('status')}, not a draft")
        return data

    def reject_policy(self, policy_id: str, note: str) -> dict:
        """A human rejects a draft policy: it is kept, with the note, and never enforced."""
        sim = self.sim
        self._draft(policy_id)
        sim.store.append(
            "entity_patch",
            {"entity": "policy", "id": policy_id, "patch": {"status": "rejected", "note": note}},
            sim.clock.now(),
            cause="human",
        )
        return PolicyRecord.model_validate(sim.store.get("policy", policy_id)).model_dump(
            mode="json"
        )

    def confirm_policy(self, policy_id: str) -> dict:
        """A human confirms a draft policy: it becomes active and the gate enforces it on
        every action admitted from now on (intents already admitted are not re-checked)."""
        sim = self.sim
        self._draft(policy_id)
        now = sim.clock.now()
        sim.store.append(
            "entity_patch",
            {
                "entity": "policy",
                "id": policy_id,
                # R49 review: the invariant never judges sends made before this
                "patch": {"status": "active", "activated_at": now.isoformat()},
            },
            now,
            cause="human",
        )
        return PolicyRecord.model_validate(sim.store.get("policy", policy_id)).model_dump(
            mode="json"
        )

    def inject(self, event: dict) -> dict:
        """Drop one judge event into the running world (ruling R46). ``None`` fields are
        dropped first, so an MCP caller can leave every unused field empty. Returns
        ``{kind, at, note, status}``; a bad event raises ``ValueError`` and changes nothing.
        In replay mode a free-text event needs a model call the cassette cannot hold, so
        the next ``advance`` raises ``ReplayMiss``."""
        self._job(None)
        result = self.sim.inject({k: v for k, v in event.items() if v is not None})
        return {**result, "status": self.status()}

    def kill_and_restart(self) -> dict:
        """Kill the Keystone process and restart it from disk (in-process in Phase 1)."""
        self._job(None)
        self.sim.restart()
        return self.status()

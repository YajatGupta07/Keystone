"""``keystone ui``: the web app. A person gives a job, watches it run, and approves or rejects
every external action.

Thin over ``Host`` (all state lives there). Nothing on the page is written by hand: the example
jobs are the files in ``scenarios/``, the models and modes come from the config, and the cards,
plan, approvals, report and tables are read from the running job's ledger and world.

SQLite objects belong to one thread, so every Host call runs on ONE worker thread. An action is
queued there and its request returns at once; the page polls ``/api/state``, which reads the two
database files read-only while the worker is busy, so cards appear while the model is thinking.

Security: 127.0.0.1 only, local Host header, JSON POSTs from the same origin, capped bodies.
Shared online (``keystone ui --share``): only the named web addresses, and a password on every request.
Story cards are escaped by ``story``; everything else is sent as JSON and set as text.

Replay: a recording holds the decisions at ``asked + delay_hours``, so in recorded mode a decision
first moves the simulated clock there. Anything off the recording needs the live model.
"""

from __future__ import annotations

import base64
import hmac
import json
import re
import sqlite3
import tempfile
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from keystone_agent.config import Config, active_profile
from keystone_agent.harness.inject import INJECTABLE_TOOLS
from keystone_agent.harness.scenario import Scenario, load_scenario
from keystone_agent.host import SAMPLE_SEEDS, Host
from keystone_agent.importer import import_table
from keystone_agent.llm.gateway import LLMUnavailable, ReplayMiss, read_keys
from keystone_agent.receipt import receipt
from keystone_agent.runarchive import check_archivable
from keystone_agent.runtime.ledger import EventKind
from keystone_agent.story import RunMissing, build_story, load_run

__all__ = ["UiApp", "UiError", "build_app"]

WEB = Path(__file__).parent / "web"
MAX_BODY = 2 * 1024 * 1024
OWN_JOB = "my-job"  # the run directory and scenario id of a job typed in the page
SAMPLE = "sample"  # the project id of the built-in synthetic project
_SEQ = re.compile(r"class=seq>#(\d+)<")


class UiError(Exception):
    """A problem the person can read and act on. ``code`` lets the page offer the way out."""

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


class UiApp:
    def __init__(self, config: Config, workdir: Path, repo_root: Path, approver: str | None = None) -> None:
        self.config = config
        self.workdir = Path(workdir)
        self.repo_root = Path(repo_root)
        self.host = Host(config, self.workdir, "live", repo_root=self.repo_root, approver=approver)
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="keystone-ui")
        self._job: Future | None = None
        self._doing, self._since = "", 0.0
        self._error: dict | None = None
        self._scenario: Scenario | None = None
        self._run: dict | None = None  # what is loaded: id, goal, mode, project
        self._off_recording = False  # a replay was asked something it has no answer for: it is over
        self._snap: dict | None = None  # the run as the worker last saw it
        self._starting = threading.Lock()  # two clicks at once queue one action, not two
        self._files = threading.Lock()  # Windows cannot archive a run while a reader has it open

    def close(self) -> None:
        self._worker.submit(self.host.close).result()
        self._worker.shutdown()

    # ---- the worker ------------------------------------------------------------------

    @property
    def busy(self) -> bool:
        return self._job is not None and not self._job.done()

    def ask(self, fn):
        """Run a quick read on the worker and return its value; refused while an action runs."""
        if self.busy:
            raise UiError("Keystone is still working. Try again when it stops.", "busy")
        return self._worker.submit(fn).result()

    def act(self, doing: str, fn) -> None:
        """Queue an action and return at once; its error, if any, is shown by ``state``."""

        def job() -> None:
            try:
                fn()
            except Exception as exc:  # noqa: BLE001  # shown to the person, never swallowed
                self._error = self._explain_error(exc)
            try:
                if self._run is not None:
                    self._snap = self._snapshot()
                    self._save_run(finished=self._snap.get("finished", False))
            except Exception as exc:  # noqa: BLE001
                self._error = self._error or self._explain_error(exc)

        with self._starting:
            if self.busy:
                raise UiError("Keystone is still working. Wait for it to stop.", "busy")
            self._error, self._doing, self._since = None, doing, time.monotonic()
            self._job = self._worker.submit(job)

    def _explain_error(self, exc: Exception) -> dict:
        if isinstance(exc, ReplayMiss):
            self._off_recording = True
            return {"code": "not_recorded", "message":
                    "The run left its recording: it needs an answer the model never gave. Press "
                    "'Carry on with the live model', or start the job again."}
        if isinstance(exc, LLMUnavailable):
            wait = f" It asks to wait {exc.retry_after_s:.0f} s." if exc.retry_after_s else ""
            return {"code": "model_unavailable", "message":
                    f"The model could not be reached.{wait} Nothing is lost: press Continue to try again.",
                    "detail": str(exc)[:300]}
        return {"code": getattr(exc, "code", ""), "message": str(exc) or type(exc).__name__}

    # ---- what can be started ------------------------------------------------------------

    def setup(self) -> dict:
        """Models, modes, example jobs and projects, all read from the config and the folders."""
        roles = {"planner": self.config.llm.planner, "extractor": self.config.llm.extractor}
        missing = sorted({p.api_key_env for p in roles.values()
                          if p.kind == "openai_compat" and p.api_key_env and not read_keys(p.api_key_env)})
        return {
            "fake": self.host.fake,
            "profile": self.config.profile or active_profile(),
            "models": {role: p.model for role, p in roles.items()},
            "sends_to": sorted({urlsplit(p.base_url).hostname or "" for p in roles.values()
                                if p.kind != "fake"}),
            "live_ready": not missing,
            "missing_keys": missing,
            "approver": self.host.approver,
            "examples": [
                {"id": sc.id, "goal": " ".join(sc.job.split()), "start": sc.start.date().isoformat(),
                 "recorded": self._recorded(sc.id)}
                for sc in map(load_scenario, self.host._scenarios().values())
            ],
            "projects": self.projects(),
            "tools": sorted(INJECTABLE_TOOLS),
            "resumable": self._resumable(),
        }

    def _recorded(self, scenario_id: str) -> bool:
        return not self.host.fake and (self.repo_root / self.config.cassette_path(scenario_id)).is_file()

    def projects(self) -> list[dict]:
        out = [{"id": SAMPLE, "name": "Project Alpha (sample data)",
                "counts": _counts([self.repo_root / s for s in SAMPLE_SEEDS])}]
        for p in sorted((self.workdir / "projects").glob("*.json")):
            out.append({"id": p.stem, "name": p.stem, "counts": _counts([p])})
        return out

    def add_project(self, body: dict) -> dict:
        """Check an uploaded .csv or .json project table and keep it as a seed file."""
        name, text = Path(str(body.get("filename", ""))).name, body.get("text")
        stem = re.sub(r"[^A-Za-z0-9_-]+", "-", Path(name).stem).strip("-")[:60]
        if not stem or not isinstance(text, str) or not text.strip():
            raise UiError("Choose a .csv or .json file that has rows in it.")
        if stem.lower() == SAMPLE:
            raise UiError("That name is taken by the sample project. Rename the file.")
        if "\ufffd" in text:  # the browser could not read some letters
            raise UiError("Some letters in this file cannot be read. In Excel, save it as 'CSV UTF-8', then add it again.")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / f"upload{Path(name).suffix.lower()}"
            path.write_text(text, encoding="utf-8")
            try:
                seed = import_table(path, date_format=str(body.get("date_format") or "") or None)
            except (ValueError, OSError) as exc:  # ImportErrors lists every bad row
                said = str(exc).replace("give its format, e.g. %m/%d/%Y", "choose how dates look under 'Dates in the file'")
                if "say which one" in said or "Name it, e.g." in said:  # the page has no column picker
                    said = re.sub(r" Name it, e\.g\. \S+=<heading>\.", "", said).replace("; say which one", "")
                    said += "\nRename the heading in your file (for example ID, Vendor, Email, Due), then add it again."
                raise UiError(f"{name} was not added:\n{said}", "bad_file") from exc
        dest = self.workdir / "projects" / f"{stem}.json"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(seed, indent=2), encoding="utf-8")
        return {"id": stem, "projects": self.projects()}

    # ---- starting and reopening ---------------------------------------------------------

    def start(self, body: dict) -> None:
        mode = body.get("mode", "live")
        goal = " ".join(str(body.get("goal") or "").split())
        example = body.get("example")
        if mode not in ("live", "replay"):
            raise UiError("Choose the live model or the recording.")
        if mode == "live" and (missing := self.setup()["missing_keys"]):
            raise UiError(f"The live model needs a key. Set {', '.join(missing)} and start the app again.", "no_key")
        if len(goal) > 2000:
            raise UiError("Keep the job under 2,000 characters.")
        if example:
            paths = self.host._scenarios()
            if example not in paths:
                raise UiError("That example is not in the scenarios folder.")
            if mode == "replay" and not self._recorded(example):
                raise UiError("That example has no recording. Use the live model.")
            path, scenario, project = paths[example], load_scenario(paths[example]), None
            own = " ".join(scenario.job.split())
            if mode == "replay" and goal and goal != own:
                raise UiError("A recording only fits its own wording. Use the live model for a changed job.")
            goal = goal or own
        else:
            if not goal:
                raise UiError("Write what Keystone should do.")
            if mode == "replay":
                raise UiError("Your own job needs the live model: there is no recording of it.")
            path, scenario, project = self._own_scenario(goal, body)
        run_dir = self.workdir / scenario.id
        if not body.get("force"):
            try:
                check_archivable(run_dir)
            except ValueError:
                raise UiError("The last run of this job still has actions nobody decided on. "
                              "Start again anyway? The old run is kept in the archive.", "unfinished") from None

        def go() -> None:
            self._run = self._snap = None
            self._off_recording = False
            self.host.mode = mode
            with self._files:
                self.host.load_scenario(str(path), auto_approve=False, force=True)
            self._run = {"id": scenario.id, "goal": goal, "mode": mode, "project": project}
            self._scenario = scenario
            self._save_run(finished=False)
            self.host.start_job(goal)

        self.act("Reading the job and planning", go)

    def _own_scenario(self, goal: str, body: dict) -> tuple[Path, Scenario, str]:
        project = str(body.get("project") or SAMPLE)
        if project == SAMPLE:
            seeds = [self.repo_root / s for s in SAMPLE_SEEDS]
        elif project in {p["id"] for p in self.projects()}:
            seeds = [self.workdir / "projects" / f"{project}.json"]
        else:
            raise UiError("That project is not here any more. Add its file again.")
        try:
            start = datetime.fromisoformat(str(body.get("start") or "2027-01-11"))
            days = int(body.get("days", 30))
        except (TypeError, ValueError):
            raise UiError("Use a real start date and a whole number of days.") from None
        if start.tzinfo is not None or not 1 <= days <= 365:
            raise UiError("Use a plain start date, and between 1 and 365 days.")
        scenario = Scenario.model_validate({
            "id": OWN_JOB, "tier": "G", "job": goal, "end": f"day+{days}",
            "start": start.replace(hour=start.hour or 9), "approvals": {"mode": "manual"},
            "seed_file": str(seeds[0].resolve()),
            "seed_overlay": [str(s.resolve()) for s in seeds[1:]] or None,
        })
        self.workdir.mkdir(parents=True, exist_ok=True)
        path = self.workdir / f"{OWN_JOB}.scenario.yaml"  # JSON is YAML; Host loads a scenario by path
        path.write_text(json.dumps(scenario.model_dump(mode="json")), encoding="utf-8")
        return path, scenario, project

    def _save_run(self, finished: bool) -> None:
        """What a later start of the app needs to offer this run again (or not, once it is over)."""
        (self.workdir / self._run["id"] / "ui.json").write_text(json.dumps(
            {**self._run, "finished": finished, "scenario": self._scenario.model_dump(mode="json")}), encoding="utf-8")

    def _resumable(self) -> dict | None:
        """The newest unfinished run on disk, so a closed app (or a killed one) can carry on."""
        if self._run is not None:
            return None
        for state in sorted(self.workdir.glob("*/sim_state.json"), key=lambda p: -p.stat().st_mtime):
            try:
                saved = json.loads((state.parent / "ui.json").read_text(encoding="utf-8"))
                if not saved["finished"]:
                    return {k: saved[k] for k in ("id", "goal", "mode")}
            except (OSError, ValueError, KeyError):
                continue
        return None

    def resume(self, _body: dict) -> None:
        found = self._resumable()
        if found is None:
            raise UiError("There is no run to carry on.")
        saved = json.loads((self.workdir / found["id"] / "ui.json").read_text(encoding="utf-8"))
        scenario = Scenario.model_validate(saved.pop("scenario"))
        del saved["finished"]

        def go() -> None:
            self.host.mode = saved["mode"]
            self.host.resume(scenario=scenario)
            self._run, self._scenario = saved, scenario

        self.act("Reading the ledger and picking up the job", go)

    def go_live(self, _body: dict) -> None:
        """A recording ran out (a pulled plug or a new event asks what it never answered): reopen
        the same run from its ledger with the live model, so the job carries on instead of ending."""
        run = self._need_run()
        if run["mode"] != "replay" or not self._off_recording:
            raise UiError("Only a recording that ran out can switch to the live model.")
        if missing := self.setup()["missing_keys"]:
            raise UiError(f"The live model needs a key. Set {', '.join(missing)} and start the app again.", "no_key")

        def go() -> None:
            # a restart in place, as after a pulled plug, but with the live model: the open run
            # stays whole even if the model then cannot be reached (Continue retries)
            self.host.mode = "live"
            sim = self.host.sim
            sim.planner, sim.extractor = self.host._gateways(self._scenario)
            self._run = {**run, "mode": "live"}
            self._off_recording = False
            self.host.kill_and_restart()
            self.host.advance(until_quiet=True)

        self.act("Picking up the job with the live model", go)

    # ---- driving the job ----------------------------------------------------------------

    def _need_run(self) -> dict:
        if self._run is None:
            raise UiError("Start a job first.")
        return self._run

    def advance(self, body: dict) -> None:
        self._need_run()
        if self._off_recording:
            raise UiError("The run left its recording and cannot go on. Start the job again.")
        if self.ask(self.host.approvals):
            raise UiError("Decide what is waiting for you first. The clock does not move until you do.")
        if body.get("one_step"):
            self.act("Going to the next event", self.host.step)
        else:
            self.act("Working until it needs you", lambda: self.host.advance(until_quiet=True))

    def decide(self, body: dict) -> None:
        self._need_run()
        aid, approve = str(body.get("approval_id", "")), body.get("approve") is True
        note = str(body.get("note") or "").strip()[:500]
        view = next((a for a in self.ask(self.host.approvals) if a["approval_id"] == aid), None)
        if view is None:
            raise UiError("That is not waiting any more.")
        if approve and not (isinstance(body.get("digest"), str) and body["digest"]):
            raise UiError("The yes did not say which text it was for. Reload the page and read it again.")
        if not approve and not note:
            raise UiError("Say why you are rejecting it. The reason goes in the record.")

        def go() -> None:
            self._review_time(aid)
            if approve:  # the digest binds the yes to exactly what the page showed
                out = self.host.approve(aid, digest=body["digest"])
                if out["status"] == "stale":
                    raise UiError("Something changed after this was written, so it was not sent. "
                                  "Press Continue: Keystone will look again.", "stale")
            else:
                self.host.reject(aid, note)

        self.act("Sending it, once" if approve else "Recording your no", go)

    def answer(self, body: dict) -> None:
        self._need_run()
        ref, text = str(body.get("ref", "")), str(body.get("answer") or "").strip()
        if not text:
            raise UiError("Write or pick an answer.")
        self.act("Recording your answer", lambda: self.host.answer(ref, text))

    def _review_time(self, approval_id: str) -> None:
        if self.host.mode != "replay":
            return
        sim = self.host.sim
        asked = next(ev.sim_time for ev in sim.ledger.events(sim.job_id)
                     if ev.kind is EventKind.approval_requested and ev.payload.get("approval_id") == approval_id)
        at = asked + timedelta(hours=sim.scenario.approvals.delay_hours)
        if at > sim.clock.now():
            sim.step_until(at)

    def crash(self, _body: dict) -> None:
        self._need_run()
        self.act("Killed. Restarting from the ledger", self.host.kill_and_restart)

    def inject(self, body: dict) -> None:
        if self._need_run()["mode"] == "replay":
            raise UiError("A recording cannot react to something new. Start the job with the live model.")
        event = {k: v for k, v in body.items() if v not in (None, "")}

        def go() -> None:
            self.host.inject(event)
            self.host.step()  # it is due now: the job meets it at once, the clock stays put

        self.act("Delivering it", go)

    def explain(self, ref: str) -> dict:
        self._need_run()
        return self.ask(lambda: self.host.explain(ref))

    # ---- reading the job ------------------------------------------------------------------

    def state(self) -> dict:
        busy = self.busy
        run = self._run
        out = {"busy": busy, "doing": self._doing if busy else "",
               "seconds": round(time.monotonic() - self._since) if busy else 0,
               "error": None if busy else self._error, "run": None}
        if run is not None:
            out["run"] = {**run, **(self._snap or {}), **self._record(run["id"]), "off_recording": self._off_recording}
        return out

    def _record(self, run_id: str) -> dict:
        """Cards and model usage, read from the files: safe while the worker writes."""
        try:
            with self._files:
                data = load_run(self.workdir / run_id)
        except RunMissing:
            return {"cards": [], "usage": None}
        refs = {e["seq"]: {"decision": f"D-{e['seq']}", "escalation": f"E-{e['seq']}",
                           "intent": e["payload"].get("key")}.get(e["kind"]) for e in data["events"]}
        story = build_story(data, include_report=False)
        cards = []
        for day, html in story["steps"]:
            if html:
                m = _SEQ.search(html)
                cards.append({"day": day, "html": html, "ref": refs.get(int(m[1])) if m else None})
        calls = [c for e in data["events"] for c in e["payload"].get("llm") or []]
        costs = [c["cost_usd"] for c in calls if c.get("cost_usd") is not None]
        return {"cards": cards, "counts": story["stats"], "usage": {
            "calls": len(calls), "models": story["models"],
            "seconds": round(sum(c["latency_ms"] for c in calls) / 1000, 1),
            "tokens": sum((c.get("input_tokens") or 0) + (c.get("output_tokens") or 0) for c in calls),
            "cost_usd": round(sum(costs), 4) if costs else None,
        }}

    def _snapshot(self) -> dict:
        """Everything that needs the engine's own reading of the ledger. Worker thread only."""
        host = self.host
        status = host.status()
        sim = host.sim
        base = {"sim_time": status["sim_time"], "start": sim.start.isoformat(), "end": sim.end.isoformat(),
                "restarts": status["restarts"], "stopped": status["stopped"]}
        if not status["job_id"]:
            return base
        job = host.job()
        parties = {p["id"]: p for p in sim.store.query("party")}
        approvals = [
            {**a, "to": parties.get(a["target"].get("party_id") or "")} for a in host.approvals()]
        waiting = {a["step_id"] for a in approvals}
        sent = {i.action.step_id for i in sim.engine.state(sim.job_id).intents.values() if i.status == "confirmed"}
        nxt = sim.clock.next_at()
        finished = sim.finished() or job["status"] in ("done", "failed", "cancelled")

        def step_state(s: dict) -> str:
            if s["id"] in waiting:
                return "waiting"
            item = sim.store.get("item", s["id"].removeprefix("item-")) if s["id"].startswith("item-") else None
            if item is not None:  # "Get X confirmed": asking is not a confirmation
                return ("done" if item["status"] == "confirmed" else
                        "asked" if s["id"] in sent or item["status"] == "escalated" else "todo")
            return "done" if job["status"] == "done" or s["id"] in sent or s["status"] == "done" else "todo"

        plan = [{**s, "state": step_state(s)} for s in job["plan"]]
        return {**base, "status": job["status"], "plan": plan, "waits": job["waits"], "approvals": approvals,
                "questions": sorted(job["escalations"], key=lambda q: q["last_safe"][0]["date"] if q["last_safe"] else "9"),
                "report": host.report(), "refusals": host.refusals(),
                "finished": finished,
                "can_continue": not self._off_recording and not approvals and not finished and nxt is not None and nxt <= sim.end}

    def records(self) -> dict:
        """Every record of the project as it is now, table by table."""
        path = (self.workdir / self._need_run()["id"] / "world.db").resolve()
        with self._files:
            conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
            try:
                rows = conn.execute("SELECT entity, id, data FROM entities ORDER BY entity, id").fetchall()
            finally:
                conn.close()
        out: dict[str, list[dict]] = {}
        for entity, rid, data in rows:
            out.setdefault(entity, []).append({"id": rid, **json.loads(data)})
        return out

    def receipt(self) -> dict:
        with self._files:
            return receipt(self.workdir / self._need_run()["id"])

    def ledger(self) -> list[dict]:
        run_dir = self.workdir / self._need_run()["id"]
        with self._files:
            return load_run(run_dir)["events"]


def _counts(paths: list[Path]) -> dict[str, int]:
    out: dict[str, int] = {}
    for p in paths:
        for kind, rows in json.loads(p.read_text(encoding="utf-8")).items():
            if isinstance(rows, list):
                out[kind] = out.get(kind, 0) + len(rows)
    return out


def build_app(ui: UiApp, hosts: list[str] | None = None, password: str = "") -> Starlette:
    """The ASGI app: the static page plus the JSON API."""

    def reply(fn):
        async def endpoint(request: Request) -> JSONResponse:
            try:
                if request.method == "POST":
                    return JSONResponse(await run_in_threadpool(fn, await _body(request)))
                return JSONResponse(await run_in_threadpool(fn, request))
            except UiError as exc:
                return JSONResponse({"error": {"message": str(exc), "code": exc.code}}, status_code=400)
            except (ValueError, RunMissing) as exc:  # the engine's own "a caller can fix this"
                return JSONResponse({"error": {"message": str(exc), "code": ""}}, status_code=400)
        return endpoint

    def action(fn):
        def run(body: dict) -> dict:
            fn(body)
            return ui.state()
        return reply(run)

    def get(path: str, fn) -> Route:
        return Route(path, reply(fn), methods=["GET"])

    def post(path: str, endpoint) -> Route:
        return Route(path, endpoint, methods=["POST"])

    return Starlette(
        routes=[
            get("/api/setup", lambda _r: ui.setup()),
            get("/api/state", lambda _r: ui.state()),
            get("/api/records", lambda _r: ui.records()),
            get("/api/receipt", lambda _r: ui.receipt()),
            get("/api/ledger", lambda _r: ui.ledger()),
            get("/api/explain", lambda r: ui.explain(r.query_params.get("ref", ""))),
            post("/api/project", reply(ui.add_project)),
            post("/api/start", action(ui.start)),
            post("/api/resume", action(ui.resume)),
            post("/api/go-live", action(ui.go_live)),
            post("/api/advance", action(ui.advance)),
            post("/api/decide", action(ui.decide)),
            post("/api/answer", action(ui.answer)),
            post("/api/crash", action(ui.crash)),
            post("/api/inject", action(ui.inject)),
            Route("/sample.csv", lambda _r: FileResponse(
                ui.repo_root / "examples" / "project.csv", filename="keystone-sample.csv")),
            Mount("/", StaticFiles(directory=WEB, html=True)),
        ],
        middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", *(hosts or [])]),
                    *([Middleware(_Password, password=password)] if password else []),
                    Middleware(_Headers)],
    )


async def _body(request: Request) -> dict:
    """A JSON object from this page only: a form or another site's script cannot send one."""
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise UiError("Send JSON.")
    origin = request.headers.get("origin")
    if origin is not None and urlsplit(origin).netloc != request.headers.get("host"):
        raise UiError("That request came from another site.")
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY:
            raise UiError("That file is too big. The limit is 2 MB.")
    try:
        data = json.loads(raw)
    except ValueError:
        raise UiError("That is not valid JSON.") from None
    if not isinstance(data, dict):
        raise UiError("Send a JSON object.")
    return data


class _Password:
    """Shared online: every request needs the password (the browser asks; any user name)."""

    def __init__(self, app, password: str) -> None:
        self.app, self.password = app, password.encode()

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http" and not self._ok(dict(scope["headers"]).get(b"authorization", b"")):
            await send({"type": "http.response.start", "status": 401, "headers": [
                (b"www-authenticate", b'Basic realm="Keystone"'), (b"content-type", b"text/plain")]})
            await send({"type": "http.response.body", "body": b"Keystone needs the password."})
            return
        await self.app(scope, receive, send)

    def _ok(self, header: bytes) -> bool:
        scheme, _, token = header.partition(b" ")
        try:
            given = base64.b64decode(token, validate=True).partition(b":")[2]
        except ValueError:
            return False
        return scheme.lower() == b"basic" and hmac.compare_digest(given, self.password)


class _Headers:
    """No framing, no outside scripts, no caching of a job's data."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        async def wrapped(message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message["headers"], (b"cache-control", b"no-store"),
                                      (b"x-content-type-options", b"nosniff"),
                                      (b"content-security-policy", b"default-src 'self'; frame-ancestors 'none'")]
            await send(message)
        await self.app(scope, receive, wrapped if scope["type"] == "http" else send)

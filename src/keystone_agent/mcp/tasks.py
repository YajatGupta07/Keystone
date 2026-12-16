"""Keystone jobs as MCP Tasks (extension ``io.modelcontextprotocol/tasks``, SEP-2663).

A client that declares the extension (another agent, for example) gets a task handle from
``start_job`` instead of driving the job itself: it polls ``tasks/get``, each poll moves the job
on by one event, and what needs a person comes back as ``input_required`` with one form per
decision, answered by ``tasks/update``. Every approval keeps its rules: a form is bound to the
digest of the exact action, so an answer can never approve a text that changed since. The task
lives in the run's own ledger, so its id still works after the server was killed and restarted.
Clients without the extension see no change.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from mcp.server.extension import Extension, MethodBinding
from mcp.server.mcpserver.server import require_client_extension
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS, CallToolResult, RequestParams, TextContent
from pydantic import Field

from keystone_agent.host import Host
from keystone_agent.llm.gateway import LLMUnavailable, ReplayMiss

__all__ = ["TASKS_EXTENSION", "JobTasks"]

TASKS_EXTENSION = "io.modelcontextprotocol/tasks"
POLL_MS = 250


class TaskParams(RequestParams):
    task_id: str = Field(alias="taskId")


class UpdateParams(TaskParams):
    input_responses: dict[str, dict[str, Any]] = Field(alias="inputResponses")


def _when(x: dict) -> str:
    """The last safe days of a decision, under its text."""
    return "".join(f"\n\n{s['text']}" for s in x["last_safe"])


class JobTasks(Extension):
    identifier = TASKS_EXTENSION

    def __init__(self, host: Host) -> None:
        self.host = host

    def methods(self) -> list[MethodBinding]:
        return [MethodBinding("tasks/get", TaskParams, self._get),
                MethodBinding("tasks/update", UpdateParams, self._update),
                MethodBinding("tasks/cancel", TaskParams, self._cancel)]

    async def intercept_tool_call(self, params, ctx, call_next):
        result = await call_next(ctx)
        caps = ctx.session.client_capabilities
        if params.name != "start_job" or TASKS_EXTENSION not in ((caps and caps.extensions) or {}):
            return result
        failed = result.get("isError") if isinstance(result, dict) else getattr(result, "is_error", False)
        # the job is already in the ledger here, so a tasks/get for this id resolves
        return result if failed else {"resultType": "task", **self._task(), "status": "working"}

    # ---- the task, read from the run --------------------------------------------------

    def _task_id(self) -> str:
        sim = self.host.sim
        return hashlib.sha256(f"{sim.run_id}:{sim.job_id}".encode()).hexdigest()[:32]

    def _task(self) -> dict:
        sim = self.host.sim
        events = sim.ledger.events(sim.job_id)
        return {"taskId": self._task_id(), "createdAt": events[0].wall_time.isoformat(),
                "lastUpdatedAt": events[-1].wall_time.isoformat(), "ttlMs": None, "pollIntervalMs": POLL_MS,
                "statusMessage": f"Project time {sim.clock.now():%Y-%m-%d %H:%M}"}

    def _find(self, ctx, task_id: str) -> None:
        require_client_extension(ctx, TASKS_EXTENSION)
        try:
            if self.host._sim is None:  # a restarted server: the run on disk still has the job
                self.host.resume()
            if self.host.sim.job_id and self._task_id() == task_id:
                return
        except ValueError:
            pass
        raise MCPError(code=INVALID_PARAMS, message="Failed to retrieve task: Task not found")

    def _requests(self) -> dict[str, dict]:
        """One form per decision a person owes the job, keyed by what exactly is decided."""
        out = {}
        for a in self.host.approvals():
            text = a.get("plan") or "\n\n".join(filter(None, (a.get("subject"), a.get("body")))) or json.dumps(
                {k: a[k] for k in ("title", "start", "end", "attendees", "about", "agenda", "args") if a.get(k)}, default=str)
            text += _when(a)
            to = a["target"].get("party_id")
            out[f"{a['approval_id']}:{a['digest'] or ''}"] = _form(
                f"Approve this {a['type']}{f' to {to}' if to else ''}?\n\n{text}",
                {"decision": {"type": "string", "enum": ["approve", "reject"]},
                 "note": {"type": "string", "description": "Why; needed to reject"}}, ["decision"])
        job = self.host.job()
        if job["status"] == "blocked_on_human" and not out:
            for q in job["escalations"]:
                if q["answer"] is None and q["acts"]:
                    out[q["ref"]] = _form(q["question"] + _when(q), {"answer": {"type": "string"}}, ["answer"])
        return out

    def _state(self) -> dict:
        host = self.host
        task, job = self._task(), host.job()
        if host.cancelled:
            return {**task, "status": "cancelled"}
        if asks := self._requests():
            return {**task, "status": "input_required", "inputRequests": asks}
        nxt = host.sim.clock.next_at()
        waits_for_mail = host.sim.live and job["status"] != "blocked_on_human"  # real replies need no timer
        if job["status"] != "done" and (waits_for_mail or (nxt is not None and nxt <= host.sim.end)):
            return {**task, "status": "working"}
        report = {"job_id": job["job_id"], "status": job["status"], "report": host.report(),
                  "questions": job["escalations"]}
        stuck = job["status"] != "done"  # it needs a person, or the project ended first
        return {**task, "status": "completed", "result": CallToolResult(
            content=[TextContent(type="text", text=json.dumps(report, default=str))],
            is_error=stuck).model_dump(mode="json", by_alias=True, exclude_none=True)}

    # ---- the three methods -------------------------------------------------------------

    async def _get(self, ctx, params: TaskParams) -> dict:
        self._find(ctx, params.task_id)
        state = self._state()
        if state["status"] == "working":
            try:
                self.host.step()
            except ReplayMiss as exc:
                return {**self._task(), "status": "failed",
                        "error": {"code": -32603, "message": f"The run left its recording: {exc}"}}
            except LLMUnavailable as exc:  # the job retries by itself at a later event
                return {**self._state(), "statusMessage": f"The model could not be reached: {exc}"}
            state = self._state()
        return state

    async def _update(self, ctx, params: UpdateParams) -> dict:
        self._find(ctx, params.task_id)
        asks = self._requests()
        for key, answer in params.input_responses.items():
            action = answer.get("action")
            content = answer.get("content") or {}
            who = str(content.get("approver") or "") or None
            if key not in asks or action not in ("accept", "decline"):
                continue  # unknown, already answered, or put away without a decision
            try:
                if key.startswith("E-"):
                    if action == "accept" and str(content.get("answer") or "").strip():
                        self.host.answer(key, str(content["answer"]), by=who)
                    continue
                aid, _, digest = key.partition(":")
                if action == "accept" and content.get("decision") == "approve":
                    self.host.approve(aid, digest=digest or None, by=who)
                elif action == "decline" or content.get("decision") == "reject":
                    self.host.reject(aid, str(content.get("note") or "declined")[:500], by=who)
            except ValueError as exc:
                raise MCPError(code=INVALID_PARAMS, message=str(exc)) from exc
        return {}

    async def _cancel(self, ctx, params: TaskParams) -> dict:
        self._find(ctx, params.task_id)
        if self._state()["status"] not in ("completed", "cancelled"):
            self.host.cancel()
        return {}


def _form(message: str, properties: dict, required: list[str]) -> dict:
    properties = {**properties, "approver": {"type": "string", "description": "Who decided; kept in the record"}}
    return {"method": "elicitation/create", "params": {"mode": "form", "message": message, "requestedSchema": {
        "type": "object", "properties": properties, "required": required}}}

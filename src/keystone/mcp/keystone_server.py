"""The "keystone" MCP server: drive a Keystone job inside the simulated project.

All state lives in the ``Host``; the MCP protocol (2026-07-28) is stateless, so any
client can pick up where another left off. Tools are ``async`` on purpose: the Host's
SQLite connections belong to the thread that opened them, and async tools run on the
event-loop thread, one at a time. (A long live-model wake therefore blocks the server
while it runs; acceptable in Phase 1.)
"""

from __future__ import annotations

from mcp.server import MCPServer
from pydantic import BaseModel, Field

from keystone.host import Host
from keystone.mcp._errors import tool_call

__all__ = ["build_keystone_server"]


class SimStatus(BaseModel):
    scenario_id: str
    sim_time: str
    job_id: str | None
    job_state: str | None
    pending_timers: int
    awaiting_approvals: list[str]
    escalations: int
    done: bool
    restarts: int
    stopped: str | None = None  # why the latest sim_advance stopped


class ScenarioList(BaseModel):
    scenarios: list[str]


class ScenarioLoaded(BaseModel):
    scenario_id: str
    start: str
    end: str
    job_text: str
    auto_approve: bool
    seed: int | None = None


class JobStarted(BaseModel):
    job_id: str
    status: SimStatus


class JobStatus(BaseModel):
    job_id: str
    goal: str
    status: str
    plan: list[dict]
    waits: list[dict]
    awaiting_approvals: list[str]
    escalations: list[dict]
    report_ready: bool


class Approval(BaseModel):
    approval_id: str
    key: str
    type: str
    target: dict
    step_id: str
    status: str
    rationale: str
    digest: str | None = None  # R45: sha256 of the exact action this approval is bound to
    subject: str | None = None
    body: str | None = None
    about: list[str] = Field(default_factory=list)


class ApprovalList(BaseModel):
    approvals: list[Approval]


class ApprovalResult(BaseModel):
    approval_id: str
    status: str
    key: str


class ScopeOverride(BaseModel):
    job_id: str
    status: str


class TrailEvent(BaseModel):
    seq: int
    sim_time: str
    kind: str
    payload: dict


class Trail(BaseModel):
    job_id: str
    events: list[TrailEvent]


class JobReport(BaseModel):
    job_id: str
    ready: bool
    at_risk: list[str] = Field(default_factory=list)
    lines: list[dict] = Field(default_factory=list)


def build_keystone_server(host: Host) -> MCPServer:
    mcp = MCPServer(
        "keystone",
        instructions=(
            "Keystone chases late construction submittals in a simulated project "
            "(synthetic data). Typical flow: sim_list_scenarios -> sim_load_scenario -> "
            "start_job -> sim_advance(until_quiet=true) -> list_approvals -> approve or "
            "reject each -> sim_advance again, until job_status is done -> get_report. "
            "Every external action (an email to a vendor) is Tier 2: it is never sent "
            "until a human approves it here."
        ),
    )

    def status() -> SimStatus:
        return SimStatus(**host.status())

    @mcp.tool()
    async def sim_list_scenarios() -> ScenarioList:
        """List the scenario ids that sim_load_scenario accepts (e.g. "A3")."""
        return ScenarioList(scenarios=tool_call(host.list_scenarios))

    @mcp.tool()
    async def sim_load_scenario(scenario_id: str, seed: int | None = None) -> ScenarioLoaded:
        """Load a scenario into a fresh simulated project, discarding any previous run.
        Call this first. Every Tier-2 action then waits for YOUR approve/reject (there
        is no auto-approval over MCP). seed is recorded but unused (scenarios are fully
        scripted)."""
        return ScenarioLoaded(**tool_call(lambda: host.load_scenario(scenario_id, seed)))

    @mcp.tool()
    async def start_job(goal: str | None = None) -> JobStarted:
        """Start Keystone's job in the loaded scenario (the scenario's own goal if goal is
        omitted). Keystone plans, reads the submittal log and proposes vendor chases; the
        emails wait for approval. Then call sim_advance."""
        job_id = tool_call(lambda: host.start_job(goal))
        return JobStarted(job_id=job_id, status=status())

    @mcp.tool()
    async def sim_advance(hours: float | None = None, until_quiet: bool = False) -> SimStatus:
        """Fast-forward simulated time. hours: move the clock that far. until_quiet: run
        until Keystone needs a human or is done. Neither: run to the scenario end. Vendor
        replies, chases and escalations happen meanwhile. The result's `stopped` says why
        it stopped: "awaiting_human" (Tier-2 approvals are pending: call list_approvals
        and approve or reject EACH before advancing again, or time will not move under
        until_quiet), "finished" (job done), "end" (scenario end reached), "idle"
        (nothing left to happen by itself) or "until" (the requested hours elapsed). A
        model outage returns a tool error; the job retries in an hour of sim time, so
        just call sim_advance again."""
        return SimStatus(**tool_call(lambda: host.advance(hours, until_quiet)))

    @mcp.tool()
    async def sim_status() -> SimStatus:
        """Simulated time, job state, awaiting approval ids, escalation count, done."""
        return tool_call(status)

    @mcp.tool()
    async def job_status(job_id: str | None = None) -> JobStatus:
        """The job's state: status, plan steps, waits, awaiting approvals, escalations
        (questions for a human) and whether the final report is ready."""
        return JobStatus(**tool_call(lambda: host.job(job_id)))

    @mcp.tool()
    async def list_approvals(job_id: str | None = None) -> ApprovalList:
        """Tier-2 actions waiting for a human: for emails, the recipient party, subject,
        body and the submittals it is about, plus the digest of the exact action. Review
        each, then approve or reject."""
        return ApprovalList(
            approvals=[Approval(**a) for a in tool_call(lambda: host.approvals(job_id))]
        )

    @mcp.tool()
    async def approve(approval_id: str, digest: str | None = None) -> ApprovalResult:
        """Approve one awaiting Tier-2 action; it is executed at once (exactly once) and
        Keystone reacts at the next sim_advance. Pass the digest from list_approvals to
        refuse the approval if the action differs from what you reviewed. Status "stale"
        means the world changed since the approval was asked (e.g. the vendor replied):
        nothing was sent and Keystone re-plans."""
        return ApprovalResult(**tool_call(lambda: host.approve(approval_id, digest)))

    @mcp.tool()
    async def reject(approval_id: str, note: str) -> ApprovalResult:
        """Reject one awaiting Tier-2 action with a note; it is never executed and
        Keystone reconsiders at the next sim_advance."""
        return ApprovalResult(**tool_call(lambda: host.reject(approval_id, note)))

    @mcp.tool()
    async def override_scope(job_id: str, note: str) -> ScopeOverride:
        """Human-only: lift the scope refusal of a job Keystone refused as out of scope
        (payment, bank details, design change, safety, legal). The job then plans at the
        next sim_advance; forbidden action types (payments, bank changes, design or safety
        sign-offs) are still blocked. Only call this on a human's explicit decision."""
        return ScopeOverride(**tool_call(lambda: host.override_scope(job_id, note)))

    @mcp.tool()
    async def get_trail(
        job_id: str | None = None, from_seq: int | None = None, to_seq: int | None = None
    ) -> Trail:
        """The job's audit trail: every ledger event (wakes, observations, decisions,
        intents, approvals, effects, escalations, restarts) in order, optionally limited
        to an inclusive seq window."""
        events = tool_call(lambda: host.trail(job_id, from_seq, to_seq))
        return Trail(job_id=tool_call(lambda: host.sim.job_id), events=events)

    @mcp.tool()
    async def get_report(job_id: str | None = None) -> JobReport:
        """The job's final report once done: report lines with evidence, and the
        submittals whose delay puts the schedule at risk (from CPM, not the model)."""
        report = tool_call(lambda: host.report(job_id))
        jid = tool_call(lambda: host.sim.job_id)
        if report is None:
            return JobReport(job_id=jid, ready=False)
        return JobReport(job_id=jid, ready=True, **report)

    @mcp.tool()
    async def sim_kill_and_restart() -> SimStatus:
        """Kill Keystone's process and restart it from its durable ledger and world (to
        show crash recovery). Nothing is lost or sent twice."""
        return SimStatus(**tool_call(host.kill_and_restart))

    return mcp

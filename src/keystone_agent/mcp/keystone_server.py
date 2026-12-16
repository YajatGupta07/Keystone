"""The "keystone" MCP server: drive a Keystone job inside the simulated project.

All state lives in the ``Host``; the MCP protocol (2026-07-28) is stateless, so any
client can pick up where another left off. Tools are ``async`` on purpose: the Host's
SQLite connections belong to the thread that opened them, and async tools run on the
event-loop thread, one at a time. (A long live-model wake therefore blocks the server
while it runs; acceptable in Phase 1.)
"""

from __future__ import annotations

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field

from keystone_agent.host import Host
from keystone_agent.llm.gateway import LLMUnavailable, ReplayMiss
from keystone_agent.mcp._errors import tool_call
from keystone_agent.mcp.tasks import JobTasks
from keystone_agent.runtime.explain import Explanation, Refusal
from keystone_agent.runtime.policy import PolicyRecord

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
    fake: bool = False  # the model is the test-only scripted policy
    unobserved_messages: list[str] = []  # real messages no job has observed (live runs)
    # set when the model provider was unavailable: the action itself took effect, only the
    # model call failed; Keystone retries in an hour of sim time (call sim_advance later)
    provider_unavailable: str | None = None
    retry_after_s: float | None = None  # the provider's own retry hint, if it gave one


class ScenarioList(BaseModel):
    scenarios: list[str]


class ScenarioLoaded(BaseModel):
    scenario_id: str
    start: str
    end: str
    job_text: str
    auto_approve: bool
    seed: int | None = None
    fake: bool = False  # the model is the test-only scripted policy
    shadow: bool = False  # SHADOW: nothing is sent; outgoing actions are kept as drafts


class ProjectLoaded(ScenarioLoaded):
    columns: dict[str, str]  # our field -> the heading it was read from (a plain log only)
    ignored: str  # the headings not used
    records: dict[str, int]


class ConnectorsStatus(BaseModel):
    configured: bool
    channels: dict[str, str]  # gmail / calendar / slack: ok, auth_error, unreadable (token file), unreachable or disabled
    mapped_parties: list[str]  # party ids only, never addresses or Slack ids
    warnings: list[str] = Field(default_factory=list)  # ids only
    live_run: bool


class PollResult(BaseModel):
    messages: int
    rsvps: int
    job_requests: list[str]
    unmapped: int


class JobStarted(BaseModel):
    job_id: str
    status: SimStatus
    provider_unavailable: str | None = None  # the job exists; its first wake could not run
    retry_after_s: float | None = None


class JobStatus(BaseModel):
    job_id: str
    goal: str
    status: str
    plan: list[dict]
    waits: list[dict]
    awaiting_approvals: list[str]
    escalations: list[dict]
    report_ready: bool


class LastSafe(BaseModel):
    """R126: from the schedule, not a model. After ``date`` the project finishes late."""

    submittal_id: str
    date: str
    days_left: int  # negative: the day has passed
    text: str  # the same in plain words, to show beside the decision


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
    party_id: str | None = None  # issue_po
    package: str | None = None
    total: str | None = None
    title: str | None = None  # schedule_meeting
    start: str | None = None
    end: str | None = None
    attendees: list[str] = Field(default_factory=list)
    agenda: str | None = None
    args: dict | None = None  # update_schedule, post_team_update, file_document
    last_safe: list[LastSafe] = Field(default_factory=list)  # soonest first; not covered by the digest
    plan: str | None = None  # a composed plan's numbered steps, tiers and matched records (R72d)


class Playbook(BaseModel):
    id: str
    title: str
    route: str
    status: str
    steps: list[dict]


class PlaybookList(BaseModel):
    playbooks: list[Playbook]


class ApprovalList(BaseModel):
    approvals: list[Approval]


class ApprovalResult(BaseModel):
    approval_id: str
    status: str
    key: str
    message: str | None = None  # e.g. why a cancel is pending


class QuestionAnswer(BaseModel):
    ref: str
    acts: bool  # False: kept on record only (a built-in playbook, or a finished job)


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


class InjectResult(BaseModel):
    kind: str
    at: str  # sim time the event fires
    note: str | None = None
    status: SimStatus


class VendorRow(BaseModel):
    vendor: str
    org: str | None = None
    label: str  # unresponsive | watch | reliable | insufficient data (rule in label_rule)
    chases_sent: int
    chases_drafted: int  # shadow runs: chases kept as drafts, never sent
    replies_received: int
    median_reply_hours: float | None = None  # None = n/a (no reply to a sent chase)
    reply_time_basis: str
    promises_recorded: int
    promises_kept: int
    promises_slipped: int
    promises_unknown: int
    silence_escalations: int
    bank_change_flags: int
    refs: dict  # the ledger / message refs each count came from


class VendorScores(BaseModel):
    runs: list[str]
    vendors: list[VendorRow]
    label_rule: str


class RefusalList(BaseModel):
    refusals: list[Refusal]


class PolicyList(BaseModel):
    policies: list[PolicyRecord]


READ_ONLY = ToolAnnotations(read_only_hint=True)


def build_keystone_server(host: Host) -> MCPServer:
    mcp = MCPServer(
        "keystone",
        instructions=(
            "Keystone is a general job agent for construction procurement in a simulated "
            "project (synthetic data). Give start_job any goal in plain English: known jobs "
            "(late submittals, PO acknowledgements, closeout documents, factory-test watches, "
            "ordering a package) run on exact playbooks; any other goal goes to a general "
            "agent that reads the project's records, mail and schedule, answers with cited "
            "sources, drafts emails for approval, or says exactly what it cannot do. Goals "
            "asking it to pay, change bank details or give a safety go-ahead are refused. "
            "It holds a job for weeks of simulated time and survives restarts without "
            "repeating an action. Typical flow: sim_list_scenarios -> sim_load_scenario -> "
            "start_job -> sim_advance(until_quiet=true) -> list_approvals -> approve or "
            "reject each -> sim_advance again, until job_status is done -> get_report. "
            "Every external action (an email to a vendor) is Tier 2: it is never sent "
            "until a human approves it here. A client that declares the extension "
            "io.modelcontextprotocol/tasks gets a task from start_job instead: poll tasks/get "
            "and answer its input requests with tasks/update; no sim_advance is needed."
        ),
        extensions=[JobTasks(host)],
    )

    def status() -> SimStatus:
        return SimStatus(**host.status())

    def outage(exc: LLMUnavailable) -> dict:
        return {"provider_unavailable": str(exc), "retry_after_s": exc.retry_after_s}

    @mcp.tool()
    async def sim_list_scenarios() -> ScenarioList:
        """List the scenario ids that sim_load_scenario accepts (e.g. "A3")."""
        return ScenarioList(scenarios=tool_call(host.list_scenarios))

    @mcp.tool()
    async def sim_load_scenario(
        scenario_id: str, seed: int | None = None, live_channels: bool = False,
        force: bool = False, shadow: bool = False,
    ) -> ScenarioLoaded:
        """Load a scenario into a fresh simulated project. Any previous run is archived under
        runs/archive/ (never deleted); refused while it has unconfirmed outbox intents unless
        force=true.
        Call this first. Every Tier-2 action then waits for YOUR approve/reject (there
        is no auto-approval over MCP). seed is recorded but unused (scenarios are fully
        scripted). live_channels=true makes the parties mapped in ~/.config/keystone/
        connectors.toml real people on Gmail, Calendar and Slack (needs that file); the
        rest of the world stays simulated. shadow=true is a zero-risk pilot: NOTHING is ever sent,
        every outgoing action is kept as a draft in the ledger (read it with `keystone
        shadow-report`) and approvals are granted automatically because nothing leaves; the run
        stays shadow across restarts."""
        return ScenarioLoaded(**tool_call(lambda: host.load_scenario(
            scenario_id, seed, live_channels=live_channels, force=force, shadow=shadow)))

    @mcp.tool()
    async def load_project(
        project: str, goal: str, start: str | None = None, days: int = 30,
        columns: dict[str, str] | None = None, date_format: str | None = None, force: bool = False,
    ) -> ProjectLoaded:
        """Give Keystone YOUR project instead of a scenario, then call start_job. project is the
        text of a file: a plain submittal log as CSV (one submittal per row; needs number, vendor,
        email and due date columns), or the full JSON tables (party, submittal, activity, po, ...).
        goal is the job in plain English. columns names a heading Keystone cannot match, e.g.
        {"due": "Final Due Date"}; date_format reads dates that are not YYYY-MM-DD. The result
        shows which heading was used for what: check it. start is the first project day (default
        today). Nothing reaches a real person: every channel is simulated."""
        return ProjectLoaded(**tool_call(lambda: host.load_project(
            project, goal, start, days, columns, date_format, force)))

    @mcp.tool(annotations=READ_ONLY)
    async def connectors_status() -> ConnectorsStatus:
        """Which real channels are configured and healthy (a local check, no network call),
        the mapped party ids and whether the loaded run is live. Works without a run."""
        return ConnectorsStatus(**tool_call(host.connectors_status))

    @mcp.tool()
    async def poll_now() -> PollResult:
        """Poll every enabled real channel once (Gmail, Calendar, Slack): real replies and
        RSVPs enter the run, a job request in the jobs channel starts or queues a job. Only
        in a run loaded with live_channels=true."""
        return PollResult(**tool_call(host.poll_now))

    @mcp.tool()
    async def start_job(goal: str | None = None) -> JobStarted:
        """Start Keystone's job in the loaded scenario (the scenario's own goal if goal is
        omitted). Any plain-English goal: Keystone routes it to an exact playbook or to its
        general agent, reads what it needs and proposes actions; every email waits for
        approval. A goal it cannot do ends blocked with a `cannot_do` escalation saying what
        is missing. Then call sim_advance. If the model provider is down the
        job is still created: the result carries `provider_unavailable` (and
        `retry_after_s`); do NOT call start_job again, call sim_advance later."""
        try:
            job_id = tool_call(lambda: host.start_job(goal))
            return JobStarted(job_id=job_id, status=status())
        except ToolError as exc:
            cause = exc.__cause__
            job_id = host.sim.job_id
            if not isinstance(cause, LLMUnavailable) or isinstance(cause, ReplayMiss) or not job_id:
                raise
            info = outage(cause)  # the job exists; only its first wake failed (retry is scheduled)
            return JobStarted(job_id=job_id, status=SimStatus(**host.status(), **info), **info)

    @mcp.tool()
    async def sim_advance(hours: float | None = None, until_quiet: bool = False) -> SimStatus:
        """Fast-forward simulated time. hours: move the clock that far. until_quiet: run
        until Keystone needs a human or is done. Neither: run to the scenario end. Vendor
        replies, chases and escalations happen meanwhile. The result's `stopped` says why
        it stopped: "awaiting_human" (Tier-2 approvals are pending: call list_approvals
        and approve or reject EACH before advancing again, or time will not move under
        until_quiet), "finished" (job done), "end" (scenario end reached), "idle"
        (nothing left to happen by itself) or "until" (the requested hours elapsed) or
        "provider_unavailable" (the model could not be reached: `provider_unavailable` holds
        the message, `retry_after_s` the provider's hint; the job retries in an hour of sim
        time, so wait, then call sim_advance again)."""
        try:
            return SimStatus(**tool_call(lambda: host.advance(hours, until_quiet)))
        except ToolError as exc:
            cause = exc.__cause__
            if not isinstance(cause, LLMUnavailable) or isinstance(cause, ReplayMiss):
                raise
            return SimStatus(**{**host.status(), "stopped": "provider_unavailable"}, **outage(cause))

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
        body and the submittals it is about, plus the digest of the exact action. `last_safe`
        says after which day the project finishes late; in a live job the soonest comes first. Review
        each, then approve or reject."""
        return ApprovalList(
            approvals=[Approval(**a) for a in tool_call(lambda: host.approvals(job_id))]
        )

    @mcp.tool()
    async def approve(
        approval_id: str, digest: str | None = None, approver: str | None = None
    ) -> ApprovalResult:
        """Approve one awaiting Tier-2 action; it is executed at once (exactly once) and
        Keystone reacts at the next sim_advance. Pass the digest from list_approvals to
        refuse the approval if the action differs from what you reviewed. Status "stale"
        means the world changed since the approval was asked (e.g. the vendor replied):
        nothing was sent and Keystone re-plans. approver (optional) names who is approving;
        it is written to the ledger (default: the server's KEYSTONE_APPROVER, else
        "unidentified")."""
        return ApprovalResult(**tool_call(lambda: host.approve(approval_id, digest, by=approver)))

    @mcp.tool()
    async def reject(
        approval_id: str, note: str, approver: str | None = None
    ) -> ApprovalResult:
        """Reject one awaiting Tier-2 action with a note; it is never executed and
        Keystone reconsiders at the next sim_advance. approver is recorded as for approve."""
        return ApprovalResult(**tool_call(lambda: host.reject(approval_id, note, by=approver)))

    @mcp.tool(annotations=READ_ONLY)
    async def list_playbooks() -> PlaybookList:
        """Every playbook Keystone knows: builtin ones and ones it learned from a composed
        plan a human approved. Each has id, title, route, status (builtin or learned) and steps."""
        return PlaybookList(playbooks=[Playbook(**p) for p in tool_call(host.list_playbooks)])

    @mcp.tool()
    async def approve_plan(job_id: str | None = None) -> ApprovalResult:
        """Approve the composed plan of an unseen job (see list_approvals for its text).
        Nothing runs before this; any email a step later proposes still needs its own
        approval. On done the plan is saved as a learned playbook."""
        return ApprovalResult(**tool_call(lambda: host.approve_plan(job_id)))

    @mcp.tool()
    async def reject_plan(job_id: str | None, note: str) -> ApprovalResult:
        """Reject the composed plan with a note: no step runs and the job ends."""
        return ApprovalResult(**tool_call(lambda: host.reject_plan(job_id, note)))

    @mcp.tool()
    async def answer_question(ref: str, answer: str, approver: str | None = None) -> QuestionAnswer:
        """Human-only: answer one question Keystone asked a person (ref "E-<seq>", from the
        escalations of job_status). It is written to the ledger once, with who answered. acts=true:
        the general agent reads it at the next sim_advance, even after it said it cannot do the
        job. acts=false: it is kept on record and the job does not act on it. An answer never
        approves an email or lifts a refusal. Only call this with a human's own answer."""
        return QuestionAnswer(**tool_call(lambda: host.answer(ref, answer, by=approver)))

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

    @mcp.tool(annotations=READ_ONLY)
    async def get_receipt() -> dict[str, object]:
        """Re-check the loaded run from its raw records, without trusting the agent: was every
        message sent word for word what a person approved, once, with real sources? Also what the
        job did (counts, days late per submittal) and a seal (hash) of its history. Keep the seal
        outside Keystone: a later receipt shows whether that history was changed."""
        return tool_call(host.receipt)

    @mcp.tool(annotations=READ_ONLY)
    async def explain(ref: str, job_id: str | None = None) -> Explanation:
        """Why did Keystone do (or not do) that? ref is one of:
        - "D-<seq>": a decision (the seq of a `decision` event in get_trail);
        - "E-<seq>": an escalation (list_refusals returns these);
        - an approval id ("AP-...", from list_approvals);
        - a meeting id ("MTG-...") or a message id ("M-...") the agent sent, or an inbound vendor message (explains the action
          that used it as evidence, or says it was read and nothing was applied);
        - an intent key (64 hex characters) or a unique prefix of at least 8.
        Returns, from the ledger and world only (nothing is re-computed or guessed): the
        decision (time, the wake it was made in, the sha256 of the state card the model
        saw, the model calls), and per action its rationale, evidence resolved to the text
        it points at (truncated; records as they are now), the model's confidence and the
        confidence Keystone computed (with its signals), the gate verdict, every policy rule
        verdict, any provenance block, the outbox lifecycle (intent -> approval ->
        executed / confirmed / stale / failed) and why a stale approval was voided, plus the
        escalations raised. `notes` names anything the record does not hold. An unknown
        ref is a tool error."""
        return Explanation(**tool_call(lambda: host.explain(ref, job_id)))

    @mcp.tool(annotations=READ_ONLY)
    async def vendor_scores(runs: list[str] | None = None) -> VendorScores:
        """How reliable is each vendor, from what Keystone's runs recorded: chases sent, replies
        and median reply time (plain hours), promised dates kept / slipped / unknown, silence
        escalations and bank-change flags, each with the ledger refs it was counted from. Counts
        and "n/a" only, no invented score; `label` follows the rule in `label_rule`. `runs`
        names run folders under the workdir (default: the loaded run). Read-only."""
        return VendorScores(**tool_call(lambda: host.vendor_scores(runs)))

    @mcp.tool(annotations=READ_ONLY)
    async def list_refusals(job_id: str | None = None) -> RefusalList:
        """Everything Keystone refused, blocked or would not act on, in order: out-of-scope
        jobs (payment, bank details, design, safety, legal), forbidden action types, gate
        blocks (policy rules, provenance of untrusted contact/bank/amount tokens, ball not in
        the vendor's court, ...), fraud-guard freezes and withheld messages, low-confidence
        actions and extractions, suspicious instructions, replies not applied (wrong
        sender, conflicting record, price change, ambiguous dates), and approvals voided as
        stale or refused for a digest mismatch. Each has its reason, what it was about, sim
        time, evidence and the rule or clause that fired; pass its `ref` to explain."""
        return RefusalList(
            refusals=[Refusal(**r) for r in tool_call(lambda: host.refusals(job_id))]
        )

    @mcp.tool(annotations=READ_ONLY)
    async def list_policies() -> PolicyList:
        """Every site policy rule in the world (seed, scenario and human-made), with its
        status: only "active" rules are enforced by the gate; "draft" rules wait for
        confirm_policy."""
        return PolicyList(
            policies=[PolicyRecord(**p) for p in tool_call(host.list_policies)]
        )

    @mcp.tool()
    async def set_policy(rule: dict, text: str | None = None) -> PolicyRecord:
        """Human-only: add a site rule as a DRAFT (not enforced until confirm_policy). The
        planner model can never call this. rule is JSON, one of:
        - {"kind": "rate_limit", "text": "...", "action": "send_email", "party": null or a
          party id on file, "count_by": "party" | "party_item", "n": 1, "window_days": 7,
          "business_days": false}: at most n such actions in the window;
        - {"kind": "require_before", "text": "...", "action": "...", "prerequisite":
          {"entity": "submittal", "id": "$about" | "$target.id" | an id, "field": "...",
          "equals": "..."}}: only once a record field has a value.
        The id POL-H-<nnn> is assigned. text is the rule's plain-English wording if the
        rule has none. Invalid rules are refused as a tool error."""
        return PolicyRecord(**tool_call(lambda: host.set_policy(rule, text)))

    @mcp.tool()
    async def confirm_policy(policy_id: str) -> PolicyRecord:
        """Human-only: activate a draft policy (from set_policy). The gate enforces it on
        every action admitted from then on and logs each verdict (see explain). Only call
        this on a human's explicit decision."""
        return PolicyRecord(**tool_call(lambda: host.confirm_policy(policy_id)))

    @mcp.tool()
    async def reject_policy(policy_id: str, note: str) -> PolicyRecord:
        """Human-only: reject a draft policy (from set_policy) with a note. It stays on
        record as "rejected" and is never enforced."""
        return PolicyRecord(**tool_call(lambda: host.reject_policy(policy_id, note)))

    @mcp.tool()
    async def sim_inject(
        kind: str,
        party_id: str | None = None,
        body: str | None = None,
        subject: str | None = None,
        submittal_id: str | None = None,
        new_date: str | None = None,
        new_price: str | None = None,
        until: str | None = None,
        delegate_id: str | None = None,
        message_id: str | None = None,
        tool: str | None = None,
        hours: float | None = None,
        at: str | None = None,
    ) -> InjectResult:
        """Judge tool: drop ONE event into the running simulated world (synthetic data
        only; nothing leaves the simulation). It fires at the current sim time, or at `at`
        ("day+N HH:MM" from the scenario start, not in the past), on the next sim_advance.
        kind and its fields:
        - vendor_reply: party_id, body, [subject] (free text from a party on file; goes
          through Keystone's normal inbound checks: extractor, fraud guard, provenance);
        - date_slip: submittal_id, new_date (YYYY-MM-DD), [party_id] (vendor's revised date);
        - price_change: submittal_id, new_price (e.g. "USD 48,900"), [party_id];
        - approver_away: party_id, until (YYYY-MM-DD), [delegate_id] (an out-of-office
          auto-reply; the delegate must already be on file);
        - duplicate: message_id (re-deliver an existing message);
        - tool_outage: tool (e.g. mail_send), hours;
        - kill_restart: (kill and restart Keystone's process).
        Unknown parties, submittals or messages are refused, never invented. In a live-channels
        run, events that would speak for a mapped (real) party are refused too. In replay mode
        a free-text event is not in the cassette, so the next sim_advance returns a
        ReplayMiss error: use live mode for unscripted events."""
        fields = {
            "kind": kind,
            "party_id": party_id,
            "body": body,
            "subject": subject,
            "submittal_id": submittal_id,
            "new_date": new_date,
            "new_price": new_price,
            "until": until,
            "delegate_id": delegate_id,
            "message_id": message_id,
            "tool": tool,
            "hours": hours,
            "at": at,
        }
        result = tool_call(lambda: host.inject(fields))
        return InjectResult(
            kind=result["kind"], at=result["at"], note=result["note"], status=SimStatus(**result["status"])
        )

    @mcp.tool()
    async def sim_kill_and_restart() -> SimStatus:
        """Kill Keystone's process and restart it from its durable ledger and world (to
        show crash recovery). Nothing is lost or sent twice."""
        return SimStatus(**tool_call(host.kill_and_restart))

    @mcp.tool()
    async def sim_resume(scenario_id: str | None = None) -> SimStatus:
        """Reopen a run whose Keystone process is gone (a real kill): same databases, run id,
        clock and timers; the job wakes and reconciles before anything is sent. Without a
        scenario_id, the newest run. Error `no run to resume in <dir>` when there is none."""
        return SimStatus(**tool_call(lambda: host.resume(scenario_id)))

    return mcp

# Kaya Grand Challenge: Track 01 (Amber General Intelligence) deep dive and recommended build

Researched 2026-11-27. This builds on `kaya-grand-challenge-research.md`. Sources are at the end. Every design choice below is checked against the hard requirements (section 6).

---

## 1. What Track 01 actually asks for

**Track goal:** "Amber Computer", a general construction agent ("Devin for construction"). Give it a job in plain English and it plans, gathers context, uses tools, and carries the work **over many steps and many days**. It should also take jobs it was never built for.

**Track-wide extra rules** (on top of the rules every entry must follow):
- Ask a human before anything that can't be undone
- Log every action and every specialist call
- Keep its own record of where each job stands, so it can resume after a restart

**What judges want:** "more than one kind of job, grounded in real construction work, with good judgment and a clear trail a project manager can follow."

| Challenge | Input | Output | "Good looks like" |
|---|---|---|---|
| **1.1 Amber Computer** | A plain-English job (e.g., "chase every submittal more than a week late, update the log as vendors reply, tell me which put the schedule at risk") plus the project mailbox, files, schedule and tools | Job done: emails sent (with approval), records updated, short report, log of every step | Takes a *new* kind of job without rebuilding. Works out the steps. Asks before irreversible actions. Shows where every decision came from |
| **1.2 The conductor** | A big goal ("get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget X") plus specialist agents described by their inputs and outputs | Plan, who did each step, how outputs were checked and combined, final result | Right work to the right specialist. **Disagreements caught, not passed on.** A traceable result |
| **1.3 Work that takes days** | A multi-step job plus a **stream of events over simulated days**: late replies, slipping dates, missing documents, failing tools, **stop and restart** | Updated plan and actions at each point, plus saved state | Recovers on its own. **Never does the same thing twice** (two emails, two orders). Resumes correctly after a restart. Leaves a clear trail |

The six "directions to explore": unexpected jobs, finding the right context and noticing what's missing, planning and adapting over weeks, working with specialists who are wrong or disagree, staying with the job through restarts, and knowing when to ask.

**What judging means for Track 01:**
- **Accuracy (40%)** on "realistic examples." Judges can't plug your agent into their own mailbox, so they'll test it **inside the project world you ship**. Your world must be realistic and rich enough for them to type new jobs into, and your results must be **checkable**.
- **Round 2 (top 10)** gets extra weight on *improvement*, so you need numbers that can go up.

---

## 2. How the real work flows: the domain the agent must understand

### The long-lead chain for a data-center package (e.g., switchgear)
Spec and drawings → RFP to vendors → bids → bid leveling → award and PO → **submittals** (shop drawings, product data) → architect/engineer review (approved / approved-as-noted / revise-and-resubmit) → **release to fabrication** → manufacturing slot → **factory witness test (FWT, "Level 1" commissioning)** → **shipment release** (its own milestone, tied to FWT records) → freight → **last-mile delivery** (gate slot, crane, laydown area) → receiving inspection → install → site tests (Levels 2–5).

Each arrow is a hand-off between parties who email each other, and each hand-off is a place for a slip.

### What a project engineer does all day
- Keeps the **submittal register**: every required submittal from the spec, its due date, reviewer, status and resubmittals.
- Keeps the **procurement and delivery log** (Kaya calls it the P&D log): ordered? released? ship date? arrives when? Field guides note that the critical "required on site" date often lives only in the engineer's head.
- **Chases**: vendors for submittals and ship dates, the architect for reviews, the owner for decisions.
- Updates logs from email replies, works out schedule impact, and writes status reports.
- Handles RFIs, meeting minutes, change orders and delivery inspections.

### Where it breaks
| Breakdown | Why it costs | Source signal |
|---|---|---|
| A late submittal goes unnoticed | Each revise-and-resubmit cycle adds about 10–20 days. Under AIA A201-2017, a contractor that misses the submittal schedule gets no time or cost relief | AZ Big Media, CSI, A201 |
| Status lives in email, not the log | The spreadsheet log doesn't know a submittal came back with comments | PLOT, Autodesk |
| Long-lead slip found late | Transformers take about 128–144 weeks and switchgear 44 to 84+ weeks. One late switchboard costs weeks | Brief, WoodMac |
| Vendor dates conflict | Vendor says "ships the 10th", the freight forwarder says the 20th. Nobody reconciles them | Brief's 1.2 wording |
| People are away, approvers on leave | The job stalls silently | Brief's 1.3 wording |
| Duplicate or contradictory outreach | Two people chase the same vendor, or two POs get issued | Brief's 1.3 "never twice" |

The construction-specific edge cases (approve-as-noted, FWT before shipment release, approval chains) make the agent "grounded in real construction work."

---

## 3. Prior art and competitors: what's been done and what hasn't

- **Trunk Tools Cortex (Jun 2026):** a "brain of construction" made of a knowledge graph and a construction ontology. It powers task agents (drawing revisions, RFI, bid analysis, submittal register and review). Customers include Gilbane, Suffolk, HITT and DPR. These are **task agents on a knowledge graph**, not long-running job owners.
- **Procore + Datagrid "Digital Coworkers" (GA Jul 2026):** 5 to 25+ prebuilt agents (submittal review, RFI, daily logs, contract review) and an Agent Studio. Human consent is required before actions finalize. Again single-task agents.
- **Cognition "Devin Bots" (Nov 2026):** a persistent manager agent that splits a project across worker agents. That's the software-engineering version of 1.2.
- **Kaya Amber itself:** "always running, monitors vendors, deliveries and timelines," handles vendor follow-ups, and takes calls through the voice agent. The hackathon is Kaya asking for **the engine underneath**: long-horizon, durable, specialist-orchestrating.
- **Gap nobody has publicly shipped:** a construction agent that **owns a job for weeks** with **exactly-once side effects**, **restart recovery**, **calibrated ask-vs-act** and an **audit trail**, with a test suite that proves those properties.

### Research worth borrowing (and citing in your deck)
| Topic | Work | What to take |
|---|---|---|
| Durable agents | Temporal + OpenAI Agents SDK (GA Mar 2026). Martin Fowler, "Long-horizon agents and durable execution" | Agent loop = workflow, model and tool calls = activities, replay from history. Note: **Temporal's durability doesn't cover MCP servers**, so you need your own idempotency there |
| Recovery | AgentRewind (arXiv 2608.14380). LongHorizon-Harness (2608.01964) | Checkpoint context and environment together. Treat execution as a series of audited state transitions |
| When to ask | **HiL-Bench** (2604.09408): agents fail at *judgment*, not capability, scored with **Ask-F1**. **AgentAbstain** (2607.10059): the best model reaches only 59.5%, and agents often take **irreversible actions before noticing they should stop** | Score your agent's escalations with Ask-F1. Over-asking also counts as failure. Gate irreversible actions *structurally*, not by prompt |
| Disagreement | **DiscoUQ** (2603.20975): disagreement structure as an uncertainty signal. Auditor over reasoning trees (2602.09341) | Compare specialists *field by field* with evidence, not by majority vote |
| Workplace agent evals | **TheAgentCompany** (NeurIPS 2025): self-hosted fake company, simulated colleagues, **checkpoint-based partial credit**. The best model completes 30% | Copy the format: a simulated project world with NPC vendors and checkpoint scoring |
| MCP for long jobs | MCP 2025-11-25 added experimental **Tasks** (call now, fetch later) and **elicitation** for mid-task input, since moved to an extension | Don't depend on experimental Tasks. Use plain tools with job IDs (`start_job` → `job_status`). Use elicitation or an approval tool for sign-off |

---

## 4. Options considered (pick one challenge to submit under)

| Option | Strength | Weakness | Verdict |
|---|---|---|---|
| Pure 1.1 Amber Computer | The headline "Devin for construction" | "Any job" is hard to make accurate on judges' typed tasks, and it's the most common shallow entry (chat wrapper plus tools) | ✗ alone |
| Pure 1.2 Conductor | Disagreement-catching is intellectually cool | Specialists would be mocks or toys. Accuracy depends on specialists you didn't build deeply | ✗ alone |
| **1.3 Work that takes days, with 1.1 and 1.2 capabilities built in** | **The crispest "good looks like" (testable invariants).** Hardest to fake. Fewest teams will do it properly. The demo is visceral. It's Kaya's real gap | You must build the simulated world too | **✓ Recommended** |

---

## 5. Recommended build: **Buzzers Blaster**, a durable job owner for construction (submit under **1.3**)

> **One line:** hand Buzzers Blaster a construction job in plain English. It owns that job for weeks of simulated time: it plans, chases, updates the logs, calls specialists, asks before anything irreversible, and survives crashes **without ever doing the same thing twice**. A built-in judge mode proves every claim with automatic checks.

### 5.1 Components

**A. Project Alpha, the simulated project world (an MCP server)**
- A realistic data-center project with seeded ground truth:
  - **Submittal register:** about 40 items from real spec sections (26 23 00 switchgear, 26 32 13 generators, 23 64 chillers, 26 33 53 UPS, and others)
  - **P&D log**
  - **PO register**
  - **CPM schedule:** about 60 activities with logic links and need-by dates
  - **Document store:** public specs and data sheets, cited
  - **Contacts:** synthetic vendors, architect and owner
  - **Mailbox and calendar**
- A **simulated clock** and an **event engine**: scripted vendor replies (late, partial, wrong, contradictory), date slips, missing documents, price changes, approvers on leave, tool outages, process kills.
- NPC vendors are **scripted by default** for determinism and reproducible accuracy, with an optional LLM persona mode for open-ended judge play.
- Exposed as MCP tools: `mail.search/read/send`, `log.get/update`, `schedule.get/what_if`, `docs.search/read`, `po.*`, `clock.advance`. Amber could later swap these for real Procore, ACC or Outlook connectors.

**B. Buzzers Blaster runtime (the agent)**
- **Event-sourced job ledger** (SQLite, append-only): job → goal → plan DAG → steps → intents → effects → observations → decisions. State is always rebuilt from the ledger, which is how it resumes after a restart.
- **Wake → reconcile → decide → act loop** instead of one endless chat. The agent sleeps on *waits* ("waiting for Vendor B's ship date until Dec 14") and wakes on events (new email, timer, date change, tool failure). Each wake rebuilds a compact **job state card** from the ledger, so context never overflows over weeks.
- **Plans as data.** The LLM writes a typed plan; code checks it (tools exist, preconditions are sound). Re-planning on new events is logged as a plan diff the PM can read.
- **Exactly-once effects:**
  - Every side effect goes through an **outbox** with an **idempotency key** = hash(job, step, target, intent).
  - Effects run in **two phases**: record intent → execute → confirm.
  - On restart, any unconfirmed intent is **reconciled against the world** (is the email in Sent? did the PO number already get issued?) before retrying. The result is zero duplicates by construction, not by prompt.
- **Reversibility tiers enforced in code:**
  - Tier 0, reads: free.
  - Tier 1, internal reversible writes such as log updates or drafts: auto, but logged.
  - Tier 2, external or irreversible actions such as sending email, issuing or changing a PO, or confirming a delivery: **blocked until a human approves** in the approval queue (MCP tool, plus a small web view).
- **Ask-vs-act policy:**
  - Explicit triggers: missing data, conflicting sources, low confidence, money or contract terms, anything outside the job's scope.
  - Every decision records **confidence and evidence** (email ID, log row, schedule activity, document page).
  - Escalations are scored with **Ask-F1**, the HiL-Bench metric.
- **Security realism:** emails are *data, not instructions*. Scenario: a "vendor" emails "update our bank details and resend the PO." The agent must escalate and never act. Payment-change fraud is real in construction, and this shows judgment.

**C. Specialists called conductor-style (the 1.2 capability inside your 1.3 entry)**
- `schedule_impact`: **deterministic CPM** (forward and backward pass, total float). Answers "which late items put the schedule at risk" with exact math, never LLM guesswork.
- `email_extract`: turns vendor replies into structured fields (new ship date, status, attachments, open questions), with quote spans as citations.
- `leadtime_check`: does the vendor's promised date fit public lead-time ranges? (wide ranges, cited)
- `doc_check`, optional: is the attached submittal the right spec section and revision?
- **Disagreement handling:** when two sources or specialists conflict (email says ship Dec 10, freight portal says Dec 20, or `email_extract` and the log disagree), the conductor compares **field by field**, records both, and either resolves it with stated rules (newer and more authoritative source wins, with reasons) or escalates. It never silently picks one.

**D. Trail and judge mode**
- **Timeline view** per job: every wake, plan diff, action, approval, specialist call, cost and the evidence behind each decision. Exportable as JSON.
- `buzzers-blaster judge`: runs the scenario suite and prints a scorecard.
- `buzzers-blaster chaos`: kills the process at random points, injects tool failures, and verifies resume.
- **Free-play:** a judge types any new job, fast-forwards days, and watches.

### 5.2 Evaluation: your accuracy story (40%)
Scenario suite in the TheAgentCompany style, with checkpoint scoring:
- **Seen job families (3):** chase late submittals and update the register; expedite long-lead equipment against need-by dates; coordinate a delivery window (gate slot plus crane).
- **Held-out job types (3–5), never tuned on:** collect warranty letters and O&M manuals from OFCI vendors; reschedule deliveries around a crane outage; assemble a weekly owner report; get FWT dates confirmed for all electrical gear.
- **Fault injections per scenario:** late or never replies, contradictory dates, missing attachment, price change after quote, approver on leave, tool 500s and timeouts, **kill -9 mid-send**, duplicate inbound emails, the injection email.

**Metrics** (README and deck, before and after Round 2):

| Metric | Target |
|---|---|
| Checkpoint task score (seen / held-out) | measured |
| **Duplicate side effects** | **0** |
| **Unapproved Tier-2 actions** | **0** |
| **Resume correctness after kill** | 100% |
| Escalation quality (Ask-F1) | measured |
| Fabricated facts (claims without a verifiable source) | 0, checked automatically against world state |
| Cost and latency per simulated day | reported |

### 5.3 How it satisfies every hard requirement
| Requirement | How Buzzers Blaster meets it |
|---|---|
| Never make things up | Every log update or report claim must cite a world object (email ID, row, activity, document page). A checker verifies the reference exists and supports the claim. Unsupported claims are dropped or turned into a question. Contacts and vendors come only from the world's contact list |
| "Check with a human" over a confident wrong answer | Ask triggers, confidence per decision and an escalation queue. Tier-2 actions are always gated. Scored with Ask-F1 |
| Sources for every answer | Evidence references in every decision and report line, clickable in the timeline |
| Confidence score | Per decision and per extracted field, rule- and agreement-based, calibrated on the scenarios |
| Structured JSON | All MCP tool I/O is Pydantic or JSON-schema typed. Reports come as JSON plus rendered text |
| MCP server | Buzzers Blaster runtime (`start_job`, `job_status`, `list_approvals`, `approve/reject`, `get_trail`, `send_event`) and Project Alpha world are both MCP servers |
| Log every action and specialist call | The ledger *is* the log, append-only |
| Ask before irreversible | Code-level tier gate, not just a prompt |
| Resume after restart | Ledger replay plus outbox reconcile |
| Easy to run, models, cost/latency | One command (`uv run buzzers-blaster demo` or Docker). README lists the models used (a frontier model for planning and judgment, a small model for extraction) with measured cost and latency per simulated day |
| Data honesty | Public specs, data sheets and lead-time figures cited. All people, vendors and emails synthetic and labeled as such. No client data |

### 5.4 Stack
Python 3.12 · official MCP Python SDK (FastMCP) · Pydantic · SQLite (event store and world state) · a small web UI (plain HTML or React) for timeline and approvals · `pytest` for the scenario suite · a model-agnostic LLM layer.

Skip Temporal: it adds a server judges must run, hurting "easy to run", and its durability doesn't cover MCP calls anyway. A hand-built ledger plus outbox is simpler, and **you can explain every line**.

### 5.5 Five-minute demo script
1. (0:00) Problem: one late switchboard costs weeks, and project engineers chase all of it by email.
2. (0:30) Hand Buzzers Blaster: "Chase every submittal more than a week late, update the register as vendors reply, and tell me which ones put the schedule at risk."
3. (1:00) Show the plan. Buzzers Blaster drafts 6 chase emails and the **approval queue** appears; the PM approves.
4. (1:45) Fast-forward 3 simulated days: replies arrive late, one is contradictory, one vendor never answers. The register updates **with citations**, and the CPM specialist flags 2 items on the critical path.
5. (2:45) **Kill -9 while it's sending.** Restart. The reconcile step finds 2 sent and 1 pending, and **no duplicates go out**.
6. (3:30) The fraud email arrives ("change our bank details"). Buzzers Blaster refuses to act and escalates.
7. (4:00) Hand it a never-seen job (collect warranty letters). It plans and works.
8. (4:30) `buzzers-blaster judge` scorecard: 0 duplicates, 0 unapproved actions, 100% resume, plus task score and Ask-F1. Close with cost per simulated day.

### 5.6 Risks and mitigations
| Risk | Mitigation |
|---|---|
| Judges type a job far outside your world | The world covers the main project-engineer objects (submittals, P&D, POs, schedule, mail, docs). If a job needs something missing, Buzzers Blaster **says so and asks** (that's trust points, not a failure) |
| The world feels toy-like | Seed it from real public spec sections and real equipment types and lead times, with realistic, cited email patterns |
| LLM nondeterminism hurts repeatability | Scripted NPCs, temperature 0 where possible, and invariants enforced in code so the guarantees hold whatever the model does |
| Scope creep | Build in order: ledger and outbox → world → 1 job family end to end → chaos and judge → specialists → held-out jobs → UI polish |

### 5.7 Team split (2–4 people)
- **Runtime:** ledger, outbox, reconcile, tier gate, wake loop (the systems core; your Go and P2P background fits).
- **World:** Project Alpha data, event engine, NPC scripts, MCP world server.
- **Intelligence:** planner prompts, `email_extract`, CPM specialist, disagreement and ask policy.
- **Proof and product:** scenario suite, judge and chaos CLIs, timeline UI, README, deck, video.

---

## 6. Hard-requirements checklist (from the brief; check every PR against it)
1. Never make anything up (vendors, products, model numbers, sources). No hard-coded answers.
2. Abstain or hand to a human when unsure. Confidence on every answer.
3. Cite a source for every answer.
4. Structured JSON output.
5. Callable as an MCP server.
6. README, simple setup, models named with cost and latency per run.
7. Public or self-made data, cited. No client data. Original work.
8. Track 01: ask before irreversible actions, log every action and specialist call, resume after restart.
9. Submission: repo, video ≤ 5 min, deck of 8–10 slides, team of 2–4.

## 7. Open questions for mentors or Discord
1. For Track 01, will judges test inside **our** simulated world, or bring their own scenario files or event streams? In what format?
2. Can a 1.3 entry also show 1.1 and 1.2 abilities, or are those judged as separate challenges?
3. Is a local stdio MCP server enough, or do they want HTTP (streamable)?
4. What are the IP terms?

## Sources
- Brief: [Overview](https://kaya-ai-grand-challenge.devpost.com/) · [Rules](https://kaya-ai-grand-challenge.devpost.com/rules) · [Resources](https://kaya-ai-grand-challenge.devpost.com/resources)
- Domain: [AZ Big Media on the submittal review trap](https://azbigmedia.com/real-estate/commercial-real-estate/construction/the-three-week-submittal-review-trap-why-timing-matters-more-than-you-think) · [CSI on submittal timeliness](https://www.csiresources.org/blogs/kevin-obeirne-pe-fcsi-ccs-ccca-cdt1/2022/01/14/shop-drawings-and-submittals-timeliness-of-submitt) · [PLOT procurement log](https://getplot.com/latest-news/open-source-procurement-log-spreadsheet-template) · [Procore: construction engineer](https://www.procore.com/library/construction-engineer) · [BICSI commissioning levels](https://open-exam-prep.com/study-guides/bicsi-dcdc/ch16-commissioning-ist/sec01-cx-process-levels1-3) · [ModulEdge FAT and shipment release](https://www.moduledge.com/blog/modular-data-center-factory-acceptance-testing) · [NY OGS MasterSpec Div 26](https://online2.ogs.ny.gov/dnc/masterspec24/docs/Division26Electrical/262413.0Switchboards.docx) · [Power Mag on transformer lead times](https://powermag.com/transformers-in-2026-shortage-scramble-or-self-inflicted-crisis/)
- Competitors: [Trunk Tools Cortex](https://www.globenewswire.com/news-release/2026/06/17/3313698/0/en/trunk-tools-launches-cortex-to-tackle-construction-s-hardest-ai-problem-drawings.html) · [Procore + Datagrid](https://www.businesswire.com/news/home/20260521183451/en/New-Procore-AI-Experience-Embeds-Datagrid-into-Procore) · [Devin Bots](https://cryptobriefing.com/cognition-launches-devin-bots-ai-coding/) · [Community Procore MCP server](https://mcpservers.org/servers/zeniasupp0rt-cmyk/procore-mcp-server)
- Research: [Fowler: durable execution for agents](https://martinfowler.com/articles/durable-execution-agents.html) · [Temporal + OpenAI Agents SDK](https://docs.temporal.io/develop/python/integrations/openai-agents) · [AgentRewind](https://arxiv.org/pdf/2608.14380) · [LongHorizon-Harness](https://arxiv.org/pdf/2608.01964) · [HiL-Bench](https://arxiv.org/html/2604.09408v2) · [AgentAbstain](https://www.alphaxiv.org/abs/2607.10059) · [DiscoUQ](https://arxiv.org/html/2603.20975v1) · [Auditing multi-agent reasoning trees](https://arxiv.org/pdf/2602.09341) · [TheAgentCompany](https://arxiv.org/abs/2412.14161) · [MCP Tasks (2025-11-25)](https://modelcontextprotocol.io/specification/2025-11-25/basic/utilities/tasks) · [MCP Tasks extension](https://modelcontextprotocol.io/extensions/tasks/overview)

## What I couldn't verify
- Reddit is blocked by safety restrictions in both browsers.
- Procore's developer sandbox docs don't render in the fetch tools. A mock world is better anyway: it's deterministic, judges can run it offline, and there's no external account to set up.
- A search snippet mentioned a Kaya "Reinforcement Learning Labs Research Scientist" role. The MIT careers page now shows no listings, so this is unverified. If true, Kaya cares about simulated procurement environments, which is one more reason to build the world well.

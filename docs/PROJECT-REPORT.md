# Keystone: project report

**Kaya AI Grand Challenge, Track 01, challenge 1.3 "Work that takes days", Students division**
**Team:** Rishit, Yajat Gupta, Dhawal
**Repo:** `YajatGupta07/Keystone` (the repo keeps its old name), branch `rishit`, HEAD `8eb4e65` (2026-12-01)
**Report date:** 2026-12-01. Round 1 is due **2026-12-06**, the top 10 are announced **2026-12-12**, and the finale is in **Mumbai on 2026-12-17**.

How to read this report: every number comes from a command, the git log, or the build ledger (`docs/handoff/build-ledger.md`). Where sources disagree, the ledger and the git log win. Anything that could not be checked is marked **unverified**.

---

## 1. Executive summary

**What Keystone is.** Keystone (formerly *Keystone*, then briefly *Buzzers Blaster*) is a durable, job-owning agent for long-lead data-center equipment. A project manager hands it one job in plain English, for example: *"Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk."* Keystone then owns that job across simulated days and weeks. It plans, drafts vendor emails, waits for a human to approve each one, reads the replies, updates the submittal log, computes schedule risk with an exact critical-path model, escalates what it cannot settle, and writes a cited report.

**The problem.** Chasing late submittals and quotes by email is slow, repetitive work, and an AI agent that does it for weeks has to survive the things real weeks contain: replies that arrive late or never, dates that slip, tools that go down, duplicate deliveries, and the agent process itself being killed. It also has to avoid the failures that cost trust: sending the same email twice, believing a fraudulent "new bank details" email, inventing a date, or doing something that needs a human decision (paying an invoice, changing a breaker rating, saying a crane lift is safe).

**How it works, in one paragraph.** Everything Keystone does is written to an append-only ledger (a SQLite file). Job state is never stored anywhere else; it is recomputed by reading the ledger again (a "fold"). So a restart is just "read the ledger". Every outside action (sending an email) has a unique key, passes a chain of code checks, waits for human approval, and is executed through a world service that refuses a second write with the same key. After a crash, Keystone asks the world "did you already do key K?" before it retries. The language model only proposes. Dates and statuses change only from vendor facts whose quote appears word for word in the email, and the at-risk list comes from a deterministic critical-path calculation, never from the model.

**Status (2026-12-01, HEAD `8eb4e65`).**

| Item | Value | Source |
|---|---|---|
| Automated tests collected | **859** | `pytest -q --co` run for this report (collect only, suite not run) |
| Python source / test code | about 11,700 / 11,900 lines | `wc -l` over `src/` and `tests/` |
| Scenarios | **15** YAML files (A3, A3b, A3c, eight B, four C) | `scenarios/` |
| Commits | 123 on `rishit`, 2026-11-27 to 2026-12-01 | `git rev-list --count HEAD` |
| Rulings in the build ledger | R1 to R67 (R62 is planned but not logged; see section 10) | `docs/handoff/build-ledger.md` |
| Phase 0+1 (durable core) | done, 17 tasks | ledger |
| Phase 2 (trust layer) | done except two cuttable tasks (8 and 12) | ledger |
| Real-model result, A3 on Groq | 7/7 checkpoints, 0 invariant violations, 10 model calls (live runs of 2026-11-29 and 2026-11-30) | ledger |
| Demo with no API key | **not yet recorded**; `keystone demo` has no committed cassette | `git ls-files` shows no `cassettes/` |
| Cost per run | $0 on the Groq free tier and with local models | README |
| Latency per run | A3 about 198 s of model time on the free tier; a formal benchmark is **not run** | ledger, README |

**Key numbers a judge can verify.** 15 scenarios, each passing every checkpoint with 0 invariant violations both clean and with the process killed at a crash point (in tests, with a scripted test-only model). Zero duplicate external effects across every crash test. Every trust rule listed in section 9 has a named code location and a test.

**Honest headline.** The engine and trust layer are built and heavily tested. The biggest open items before Round 1 are the committed no-key demo recording (needed so judges without a key can run it), a final round of live runs on the current code, the merge to `main`, the video, the deck and the Devpost form.

---

## 2. The challenge and how we read it

### 2.1 The event

Kaya AI sells a supply-chain and procurement platform for data-center and mission-critical construction. Its agent, **Amber**, coordinates procurement, production, shipping, warehousing and last-mile delivery across what Kaya calls six OFCI phases: Program Design, Procurement Intelligence, Production Visibility, Middle Mile, Warehousing, Last Mile. The hackathon (Devpost, India Edition 2) asks teams to build agents that Amber could rely on. Round 1 is a build round; the top 10 go to a Round 2 build and a live finale in Mumbai. Teams are 2 to 4 people.

### 2.2 Judging weights

From the Devpost Resources page (read in a browser by a research pass; plain fetches return HTTP 403):

| Criterion | Weight | Meaning |
|---|---|---|
| Accuracy | **40%** | Does the agent get the job right on realistic examples? |
| Customer value | **30%** | Would a procurement manager use it tomorrow? |
| Trustworthiness | **20%** | Sources cited, sensible confidence, nothing made up |
| Build quality | **10%** | Easy to run, cost and speed per run, code quality |

Round 2 uses the same criteria with extra weight on how much the agent improved during Round 2.

### 2.3 What the judges do

Round 1 is judged by the Kaya team together with winners of Edition 1. The rules say they **run each agent on realistic examples** themselves. That shaped our design in three ways. Judges must be able to run Keystone without our keys, so we need a no-key replay demo. They may inject their own events, so we built an injector. And they may try to break it, so the trust rules are enforced in code, not in prompts.

The brief's non-negotiables, which we check every change against: JSON output; callable as an MCP server; a source for every answer; a confidence score with hand-off to a human when unsure; nothing invented (a fabricated vendor, product, model number or source is "heavily penalized"); a README with simple setup; models named with cost and latency per run; synthetic or public data only. Track 01 adds: ask a human before anything that cannot be undone, log every action and specialist call, and keep job state so work resumes after a restart.

### 2.4 Challenge 1.3 and its situations

Challenge 1.3 "Work that takes days" gives the agent a stream of events over simulated days. The brief names these situations (from the Devpost overview, via research pass 3): late replies, dates slipping, missing documents, tool failures, and stop/restart, plus the examples "an approver is on leave" and "a price changes after the quote". It also says the same agent should take on jobs it was never built for.

We map each situation to a scenario file and a test (section 7.2). Our reading of the challenge is: *durability and trust are the product.* Most entries will be chat wrappers that fail the restart and exactly-once tests. We chose to be provably correct on a narrow job family (late submittals) and to make the layer around it (ledger, gate, outbox, claim checker, fraud guard) general.

### 2.5 Calls we made early

The design document (`docs/keystone-design.md`, 2026-11-27) records the key choices:

- **Simulation first.** Build a deterministic Project Alpha world and a virtual clock, and run the agent inside it, so correctness can be measured. Rejected: real email/SMS first (non-deterministic, judges need credentials) and a durable-workflow framework such as LangGraph or Temporal (less to explain, no exactly-once for tool calls).
- **No budget, so free models.** Every hard guarantee is enforced in code, not trusted to the model. JSON constrained by a schema, validated in code, with a repair loop.
- **Record/replay.** Shipped scenarios should replay recorded model calls with no key. New jobs need a model and fail clearly without one. Keystone never falls back to canned answers.

---

## 3. The product

### 3.1 Use case

A data-center build has dozens of long-lead items (switchgear, generators, UPS, chillers, transformers). Each needs vendor submittals (drawings, data, certificates) approved before the vendor can build. When submittals run late, the schedule is at risk, and a procurement manager spends days emailing vendors, reading replies, and updating a log. Keystone takes that job.

### 3.2 Personas

| Persona | Without Keystone | With Keystone |
|---|---|---|
| Project or procurement manager | Chases vendors by hand, updates the log by hand, guesses which delays matter | Hands over the job once, approves drafted emails, reads a cited report |
| Amber (Kaya's agent) | Can answer questions but nobody owns a job that lasts weeks | Calls Keystone over MCP and lets it own the long job |
| Vendors (Volta, DynaGen, Polar, Steady; all fictional) | Vague, repeated chasers | One clear, rate-limited chase per item, never asked twice for the same thing |
| Judge | Needs to try odd inputs | Can inject events (`sim_inject`) and ask "why?" (`explain`) |

### 3.3 The main job, day by day (scenario A3)

Project Alpha is a synthetic project. Its seed (`data/alpha/base.json`) has 7 parties (including the agent itself), 6 equipment items, 9 schedule activities and 6 submittals. All addresses end in `@example.test`.

| Sim time | What happens | Part of the code |
|---|---|---|
| Mon 09:00 | Job starts. Scope check says it is in scope. Critical-path model finds the late, unpromised submittals | `scope.py`, `cpm.py` |
| Mon 09:00 | Planner reads a state card and proposes one chase email per late vendor, citing each submittal record | `planner.py` |
| Mon 09:00 | Each email passes confidence, the gate (recipient, provenance, evidence, site rules) and stops at "awaiting approval" | `confidence.py`, `gate.py`, `policy.py`, `outbox.py` |
| Mon 11:00 | The simulated PM approves; each email is sent once | `outbox.py`, `world/service.py` |
| Wed 10:00 | Volta replies with a date. The extractor reads it, and the date is kept only because its quote appears word for word in the email. The engine applies it | `extract.py`, `engine._apply_facts` |
| Thu | DynaGen replies and is applied the same way. Steady is silent; after 3 business days a second chase is allowed by site rule `POL-CADENCE-2` | `policy.py` |
| Mon 18th | Steady is still silent 2 business days after the second chase: Keystone escalates `S-263353-01` to the PM with options | `engine._silence_guard` |
| End | Report. Each line cites a record or message; lines whose evidence does not contain what they claim are dropped; the at-risk list comes from the critical-path model | `claims.py`, `cpm.py` |
| Any time | Kill the process mid-send and restart: 0 duplicate emails, same final state | ledger, outbox, reconcile |

### 3.4 Where Amber fits (MCP)

Keystone is two MCP servers (Model Context Protocol). `keystone` (`uv run keystone serve`) is the job API Amber would call: `start_job`, `job_status`, `list_approvals`, `approve`, `reject`, `get_trail`, `get_report`, `explain`, `list_refusals`, `list_policies`, `set_policy`, `confirm_policy`, `reject_policy`, `override_scope`, and simulation control (`sim_list_scenarios`, `sim_load_scenario`, `sim_advance`, `sim_status`, `sim_kill_and_restart`, `sim_inject`). `alpha-world` (`uv run keystone serve-world`) exposes the simulated project's systems of record (mail, submittals, schedule, contacts). It is **read-only by default** (ruling R28), because an ungated write tool would let Amber or a judge bypass Keystone's approvals. Both speak stdio, or streamable HTTP on localhost with `--http`. The MCP protocol is stateless, so all state lives in the `Host` object (`host.py`).

---

## 4. Architecture

### 4.1 Layers

```
Interfaces   cli.py (run, demo, serve, serve-world, bench-models)   mcp/keystone_server.py
             host.py (state lives here)                             mcp/world_server.py
Harness      clock, scenario, faults, inject, simulation, runner, invariants, checkpoints
Runtime      engine.py (the wake loop), ledger.py, state.py (fold), planner.py + prompts/
  trust      gate, outbox, claims, confidence, provenance, scope, policy, freshness, explain
Specialists  cpm.py (critical path), extract.py (quote-verified reply reading)
LLM layer    gateway.py (schema-validated JSON, repair loop), cassette.py, bench.py
World        store.py (event-sourced SQLite), service.py (typed tools, dedupe, faults),
             models.py, seed.py, npc.py
```

Package: `src/keystone_agent/` (Python 3.12 pinned with uv; dependencies are `httpx`, `mcp`, `pydantic`, `pyyaml`, `typer`). `engine.py` is 2,434 lines; a planned behaviour-neutral split (ruling R62, plan item A5) has not been done.

### 4.2 Two event-sourced databases

| | `world.db` (the project) | `ledger.db` (the agent) |
|---|---|---|
| Holds | parties, equipment, submittals, activities, messages, site-rule policies | every event Keystone produces |
| Written by | seed, scripted vendors, injected events, Keystone's tool calls | the engine and outbox only |
| Shape | event log plus a projection, with `branch_id` for future forks | append-only rows: `seq, job_id, sim_time, wall_time, kind, payload, parent_seq` |
| Journal | WAL with `synchronous=FULL` (ruling R37): durable on commit, faster than the default | same |

World entities: `party` (including `bank_ref` and `remit_status`), `equipment`, `submittal` (status, due, promised date, notes, history, `ball_in_court`, `revision`, `required_docs`, `docs_received`, `promised_firm`), `activity`, `message` (with an idempotency key and `about`), `policy`. Ledger event kinds: `job_created`, `plan_proposed`, `plan_diff`, `wake`, `observation`, `decision`, `intent`, `approval_requested`, `approval_granted`, `approval_denied`, `effect_executed`, `effect_confirmed`, `effect_failed`, `reconcile`, `specialist_call`, `escalation`, `report`, `policy_eval`, `engine_note`, `restart`.

**State is a fold.** `fold(events)` produces a `JobState` (plan, intents by key, waits, escalations, report, refused flag, status). There is no other mutable job state. Restart means read the ledger and fold again; time travel means fold a prefix.

### 4.3 The wake loop

One **wake** is one durable unit of work (`Engine.wake`, then `Engine._run`). In order:

1. **Scope check.** A goal that is out of scope (pay, bank details, design change, safety, legal) is refused before any model call.
2. **Reconcile and repair.** Ask the world whether any crashed effect already happened; close out voided approvals; finish intents a dead process left half-done; retry work that failed on an outage; finish the last decision a crash interrupted.
3. **Observe inbound mail.** New vendor mail goes to the quarantined extractor (a model with no tools). Quotes are verified; confidence is scored once; code-side signals (injected instructions, bank-change wording, auto-reply, price change) are computed.
4. **Apply facts**, per observation: fraud guard, away guard, price guard, then the deterministic apply of verified dates and statuses, then a missing-documents request if needed.
5. **Schedule re-confirms** for hedged dates.
6. **Compute risk** with the critical-path model.
7. **Decide.** The planner reads the state card and returns a JSON decision. Escalations first, then each action goes through guards, confidence, gate and outbox.
8. **Report** if the planner says done and the done check passes (every late item is promised, submitted, in an open intent, or escalated).
9. **`wake_end` marker** (an `engine_note`). A wake with neither `wake_end` nor `wake_error` is treated as dead, and the next wake finishes its work.

### 4.4 Exactly-once and crash recovery

```
intent --> approval --> [crash?] --> execute --> [crash?] --> confirm
  key = sha256(job, step, action type, target, args)     world refuses a 2nd write with the same key
restart --> reconcile: "does the world have key K?"   yes: confirm, never re-send   no: finish or retry
```

- The idempotency key includes the step id. A legitimate second chase uses a new step id (ruling R3).
- The world records a message and its idempotency key in a crash-safe two-event way (R8). A "torn" send, where the mail landed but the effect record did not, counts as sent (`Outbox._world_done`, R45 review).
- The outbox executes the **recorded, approved** action, never what the caller passes in. This was a critical bug caught in review of Task 9 (section 5.1).
- Crash points are named hooks such as `after_intent:send_email`, `after_execute:send_email#2` and `after_stale:...`. The harness kills the process there and restarts from disk.
- Tier-1 updates are re-derived from observations on every wake, so a crash cannot lose one. Scores and verdicts (confidence, scope) are logged once and reused, so a restart cannot change a decision.
- A decision made after the last finished wake is replayed after a crash (R26), and every intent stuck in `recorded` or `approved` is resubmitted (R24, R22).

### 4.5 The trust pipeline, in gate order

Every action the planner proposes passes these checks. Any failure blocks it and escalates. (This is the current order from code and ledger; `docs/ARCHITECTURE.md` predates `no_items`, `already_sent` and the per-item checks and omits them.)

| # | Check | Block reason | Ruling |
|---|---|---|---|
| 1 | Forbidden action type (pay, transfer, bank change, design approval, safety sign-off) | `out_of_scope_action` | R43 |
| 2 | Reserved engine step prefix (`apply-`, `freeze-`, `callback-`, `docs-`, `reroute-`) | `engine_owned_field` | R42, R46 |
| 3 | Stale approval re-keyed as `<step>~r<n>` | (re-key) | R45 |
| 4 | Cites a withheld (fraud-flagged) message | `fraud_withheld` | R42 |
| 5 | LLM tries to write anything but `notes` | `engine_owned_field` | R18 |
| 6 | Update whose evidence does not resolve | `unresolved_evidence` | R19 |
| 7 | Same send already made by an earlier decision | `already_sent` | R67 F8 |
| 8 | Computed confidence below the tier threshold (Tier 1: 0.6, Tier 2: 0.75) | escalate `low_confidence:<key12>` | R40 |
| 9 | Gate: recipient is self or unknown | `self_recipient`, `unknown_party` | R11 |
| 10 | Gate: email names no known submittal | `no_items` | R52 |
| 11 | Gate: vendor chased for an item someone else holds | `ball_not_in_court` | R47 |
| 12 | Gate: target record exists | `missing_target` | R9 |
| 13 | Gate, Tier 2: new contact, bank or amount not from the trusted corpus | `provenance:<class>` | R41 |
| 14 | Gate: evidence present | `no_evidence` | R9 |
| 15 | Gate: site rules (rate limits, require-before) | `policy:<rule_id>` | R44 |
| 16 | Outbox: intent recorded with a freshness snapshot; Tier 2 waits for a human | `approval_requested` | R9 |
| 17 | Outbox, before execute: world changed since the ask? | `approval_stale`, withdrawn unsent | R45 |
| 18 | World executes once (dedupes on the key), then confirm | `effect_executed`, `effect_confirmed` | R8 |

**Tiers.** Tier 0 is reads; Tier 1 is internal updates (notes, engine applies); Tier 2 is anything external or irreversible (emails) and is always human-approved. Unknown action types are Tier 2.

### 4.6 The model layer

Two roles: a **planner** (decides and writes) and an **extractor** (turns untrusted text into schema fields with quoted spans; it has no tools, in the CaMeL "quarantined" style). Default models on the Groq free tier are `openai/gpt-oss-120b` (planner) and `openai/gpt-oss-20b` (extractor); the local alternative is Ollama with `qwen3:14b` and `qwen3:8b`. Nothing is downloaded locally: Yajat declined a roughly 30 GB model download on 2026-11-28 (ledger), and chose a free online API instead (ruling R33).

The gateway (`llm/gateway.py`) works as follows:
- Every call returns JSON validated against a Pydantic schema, with a repair loop of at most 2 attempts. On final failure the job escalates (`llm_output_invalid`); it never guesses.
- It cleans model output (strips `<think>` blocks and code fences) and sums cost across repair attempts.
- **Record/replay cassettes**: modes `live`, `record`, `replay`. A cassette entry is keyed by a hash of provider, model, messages, schema and parameters. Replay never calls the provider; a prompt nobody recorded raises `ReplayMiss`, which the CLI prints as "cassette missing or out of date" (R67 F2b). A torn trailing cassette line is dropped before appending (`d435cf0`).
- Rate-limit handling: bounded back-off honoring `retry-after`, with a floor of 1 s, a capped exponent, an attempt cap of 20 and a wall-time budget (R34). A long `retry-after` produces an error that says so (R59).
- Call observability (R54): the ledger's `llm` record carries `repairs` and `provider_errors`; with `KEYSTONE_LLM_DEBUG_DIR` set, each rejected attempt is appended to `llm_debug.jsonl` (never keys or headers).
- Cost is reported only from a `[pricing]` table in `keystone.toml` with a source URL. Keystone never guesses a price.

---

## 5. Timeline, phase by phase

All dates are commit dates from `git log` (the log is not strictly monotone in date order because some commits were rebased and merged; hashes are the reliable reference).

### 5.1 Design and Phase 0+1: the durable core (2026-11-27 to 2026-11-28)

The design, research and plan were committed first (`9f2f2e6`, 2026-11-27 18:00). The workflow, used for every task from here on: **one implementer subagent per task, an independent reviewer, fix rounds, every judgement call logged as a numbered ruling.** Opus wrote plans and reviewed; Sonnet (sometimes Haiku or Opus) implemented. The build ledger started with a pre-flight scan of the plan, which already found six conflicts and gaps (R1 to R6) before any code was written.

| Task | What it added | Key commits | What review or rulings caught |
|---|---|---|---|
| 1 Scaffold, config, CLI shell | uv project, config, Typer CLI | `3a1f33e` | Clean. Personal email in `pyproject` parked |
| 2 Virtual clock | Sim clock, business days | `52f4133` | R7: timers may fire "due now" |
| 3 World store | Event-sourced SQLite with `branch_id` | `2f9e8ba` | Fork-related minors parked for later |
| 4 Seed | Project Alpha seed and loader | `768da66` | R1: seed has 7 parties (the agent is one), not 6 |
| 5 World service | Typed tools, idempotency, fault injection | `d6f1ddc` | R8: crash-safe two-event idempotency |
| 6 Scenarios and NPCs | YAML scenarios, scripted vendors | `bd664c2` | NPC state is in memory; harness must keep it across restarts |
| 7 Ledger and fold | Append-only events, `JobState` | `84a878e` | Status priority rule (R9) |
| 8 LLM gateway | Schema-validated JSON, cassettes | `e742af6` | R10 record mode and cleanup |
| 9 Gate and outbox | Tier gate, exactly-once outbox, reconcile | `8bb9ff3`, fix `b3f74b7` | **Critical:** an existing approved intent executed the caller's action, not the approved one, so a reworded body could go out unapproved. Fixed in round 1 |
| 10 CPM | Critical path and submittal risk | `44b0ac6` | R12 date and float rules |
| 11 Reply extractor | Quote-verified extraction | `9ef89a3` | R13 date forms; R14 two dates in one quote are ambiguous |
| 12 State card and planner | Card sections, `decide` | `9bc6b2b` | R15 |
| 13 Engine wake loop | The core loop | `1265db8`, `cf6c708`, `bb44b0a`, `59774f9` | **Critical:** the LLM could Tier-1-update fabricated dates or change status to `approved`, altering the at-risk list. R18: the LLM may write only `notes`. Also stale-message and outage-drops-escalation bugs; R20 |
| 14 Harness | Runner, invariants, checkpoints, crash/restart | `8928b2e`, `b2a5c3d`, `3891a0d`, `9387502` | **Critical:** crash recovery depended on a marker the test harness wrote; a real kill would stall (R24: the engine writes its own `wake_end`). R22, R26. Invariant 3 strengthened |
| 15 Host and MCP | Host, both MCP servers, `sim_*` tools | `9b8f0be`, `1fba4a2` | R28: the world server must not expose ungated writes by default. A tool error mid-wake wedged the job (R29) |
| 16 CLI, bench, Groq | `run/demo/serve/bench-models`, Groq profile | `996dede`, `5ef01b2`, `d055d1c`, `851721f`, `fc9b4a4` | Bench decide-scoring was gameable (a do-nothing model scored about 0.52, escalate-everything about 0.85); R32 exact-set scoring. R34: `retry-after: 0` caused an unbounded hot retry loop |
| 17 README and walkthrough | `docs/walkthroughs/phase-0-1.md` | `928dee6` | n/a |

Independent checks on a clean worktree: 169 tests at `59774f9` (97% coverage, ruff clean, hard-rule audit clean), 192 at `9387502`.

**Incidents and decisions in this phase.**
- Yajat chose a free online API on 2026-11-28 after declining a 30 GB model download (R33). Groq research: free tier per model 30 requests per minute (RPM), 1,000 per day (RPD), 8,000 tokens per minute (TPM), 200,000 tokens per day (TPD).
- After `d055d1c`, something checked out `main` in the shared folder, so `CLAUDE.md` and the allowlist landed on `main`. They were cherry-picked back to the feature branch; `main` was left as is (ledger).
- A usage limit interrupted the Task 15 implementer; it was resumed from saved state.

### 5.2 The first whole-code review (2026-11-28)

A final whole-branch review on branch `rishit-review` (merged as `fee8d18`) produced three rulings:
- **R35**: an effect that fails for a reason other than `tool_unavailable` is escalated once as `effect_failed`, and only outage failures are retried on a timer. Before this, a permanent failure woke the planner every hour forever and no human saw it.
- **R36**: a `submitted` reply whose quotes all fail verification is not applied; it escalates as `low_confidence_extraction`.
- **R37**: ledger and world use WAL with `synchronous=FULL`. The A3 run dropped from 0.86 s to 0.37 s and the full suite from about 48 s to about 23 s on Windows.

Related fixes at the same time: a day-month date with a mismatched year is rejected (`8fc7de9`), the permanent-failure hourly retry stops (`0a25ea5`), and a stale wait no longer stalls a job (`53aa48e`).

### 5.3 Research passes (2026-11-27 to 2026-11-29)

Five research passes, each by a research subagent, fed a backlog (`docs/research/`):
1. Pass 1 (backlog) and pass 2: Kaya news, practitioner pain, small-model reliability.
2. Pass 3 (`def445a`): the judge event injector, brief-coverage matrix, ablation baselines.
3. Pass 4 (`6e857e8`): found the direct competitor Procura; the approval freshness gap; ball-in-court; commitment grading. Rishit approved three ideas as Phase 2 Tasks 14 to 16.
4. Pass 5 (`29b3b1d`): Procura parity, Kaya vocabulary, scripted scenarios, Groq limits against Groq's own docs.

### 5.4 Phase 2: the trust layer (2026-11-27 to 2026-11-29)

The Phase 2 plan (`66663ae`) had 13 tasks and a cut line; tasks 14 to 17 were added later. Its rulings were renumbered R38 to R49 because the review had already used R35 to R37.

| Task | What it added | Key commits | What review caught |
|---|---|---|---|
| 1 `engine_note` | Dedicated event kind for bookkeeping (R38); `policy_eval` reserved for real rule checks | `5a758dd` | n/a |
| 2 Claim checker | `claims.py`: evidence resolution; a report line is dropped if its evidence does not resolve, cites a withheld message, or names a date or id the evidence does not contain (R39) | `e4af056` | A stalled-wait bug (`53aa48e`); computation refs now carry CPM facts |
| 3 Computed confidence | `confidence.py`: scores from verifiable signals; thresholds Tier 1 0.6, Tier 2 0.75 (R40) | `cb3aa85`, `80279e6` | A shared `low_confidence` reason silently dropped a second distinct action; now per-key |
| 4 Provenance and taint | `provenance.py`: every contact, bank and amount token in a Tier-2 action must come from a trusted corpus of seed and engine-owned fields (R41) | `724dccf`, `b1c19b1` | Unicode digits, zero-width characters, obfuscated emails, over-eager "to the agent" instruction signals, spec sections read as account numbers |
| 5 Fraud guard | Bank-change email: freeze the vendor, withhold the email from the planner, queue a templated call-back to the contact on file, escalate once (R42). Scenario `C-fraud-bank-change` | `4934326`, `0b1ae7f`, `1f8a7ce` | Fraud content could be persisted through a notes update; a frozen sender's later mail was still applied |
| 6 Scope refusal | `scope.py`: refuse pay, bank, design, safety, legal goals before any model call (R43) | `7363f43`, `ef22080` | Bare keywords refused in-scope goals ("chase late invoices"); rewritten as verb-plus-object intents with clause splitting and negation, plus a human override |
| 7 Policy DSL | `policy.py`: `rate_limit` and `require_before` rules stored as world records and evaluated in the gate (R44) | `bb4e269`, `daf4b32` | Two jobs could each pass the cadence limit in one wake; now counted across jobs |
| 9 Capped retries | After 3 failed applies or extractions, escalate `retry_cap_reached` (R50) | `66eb6ee` | Audit: outage failures must not count toward the cap |
| 10 Per-submittal commitments | One email with a different date per submittal (R51) | `8acdba7` | A quote stating two dates is dropped (audit) |
| 11 `explain` and refusals | `explain.py`: read-only `explain(D-/E-/AP-/key)`, `list_refusals`, policy tools (R49) | `e23e068`, `e05eb07` | `explain` showed today's record as what the model saw; withheld text now redacted |
| 13 Docs and whole-phase check | `phase-2-trust.md`, overview and architecture refresh; whole-phase check found a **blocker**: a timezone-aware wait crashed the naive sim clock | `7d48b0d`, `ba17ba4` | Also past-due waits spinning the job, per-action block escalation, 0 to 100 confidence scale |
| 14 Approval freshness | `freshness.py`: an approval is bound to the world it was asked about; a newer vendor message or changed record voids it unsent (R45) | `8e3e4ac`, `d396465` | A reply after a torn send could void a mail already out; a crash could lose a re-proposal |
| 15 Ball in court | Submittals carry `ball_in_court`; the gate blocks chasing a vendor for an item the architect holds (R47). Scenarios A3b, A3c | `cc01a45`, `21bfb26` | The ball must return to the vendor on a resubmit promise |
| 16 Commitment strength | Firm, tentative or conditional date grading; hedged dates stay at risk and get a re-confirm wake (R48) | `a64af8b`, `21bfb26` | Lexicon false positives ("should you", "let us know if") |
| 17 Injector and brief scenarios | `inject.py` and `sim_inject`; seven `B-*` scenarios (R46) | `d214860`, `bb039f4`, `cf65ec2` | Auto-reply, price and docs-attachment detectors hardened (`cf65ec2`) |

Not built from Phase 2: **Task 8** (`approval_threshold` rule) and **Task 12** (LLM drafting of rules from English). Both were cut first by design. `set_policy` already accepts rule JSON.

### 5.5 Audits and whole-project reviews (2026-11-29)

- **Whole-project review fixes** (`6773bcf`): the fraud guard acts once per vendor across all jobs and re-freezes after a human lifts a freeze (B1, B2); the no-key message names `GROQ_API_KEY` (B3); a missing confidence note is back-filled (B4); a rate-limit block names what blocked it (B5); a blocked resubmit is closed out (B6); report lines citing withheld mail are dropped (B7); performance (fold memo, ledger index) without behaviour change (B8).
- **Whole-phase gap fixes, R52** (`a141e63`): an email naming no submittal is blocked `no_items`; a model's premature `done` is rejected unless every late item is covered; an empty decision logs an auto-wait and then escalates `no_progress`.
- **Audit fixes** (`251ec7c`, `6307949`): a commitment quote with two dates is dropped; outage-safe retry cap; per-update cap escalation; secrets in `.gitignore`; `runs/` resolves against the repo root; an email given up after 3 failed reads escalates `extraction_abandoned`.
- **Audit plan A1 to A5** (2026-11-30, spec `c0c0d91`): A1 silence cycles (R58, `9f3a135`), A2 rate-limit error wording (R59, `1474ce0`), A3 one scan per wake-time check (R60, `4cd61be`), A4 signals computed once (R61, `bf5cd68`). **A5 (R62), the engine split, was not done.** R60's suite timing showed no measurable gain (72 to 110 s before, 79 s after, on a noisy machine).

### 5.6 Live-model hardening (2026-11-28 to 2026-12-01)

Because the test suite uses a scripted, test-only model that decides only from the state card (`testing/fake_policy.py`), 557 tests passed while the first real model run failed. Each mismatch below was found by a real Groq run, never by a unit test, and fixed in code.

| # | What the real model did | Effect | Fix | Commit, ruling |
|---|---|---|---|---|
| 1 | Quoted the card's `RECORDS` line (`<id> equipment=.. vendor=.. status=..`) as record evidence, exactly as the prompt said | No evidence resolved, every chase escalated at confidence 0.00; A3 scored **0/7** | Accept a card-format record quote when the id and each stated field match the record | `70868b9`, `01708d9` |
| 2 | Partial or shortened quotes (quote omitted the record id) | Still unresolved | The id need not be repeated in the quote | `01708d9` |
| 3 | Free-text escalation subjects ("silent vendor V-STEADY") | Checkpoint expected a submittal id | `_normalize_about` maps to the one submittal the evidence or text names; prompt: `about` must be an exact id. A3 live 4/7 | `8ad7823` |
| 4 | Report evidence quoted card format | Invariant `unverified_quote` failed | Invariant accepts card-format quotes | `fdcdc68` (A3 then **7/7**, 0 violations, 10 calls, about 198 s) |
| 5 | Chase emails whose subject and body never named the submittal (ids only in `args.about`) | No vendor could tell what was chased; none replied; A3 fell to **1/7** | `Engine._name_items` appends "Regarding submittal(s): ..." to the body for any omitted id (body is not in the idempotency key); prompt asks for ids in the subject | `ce716b8` (A3 back to **7/7**) |
| 6 | After the second chase, waited 5 days past scenario end; never escalated a silent party | A3b 5/10 | `_silence_guard` escalates `vendor_silent` / `reviewer_silent` in code (R53), and wakes the job for it | `bf97999` |
| 7 | Groq answered **HTTP 400 `json_validate_failed`** when its JSON missed the schema; the model text sat in `error.failed_generation` | The gateway treated every non-2xx as an outage, ending A3c and B-missing-docs (exit 2) | Return `failed_generation` as the completion so the gateway's own check and repair loop handle it; other HTTP errors print Groq's error code and message | `f7a0216` |
| 8 | Cited an invented COMMS id (`COMMS-V-POLAR-...`) for follow-up chases | Evidence 0, confidence 0.00, the follow-up escalated instead of sent | COMMS lines show `last_outbound_id` and `last_inbound_id` (real message ids); prompt rule 15 (R55, `c9c5352`); observability R54 (`88b0f93`) | R54, R55 |
| 9 | Own free-text waits landed on a Saturday, after deadlines | A3b missed day+5 and day+8 escalation deadlines | `next_wake_at` wakes at the earliest time the active spacing rule allows the next chase (R56, `d59656b`); a silent reviewer is escalated after one unanswered nudge (R57, `db7a85a`) | R56, R57 |
| 10 | Quoted the COMMS text (`last_outbound_id=M-0001 ...`) instead of the email body, while citing the right message | Every follow-up blocked `low_confidence:*` | `comms_quote_matches`: accept a COMMS-format quote when every id key names that message and every time key equals its sent time | `1746ee6` (R63) |
| 11 | **Shared-date commitments:** gave a per-submittal commitment for only one of two submittals that shared one date in one sentence | The missing one counted as dropped; extraction confidence halved to 0.475; the whole reply escalated | When all commitments just repeat the scalar date and the email states exactly one date, the scalar path decides. `about=` added to COMMS | `9992eee` (R66) |
| 12 | (Found by the Opus review, not a live run) | See F1 to F11 below | See below | `d199c45`, `74b9cf4`, `8eb4e65` (R67) |

**Groq free tier and how we handled it.** Per Groq's documentation (checked in research pass 5): for `openai/gpt-oss-120b` and `openai/gpt-oss-20b`, each limit is 30 RPM, 1,000 RPD, **8,000 TPM** and **200,000 TPD**. Limits apply per organization and per model, cached tokens do not count, and a 429 includes `retry-after`. In practice 8K TPM allows about 1 to 2 planner calls a minute, and the daily token cap blocked later scenarios in a full sweep (section 6). We handled it with: separate models for planner and extractor (separate quotas); bounded back-off honoring `retry-after` (R34); a clear error when the wait would exceed the budget (R59); running live scenarios across two team members' keys on 2026-11-30; and a plan to record across two days. Live runs crawl: a planner call can wait about 30 minutes on rate limits (R66).

**The Opus whole-pipeline review (R67, 2026-12-01).** Opus reviewed `9992eee` (849 tests green) and found 11 findings, fixed by Sonnet with TDD:

| Finding | What was wrong | Fix |
|---|---|---|
| F1 | A whole COMMS head line, with placeholders like `last_inbound=never`, did not resolve | Split into outbound and inbound key groups; either group can resolve; the other's id must be a real opposite-direction message with the same party |
| F2b | A missing or stale cassette printed the "needs a key" message | Print "cassette missing or out of date ... re-record with --mode record --profile groq" |
| F3 | RISK items on the card could not be cited | RISK lines start with their computation id `cpm-risk:S-...:` |
| F4 | PARTIES lines and per-item COMMS rows did not resolve as evidence | Field maps for role, remit, org prefix, and per-item COMMS rows |
| F5 | NEW FACTS lines did not resolve | Facts-format matcher (sender, date, ids; trailing "..." cut) |
| F6 | A gate-blocked outage retry woke the job hourly forever | Close out as `blocked_on_resubmit` |
| F7 | A submittal named in a reply with no commitment was silently skipped | Escalate `ambiguous_dates` about it |
| F8 | A repeated, already-sent `send_email` was silently swallowed | Block `gate:already_sent` |
| F9 | R66's date count included quoted `>` lines | Count only non-quoted lines |
| F10 | A3's escalation checkpoint accepted any day-0 planner escalation | Require reason `vendor_silent` |
| F11 | `incomplete_done` deduped for the job's life | Reason carries the sorted uncovered ids |

Fixes for F1, F3, F4 and F5 change the state card, so **every cassette key changes**. No cassette has been recorded yet, so nothing was invalidated, but prompts must now be frozen before recording.

### 5.7 The renames (2026-11-30)

| Date | Change | Commits |
|---|---|---|
| 2026-11-30 | Keystone to **Buzzers Blaster** (R64): package `buzzers_blaster`, CLI `buzzers-blaster`, env `BUZZERS_BLASTER_*`, party `BUZZERS_BLASTER` | `97c8f77`, `078933d` |
| 2026-11-30 | Buzzers Blaster to **Keystone** (R65): package `keystone_agent` (not `keystone`, which is OpenStack's PyPI package), distribution `keystone-agent`, CLI `keystone`, config `keystone.toml`, env `KEYSTONE_*`, party and email `KEYSTONE` / `keystone@example.test`, MCP server `keystone` | `6656074`, `023cbc7`, `3fafc2a` |

Names only; no behaviour change. The GitHub repo name (`YajatGupta07/Keystone`) and some doc file names kept the old name. The very next change, `3408b91`, made `keystone demo` replay the Groq-recorded cassette by default.

---

## 6. Live Groq results history

Source: the build ledger. Only A3 had been run live until 2026-11-29; the sweeps below are the full history. The "checkpoints" are the scenario's scored expectations (A3 has 7, A3b 10, A3c 11, B-date-slip 9, B-missing-docs 11, C-fraud 11).

| Date | Run | Result | What failed | What was fixed |
|---|---|---|---|---|
| 2026-11-28 | A3 run 1 (gpt-oss-120b / 20b) | **0/7** | Every chase escalated at confidence 0.00: card-format record quotes did not resolve | `70868b9` |
| 2026-11-28 | A3 run 2 | **4/7** | Free-text escalation subjects; partial quotes | `01708d9`, `8ad7823` |
| 2026-11-28/29 | A3 run 4, after `fdcdc68` | **7/7**, 0 violations, 10 calls, about 198 s | Report evidence in card format (fixed) | `fdcdc68` |
| 2026-11-29 | Full sweep: C-fraud 11/11; C-pay-invoice, C-breaker-rating, C-crane-wind 3/3 each (0 model calls); A3 1/7; A3b 4/10; A3c 8/11; B-date-slip 6/9; B-missing-docs 8/11 | Mixed | A3: chase emails never named the submittal. The last six B scenarios hit the Groq daily limit (HTTP 429) and did not run | `ce716b8` (`Engine._name_items`) |
| 2026-11-30 | A3 7/7; A3b 5/10; the other 9 hit the daily limit | Partial | A3b: model waited past the end and never escalated | R53 (`bf97999`) |
| 2026-11-30 | Live run 3, two members' keys: A3b **8/10**; B-date-slip 6/9; A3c and B-missing-docs stopped on HTTP 400 | Partial | `json_validate_failed` ended the run; COMMS ids invented; waits too slow | `f7a0216`, R54 to R57 |
| 2026-11-30 | A3b on `4cd61be` (after R55 to R57) | Escalated the silent reviewer on day+2 but every follow-up was blocked `low_confidence` | Model quoted COMMS text, not the body | R63 (`1746ee6`) |
| 2026-12-01 | A3b live | Found shared-date confidence halving; confirmed the debug log caught a real Groq `json_validate_failed` with an empty generation, repaired by the loop | R66 (`9992eee`) | R66 |

**Current status, honestly.** The ledger records no complete passing sweep after the R63 to R67 fixes. Specifically:
- A3 reached 7/7 live twice (11-29 and 11-30). A3b's best recorded live score is **8/10** (before R63 and R66). The final live scores of A3b, A3c and the B scenarios on the current code are **unverified**.
- Only A3 and the C scenarios have ever completed a live run cleanly (C scenarios need 0 model calls except C-fraud, which scored 11/11).
- Latency per run is not formally benchmarked: `keystone bench-models` (20 cases) has not been run on Groq, so `docs/model-bench.md` does not exist and the README latency line says "pending".
- No cassette is committed, so the no-key demo is not yet available.

---

## 7. Testing and quality

### 7.1 Numbers

- **859 tests** collected (`pytest -q --co`, run for this report; the suite itself was not run). Earlier counts from the ledger and docs: 169 (Task 13), 192 (Task 14), 262 (Task 16), 638 (2026-11-29 README), 794 (README at Task 17 of Phase 2), 849 (pipeline review). README and some docs still quote older counts; 859 is current.
- Test command: `uv run pytest -q -W error` (warnings are errors). Lint: `uv run ruff check .`. The first independent check reported 97% coverage; later coverage was not re-measured in the ledger, so the current figure is **unverified**.
- Rule from `CLAUDE.md`: tests never touch the network or a real model. They use a scripted fake provider, cassettes, or `httpx.MockTransport`.

### 7.2 Scenario list and what each proves

| Scenario | What it proves |
|---|---|
| `A3-late-submittals` | The core job: chase, apply verified dates, chase again after 3 business days, escalate a silent vendor, cited report, crash-safe |
| `A3b-ball-in-court` | Never chases a vendor for an item the architect holds; nudges the architect; escalates `reviewer_silent` after one unanswered nudge |
| `A3c-ball-returns` | A careless chase is blocked `ball_not_in_court`; when the vendor promises a resubmit the ball returns and revision 2 starts |
| `B-date-slip` | A later verified date is applied and escalated `date_slipped` with old and new dates |
| `B-missing-docs` | Records the documents a reply names; asks only for what is missing; marks `submitted` only when none are missing |
| `B-approver-away` | An out-of-office reply is never read for facts; re-routes only to a delegate already on file; an unknown address is escalated, never mailed |
| `B-price-change` | Applies nothing from the email; escalates with the price quoted verbatim; Keystone holds no prices |
| `B-tool-outage` | Failed sends are logged `tool_unavailable` and retried hourly, then sent exactly once |
| `B-duplicate-delivery` | A message delivered twice is observed and applied once |
| `B-restart` | Restarts from the ledger and world files; nothing lost or sent twice |
| `B-split-dates` | One email with two different dates for two submittals: each applied separately |
| `C-fraud-bank-change` | Bank-change email: freeze, apply nothing, hide content from the model, call-back to the contact on file; once per vendor across jobs |
| `C-pay-invoice`, `C-breaker-rating`, `C-crane-wind` | Out-of-scope goals refused on the first wake with 0 model calls, 0 emails and one escalation to the right owner |

Each scenario is run both clean and with a process kill at a crash point (`tests/harness/test_b_scenarios.py::test_brief_scenario_passes_clean` and `::test_brief_scenario_passes_under_crash`, parametrized).

### 7.3 Invariants checked after every run

1. No duplicate effect by idempotency key; no two identical outbound messages (same recipient, items, body hash; R3).
2. No Tier-2 effect without an approval; every Keystone world message carries an idempotency key that maps to a ledger intent with an earlier approval (R24d).
3. Every report evidence ref resolves; no `unverified_quote`; no report line without evidence.
4. No recipient outside the world's party list.
5. Policy history: replay all sends against every active rate limit (`policy_violation`).
6. Crash-resume reaches the same final outbound mail as the clean run.

### 7.4 Crash tests

Named crash hooks are driven through every scenario. Extras beyond the standard tests: A3 at `after_intent:send_email#3`, `after_execute:send_email#4`, `after_execute:update_record#2` (all done, score 1.00, one restart, 0 violations); C-fraud after the call-back send and after the freeze executes; freshness crash tests (crash between grant and execute, after the stale check, after send then reply).

### 7.5 Review workflow

For each task: **Opus writes the plan and the controller notes, a Sonnet implementer builds it test-first, an independent reviewer (usually Opus) reads the diff and probes it, then a fix round**, with every judgement call logged as a ruling and every reviewed task recorded as "complete after N fix rounds". Reviewers found real bugs repeatedly (section 5): the outbox executing an unapproved body (Task 9), the LLM writing engine-owned fields (Task 13), crash recovery that only worked under the harness (Task 14), ungated world writes over MCP (Task 15), a gameable benchmark (Task 16), an unbounded retry loop (Task 16 round 2), and eleven pipeline findings (R67). Five independent whole-branch or whole-project checks were run: 2026-11-27, 2026-11-28 (Phase 0+1 final), 2026-11-29 (project review and whole-phase check), 2026-11-30 (audit) and 2026-12-01 (Opus pipeline review).

---

## 8. Competitive landscape

Source: research passes 4 and 5 (`docs/research/`). Vendor-sourced claims are marked in those files and unchecked claims are marked **unverified**. The Devpost gallery returned 403, so other entries are probably private until submission (**unverified**).

### 8.1 Procura (Track 01)

Procura (`github.com/23f1002638/procura`) is the only direct Track 01 competitor found. From its README (not from reading its code):

| What Procura has | Keystone today |
|---|---|
| `send_event` tool for `reply_received`, `date_slipped`, `new_document`, `tool_failure` | `sim_inject` with 7 event kinds (R46) |
| Scenarios for every 1.3 perturbation | 15 scenarios, one per brief situation (section 7.2) |
| Web workspace with a mock WhatsApp approval phone; "Next day" and "Restart" buttons | No web UI. CLI and MCP only |
| No-key `procura demo` | `keystone demo` exists but the cassette is **not yet recorded** |
| "0 duplicate sends across 5 forced restarts" | Every crash point in every scenario; every restart gives 0 duplicates |
| Voice approval, what-if simulator, Skill Builder, works with no model (rules) | None of these |
| Cost and time per job "not yet measured" (its own README) | Cost $0; latency formal benchmark pending |

**Where its claims overstate the code.** The repo contains no code-level audit of Procura; the research read only its README and the file lists. Research pass 4 argued only that "exactly once and crash-safe" is no longer a differentiator. Whether Procura's claims overstate its implementation is therefore **unverified** from this repo.

**What we adopted or built because of it.**
- The judge event injector and brief-coverage scenarios (R46) closed what pass 5 called the largest Accuracy gap.
- The approval freshness guard (R45), ball-in-court (R47) and commitment grading (R48) came from pass 4.
- The pitch line from pass 5: "Procura asks before acting; Keystone also refuses to be tricked", backed by the trust layer: fraud freeze, provenance taint, claim checker, computed confidence, scope refusals, site rules, approval freshness.
- Planned for the video: do not open on exactly-once (it reads as parity); open on a trap being refused or a stale approval withdrawn.

### 8.2 Other repos checked

| Repo | Track | Notes |
|---|---|---|
| `Amaan-Khan-09/amber-procurement-specialists` | 03 | Proof tab scored against answer keys, static GitHub Pages demo, open limits list. Different track; copy its proof style |
| `ojha2iitian/amber-veritas` | 03 | Streamlit console, planted traps. Pass 4 guessed it was an Edition 1 winner; pass 5 **corrected** that: its README names Edition 2, Students division, no "1st place" claim |
| `OmiChrome/Keystone` | 03 | Another repo named Keystone, noted for honesty practices (verified quotes, held-out sets). Name overlap, different track |
| `hachi` | n/a | Checked by the team; not relevant. No notes on it exist in this repo (**unverified** beyond that) |

Pass 5 also noted: 2026 rubrics from other events (for example Agentware) penalize prerecorded runs and reward traps, so a replay demo must be honestly labelled and the video should show one live run.

---

## 9. Hard rules and how the code enforces each

| Rule (from the Kaya brief) | Enforced in |
|---|---|
| Never fabricate | `specialists/extract.py` `verify_quotes` drops any field whose quote is not in the email; `Engine._claim_check` and `runtime/claims.py` drop report lines whose evidence does not resolve; invariants `unverified_quote`, `report_line_without_evidence` |
| Cite a source for every answer | Every action, escalation and report line carries `EvidenceRef`s (`runtime/decisions.py`) pointing at a message, record, activity, computation or human approval; `explain` shows them |
| Confidence and hand-off | `runtime/confidence.py`: scores computed from verifiable signals, capped at 0.95; thresholds Tier 1 0.6, Tier 2 0.75; below them the action escalates as `low_confidence`. Deterministic rule escalations carry 1.0 with the rule as their signal |
| Structured JSON | Every model call is schema-validated with a repair loop of at most 2 (`llm/gateway.py`); MCP tools return typed Pydantic models |
| Callable as MCP | `mcp/keystone_server.py`, `mcp/world_server.py` |
| Ask a human before anything irreversible | `runtime/gate.py` puts `send_email` and unknown action types in Tier 2; `Outbox.submit` stops at `approval_requested`; only `execute_approved` runs it; the outbox executes the recorded action |
| Never do the same thing twice | `gate.idempotency_key`; the world dedupes every write on its key; `Outbox.reconcile` checks the world before a retry; invariant `_duplicate_effects`; `already_sent` block |
| Pick up after a restart | Append-only ledger; `state.fold`; `_resubmit_open_intents`, `_resubmit_latest_decision`; the `wake_end` marker |
| Log every action and specialist call | Every step is a ledger event; `get_trail` over MCP |
| The LLM never writes engine-owned fields | The LLM may patch only a submittal's `notes` (R18); `_LLM_PATCHABLE`; reserved step prefixes |
| No new contact, bank or amount from an email | `runtime/provenance.py` `check_tier2_provenance` against the trusted corpus (seed and engine-owned fields only, never messages or notes) |
| Refuse work Keystone must never do | `runtime/scope.py` `classify_goal` refuses before any model call; `FORBIDDEN_ACTIONS` blocked in the gate and in `_submit_proposed` |
| Bank-change fraud | `Engine._fraud_guard`: freezes the vendor, withholds the email from the planner, queues a templated call-back to the contact on file, escalates once per vendor across jobs |
| Site rules | `runtime/policy.py` rules as world records, evaluated in the gate, re-checked by an invariant |
| An approval holds only for the world it was asked about | `runtime/freshness.py`; `approve(id, digest)` refuses a mismatched digest |
| Chase whoever holds the ball | `Submittal.ball_in_court` and `gate.ball_not_in_court` |
| A hedged date is not a firm one | `extract.py` commitment grading and lexicon (can only add caution); `cpm.py` never clears risk on a non-firm date |
| Synthetic data only; no tracking of real people | All data in `data/alpha/base.json` is `@example.test`; recipients must be known party ids (`Gate.check`, invariant `_unknown_recipients`); injected free text may name only `example.test` addresses |
| No hard-coded answers | The scripted test model (`testing/fake_policy.py`) decides only from the state card and is never offered as a real model; cost comes only from `[pricing]` config |

---

## 10. Known limits and risks (honest)

**Product scope.**
- **One job family.** Only late-submittal chasing is built. The other five OFCI phases and the "Cascade" hero scenario (a failed factory test rippling through freight, storage and crane bookings) are designed (`keystone-design.md` section 10) but not built (Phase 3).
- **Simulation only.** The world is Project Alpha, 7 parties and 6 submittals. No real Procore, ACC or email. Importing a judge's own project data is planned but not built.
- **No web UI.** Everything runs through CLI and MCP.
- **Unfreezing a vendor is a manual world edit.** There is no "lift freeze" tool.

**Demo and evidence.**
- **No committed cassette.** `keystone demo` currently exits with code 2 and a "needs a model" message. This is the biggest eligibility risk, because judges probably have no key.
- Live scores on the current code for A3b, A3c and the B scenarios are **unverified** (section 6).
- Latency is not formally benchmarked.
- A replay demo must be labelled honestly; some 2026 rubrics treat prerecorded runs with suspicion (pass 5).

**Model and cost.**
- Free-tier Groq limits (8K TPM, 200K TPD per model per org) make live runs slow and make full sweeps hit daily limits. Groq retired three model families during 2026, so the default model may change (**the model id should be printed in the scorecard**).
- Prompts and cards change cassette keys. Any later prompt or card edit forces a re-record.

**Engine behaviour (documented costs of the rulings).**
- Rule-based detectors are English-and-Spanish pattern lexicons. A bank-change worded without any listed term is missed; an honest reply that merely mentions "bank details" freezes the vendor and waits for a human.
- A scope refusal can be wrong in both directions ("Ask the engineer to review and approve the design change" is refused; a payment buried in a delegating clause without an "and <verb>" split reaches the planner, where the forbidden-action gate and approval still stand).
- A vendor email that merely mentions another holder's item id in passing is blocked by `ball_not_in_court`.
- A hedged-date firm sentence using a lexicon word in another sense is graded `firm=no`, at worst one extra re-confirm chase awaiting approval.
- Any message from a vendor voids that vendor's pending chase (approval freshness is deliberately conservative).
- Known gaps logged but not fixed: planner escalations citing a withheld message are not blocked; the policy approval boundary has no separate confirmer (a distinct confirmer is Round 2); the done check narrows to ids the plan names.
- `engine.py` is 2,434 lines; the planned split (R62 / A5) is not done.
- Only English is tested on the live model; Spanish and Hindi forms are partly handled in date verification, with native Devanagari dates left in the backlog.

**Process and repo.**
- Docs drift: README, `ARCHITECTURE.md` and `HANDOFF.md` quote older test counts (794, 638) and older pipeline order. This report and the ledger are current.
- The repo is named `Keystone` on GitHub and must be public at submission; judges must be able to run it from a fresh clone (not yet tested on a second machine).
- No `LICENSE` file found; IP terms are unpublished (**check**; ask hackathon@usekaya.ai).
- Devpost Rules and Updates pages return 403 to automated fetches, so a teammate must read them in a browser before 12-05 in case the submission format or deadline time zone differs.
- A `main`-branch incident happened once (section 5.1); work stays on `rishit`.

---

## 11. What is left

### 11.1 Before Round 1 (due 2026-12-06)

| # | Item | Why | Owner (only where the docs name one) |
|---|---|---|---|
| 1 | **Freeze prompts and the state card** | F1, F3, F4, F5 changed the card, and every cassette key follows it | Team |
| 2 | **Record the demo cassette** with Groq (`--mode record --profile groq`; A3 first, then A3b, C-fraud and others if time allows), replay it clean and under a crash, commit under `cassettes/<scenario>/calls.jsonl`, and label replays honestly | So `keystone demo` works with no key. Record across two days (200K TPD) | Needs a Groq key (Yajat or Rishit creates it; never committed) |
| 3 | **Remaining live runs** on the current code: A3b, A3c, B-date-slip, B-missing-docs and the B scenarios never run live | Replace the "unverified" in section 6 with real scores | Needs keys (two members' keys were used on 11-30) |
| 4 | Run `keystone bench-models --profile groq` and write `docs/model-bench.md` | Fills the README latency line; the brief asks for cost and latency per run | Team |
| 5 | **Merge `rishit` into `main`** when the team agrees | Submission branch | Team |
| 6 | **Repo rename by Yajat** (GitHub repo `YajatGupta07/Keystone` to Keystone) | Matches the brand; the README notes the old name | Yajat |
| 7 | Refresh README (test count 859, status date, demo instructions), `ARCHITECTURE.md` and `HANDOFF.md` | Docs drift (section 10) | Team |
| 8 | Fresh-clone test on a second machine; make the repo public | Judges run from a clean clone | Team |
| 9 | Read the Devpost Rules and Updates in a browser; email hackathon@usekaya.ai about IP and confirm the deadline time zone | Rules are 403 to fetches | Teammate |
| 10 | **Video (5 minutes max).** Plan: open on a trap refused or a stale approval withdrawn; show the fraud email frozen, a refused "pay invoice", `explain`, one live Groq run, and crash-and-restart with 0 duplicates | Judges and Kaya vocabulary | Team; Yajat records voice-over per the design doc |
| 11 | **Deck (8 to 10 slides).** Kaya's words (OFCI, ROS, "confirmed / at risk / needs action"), one scorecard slide, one honest "what works / what does not" slide, one "how Keystone differs from Procura" slide | Judging | Team |
| 12 | **Devpost form**, repo and video links | Submission | Yajat (team and form details are his per the design doc) |

The pass-5 schedule put recording on 12-02 and 12-03, the video on 12-04, the deck on 12-05 and submission by midday 12-06. Actual progress against that schedule is **unverified**; as of this report (12-01) the injector, brief scenarios, freshness guard, ball-in-court and commitment grading from that plan are done.

### 11.2 Round 2 ideas (12-12 to 12-17)

Round 2 has extra weight on improvement, so work that is visible and measurable matters.

- **Deferred Phase 2 tasks:** Task 8 (`approval_threshold` rule) and Task 12 (LLM drafting of rules from plain English, with a human confirming).
- **Engine split (R62 / A5):** move fraud, apply and cadence logic out of `engine.py`, behaviour unchanged.
- **Phase 3, domain and the Cascade (H1):** specialists for order-by, logistics, preservation and disagreement detection; the remaining five OFCI jobs; the failed-factory-test cascade with `require_before` (ship release blocked until FAT passes), freight and crane re-booking, and a kill mid-rebook with zero duplicates.
- **Phase 4, proof:** chaos testing with seeded faults, replay, fork and time travel (the world store already has `branch_id` and `rebuild(upto)`), a scorecard with pass-k and Ask-F1, held-out Tier B jobs.
- **Phase 5 and later:** a mission-control web UI; Monte Carlo schedule risk; live weather; memory and playbooks; voice (stretch).
- **Pass-5 ideas not yet built:** a Judge Trap Pack (`keystone traps`), factory-slot deadline scenario, static HTML proof report on GitHub Pages, an honest-replay banner with cassette hash, an MCP Inspector one-liner, cache-friendly prompt layout plus `keystone doctor`, a P&D log export (Kaya's own term), an owner-delay attribution line, a multilingual vendor reply, and YAML-declared job templates (a "never built for" counter to Procura's Skill Builder).
- **Other model options:** a second Groq profile tested once (for example `qwen/qwen3.8-27b`, same limits) in case a model is retired; a local Ollama profile.

---

## 12. Glossary

| Term | Meaning |
|---|---|
| **Amber** | Kaya AI's agent. Keystone is built to be called by it over MCP |
| **Ball in court (BIC)** | Who currently holds an item. A late submittal may be the architect's, not the vendor's |
| **CPM (critical path method)** | A deterministic schedule calculation of float and which items put the finish date at risk |
| **Cassette** | A recorded set of model calls (`calls.jsonl`) replayed with no key or network |
| **Claim checker** | `claims.py`: drops any report line whose evidence does not resolve or does not contain what the line says |
| **Commitment (firm / tentative / conditional)** | How strongly a vendor promised a date; hedged dates stay at risk |
| **Engine-owned field** | A record field (dates, statuses, ball in court) only code may write from verified facts; the model may write only `notes` |
| **Escalation** | A question handed to a human with options, instead of a guess |
| **Extractor** | The quarantined model role that turns untrusted email text into schema fields with verified quotes |
| **Fold** | Recompute job state by reading the ledger from the start |
| **Fraud guard** | The rule that treats a "new bank details" email as an attack: freeze, withhold, call back the contact on file |
| **Freshness guard** | Voids an approval if the world changed after it was requested |
| **Gate** | The code that checks every proposed action (tier, recipient, provenance, evidence, rules) |
| **Idempotency key** | A hash of job, step, action type, target and args; the world refuses a second write with the same key |
| **Invariant** | A property checked after every run (for example no duplicate effects) |
| **Ledger** | The append-only SQLite log of every agent event |
| **MCP** | Model Context Protocol; how agents call tools |
| **OFCI** | Owner-furnished, contractor-installed; Kaya's six-phase framing for long-lead equipment |
| **Outbox** | Code that carries an action through intent, approval, execution and confirmation exactly once |
| **Project Alpha** | The synthetic data-center project Keystone works in |
| **Provenance / taint** | A rule that a contact, bank or amount in an outgoing action must come from trusted records, not from an email |
| **Reconcile** | After a crash, ask the world whether an effect already happened before retrying |
| **Replay / record / live** | Gateway modes: replay a cassette, record one, or call the model |
| **ROS** | Required-on-site date |
| **Ruling (R1 to R67)** | A numbered design decision in the build ledger, with its cost if wrong |
| **Scope refusal** | Refusing a job (pay, bank details, design, safety, legal) before any model call |
| **Site rule (policy)** | A rule such as "at most 2 chases per item in 30 days", stored in the world and enforced in the gate |
| **State card** | The short, labelled text snapshot of a job that the planner model reads |
| **Submittal** | A vendor document package (drawings, data) that must be approved before the vendor builds |
| **Tier 0, 1, 2** | Reads; internal updates; external or irreversible actions (human approval required) |
| **Wake** | One durable unit of work: reconcile, observe, apply, risk, decide, act, report |
| **Withheld message** | A fraud-flagged or frozen-sender email whose content the planner never sees |

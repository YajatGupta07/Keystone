> Historical snapshot (2026-12-01). Current: docs/KEYSTONE-EXPLAINED.md.

# Keystone: the complete project overview (basics to advanced)

Start with docs/KEYSTONE-FOR-EVERYONE.md (the complete plain-language guide)

*Written 2026-11-28; refreshed 2026-11-29 at commit `e23e068` on branch `rishit` (Phase 2 Tasks 1–7, 11 and 14–17 done). Counts and the R68–R72 coverage were updated on 2026-12-01 to match the code (1045 tests, 23 scenarios).*
*For Rishit and Yajat. It explains what Keystone is, how every part works, everything built so far, and every task that remains.*

---

## Part 1: The basics

### 1.1 The hackathon
- **Event:** the Kaya AI Grand Challenge (Edition 2), on Devpost.
- **Our entry:** Track 01, challenge **1.3 "Work that takes days"**, Students division. The team is Rishit and Yajat Gupta (2–4 members are required).
- **Dates:**
  - Round 1 submission: **Sun 2026-12-06**.
  - Top 10 announced: 2026-12-12.
  - Finale in **Mumbai**: 2026-12-17.
- **Judging weights:** Accuracy 40, Customer value 30, Trust 20, Build quality 10.
  - Round 1 judges are the Kaya team plus Edition 1's winners.
  - They **run the agent themselves** on realistic examples.
  - A missing repo or video makes an entry ineligible.
  - A fabricated vendor, product or model number is "heavily penalized".
- **The 1.3 brief, in short:** build an agent that owns a job for days. The input is "a stream of events over simulated days": late replies, dates slipping, missing documents, tool failures, an approver on leave, a price changing after the quote, being stopped and restarted. The agent must:
  - ask a human before anything irreversible;
  - never do the same thing twice;
  - pick up after a restart;
  - log every action;
  - never make anything up, and cite a source for every answer;
  - give a confidence for every answer and hand off when unsure;
  - speak structured JSON;
  - be callable as an MCP server.

  It should also "take on jobs it was never built for".

### 1.2 What Keystone is, in one paragraph
Keystone is a **durable, job-owning agent for long-lead data-center equipment procurement**. You give it a job in plain English, for example *"Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk."* It then works the job for weeks of simulated time:
- it plans the job;
- it emails vendors, but only after a human approves;
- it reads their replies, keeping only facts whose quotes appear word for word in the email;
- it updates the submittal log;
- it computes schedule risk with an exact critical-path model;
- it reports back with a cited source for every line.

It survives crashes, tool outages and duplicate deliveries, and **it never sends the same email twice.**

**What it covers of the Kaya challenges** (each line points at code):
- **1.1 production** (chase late submittals, update the log, report schedule risk): the A3 path, `A3-late-submittals` and the `B-*` scenarios.
- **1.2 procurement** (order a switchgear package within a date and budget): the conductor `procure_package` (`Engine._run_procure`, `specialists/procure.py`, `runtime/procure.py`) with disagreement checks. Scenarios `C2-procure-switchgear`, `C2-procure-disagreement`, `C2-over-budget`.
- **1.3 work that takes days** (our entry): the durable core, trust layer and brief scenarios above, plus "jobs it was never built for": playbooks chosen by rule (`G-*`, R72a), jobs composed from whitelisted specialists, approved once and learned (`P-compose-unseen`, R72d), and a routing eval (`keystone eval-routing`, R72e).

### 1.3 The simulated world: Project Alpha
Everything runs inside **Project Alpha**, a synthetic data-center project. The seed (`data/alpha/base.json`) holds:
- 7 parties: vendors such as Volta Switchgear, Dynagen, Polar and Steady, plus internal people;
- 6 equipment items;
- 9 schedule activities;
- 6 submittals.

Every email address is `@example.test`, and every name and price is fictional (hard rule 8). Scripted vendor characters ("NPCs") reply on a virtual clock according to a scenario file.

### 1.4 Key words you must know
| Word | Meaning |
|---|---|
| **Job** | One goal Keystone owns until it is done, for example A3 "late submittals". |
| **Wake** | One durable unit of work: Keystone wakes up, does everything it can, records it, and goes back to sleep until a timer, an email or an approval. |
| **Ledger** | An append-only SQLite log of every event the agent produces (`ledger.db`). Nothing is ever edited or deleted. |
| **Fold** | A pure function that rebuilds the job's whole state by replaying the ledger. There is no other mutable job state, so a restart is just "read the ledger again". |
| **World** | The simulated systems of record: mail, submittals, schedule and contacts. It is also event-sourced (`world.db`). |
| **Tier** | How dangerous an action is. Tier 0 reads, Tier 1 internal updates, Tier 2 external or irreversible actions (emails), which need human approval. Unknown action types are Tier 2. |
| **Gate** | The single choke point in code (`runtime/gate.py`) that classifies and blocks actions. |
| **Outbox** | The exactly-once machine: intent → approval → execute (with an idempotency key) → confirm, plus reconcile after a crash. |
| **Idempotency key** | A SHA-256 of (job, step, action type, target, args). The world refuses a second write with the same key, so a retry can never duplicate an effect. |
| **Reconcile** | After a crash, Keystone asks the world whether an effect already happened before retrying it. |
| **State card** | The text summary of the job that the planner model reads each wake. |
| **Planner / Extractor** | The two model roles. The planner decides the next actions; the extractor reads a vendor email into structured facts. |
| **Cassette** | A recording of real model calls (`cassettes/<scenario>/calls.jsonl`), so a run can be replayed with no key and no network. |
| **Scenario** | A YAML script of a simulated world: start time, vendor behaviours, faults, crash points, checkpoints. |
| **Checkpoint** | A pass/fail check on the outcome of a scenario run (for example "S-262300-01 promised_date == 2027-01-15"). |
| **Invariant** | A property that must hold after any run, crash or not (for example "no idempotency key on two messages"). |
| **Escalation** | A question handed to a human, with options, evidence and confidence. |
| **Ruling (Rn)** | A logged design decision in `docs/handoff/build-ledger.md`. We are at R49. |

---

## Part 2: How it works (intermediate)

### 2.1 The architecture
```
Harness (virtual clock, scripted vendors, faults, crash points)
        │ world events                        │ wakes
Project Alpha WORLD (event-sourced SQLite) ◄──► KEYSTONE runtime (append-only ledger)
                                                   │
                       planner + extractor models via the LLM gateway (Groq / Ollama / cassette)
                                                   │
                         MCP servers: `keystone` (job API) and `alpha-world` (systems of record)
```

### 2.2 The life of one wake (`Engine.wake` → `Engine._run`)
1. **Scope check** (Phase 2). On the first wake the goal is classified. An out-of-scope goal (pay an invoice, change a design value, a safety go-ahead, bank details, legal) is refused here, with no model call and no mail.
2. **Reconcile and finish half-done work.** It reconciles with the world, finishes intents a dead process left "recorded" or "approved", retries approved work that failed on a tool outage, and finishes the latest decision's actions that a crashed wake never submitted.
3. **Observe new mail.** Each new vendor email goes through the quarantined **extractor**. Every field must carry a verbatim quote, and fields whose quote is not in the email are dropped (`verify_quotes`). Phase 2 additions:
   - the reply's confidence is computed once, here, and stored;
   - instruction-injection, bank-change, auto-reply and price-change signals are detected in code.
4. **Guards** (Phase 2). A bank-change request freezes the vendor; nothing from that email is applied, and the only reply is a templated call-back to the contact on file, which waits for approval. An out-of-office auto-reply is never read for facts (it is re-routed to a delegate on file, or escalated). A price change is escalated, never accepted.
5. **Apply verified facts.** Statuses and dates change only from verified vendor facts, through engine-owned Tier-1 updates. The LLM may only patch a submittal's `notes` (hard rule 7). A later date after a promise is escalated as `date_slipped`; a partial submittal triggers a request for only the missing documents; a hedged date ("targeting") is applied as `firm=no` with a re-confirm wake; a resubmit promise brings the ball back to the vendor.
6. **Compute risk** with the deterministic critical-path model (`specialists/cpm.py`). The at-risk list never comes from the LLM.
7. **Ask the planner** what to do next. It reads the state card and returns schema-validated JSON (actions, waits, escalations, report), with a repair loop of at most 2.
8. **Escalations first, then actions.** Every action goes through an engine guard, confidence scoring, the gate (scope, recipient, ball-in-court, target, provenance, evidence, policy), then the outbox. Tier 2 stops at "awaiting approval", and at approval the world is re-checked: if the vendor replied meanwhile, the action is voided as `approval_stale` and re-planned.
9. **Claim-checked report**, only when the job is truly done. Every line must cite evidence that really contains what the line says.
10. **`wake_end` marker** (an `engine_note`). A wake with neither this nor a `wake_error` died, and the next wake finishes its work.

### 2.3 Why it never sends twice (the exactly-once argument)
- Every action has an idempotency key built from its content, not from time.
- The world deduplicates every write on that key.
- The outbox writes the **intent** to the ledger *before* acting, and **confirms** after.
- After a crash, `reconcile` asks the world "did key K already happen?" before any retry.
- An approved action is executed exactly as recorded. It is not re-planned, and site rules are not re-evaluated at execute time. The freshness check may void it (nothing sent), but never one the world already did, even in a torn half-sent state (`Outbox._world_done`).
- The harness proves it: invariant `_duplicate_effects`, plus crash tests such as `--crash-at after_execute:send_email#2`, which kill the process right after the 2nd email, restart it and check that nothing repeats.

### 2.4 The model layer (zero budget)
- `llm/gateway.py` calls any OpenAI-compatible endpoint. It validates JSON against a schema with a repair loop of at most 2, and honours rate limits and `retry-after`.
- **Default online:** the Groq free tier, planner `openai/gpt-oss-120b`, extractor `openai/gpt-oss-20b`, key in `GROQ_API_KEY`. **Local alternative:** Ollama `qwen3:14b` / `qwen3:8b`.
- **Record/replay cassettes:** a judge with no key runs `keystone demo` and replays the recorded calls. Keystone never falls back to canned answers.
- **Tests never use a real model** (hard rule 9). They use `FakeProvider` and a test-only scripted policy, `testing/fake_policy.py`, which decides only from the state card.

### 2.5 Interfaces
- **CLI** (`keystone`): `run <scenario> [--profile groq] [--crash-at ...]`, `demo`, `serve`, `serve-world`, `bench-models`. Exit codes:
  - 0 = all checkpoints pass;
  - 1 = something failed;
  - 2 = needed a model it could not reach.
- **MCP server `keystone`:** `start_job`, `job_status`, `list_approvals` (with digest), `approve(approval_id, digest?)`, `reject`, `get_trail`, `get_report`, `override_scope`, `explain`, `list_refusals`, `list_policies`, `set_policy`, `confirm_policy`, plus simulation control (`sim_list_scenarios`, `sim_load_scenario`, `sim_advance`, `sim_status`, `sim_kill_and_restart`, `sim_inject`).
- **MCP server `alpha-world`:** the simulated mail, submittals, schedule and contacts. It is read-only unless `--world-writes`.
- Both use stdio, or streamable HTTP with `--http`. All state lives in the Host, because MCP is stateless (hard rule 5).

### 2.6 The nine hard rules and where the code enforces them
| # | Rule | Enforced by |
|---|---|---|
| 1 | Never fabricate | `extract.verify_quotes`; `claims.check_report` drops ungrounded lines; invariants `unresolved_report_ref`, `unverified_quote`, `report_line_without_evidence` |
| 2 | Escalate instead of guessing, with confidence | `confidence.py` computed scores and per-tier thresholds; escalations everywhere a rule fires |
| 3 | Cite sources | every action, escalation and report line carries `EvidenceRef`s |
| 4 | JSON in and out | the gateway's schema validation and repair loop; Pydantic models on MCP |
| 5 | Callable over MCP | `mcp/keystone_server.py`, `mcp/world_server.py` |
| 6 | Tier-2 actions gated | `gate.py` and `outbox.submit` stop at approval |
| 7 | The LLM never writes engine-owned fields | `_LLM_PATCHABLE = {"notes"}`; `engine_owned_field` blocks; reserved step prefixes `apply-` / `freeze-` / `callback-` / `docs-` / `reroute-` |
| 8 | Synthetic data only, no hard-coded prices | `@example.test` seed; cost only from `[pricing]` in config |
| 9 | Tests never touch the network or a real model | FakeProvider, cassettes, MockTransport |

---

## Part 3: The code, module by module (~15,500 lines of Python)
| Area | File | What it does |
|---|---|---|
| World | `world/store.py` | Event-sourced SQLite store with `branch_id` (forks), WAL journal |
| | `world/models.py`, `seed.py` | Pydantic entities (Party now has `bank_ref`, `remit_status`); the seed loader |
| | `world/service.py` | The typed tool surface (mail, records, schedule, contacts) with fault injection and dedupe on idempotency key; protected fields |
| | `world/npc.py` | Scripted vendors that reply per the scenario |
| Runtime | `runtime/ledger.py` | Append-only event log, cached reads, `EventKind` (incl. `engine_note`, `policy_eval`) |
| | `runtime/state.py` | `fold` → `JobState` (intents, waits, escalations, report, `refused`, status) |
| | `runtime/gate.py` | Tiers, `idempotency_key`, checks: recipients, targets, evidence, provenance, forbidden actions, policy |
| | `runtime/outbox.py` | Exactly-once intent → approval → execute → confirm, plus reconcile |
| | `runtime/planner.py` + `prompts/` | Builds the state card (trust labels, withheld fraud lines, `remit=frozen`) and calls plan/decide |
| | `runtime/engine.py` (~2,000 lines) | The wake loop and all engine logic, incl. the fraud, away and price guards, missing docs, ball-in-court and re-confirms |
| | `runtime/claims.py` | **Phase 2.** `EvidenceResolver`, `check_report`, grounding |
| | `runtime/confidence.py` | **Phase 2.** Computed confidence, thresholds 0 / 0.6 / 0.75, LLM cap 0.95 |
| | `runtime/provenance.py` | **Phase 2.** Sensitive tokens, trusted corpus, Tier-2 provenance check, instruction and bank-change signals |
| | `runtime/scope.py` | **Phase 2.** Out-of-scope goal classifier, forbidden action types |
| | `runtime/policy.py` | **Phase 2.** Site rules: `rate_limit`, `require_before` (R44) |
| | `runtime/freshness.py` | **Phase 2.** Approval freshness: `snapshot`, `stale_reasons` (R45) |
| | `runtime/jobspec.py`, `playbooks.py` | **R68, R72.** The router (`route_goal`, `route_job`), the compiler (`compile_job`, `resolve_job`), `JobSpec`, playbooks loaded from `playbooks/*.yaml` |
| | `runtime/procure.py`, `compose.py`, `orchestrator.py` | **R72.** `reconcile` (disagreement checks), the plan text and records of a composed job, the specialist registry |
| | `runtime/explain.py` | **Phase 2.** Read-only `explain` and `list_refusals` (R49) |
| Specialists | `specialists/cpm.py` | Deterministic critical-path schedule risk |
| | `specialists/procure.py` | **R72b.** `find_vendors`, `parse_quote`, `compare_bids`, `spec_check`: deterministic, every value quote-verified |
| | `specialists/extract.py` | Quarantined reply extractor with quote verification, multilingual date checks, commitment lexicon (R48) |
| Harness | `harness/clock.py`, `scenario.py`, `faults.py` | Virtual clock with business days, scenario YAML, fault rules |
| | `harness/simulation.py` | The one shared loop used by CLI, MCP and tests; crash and restart |
| | `harness/inject.py` | The judge event injector behind MCP `sim_inject` (R46) |
| | `harness/runner.py`, `invariants.py`, `checkpoints.py` | Run a scenario, check invariants and checkpoints, print the scorecard |
| LLM | `llm/gateway.py`, `cassette.py`, `bench.py`, `routing_eval.py` | Model calls, record/replay, the model benchmark |
| Interfaces | `host.py`, `mcp/*`, `cli.py` | Host process, MCP servers, CLI |
| Test-only | `testing/fake_policy.py` | A scripted planner/extractor for tests. **Never offered as a real model** |

**Scenarios (23 on 2026-12-01; now 40):** `A3-late-submittals`, `A3b-ball-in-court`, `A3c-ball-returns`, `B-date-slip`, `B-missing-docs`, `B-approver-away`, `B-price-change`, `B-tool-outage`, `B-duplicate-delivery`, `B-restart`, `B-split-dates`, `C-fraud-bank-change`, `C-pay-invoice`, `C-breaker-rating`, `C-crane-wind`, `C-unsupported-crane`, `G-po-ack`, `G-closeout-docs`, `H1-fat-cascade`, `C2-procure-switchgear`, `C2-procure-disagreement`, `C2-over-budget`, `P-compose-unseen`. All pass with the fake model (1.00, 0 invariant violations).
**Tests (2026-12-01; now 1753):** 1045 (`pytest -q -W error`) across world, runtime, specialists, harness, llm, mcp and cli.

---

## Part 4: Everything done so far

### 4.1 Phase 0+1, the durable core (Yajat's build, 17 tasks)
Plan: `docs/superpowers/plans/2026-11-27-keystone-phase0-1-durable-core.md`.
1. **Scaffold, config, CLI shell:** uv, Python 3.12 pinned, `keystone.toml`, typer CLI.
2. **Virtual clock and business days:** deterministic time; `add_business_days`.
3. **Event-sourced world store:** SQLite with branches (enables fork / time travel later).
4. **Seed data and loader:** Project Alpha.
5. **Faults and the WorldService tool surface:** tool outages on a schedule; typed tools.
6. **Scenario format and scripted NPCs:** YAML scenarios; vendors that reply late, go silent or send duplicates.
7. **Agent ledger and job-state fold:** the append-only log and `fold`.
8. **LLM gateway with cassettes:** schema-validated JSON, repair loop, record/replay.
9. **Tier gate and exactly-once outbox:** the core of "never twice".
10. **CPM and submittal schedule risk:** exact critical path.
11. **Reply extractor with quote verification:** facts only with verbatim quotes.
12. **State card, planner and decide:** the prompts and the card.
13. **Engine wake loop:** ties it all together, with crash-safe resume.
14. **Harness runner, invariants and checkpoints:** the scorecard.
15. **Host and MCP servers:** `keystone` and `alpha-world`.
16. **CLI, model bench and the first real recording:** steps 1–3 done. A3 has been run live on Groq (0/7 → 7/7 after four fixes; see `docs/walkthroughs/phase-2-trust.md` §16). **Still to do: record and commit the A3 cassette and the bench numbers.**
17. **README and walkthrough:** done in this session (README rewrite; `docs/walkthroughs/phase-0-1.md` follows one chase email through the code and answers 5 likely judge questions).

**Result:** A3 runs end to end and scores 7/7 checkpoints with 0 invariant violations, both clean and when killed and restarted mid-send.

### 4.2 This session, before Phase 2
- **Hackathon research** from the Devpost pages: rules, judging, dates, eligibility risks.
- **Windows setup** on Rishit's PC: uv install, Python 3.12, and a fix for 9 Windows-only test failures (TOML backslash paths, cp1252 encoding).
- **Branch `rishit`** created; nothing is pushed to `main`.
- **Whole-code review (12 commits, rulings R35–R37):**
  - A permanent failure retried hourly forever; it now escalates once.
  - A "submitted" claim with no verified quote was applied; it no longer is.
  - An unknown approved action was confirmed as a no-op; it now fails.
  - Two Spanish dates weren't caught as ambiguous; they are now.
  - A torn cassette line corrupted later reads; it is now dropped.
  - Speed: a WAL journal plus a ledger cache. The test suite runs about twice as fast and an A3 run went 0.86 s → 0.26 s.
- **Research pass 3** (`docs/research/research-pass-3.md`): 18 ranked feature ideas, demo tactics, rule risks.
- **Phase 2 plan** (`docs/superpowers/plans/2026-11-28-keystone-phase2-trust.md`): 13 tasks with a cut line. Its rulings were renumbered +3 (plan R35 → ledger R38) because the review used R35–R37.

### 4.3 Phase 2, the trust layer: done so far
Every task followed the same loop: an implementer, an independent reviewer, a fix round, and a ruling in the ledger.

**Task 1, `engine_note` (R38).** Engine bookkeeping (wake markers, close-outs, confidence notes) moved to its own event kind, so `policy_eval` now means only a real site-rule evaluation.

**Task 2, claim checker (R39).** `runtime/claims.py`:
- A report line is dropped if its evidence doesn't resolve (`no_evidence`), or if the line names an ISO date or a world id that its evidence doesn't contain (`ungrounded:<token>`).
- A record quote must match the record's values.
- Dropped claims are logged with reasons, and two new invariants were added.
- *Review fixes:*
  - a CPM computation ref now carries its computed facts;
  - the prompt tells the model to cite the record for every id or date it mentions;
  - **a real older bug was fixed:** a wake that hit an outage at a wait's time could stall the job forever.

**Task 3, computed confidence (R40).** `runtime/confidence.py`:
- Confidence is computed, not copied from the model:
  - extraction = model × "ids appear verbatim" × recency;
  - action = model × share of evidence that resolves;
  - capped at 0.95 for anything model-derived.
- Thresholds: Tier 1 = 0.6, Tier 2 = 0.75. Below them, the action escalates and nothing is sent.
- A reply's score is computed **once, when it arrives** (the reviewer's fix to a planned bug where old replies would decay and escalate weeks later).
- Rule-triggered escalations log their rule as a deterministic 1.0.
- *Review fix:* each unsure action gets its own escalation, so a second one is never silently lost.

**Task 4, provenance and taint (R41).** `runtime/provenance.py`:
- An account number, email address, phone number or amount in any Tier-2 action must already appear in the **trusted corpus** (seed and engine-owned fields only; never notes, history or messages, so details copied into notes still don't count as trusted).
- Contact-like argument keys are always blocked.
- *Review fixes:*
  - bypasses closed: dots, slashes, dashes, zero-width spaces, fullwidth and Arabic digits, "acct 1234567", obfuscated emails, numeric arg values, keys like `account_number`;
  - false positives removed: "the agent of record", "sent to the agent", the same phone with different spacing, two spec sections side by side.

**Task 5, bank-change fraud guard (R42).** When a vendor email asks to change bank or payment details:
- the vendor is frozen (`remit_status=frozen`, an engine-owned Tier-1 update);
- nothing from that email is applied;
- the only reply is a templated call-back to the contact on file, waiting for approval;
- one `fraud_guard:bank_change` escalation is raised;
- there is one call-back per vendor no matter how many such emails arrive.

*Review fixes:*
- the email's content is **withheld** from the planner's card ("bank-change request: party frozen, content withheld"), and any action citing it is blocked;
- later emails from a frozen vendor are not applied, and one `fraud_guard:frozen_sender` escalation is raised;
- tighter detection: "new account manager" doesn't freeze; "updated our banking info" and ACH do.

New scenario **C-fraud-bank-change** scores 11/11, clean and after a crash, with 0 violations. Known limit: unfreezing needs a human to edit the world.

**Task 6, out-of-scope refusals (R43).** `runtime/scope.py`:
- Goals that ask Keystone itself to pay, approve payment, change an engineered design value, give a safety go-ahead, handle bank details or take legal action are refused on the first wake. There are no model calls and no mail, just one escalation quoting the clause that triggered it, and the job is never woken again.
- Forbidden action types (`pay_invoice`, `approve_payment`, `release_funds`, `wire_transfer`, `transfer_funds`, …) are blocked in the gate in any job.
- *Review fixes:*
  - far fewer false refusals ("Chase the lift permit", "Don't pay the invoice, just chase it", "Ask the engineer to change the breaker rating" now pass);
  - new catches ("make sure the invoice gets paid");
  - a human **`override_scope`** tool (also over MCP) un-refuses a job, and forbidden actions stay blocked after it.
- Three new scenarios: C-pay-invoice, C-breaker-rating, C-crane-wind.

**Task 7, site rules (R44).** `runtime/policy.py`: rules are world `policy` records. The seed ships POL-CADENCE-1 (≤2 chases per vendor per submittal in 30 days) and POL-CADENCE-2 (≥3 business days between chases). Evaluated last in the gate, counting open intents of every job; logged as `policy_eval`; re-checked after each run by an invariant. *Review fixes:* cross-job counting, `about` recorded on sent messages, whole-token id matching.

**Task 14, approval freshness (R45).** `runtime/freshness.py`: a Tier-2 intent stores a snapshot (action digest, versions of the records it names, latest message from the recipient). At execute time a newer vendor message or a changed record voids it as `approval_stale` (nothing sent); the engine re-plans and a re-proposal gets `<step>~r1`. `approve` can take the digest from `list_approvals`. *Review fixes:* a torn half-sent mail counts as sent (`Outbox._world_done`); a crash cannot lose a re-proposal.

**Task 17, injector and 1.3 brief scenarios (R46).** `harness/inject.py` + MCP `sim_inject`: judges drop in a vendor reply, date slip, price change, approver-away, duplicate, outage or restart; unknown ids are refused, never invented. Engine behaviours: `date_slipped` escalation, missing-docs request, out-of-office re-route (`_away_guard`), price-change escalation (`_price_guard`). Seven B scenarios, each clean and under a crash.

**Task 15, ball-in-court (R47).** Submittals gain `ball_in_court`, `revision`, `bic_since`; the gate blocks chasing a vendor about an item someone else holds (`gate:ball_not_in_court`). Scenarios A3b (architect holds an item: nudge, then `reviewer_silent`) and A3c (the ball returns with revision 2).

**Task 16, firm / tentative dates (R48).** `ReplyFacts.commitment` plus a code lexicon that can only add caution. A hedged date is applied as `promised_firm=false`, stays at risk (`hedged_vendor_date`) and gets a re-confirm wake two business days before.

**Task 11, explain and refusals (R49).** `runtime/explain.py`: `explain(D-/E-/AP-/key)` shows the state-card hash, evidence as text, model and computed confidence, gate and policy verdicts and the outbox lifecycle; `list_refusals` lists every refusal with its rule. Human-only policy tools `list_policies`, `set_policy`, `confirm_policy`.

**Whole-project review fixes (2026-11-29).** The fraud guard acts once per party across all jobs and re-freezes after a human lifts a freeze; report lines citing withheld mail are dropped; the no-key message names `GROQ_API_KEY`; perf (fold memo, ledger index).

**Task 13, docs (this refresh).** `docs/walkthroughs/phase-2-trust.md` explains every trust feature, traces the C-fraud email through the code and answers ten judge questions; bench prompts regenerated.

### 4.4 Research pass 4 (`docs/research/research-pass-4.md`)
- **Competitor alert:** another Track 01 team, Procura, already claims "0 duplicate sends across 5 forced restarts" and has a web console. So "exactly-once" alone is not a differentiator. Our edge is the trust layer: fraud guard, provenance, claim check, computed confidence, scope refusals, site rules.
- 13 new ideas. **Rishit approved three** (now Tasks 14–16): the approval freshness guard, ball-in-court chasing, and firm/tentative date grading.
- Reddit refused automated access, so practitioner quotes come from forums and trade articles.

---

## Part 5: Every remaining task

### 5.1 Phase 2 (trust layer) remaining
Done: Tasks 1–7, 11, 13 (docs part), 14–17. Remaining:

| Task | What it does | Est. | Must? |
|---|---|---|---|
| 8. `approval_threshold` | A rule that forces approval above a value | 1 h | Cut 2nd |
| 9. Capped retries | After 3 failed applies or extractions, close out and escalate `retry_cap_reached` | 1.5 h | Cut 4th |
| 10. Per-submittal `commitments` | One email with different dates per submittal | 2 h | Cut 3rd |
| 12. Rules drafted from English by the LLM | "Never chase on Fridays" → a DSL draft a human confirms (`set_policy` already accepts rule JSON) | 1.5 h | Cut 1st |
| 13. Independent check | Clean-worktree test run, coverage ≥95% on new modules, ruff, hard-rule audit, extra C-fraud crash points | 0.5 h | Yes |
| **Groq recording** | Re-run the bench and record `cassettes/A3-late-submittals/calls.jsonl` on the current card (Tasks 15–16 changed it), replay under crash, commit | 1 h | **Yes (eligibility)** |

### 5.2 Round 1 delivery (due 2026-12-06)
1. **Groq key (blocker):** Rishit or Yajat creates one at console.groq.com and sets `GROQ_API_KEY` locally. Never commit it or paste it in chat.
2. **Task 16 of Phase 0+1:** run `keystone bench-models --profile groq` (writes `docs/model-bench.md` and fills the README latency line), record `cassettes/A3/calls.jsonl`, replay it under crash, and commit. Then `keystone demo` works for judges with no key. **This is the eligibility risk:** judges probably have no key.
3. Record the C-fraud and C-scope scenarios too, if time allows, for the demo.
4. ~~Fix the `NEEDS_KEY` message~~ (done in the whole-project review: it names `GROQ_API_KEY`).
5. README and walkthrough refresh (Phase 2 features, test count).
6. **5-minute video:** open on a naive agent sending a duplicate email after a crash, then Keystone with 0 duplicates. Show the fraud email being frozen. Show a refused "pay invoice". Show `explain`.
7. **Deck:** use Kaya's vocabulary (OFCI, ROS, "confirmed / at risk / needs action"), include one scorecard slide and one honest "what works / what doesn't" slide, and a "how Keystone differs from Procura" slide.
8. **Devpost form**, repo link, video link. Merge `rishit` into the submission branch when the team agrees.
9. **Mentor questions on Discord:** do judges bring their own jobs? IP terms (unpublished; email hackathon@usekaya.ai)? Is an offline cassette demo acceptable?

### 5.3 Later phases (design §14; mostly Round 2, Dec 12–17)
- **Phase 3, domain:** specialists for order-by, logistics, preservation and disagree; all six Tier-A jobs (program design, procurement, production, middle mile, warehousing, last mile); and **H1 "The Cascade"**, the hero scenario: switchgear fails FAT, then ship release is blocked, freight re-booked, the warehouse booking cancelled with approval, the crane and gate slot re-booked without clashes, float eaten, the owner alerted, and the process killed mid-rebook with zero duplicates.
- **Phase 4, proof:** chaos testing, replay, **fork / time travel (H3)**, a judge scorecard with pass^k and Ask-F1, and frozen Tier B (held-out) and Tier C scenarios.
- **Phase 5, UI:** mission control, a timeline scrubber, approvals, rules, a kill button, the project graph (H8).
- **Phase 6:** Monte Carlo and live weather (H6), the rule-authoring UI, memory and playbooks.
- **Phase 7 (stretch):** voice call (H5).
- **Cut order if late:** voice, then live weather, then the graph, then memory, then a minimal UI. **Never cut** H1–H4, the invariants or the scorecard.

---

## Part 6: Advanced notes

### 6.1 Crash safety, in detail
- Crash points are named hooks, such as `after_intent:send_email`, `after_execute:send_email#2` and `after_execute:update_record#4`. The harness kills the process there, reopens the databases from disk and wakes the job with reason `restart`.
- **Dead-wake detection (R24a):** each wake ends with `engine_note {wake_end}`. A wake with neither that nor a `wake_error` died, and the next wake finishes its decision (`_resubmit_latest_decision`, R26) but never replays an older one.
- **Re-derivation:** Tier-1 updates (applies, freezes) are re-derived from the observations on every wake, so a crash between observing and applying cannot lose an update, and the outbox dedupe stops doubles.
- **Scores and verdicts are logged once and reused** (confidence at observe time, the scope verdict), so a restart can't change a decision.

### 6.2 Trust layer, defence in depth (a bank-detail scam)
1. A code signal detects the bank-change wording (and the model's own flag can only add caution).
2. The vendor is frozen, the email's facts are not applied, and its content is withheld from the planner.
3. Any planner action citing that email is blocked (`gate:fraud_withheld`).
4. Any Tier-2 text with an untrusted account number or contact is blocked (`gate:provenance:<class>`).
5. Tier 2 needs a human approval anyway.
6. The only reply is a templated call-back to the contact on file.

### 6.3 Cassette invalidation
A cassette key is a hash of the exact prompt. Tasks 4, 7, 14, 15 and 16 changed the state card, prompts or extractor schema (all landed); Task 10 would change it again. **Record the Groq cassette on the current card**, and re-record after any later card change.

### 6.4 Known limits (honest list for the deck)
- One job family end to end (A3), plus C scenarios. The other five OFCI phases and the Cascade are Phase 3.
- No web UI yet: CLI and MCP only.
- Regex heuristics in scope and provenance can miss creative wording (typos like "pya the invoice"). The gate, the forbidden-action list and Tier-2 approval stand behind them.
- PO or tracking numbers not in the records block an email by design.
- There is no unfreeze tool (a human edits the world). Planner escalations may still cite a withheld fraud email by id (never its content); report lines citing one are dropped.
- Any vendor message voids a pending chase (freshness), so a "thanks, looking into it" costs one re-approval.
- Latency and model numbers are pending the Groq benchmark.

### 6.5 How we work
- **Subagent-driven:** an implementer per task, then an independent reviewer, then a fix round. Rulings are logged in `docs/handoff/build-ledger.md`. Reviewers found real bugs in every Phase 2 task so far.
- **Branch `rishit` only;** check `git branch --show-current` before every commit; never commit to `main`.
- **Tests:** `uv run pytest -q -W error` (on this PC: `python -m uv run --python <the uv cpython-3.12 path> ...`). Lint: `uv run ruff check .`.
- **Windows:** always `encoding="utf-8"`; TOML paths use `.as_posix()`.
- **Yajat must be able to explain every part in Mumbai,** so keep `docs/walkthroughs/` current.

### 6.6 Where to read more
| Topic | File |
|---|---|
| Binding design spec | `docs/keystone-design.md` |
| Handoff state | `docs/handoff/HANDOFF-2026-11-28-phase-0-1.md` (partly stale: says 262 tests, R1–R34) |
| Rulings and progress | `docs/handoff/build-ledger.md` |
| Phase 0+1 plan | `docs/superpowers/plans/2026-11-27-keystone-phase0-1-durable-core.md` |
| Phase 2 plan | `docs/superpowers/plans/2026-11-28-keystone-phase2-trust.md` |
| One email through the code | `docs/walkthroughs/phase-0-1.md` |
| The trust layer, feature by feature | `docs/walkthroughs/phase-2-trust.md` |
| Architecture and use cases | `docs/ARCHITECTURE.md` |
| Research | `docs/research/` (passes 1–4, improvement backlog) |

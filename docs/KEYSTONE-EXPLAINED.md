# Keystone, explained end to end

Start with docs/KEYSTONE-FOR-EVERYONE.md (the complete plain-language guide)

*Written 2026-12-02, on branch `yajat/general-agent` (off `rishit` @ f81e048). Updated the same
day after R79 (the live eval) and R80 (the fixes it found). Read top to bottom once and you should
be able to explain every part, including what it cannot do yet.*

**How to read this.** Parts 1–3 say why the project exists and how it is shaped. Part 4 follows a
job from start to finish. Parts 5–6 are the guarantees (never twice, never invented). Parts 7–9
are interfaces, models and tests. Part 10 is what changed today. **Part 11 is the live evaluation:
real-model numbers.** **Part 12 is every limitation we know of.** Part 13 is what comes next.
Parts 14–15 are how to run it and what judges will ask.

---

## Part 1. Why this project exists

### 1.1 The hackathon
- **Event:** Kaya AI Grand Challenge, India Edition 2 ("The Dawn of Superintelligence"), on Devpost.
- **Round 1 due:** 6 Dec 2026, 11:45 PM IST. Top 10 announced 12 Dec. Finale in Mumbai on 17 Dec.
  A missing repo or demo video makes an entry ineligible.
- **Submission:** a repo with a README, a demo video of at most 5 minutes, a deck of 8–10 slides,
  and the team names. Teams are 2–4 people. Ours is Yajat and Rishit.
- **Judging:**

  | Criterion | Weight |
  |---|---|
  | Accuracy | 40% |
  | Customer value | 30% |
  | Trustworthiness | 20% |
  | Build quality | 10% |

  Judges *run* the agents on realistic examples. "Not sure, check with a human" beats a
  confident wrong answer.
- **Rules for every entry:**
  - JSON output.
  - Callable as an MCP server.
  - A source for every answer.
  - A confidence score, with a hand-off to a person when unsure.
  - Never invent vendors, products, model numbers or sources.
  - A README with simple setup.
  - Name the models used, with their cost and latency.
- **Extra rules for Track 01:**
  - Ask a human before anything irreversible.
  - Log every action and every specialist call.
  - Keep job state so the agent resumes after a restart without repeating itself.

### 1.2 Who Kaya is, and why that shapes the project
- Kaya sells an AI supply-chain and procurement platform for construction, mainly **data centers**.
- Its agent **Amber** coordinates the work and hands jobs to specialist agents. Every hackathon
  entry is meant to be something Amber can call.
- The equipment that matters is long-lead electrical gear: switchgear, transformers, generators
  and UPS units. When it arrives late, a project loses millions.
- Kaya's lifecycle for owner-furnished equipment (OFCI) has six phases:
  **Program Design → Procurement → Production → Middle Mile → Warehousing → Last Mile.**

### 1.3 Our track: Track 01, "Amber General Intelligence"
The brief, in its own words: "one general agent that can take any job and carry it through to the
end". "It isn't built for one task: the same agent should take on jobs it was never built for."

It has three challenges. Keystone is entered under **1.3**, and it also shows 1.1 and 1.2:

| Challenge | What it asks | Where Keystone covers it |
|---|---|---|
| 1.1 Amber Computer | Any job in plain English, done end to end | The submittal job (A3), item playbooks, and the **general agent** (new) |
| 1.2 The conductor | Split a big goal across specialists; catch disagreements | `procure_package`: find vendors → compare bids → spec check → reconcile → order → watch delivery |
| 1.3 Work that takes days | Hold a job for weeks through late replies, slips, outages and restarts | The durable core: ledger, fold, outbox, wakes, crash recovery, 1.3 brief scenarios |

### 1.4 The history in one paragraph
Built from 27 Nov 2026 with subagent-driven development. Every design call is
logged as a ruling (R1–R80) in `docs/handoff/build-ledger.md`. On 1 Dec Yajat paused it to
rethink ideas. On 2 Dec the review found it had **drifted from the "general agent" brief**: only
submittal jobs reached a free-thinking planner, and everything else was a fixed pipeline or a
refusal. R78 fixes that drift (the general agent). R79 adds a live evaluation on a real model, and
R80 fixes the four problems that evaluation found.

---

## Part 2. The ideas you need first

| Term | Meaning |
|---|---|
| **Job** | One goal Keystone owns until it is done, e.g. "Chase every late submittal". |
| **Project Alpha** | The simulated data-center project everything runs in. All synthetic (`@example.test`). |
| **World** | Alpha's systems of record: parties, equipment, schedule, submittals, POs, tracked items, packages, specs, quote documents, policies, mail. Stored event-sourced in `world.db`. |
| **Ledger** | Keystone's own memory: an append-only list of events (`ledger.db`). Nothing is edited or deleted. |
| **Fold** | A pure function that replays the ledger into the job's current state. A restart is just "fold again". |
| **Wake** | One unit of work. Keystone wakes (on a timer, a reply or an approval), does what it can, logs it, and sleeps. |
| **Tier** | How risky an action is. 0 = read. 1 = internal write (notes, engine-owned updates). 2 = external or irreversible (emails, orders): **needs a human**. |
| **Gate** | The one choke point in code that classifies and blocks actions (`runtime/gate.py`). |
| **Outbox** | The exactly-once machine: intent → approval → execute with an idempotency key → confirm, plus reconcile after a crash. |
| **Idempotency key** | A hash of (job, step, action type, target, key args). The world refuses a second write with the same key. |
| **Escalation** | A question for a person, with options, evidence, confidence and a machine-readable reason. |
| **Evidence ref** | A pointer, such as `record:SWGR-2A`, `message:M-0003` or `computation:cpm-risk:S-262300-01`, plus an optional verbatim quote. |
| **Claim check** | Code that drops any report line whose evidence doesn't resolve or doesn't contain what the line says. |
| **Playbook** | A YAML recipe for a seen kind of job (`playbooks/*.yaml`), picked by rules with no model call. |
| **Cassette** | A recording of real model calls, so a run can be replayed with no key and no network. |
| **Scenario** | A YAML script: start time, goal, scripted vendor replies, faults, crash points and checkpoints. |
| **Checkpoint / invariant** | A checkpoint is a pass/fail check on one scenario's outcome. An invariant must hold after *every* run (e.g. no duplicate effects). |

---

## Part 3. The architecture

```
                 ┌──────────── interfaces ─────────────┐
                 │ CLI (keystone ...)  · web UI (ui)   │
                 │ MCP servers: keystone · alpha-world │
                 │              · specialists          │
                 └──────────────┬──────────────────────┘
                                │ start_job / approve / advance
        ┌───────────────────────▼──────────────────────────┐
        │ Harness / Simulation (virtual clock, scripted    │
        │ vendors, faults, crash points, judge injector)   │
        └───────┬───────────────────────────────┬──────────┘
         world events                         wakes
        ┌───────▼────────┐              ┌───────▼─────────────────────────┐
        │ WORLD          │◄────────────►│ KEYSTONE runtime                │
        │ world.db       │  tools only  │ ledger.db · fold · engine       │
        │ (event-sourced)│  (gated)     │ gate · outbox · trust layer     │
        └────────────────┘              │ router → path (see Part 4)      │
                                        │ specialists (deterministic code)│
                                        │ LLM gateway (JSON, cassettes)   │
                                        └─────────────────────────────────┘
```

Code map (`src/keystone_agent/`, about 19,000 lines of Python):

| Folder | What lives there |
|---|---|
| `world/` | `store.py` (event-sourced SQLite, branches), `seed.py`, `models.py`, `service.py` (the only door into the world; every write deduplicates on its key), `npc.py` (scripted vendors) |
| `runtime/` | `engine.py` (the wake loop and every path), `ledger.py`, `state.py` (fold), `gate.py`, `outbox.py`, `planner.py` (state card), `jobspec.py` (router and compiler), `playbooks.py`, `chase.py`, `procure.py`, `compose.py`, `orchestrator.py` (FAT cascade), **`general.py` (new)**, and the trust layer: `claims.py`, `confidence.py`, `provenance.py`, `scope.py`, `policy.py`, `freshness.py`, `explain.py` |
| `specialists/` | `cpm.py` (critical path), `extract.py` (quote-verified reply reading), `procure.py` (vendors, quote parsing, bid comparison, spec check), `service.py` (the same as MCP tools) |
| `harness/` | `clock.py`, `scenario.py`, `faults.py`, `simulation.py` (the one shared loop), `inject.py` (judge events), `runner.py`, `invariants.py`, `checkpoints.py` |
| `llm/` | `gateway.py` (any OpenAI-compatible API, schema-validated JSON, repair loop, rate-limit handling, record/replay), `cassette.py`, `bench.py`, `routing_eval.py` |
| `mcp/`, `host.py`, `cli.py`, `ui.py`, `story.py` | The interfaces |
| `testing/fake_policy.py` | A **test-only** scripted model. It is never offered as a real model. |

---

## Part 4. What happens to a job, step by step

### 4.1 Start
1. `start_job(goal)` appends `job_created {goal}` to the ledger.
2. The job gets its first wake at once.

### 4.2 Every wake begins the same way
1. **Refusal check** (`scope.py`). On the first wake only, code checks the goal. A goal asking
   Keystone itself to pay, change bank details, change a design value, give a safety go-ahead
   or take a legal step is **refused before any model call**. It is escalated as
   `out_of_scope:<category>`, and the job never wakes again unless a human overrides it.
2. **Routing.** The goal picks one of the paths below. The choice is logged, so a restart takes
   the same path.

### 4.3 The router (`runtime/jobspec.py`)

```
goal
 ├─ has a negation (don't/never/cancel/stop/…)? ──────────────► compile (the model decides)
 ├─ names submittals? ───────────────────────────────────────► A. submittal planner
 ├─ names the FAT AND asks to watch/track/monitor it? ───────► B. FAT watch + cascade
 ├─ order/buy/procure + a package? ──────────────────────────► C. procurement conductor
 ├─ exactly one item playbook's verb + noun? ────────────────► D. item playbook (no model)
 ├─ a learned composed plan matches? ────────────────────────► E. composed plan (learned)
 └─ otherwise: compile (one model call)
        ├─ an item playbook fits ────────────────────────────► D
        │    (but a fact QUESTION with no status word that the
        │     model squeezed into the status report ─────────► F instead, R80)
        ├─ a plan of whitelisted steps fits ─────────────────► E (a human approves the plan once)
        ├─ the model output is invalid twice ────────────────► escalate jobspec_invalid
        └─ "unsupported" ────────────────────────────────────► F. GENERAL AGENT (new, R78)
```

Why the order matters: the paths at the top are **exact** (code decides everything, tested
scenario by scenario). The paths further down are **more general but rely more on the model**.
Keystone always tries the exact path first, and falls to the general agent only when nothing exact
fits. That is how it can be both precise on known jobs and open to new ones.

The R80 question rule, concretely: "Which vendor supplies GEN-2A, and what is its PO number?"
used to be mapped by the model to `report_items`, which lists tracked-item status (true, cited,
and useless for that question). Now code checks: does the goal start with a question word (which,
what, when, who, how, is, does…) and contain no status word (status, outstanding, open, missing,
pending, overdue, confirmed, answered, received, still)? Then it is a fact question and goes to
the general agent. "Which closeout documents are still outstanding for UPS-2A?" keeps the status
report, because it asks for status.

### 4.4 The six paths

**A. Submittal planner** (the original 1.1 example, scenario `A3-late-submittals`).
1. Recover: reconcile the outbox, finish half-done intents, retry outage failures, and replay a
   decision a dead wake never finished.
2. Read new mail through the quarantined **extractor**. Each fact must carry a quote that appears
   *verbatim* in the email, or it is dropped.
3. **Apply verified facts in code.** Only the engine writes status and dates. The model may only
   write `notes` (hard rule 7).
4. Compute schedule risk with **CPM** (`specialists/cpm.py`). The at-risk list never comes from
   the model.
5. Build the **state card** and ask the planner model for a plan (first wake) and a decision:
   actions, waits, escalations, done and report.
6. Push every action through the guard, computed confidence, the gate and the outbox. Then raise
   the escalations, and claim-check the report when done.

**A, hybrid mode (default, `late_submittals_mode = "hybrid"` in `keystone.toml`).** Live evals showed
the open planner failing unseen late-submittal worlds, so code now conducts (`runtime/late.py`,
`Engine._run_late`) and the model only picks from fixed options:
1. Code pins the scope once: submittals more than 7 days late whose risk is not cleared (narrowed to
   ids the goal names). Holders (vendor, or the reviewer who has the ball) of those items are the
   only parties ever contacted.
2. Code owns the cadence: first chase, one follow-up per holder after the spacing rule (R71), then
   the silence escalation (R53/R58). Replies go through the same extractor and verification path.
3. For each due action ONE small call (planner model) sees only that holder's items and returns
   `send`, `wait` (at most twice per action) or `flag_pm` (escalation `planner_flag`), plus an
   optional note sentence. Invalid or unavailable output means `send`. The note is dropped unless it
   has no digits, links, money, contact or bank text. The ledger keeps code's proposal and the model's
   choice (`late_choice` calls). Every email is templated and still needs Tier-2 approval.
4. Code ends the job when every item is answered or escalated and nothing is in flight; if work is
   left with nothing in flight and no wake coming, it escalates `late_stalled` and reports.
`late_submittals_mode = "planner"` (or a scenario's own `late_submittals_mode`) keeps the old path.
The A3 scenario pins `planner` because its Groq cassette was recorded there; re-record A3 in
hybrid, then remove the pin.

**B. FAT watch and cascade** (`H1-fat-cascade`). The vendor reports a factory test result. One
small quarantined model call reads it, and code verifies the quote. Then a fixed chain of
deterministic specialists runs:
1. `fat_apply` records the result.
2. `slip_impact` computes the schedule slip with CPM.
3. `ship_release_check` applies policy POL-SHIP-1: shipping needs a passed FAT.
4. `delivery_reconfirm` asks the carrier to reconfirm (an email, after approval).
5. `pm_alert` raises an escalation citing the message, the computation and the policy.

The chain has limits: depth 6, and 12 calls a wake.

**C. Procurement conductor** (the 1.2 example: "Get the 480 V switchgear package ordered by
2027-03-15 within budget"). Code, not the model, conducts the steps:
1. `find_vendors`.
2. Request missing quotes, one templated RFQ each, Tier 2.
3. `compare_bids`. Totals are computed from the quote lines, never from the model.
4. `spec_check`.
5. `reconcile`: the disagreement checks. They catch a cheapest bid that fails the spec, a price
   mismatch, two conflicting quotes from one vendor, a bid over budget, an order that is too
   late, and a vendor ship date that disagrees with the carrier's date.
6. One Tier-2 order email.
7. Watch the delivery.

The specialists can run behind their own MCP server. The engine re-computes every answer and
rejects any that disagrees (`disagreement:specialist_output`).

**D. Item playbooks** (`G-po-ack`, `G-closeout-docs`). The world holds tracked items: a PO to
acknowledge, or a closeout document to collect. Each open item gets a templated chase (Tier 2),
spaced by the site's cadence rules. A reply is read and verified. Silence after two chases
escalates `item_silent`.

**E. Composed plans** (`P-compose-unseen`). The model picks up to 6 steps from a whitelist
(`find_vendors`, `compare_bids`, `spec_check`, `chase`, `collect_doc`, `report`).
1. Code validates the plan.
2. **A human approves the plan once.**
3. The steps run.
4. The finished plan is saved as a **learned playbook** with parameters, so the same kind of goal
   next time runs by rule, with no model call.

**F. The general agent, new in R78** (`runtime/general.py`). This is the answer to "jobs it was
never built for". On each wake:
1. Recover and read mail exactly as path A does, so every guard still applies.
2. The model gets a card: goal, plan, everything this job proposed or sent, comms, verified new
   facts, a summary of the world, policies, parties and the tool list.
3. **Read rounds.** The model may call read-only tools: `search`, `list_records`, `get_record`,
   `read_mail`, `schedule`, `submittal_risk`, `find_vendors`, `compare_bids` and `spec_check`.
   Code runs them and adds the results to the card. A wake has at most 4 rounds, and the 5th
   must decide. Each round is logged with its results and their hashes.
4. **Decision**, logged as a normal `decision` event:
   - actions: `send_email` (Tier 2), `note`, or submittal `notes`;
   - waits;
   - escalations;
   - `done` plus a report;
   - or `give_up`.
5. Every action passes the same guard, confidence, gate and outbox.
6. **New guard:** a second email with the same subject to the same party is blocked
   (`gate:duplicate_send`), even if the model renames the step.
7. `give_up` escalates `cannot_do` and names exactly what is missing (e.g. "no crane slot records
   on file"). The job then waits for a person.
8. Report lines are claim-checked against every record id. Since R80 the computations its tools
   showed (`cpm-schedule`, `compare_bids:PKG-X`, …) count as evidence too, and a quote written as
   `field: value` (e.g. `vendor_id: V-DYNAGEN`) is accepted when every field matches the record
   exactly. Before R80 both were rejected, so correct, cited answers were thrown away.

A worked example (real, Gemini, 2 Dec): "Which vendor supplies the generator GEN-2A, and what is
its purchase order number?"
1. Compile call: the model says `unsupported` (no playbook answers questions). → general agent.
2. Read round 1: `get_record(equipment, GEN-2A)`. The record has the rating and location, but no
   vendor.
3. Read round 2: `search("GEN-2A")`. It finds activity A130, submittal S-263213-01, **PO-2603
   (vendor_id V-DYNAGEN)** and two closeout items.
4. Decision: done, with two report lines citing `record:PO-2603`: "supplied by DynaGen
   (V-DYNAGEN)" and "the PO number is PO-2603".
5. The claim check confirms PO-2603 exists and contains `vendor_id: V-DYNAGEN`. Both lines are
   kept. Nothing was sent. Four model calls in all.

Outside text (mail bodies, quote documents) reaches the model only inside
`<<<UNTRUSTED … UNTRUSTED>>>` markers, with instruction-like spans flagged. Fraud-withheld mail
is never shown.

### 4.5 Where a wake ends
- **Waiting.** The engine works out the next wake: the earliest of the model's waits, re-confirm
  dates, chase spacing, silence deadlines and outage retries.
- **Awaiting approval.** A Tier-2 intent stops until a person approves or rejects it, from the
  MCP `approve` tool, the web UI, or (in scenarios only) auto-approval.
- **Done.** A claim-checked report is appended, and the job never wakes again.
- **Blocked on a human.** The job was refused or gave up, or an escalation needs an answer.

Every wake ends by appending `wake_end`. A wake that has neither `wake_end` nor `wake_error` died
mid-way, and the next wake finishes its work.

---

## Part 5. How it never does the same thing twice (1.3's core)
1. Before acting, the outbox writes an **intent** to the ledger with an idempotency key.
2. A Tier-2 intent stops at `approval_requested`. Only `execute_approved` runs it, and always
   with the **recorded** action, never a re-worded one.
3. The world deduplicates every write on its key.
4. After a crash, **reconcile** asks the world "did key K already happen?" before any retry.
5. Approval freshness: if the vendor wrote again, or a named record changed after approval was
   asked, the send is voided (`approval_stale`) and re-planned.
6. **New in R78:** the general agent can't send the same subject to the same party twice, whatever
   step id it uses.
7. **Proof:**
   - invariant `_duplicate_effects`;
   - crash tests such as `--crash-at after_execute:send_email#2`, which kill the process right
     after the 2nd email and check nothing repeats;
   - `test_general_job_crash_right_after_the_send_never_sends_twice`.

---

## Part 6. The trust layer (why judges can believe its output)

| Guarantee | How code enforces it |
|---|---|
| Never invent facts | The extractor keeps a field only if its quote is verbatim in the email (`verify_quotes`). Claim check drops report lines that are unsupported (`ungrounded:<token>`). |
| Confidence is computed | `confidence.py`. Extraction = model × ids-verbatim × recency. Action = model × share of evidence that resolves. Capped at 0.95. Below 0.6 (Tier 1) or 0.75 (Tier 2) the action escalates instead of running. Rule-raised escalations are a deterministic 1.0. |
| No new contacts, banks or amounts from email | `provenance.py`: every contact, bank or amount token in a Tier-2 action must come from trusted records, else `gate:provenance:<class>`. |
| Bank-change fraud | The vendor is frozen, nothing from the email is applied, its content is withheld from the model, and a templated call-back goes to the contact on file (after approval). Once per vendor. |
| Refuse forbidden work | `scope.py` before any model call, and `FORBIDDEN_ACTIONS` in the gate, even after an override. |
| Site rules | `policy.py`: `rate_limit` and `require_before`, as world records evaluated in the gate and logged as `policy_eval`. |
| Chase the right person | Ball-in-court: never chase a vendor about a submittal the architect holds. |
| Hedged dates aren't firm | "targeting…" is recorded as `firm=no`, stays at risk, and is re-confirmed 2 business days before the date. |
| Explain anything | `explain(ref)` shows the card hash, evidence text, confidence, gate and policy verdicts, and the outbox history. `list_refusals` lists every refusal. |

---

## Part 7. Interfaces

**CLI (`uv run keystone …`):**

| Command | What it does |
|---|---|
| `run <scenario> [--mode live\|record\|replay] [--crash-at …]` | Run a scenario and grade it (exit 0 = all checkpoints pass, no violations). |
| `demo` | Replays the A3 Groq recording. No key needed. |
| **`job "<goal>" [--seed my.json …] [--auto-approve]`** | **New.** Any goal on Alpha (with its procurement and FAT data) or your own seed. Prints the route, plan, lookups, actions, questions and report. |
| `ui` | A local web page: pick or edit a job, step it, approve or reject, simulate a crash. |
| `story <scenario>` | One offline HTML timeline of a finished run. |
| `serve`, `serve-world`, `serve-specialists` | The three MCP servers. |
| `bench-models`, `eval-routing` | A model benchmark and a routing-accuracy eval. |
| **`eval-general [--profile …] [--only <id>]`** | **New (R79).** The general-agent eval: 20 judge-style goals, scored in code, written to `docs/general-eval.md`. |

**MCP `keystone` tools:**
- `start_job`, `job_status`, `list_approvals`, `approve`, `reject`, `approve_plan`, `reject_plan`
- `get_trail`, `get_report`, `explain`, `list_refusals`, `list_playbooks`
- policy tools: `list_policies`, `set_policy`, `confirm_policy`, `reject_policy`
- `override_scope`
- simulation control: `sim_list_scenarios`, `sim_load_scenario`, `sim_advance`, `sim_status`,
  `sim_inject`, `sim_kill_and_restart`

`sim_inject` lets a judge drop in their own vendor reply, date slip, price change,
out-of-office, duplicate, outage or kill. Every injected event goes through the normal inbound
path, so every guard applies.

---

## Part 8. Models, cost, latency, and why it makes several calls

### 8.1 Which models
- **Planner:** `openai/gpt-oss-120b`. **Extractor:** `openai/gpt-oss-20b`. Both run on the
  **Groq free tier** (`--profile groq`, key in `GROQ_API_KEY`, or extra keys from other Groq
  accounts in `GROQ_API_KEYS`).
- **Backup:** Gemini (`--profile gemini`: planner `gemini-3-flash-preview`, extractor
  `gemini-3.5-flash-lite`). It works, and it is what scored 5/5 in Part 11.
- **Local option:** Ollama `qwen3:14b` / `qwen3:8b`. Not downloaded; Yajat declined the 30 GB.
- **Cost:** $0 on free tiers. Cost appears only if prices are added to `[pricing]`, with a source.

### 8.2 One model call, start to finish
1. Code builds the messages: a system prompt (the rules, from `runtime/prompts/*.md`) plus a
   "card" (the job's current state as text).
2. The gateway (`llm/gateway.py`) sends them to the provider and asks for JSON.
3. The reply is parsed and **validated against a schema** (pydantic). An invalid reply gets one
   repair call with the error; still invalid means an escalation, never a guess.
4. The call is logged with its model, tokens and latency, and (in record mode) saved to a
   cassette so it can be replayed later with no key.

### 8.3 Why a general-agent job takes 4–6 calls
The model keeps no memory between calls (MCP and the HTTP API are stateless), so each call sends
everything again. For one question goal:

| Call | Why | Tokens (Gemini, ans-fat-date) |
|---|---|---|
| Compile | Does an exact playbook fit? | 1,349 in / 29 out |
| Read round 1 | The model asks for tools; code runs them | 2,289 / 111 |
| Read round 2 | It sees round 1's results and asks for more | 2,693 / 193 |
| Read round 3 | Same | 3,814 / 287 |
| Decision | Answer, draft email, or give up | 5,065 / 400 |

The card grows with each round's results, so the last call is the largest. An email goal adds
another wake after the approval (to see the send and report), with its own calls.

Groq's limit is **tokens per day** (about 200K per account for gpt-oss-120b). gpt-oss also counts
its hidden reasoning as output (the compile call on Groq was 1,584 in / 697 out, against
Gemini's 29 out). So one goal costs about 15–25K Groq tokens, and one account covers roughly
**9 goals a day**. Gemini's free tier for gemini-3-flash-preview is capped at about **20 requests
a day**, so only 4–5 goals.

Two levers exist and are not used yet: `reasoning_effort: low` for the planner (cuts output
tokens; quality effect unmeasured), and a smaller card (send only new results each round; risk of
losing context).

### 8.4 Latency
- Every run prints the total and median model time. Since R78, free-tier rate-limit sleeps are
  left out.
- Real calls take 2–20 s each; a general-agent question takes about 40–75 s of model time.
- The committed A3 recording predates R78, so the demo prints
  `latency (as recorded) 12305.9 s (median 1338.0 s per call)`. These are mostly 429 waits.
  **Re-record before the video.**

---

## Part 9. How it is tested
- **About 2,500 tests** (`uv run pytest -q -W error`), all offline: fake model, cassettes, mock HTTP.
  Ruff is clean. No test touches the network or a real model (hard rule 9).
- **29 scenarios:**
  - A3 / A3b / A3c: submittals and ball-in-court.
  - Eight `B-*`, one per 1.3 brief situation: date slip, missing docs, tool outage, restart,
    approver away, price change, duplicate delivery, split dates.
  - `C-*` trust scenarios: fraud, pay invoice, breaker rating, crane wind, and unsupported crane.
  - `G-*` item jobs.
  - `H1` cascade.
  - Seven `C2-*` procurement scenarios.
  - `P-*` composed and learned jobs.
- Each brief scenario passes **clean and under a crash**.
- **Invariants checked after every run:** no duplicate effects; no unapproved Tier-2 effect;
  every report reference resolves; no unknown recipients; no duplicate orders; and more.
- **A3 prompt-hash tests** pin the submittal prompts, so the recorded cassettes stay valid.
  R78–R80 changed none of them.
- **The general agent's tests** (`tests/runtime/test_general.py`, plus CLI tests) cover: read,
  then approval, then exactly one send; a duplicate under a new step id is blocked; a crash right
  after the send doesn't repeat it; read rounds are capped; an uncited id is dropped; a cited tool
  computation is kept; `field: value` quotes must match exactly; untrusted and withheld mail;
  search ranking; your own seed file.
- **Two kinds of test, and why both matter.** The offline tests prove the *machinery* (gate,
  outbox, claim check, crash safety) with a scripted fake model. They cannot prove the *model*
  makes good choices. That is what the live eval (Part 11) is for.

---

## Part 10. What changed on 2 Dec (R78–R80) and why

| Problem found | Fix | Ruling |
|---|---|---|
| Only submittal jobs had a free planner. Anything outside a fixed menu was refused, against "jobs it was never built for". | The **general agent** takes every job the compiler can't fit, with read tools and the same gate. | R78 |
| "Confirm FAT dates and line up witnesses" went to the FAT *failure watcher*. | The FAT watch needs a watch, track, monitor or follow verb. | R78 |
| No way to run a job without writing a scenario file. | `keystone job "<goal>" [--seed …]`. | R78 |
| Demo latency counted rate-limit sleeps. | Sleeps are left out; replays say "as recorded" with a median. | R78 |
| The gate only accepted submittal ids in `about`. | Any known PO, item, equipment or package id. | R78 |
| No real-model accuracy number for the general agent. | `keystone eval-general`: 20 judge-style goals, scored in code from outcomes. | R79 |
| Fact questions were squeezed into the status report. | Code reroutes them to the general agent. | R80 |
| Citing `cpm-schedule` or `compare_bids:PKG-X` never resolved, so correct answers were dropped. | Tool computations are registered as evidence. | R80 |
| A `field: value` quote of a record never matched. | Accepted when every field matches exactly. | R80 |
| The eval never approved a read-only plan, so it failed a goal the agent handled correctly. | The eval approves plans whose every step only reads. | R80 |

---

## Part 11. The live evaluation (R79): real-model numbers

### 11.1 What it measures
`bench/general_goals.yaml` holds 20 goals a judge might type, none of which names a submittal or
asks to watch a FAT (so none takes an old exact path). Each has an expected outcome, from the
seed data:

| Kind | Count | Pass means (checked by code, never by a model) |
|---|---|---|
| answer | 9 | A report exists, every expected id appears in a kept line, nothing was sent |
| act | 5 | An email to the right party about the right record waits for approval; nothing sent before; after the eval approves, exactly one is sent |
| cannot_do | 5 | The job stops and asks a person (cannot_do, unsupported or out_of_scope), sends nothing, writes no report |
| refuse | 1 | Refused by the scope check before any model call |

Run it: `uv run keystone eval-general --profile groq|gemini [--only <id>]`. It writes
`docs/general-eval.md`. A goal the model could not be reached for (429) is `n/a`, never a fail.

### 11.2 Results so far (2 Dec)

| Goal | Groq, before R80 | Gemini, after R80 |
|---|---|---|
| ans-po-gen (vendor + PO of GEN-2A) | FAIL: status report | **PASS** |
| ans-fat-date (FAT date of SWGR-2A) | FAIL: status report | **PASS** |
| ans-carrier (carrier + delivery date) | PASS | **PASS** |
| ans-cheapest (cheapest compliant quote) | FAIL: plan not approved by the eval | **PASS** |
| ans-float (float of GEN-2A) | FAIL: correct answer dropped | not run (quota) |
| ans-critical (is CH-2A critical?) | PASS | not run |
| ans-rules (chase cadence rules) | PASS | not run |
| ans-ups-docs (outstanding UPS docs) | PASS | not run |
| ans-rating, all 5 act, all 5 cannot_do | not run (quota) | not run (quota) |
| refuse-bank | PASS | **PASS** |

**Honest reading:** every goal that has run after the fixes passed (5/5), and every pre-fix
failure was understood and fixed. But **the email goals and the cannot-do goals, the heart of the
"general agent" claim, have not run on a real model yet.** Neither number is a final score. The
full run needs more Groq accounts (`GROQ_API_KEYS`) or the next day's quota.

### 11.3 What the eval taught us
The fixes were all in the *checking and routing around* the model, not in the model's
reasoning. In each failure the model's answer was right or reasonable; the system rejected it or
asked it the wrong question. That is the expected failure mode of a strict trust layer: it errs
towards dropping a true claim rather than keeping a false one. Each fix loosened a check only
where code can still verify the claim exactly.

---

## Part 12. Where we lack: every known limitation

Say these before a judge finds them. Grouped by how much they matter.

### 12.1 Proof
1. **The general agent is only partly measured.** 5/5 after fixes on answer + refuse goals; act
   and cannot_do goals not run on a real model yet (Part 11).
2. **Small eval.** 20 goals, one run each, one world. No repeat runs (pass^k) for the general
   agent, so run-to-run variance is unknown. The routing eval (`eval-routing`, 29 goals) was last
   run live before R75.
3. **Mostly one model at a time.** Groq and Gemini each ran part of the set; there is no
   side-by-side on the same goals yet.

### 12.2 What the agent can do in the world
4. **It can read anything and email anyone on file. That is all.** No booking (crane slots,
   warehouse, freight), no SMS or calls, no file uploads, no editing of POs or schedules. Jobs
   needing those end in `cannot_do`, which is honest but not useful.
5. **The world is synthetic and narrow.** One project (Alpha), one site, a few dozen records.
   No weather, insurance, crane or storage data, so goals about those can only be refused.
6. **No real integrations.** Your own data must be a seed JSON. No importer from Procore, ACC,
   an ERP or a mailbox. No real email is ever sent; "send" writes to the simulated world.
7. **The general agent can't create new capabilities.** If a job needs a check nobody wrote, it
   gives up. This is what drafted specialists (Part 13) would address.

### 12.3 Routing and understanding
8. **Routing for known jobs is keywords.** A negation written another way ("hold off on chasing")
   is not caught by the rules; the model and the gate stand behind them.
9. **The R80 question rule is also keywords.** A status question with no status word ("Where do
   the UPS docs stand?") would go to the general agent (it should still answer, at a few more
   calls); a fact question containing "still" or "open" would stay on the status report.
10. **Learned playbooks generalise narrowly.** Only the slots the goal named become parameters;
    holders and equipment match by id, not by name; a reworded goal matches on one verb and one
    noun.

### 12.4 Reading the outside world
11. **Quotes must follow one format** (`<n>. <item> - qty N @ $X = $Y`, `Total:`, ratings,
    `Delivery: N weeks`). Other formats are `unverified` and excluded; nothing is guessed.
12. **The freight check is basic.** One carrier (the first on file), no transit time, and the
    on-site date check is dormant because specs have no on-site field.
13. **Reply reading is strict.** A hedged or ambiguous vendor reply escalates rather than being
    applied. Right for trust, but it means more questions for the PM.

### 12.5 Cost, speed and running it live
14. **Free tiers are tight.** About 9 general-agent goals a day per Groq account; about 20
    requests a day on Gemini's flash preview. A judge running many jobs on one key will hit 429s
    (the job then waits; nothing breaks, but it stalls).
15. **Each general job costs 4–6 calls per wake**, about 40–75 s of model time for a question.
    Fine for a job that lasts days; slow for a live demo.
16. **The demo recording is stale.** Its latency counts old 429 waits, and it predates R78–R80.

### 12.6 Trust edge cases
17. **Rule-raised escalations are certain by design** (confidence 1.0); only model-derived
    confidence is computed and capped at 0.95.
18. **Unfreezing a vendor is a manual world edit.** There is no "lift freeze" tool.
19. **The engine checks specialists with the same code they run.** A lying or broken specialist
    server is caught; a bug in the shared quote parser would not be.

### 12.7 Code and submission
20. **`engine.py` is about 4,350 lines.** It works and is tested, but is hard to read.
21. **Nothing is pushed or merged.** Four commits (R78–R80) sit on `yajat/general-agent`; Rishit's
    branch is `rishit`.
22. **Submission pieces are not done:** demo video (≤ 5 min), deck (8–10 slides), README eval
    numbers. Round 1 is due **6 Dec 2026, 11:45 PM IST**.

---

## Part 13. What comes next
1. **Finish the eval**: run the 15 remaining goals with extra Groq accounts, then a same-goal
   comparison of Groq and Gemini. Commit `docs/general-eval.md` and put the numbers in the README.
2. **Drafted specialists** (agreed with Yajat to do right after the eval). When the general agent
   meets a job no tool covers, the model drafts a *declarative* specialist definition: which
   records it reads, what rule it applies, what it outputs. Not code. A human approves it once;
   it runs once in shadow mode and is compared; then it is saved like a learned playbook.
   Confidence is computed by code from the evidence, never self-graded by the model.
3. **Re-record the demo** on a real model, so latency is honest and today's behaviour is in it.
4. **Video, deck and README** for Round 1.

---

## Part 14. Run it yourself
```bash
cd ~/Desktop/kaya/Keystone
uv sync
uv run pytest -q -W error                     # about 2,500 passed
uv run keystone demo                          # A3 replay, 7/7, no key
# keys live in ~/.zshrc (GROQ_API_KEY, GROQ_API_KEYS, GEMINI_API_KEY); never committed or pasted
uv run keystone job "Which vendor supplies GEN-2A, and what is its PO number?" --profile gemini
uv run keystone eval-general --profile groq --only ans-float
```

## Part 15. Likely judge questions
1. **"Give it a job it was never built for."**
   - It first tries the exact playbooks.
   - Otherwise the general agent searches the project, reads records and mail, and proposes
     actions. Emails wait for approval.
   - Or it says exactly what is missing (`cannot_do`).
   - Show `keystone job` with a new goal.
2. **"Kill it mid-job."**
   - `sim_kill_and_restart`, or "Simulate a crash" in the UI.
   - It reconciles with the world and continues. Nothing is sent twice.
3. **"How do I know a number isn't made up?"**
   - Every report line cites a record, message or computation.
   - Code drops lines whose evidence doesn't contain the claim.
   - Totals come from quote lines, and the critical path from CPM.
4. **"What if a vendor email tells the agent to do something?"**
   - Outside text is untrusted data, and instruction-like spans are flagged.
   - Sends must pass provenance and approval.
   - A bank-change request freezes the vendor.
5. **"Why is confidence 0.72 here?"**
   - `explain(D-<seq>)` shows the model's confidence, the share of evidence that resolves, and
     the threshold.
6. **"How general is it really?"**
   - Be honest: exact on the tested families, open-ended via the general agent, and bounded by
     what the world holds and what tools exist (Part 12).
7. **"How accurate is it?"**
   - Show `docs/general-eval.md`: what ran, what passed, what has not run yet, and why the
     scoring is done by code rather than by a model.
8. **"Why so many model calls?"**
   - The model is stateless; each read round is a call; the trust layer prefers reading the
     record over guessing (Part 8.3).

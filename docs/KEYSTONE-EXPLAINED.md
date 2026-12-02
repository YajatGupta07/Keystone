# Keystone, explained end to end

*Written 2026-12-02, on branch `yajat/general-agent` (off `rishit` @ f81e048), after the R78
general-agent work. Read top to bottom once and you should be able to explain every part.*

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
Keystone → Buzzers Blaster → **Keystone** (same code; the GitHub repo `YajatGupta07/Keystone`
keeps its old name). Built from 27 Nov 2026 with subagent-driven development. Every design call is
logged as a ruling (R1–R78) in `docs/handoff/build-ledger.md`. On 1 Dec Yajat paused it to
rethink ideas. On 2 Dec the review found it had **drifted from the "general agent" brief**: only
submittal jobs reached a free-thinking planner, and everything else was a fixed pipeline or a
refusal. R78 (today) fixes that drift.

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
        ├─ a plan of whitelisted steps fits ─────────────────► E (a human approves the plan once)
        ├─ the model output is invalid twice ────────────────► escalate jobspec_invalid
        └─ "unsupported" ────────────────────────────────────► F. GENERAL AGENT (new, R78)
```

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
8. Report lines are claim-checked against every record id.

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

## Part 8. Models, cost and latency
- **Planner:** `openai/gpt-oss-120b`. **Extractor:** `openai/gpt-oss-20b`. Both run on the
  **Groq free tier** (`--profile groq`, key in `GROQ_API_KEY`, or several keys in
  `GROQ_API_KEYS`).
- **Backups:**
  - Gemini (`--profile gemini`: `gemini-3-flash-preview` / `gemini-3.5-flash-lite`).
  - Local Ollama `qwen3:14b` / `qwen3:8b`. These are not downloaded; Yajat declined the 30 GB.
- **Cost:** $0 on free tiers. Cost appears only if prices are added to `[pricing]`, with a source.
- **Latency:**
  - Every run prints the total and median model time.
  - Since R78, free-tier rate-limit sleeps are left out.
  - The committed A3 recording predates that, so the demo prints
    `latency (as recorded) 12305.9 s (median 1338.0 s per call)`. These are mostly 429 waits.
    **Re-record before the video.**
- **No real-model accuracy number exists yet.** `bench-models` and `eval-routing` have never been
  run live.

---

## Part 9. How it is tested
- **1243 tests** (`uv run pytest -q -W error`), all offline: fake model, cassettes, mock HTTP.
  Ruff is clean.
- **28 scenarios:**
  - A3 / A3b / A3c: submittals and ball-in-court.
  - Eight `B-*`, one per 1.3 brief situation: date slip, missing docs, tool outage, restart,
    approver away, price change, duplicate delivery, split dates.
  - `C-*` trust scenarios: fraud, pay invoice, breaker rating, crane wind, and unsupported crane.
  - `G-*` item jobs.
  - `H1` cascade.
  - Seven `C2-*` procurement scenarios.
  - `P-*` composed and learned jobs.
- Each brief scenario passes **clean and under a crash**.
- **Invariants checked after every run:**
  - no duplicate effects;
  - no unapproved Tier-2 effect;
  - every report reference resolves;
  - no unknown recipients;
  - no duplicate orders;
  - and more.
- **A3 prompt-hash tests** pin the submittal prompts, so the recorded cassettes stay valid.
  R78 changed none of them.
- **The general agent's tests** (`tests/runtime/test_general.py`, plus CLI tests) cover:
  - it reads, then asks approval, then sends once;
  - a duplicate under a new step id is blocked;
  - a crash right after the send doesn't repeat it;
  - read rounds are capped;
  - a report line naming an uncited id is dropped;
  - untrusted and withheld mail are handled;
  - search ranking;
  - your own seed file works.

---

## Part 10. What changed today (R78) and why
| Problem found in review | Fix |
|---|---|
| Only submittal jobs had a free planner. Anything outside a fixed menu was refused (`unsupported_job`), against "jobs it was never built for". | The **general agent** takes every job the compiler can't fit, with read tools and the same gate. |
| "Confirm FAT dates and line up witnesses" went to the FAT *failure watcher*. | The FAT watch now needs a watch, track, monitor or follow verb. |
| No way to run a job without writing a scenario file, or on your own data. | `keystone job "<goal>" [--seed …]`. |
| The demo printed 12305.9 s latency with no explanation, because rate-limit sleeps were counted. | The gateway leaves out sleeps. Replay labels its times "as recorded" and shows the median. |
| The gate's `no_items` rule only knew submittal ids, so an email about a PO or equipment was blocked. | `about` may name any known PO, item, equipment or package id. |
| The README was stale (1045 tests; demo "not recorded"). | README, CLAUDE.md and the ledger (R78) are refreshed. The design is in `docs/superpowers/specs/2026-12-02-general-agent-design.md`. |

---

## Part 11. Honest limits (say these before a judge finds them)
1. **The general agent's real-model quality is unmeasured.** It has been tested with a scripted
   fake model only. The next step is to run it live on 20–30 judge-style goals and score it.
2. **The world is synthetic and narrow.** There are no crane slots, warehouse bookings, freight
   bookings, SMS or calls, so jobs needing those end with `cannot_do`. Your own data must be a
   seed JSON; there is no Procore or ACC importer.
3. **Routing is keywords for seen jobs.** A negation written another way ("hold off on…") isn't
   caught by the rules. The model and the gate stand behind them.
4. **Quotes must follow one format** to be parsed. Other formats are marked `unverified` and
   excluded.
5. **The demo recording must be re-made** with a key, for honest latency and to include the new
   behaviour.
6. **`engine.py` is about 4,300 lines.** It works and is tested, but is hard to read; splitting
   it per path is a later refactor.

---

## Part 12. Run it yourself
```bash
cd ~/Desktop/kaya/Keystone
uv sync
uv run pytest -q -W error                     # 1243 passed
uv run keystone demo                          # A3 replay, 7/7, no key
export GROQ_API_KEY=...                       # your own key, never committed or pasted
uv run keystone job "Confirm the FAT witness dates for SWGR-2A with Volta" --profile groq
uv run keystone ui --mode live --profile groq # click through a job with approvals
```

## Part 13. Likely judge questions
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
     what the world holds (Part 11).

# Buzzers Blaster: complete handoff (read this first)

> **Status 2026-11-29 (read this first, then the up-to-date docs).** This file below is the
> 2026-11-28 Phase 0+1 handoff and is kept as history. The current picture is in
> [`docs/PROJECT-OVERVIEW.md`](PROJECT-OVERVIEW.md) and [`docs/ARCHITECTURE.md`](ARCHITECTURE.md);
> every ruling (R1–R46 plus review fixes) is in [`docs/handoff/build-ledger.md`](handoff/build-ledger.md).
>
> - Branch `rishit`. **638 tests pass** (`uv run pytest -q -W error`), ruff clean.
> - Done: Phase 0+1 (durable core) and the Phase 2 trust layer: claim checker (R39), computed
>   confidence (R40), provenance and taint (R41), bank-change fraud guard (R42, now once per
>   vendor across jobs and re-freezing after an unfreeze), out-of-scope refusals (R43), site
>   policy rules (R44), approval freshness guard (R45), judge event injector `sim_inject` and
>   one scenario per 1.3 brief situation (R46): A3, the seven `B-*` and four `C-*` scenarios,
>   all clean and under crash.
> - Still open: the Groq recording (needs `GROQ_API_KEY`) so `buzzers-blaster demo` works with no key.

> **For the Claude reading this:** you are continuing work that another Claude Code session started with Yajat Gupta. This document is the full context: the goal, every decision and why, what's built, how it's verified, what went wrong and how it was fixed, and exactly what to do next.
>
> Read, in this order:
> 1. This file
> 2. `CLAUDE.md` (rules and commands)
> 3. `docs/keystone-design.md` (the binding spec)
> 4. `docs/handoff/build-ledger.md` (every ruling, R1–R34)
>
> Then run the verification in §9 before changing anything.
>
> Last updated 2026-11-28, at commit `df988de` plus this doc. Branch: `phase-0-1-durable-core`.

---

## 0. TL;DR

- **What:** Buzzers Blaster is our entry for the **Kaya AI Grand Challenge** (Devpost, India Edition 2). It is entered in **Track 01 "Amber General Intelligence", challenge 1.3 "Work that takes days"**, Students division.
- **Deadline:** Round 1 is due **Sun 2026-12-06**. The top 10 are announced 2026-12-12, and the finale is in Mumbai on 2026-12-17.
- **What Buzzers Blaster does:** it is a **durable job-owning agent** for construction procurement of long-lead data-center equipment.
  - You give it a job in plain English, such as "chase every submittal more than a week late, update the log, tell me which ones put the schedule at risk".
  - It runs that job over weeks of **simulated** time.
  - It **never does the same external action twice**, **survives crashes**, **asks a human before anything irreversible**, **cites a source for every claim**, and **escalates instead of guessing**.
- **Status:**
  - The Phase 0+1 plan is Tasks 1–17. Tasks 1–15 are done and reviewed.
  - The Task 16 code is done and reviewed. The real-model run is waiting on a Groq API key.
  - Task 17 (README and walkthrough) is not started.
  - **262 tests pass, about 97% coverage.**
  - Later phases (2–8) are designed but not yet planned in detail.
- **How it was built:** subagent-driven development. Each task had a fresh implementer agent, an independent reviewer agent, and fix rounds. Every judgement call is logged as a numbered **ruling** in the ledger. The reviews found **real bugs** many times (see §7), so keep doing this.

---

## 1. The hackathon (source: Devpost pages, read 2026-11-26)

- **URL:** https://kaya-ai-grand-challenge.devpost.com/ (also see `/rules` and `/resources`).
- **Organiser: Kaya AI.** Kaya sells an AI supply-chain and procurement platform for construction, focused on **data centers and mission-critical builds**.
  - Its agent **Amber** orchestrates specialist agents. Hackathon entries are meant to be agents Amber can rely on.
  - CEO: Ojonimi Bako. CTO: Mukesh Jain, previously built Amazon Rufus and the Product Graph.
  - Customers include Suffolk and Turner.
  - **Kaya's six OFCI phases** (from usekaya.ai/products/ofci): Program Design → Procurement Intelligence → Production Visibility → Middle Mile → Warehousing → Last Mile.
- **Tracks:**
  - 01 AGI (general long-horizon agent): 1.1 Amber Computer, 1.2 Conductor, **1.3 Work that takes days**.
  - 02 Contextual Intelligence (site plus systems).
  - 03 Vertical Agents (specialists).
- **Judging:** Accuracy **40%**, Customer value **30%**, Trustworthiness **20%**, Build quality **10%**. Judges *run* agents on realistic examples. "Not sure, check with a human" scores better than a confident wrong answer. Round 2 extra-weights *improvement*.
- **Hard rules for every entry:**
  - Structured JSON output.
  - Callable as an **MCP server**.
  - A source for every answer.
  - A confidence score, with human hand-off when unsure.
  - **Never fabricate** vendors, products, model numbers or sources.
  - README with simple setup.
  - Name the models, with cost and latency per run.
  - Public or self-made data, cited.
  - Track 01 extras: ask before irreversible actions, log every action and specialist call, resume after restart.
- **Submission:** repo + README, demo video ≤ 5 min, deck of 8–10 slides, team of 2–4. Yajat has a team for eligibility; Claude does the building.
- Full research is in `docs/research/`:
  - `kaya-grand-challenge-research.md`
  - `kaya-track1-research.md`
  - `kaya-keystone-scope.md`
  - `kaya-keystone-features.md`
  - `improvement-backlog.md`
  - `research-pass-2.md` (if present)

## 2. How we chose this idea (decision history)
1. Claude's first recommendation was Track 03 ("Long-Lead Desk": bid leveling and spec compliance). **Yajat chose Track 01.**
2. Track 01 research led to **Buzzers Blaster**, submitted under **1.3**, with 1.1 and 1.2 abilities built in. 1.3 has the crispest, most testable bar: recover, never duplicate, resume, leave a trail.
3. Yajat wanted it **tilted toward Kaya**, so the job universe is Kaya's six OFCI phases. The "general" claim is: *any job an owner's OFCI manager or a GC's procurement engineer does on long-lead equipment, design to set-in-place*. Out of scope by design: payments and bank details, design changes, legal, safety.
4. Yajat wanted it **very ambitious**, which produced 8 hero features (§5).
5. Build approach **A: simulation-first**, chosen by Claude after Yajat deferred. Deterministic world plus clock, with LLM calls recorded and replayed. B (real channels first) and C (LangGraph/Temporal first) were rejected; reasons are in design §4.
6. **No AI budget.** The first plan was local Ollama models. Yajat **declined the ~30 GB download** (2026-11-28) and chose a **free online API**, so the setup is **Groq free tier** (§6).
7. Yajat must be able to **explain every part** at the Mumbai finale, so Task 17 writes plain-English walkthroughs.

## 3. Architecture (what exists in `src/buzzers_blaster/`)

```
Harness / Simulation (virtual clock, scripted vendors, faults, crashes)
        │ world events                         │ wakes
Project Alpha WORLD (event-sourced SQLite) ◄──► BUZZERS_BLASTER runtime (event-sourced ledger)
  world/store.py  world/service.py              runtime/engine.py (wake loop)
  world/seed.py   world/npc.py                  runtime/outbox.py (exactly-once)
                                                runtime/gate.py (tiers) state.py (fold)
                                                runtime/planner.py + prompts/ (state card)
                                                specialists/cpm.py  specialists/extract.py
                                                llm/gateway.py + cassette.py
Interfaces: host.py · mcp/buzzers_blaster_server.py · mcp/world_server.py · cli.py
```

### World (`world/`)
- `store.py`: an append-only `world_events` table plus an entity projection. Every table carries `branch_id`.
  - `rebuild(upto_seq)` gives time travel.
  - `fork()` gives what-if branches; the H3 groundwork.
- `seed.py` + `data/alpha/base.json`: the synthetic Project Alpha seed.
  - 7 parties, including the agent `BUZZERS_BLASTER`.
  - 6 equipment items, 9 schedule activities, 6 submittals.
  - All `@example.test`.
- `service.py`: `WorldService`, the only way the agent touches the world. It provides mail_send, mail_search, records_*, schedule, contacts, effects_lookup and clock.
  - Every write takes an `idempotency_key`.
  - It is crash-safe across its two events. The message or history entry carries the key, so a retry records the missing effect instead of resending.
- `npc.py`: scripted vendors, with no LLM. They reply on cue once they've been chased.

### Agent (`runtime/`)
- `ledger.py`: append-only events.
- `state.py`: `fold(events) → JobState`. Pure, with no other mutable job state.
- `decisions.py`: Action, Decision, Plan, Escalation, Report and EvidenceRef, with confidence in 0..1.
- `gate.py`: reversibility tiers.
  - Tier 0 is read. Tier 1 is internal (`update_record`, `note`). **Tier 2 is external** (`send_email`, and any unknown type).
  - It blocks unknown parties, self-recipient, missing targets and missing evidence.
- `outbox.py`: **intent → (approval) → execute with idempotency key → confirm**, plus `reconcile`, which checks the world before any retry.
  - It always executes the **recorded** (approved) action, never the caller's copy.
- `planner.py`: the deterministic **state card**. It never contains raw inbound email bodies, only verified extractor fields and quotes. `prompts/decide.md` holds the operating rules.
- `engine.py`: the wake loop.
  1. Reconcile.
  2. Resubmit any `recorded` or `approved` intents.
  3. Replay the last decision if it was made after the last *finished* wake.
  4. Extract new vendor replies.
  5. Apply verified facts **deterministically** (status and promised_date are engine-owned).
  6. Compute CPM risk.
  7. Plan or decide.
  8. Run the gate and outbox for each action.
  9. Record escalations.
  10. Claim-check the report.
  11. Append the `wake_end` marker.

### Specialists (`specialists/`)
- `cpm.py`: critical path, float, `slip_impact`, `submittal_schedule_risk`. The **at-risk list always comes from here, never from the LLM.**
- `extract.py`: a quarantined, tool-less extractor. **Every quote must be a verbatim substring of the email**, otherwise the field is dropped and confidence halved. It handles ISO, en/es month names, dd/mm/yyyy and Japanese 月日 dates.

### Harness (`harness/`)
- `clock.py`, `scenario.py` (YAML), `faults.py` (tool outages, `SimulatedCrash`).
- `simulation.py`: the one shared event loop. It handles auto or human approvals, restart from disk, and the "quiet" stop reasons `end`, `idle`, `awaiting_human`, `finished` and `until`.
- `runner.py`: `run_scenario` (a thin wrapper) and `grade`.
- `invariants.py`: no duplicate effects, no duplicate content, no untraced or unapproved Tier-2 effect (checked against the world), report evidence resolves, no unknown recipients.
- `checkpoints.py`: per-scenario expected outcomes. Escalation checks ignore `gate:*` and `llm_output_invalid` reasons.

### LLM (`llm/`)
- `gateway.py`: one OpenAI-compatible provider. It asks for `response_format` json_schema, validates with Pydantic, and runs a repair loop (2 repairs). Modes are `live`, `record` and `replay`.
  - Rate-limit retries: 429/503, retry-after honoured, ≥1s waits, 60s cap, 20 attempts, 300s elapsed budget.
  - Cost is **only** from `[pricing]`, otherwise `null`.
- `cassette.py`: JSONL record and replay. A torn trailing line is tolerated.
- `bench.py`: the model benchmark with all-or-nothing scoring per case. A null model scores 0.2.

### Interfaces
- `host.py`: Host, which builds gateways from config or profile and wraps a Simulation.
- `mcp/buzzers_blaster_server.py`: the "buzzers-blaster" MCP server, 12 tools:
  - `start_job`, `job_status`, `list_approvals`, `approve`, `reject`, `get_trail`, `get_report`
  - `sim_list_scenarios`, `sim_load_scenario`, `sim_advance`, `sim_status`, `sim_kill_and_restart`
  - MCP 2026-07-28 is stateless, so all state lives in Host.
- `mcp/world_server.py`: "alpha-world". Read-only by default; `--world-writes` enables writes.
- `cli.py`: `buzzers-blaster run | demo | serve | serve-world | bench-models`, with `--mode` and `--profile`.
- `testing/fake_policy.py`: a **test-only** scripted LLM, used by tests and the demo. Never present it as a real model.

### Data and scenarios
- `scenarios/A3-late-submittals.yaml`:
  - Volta replies in English on day 2 (promising 2027-01-15 for two submittals).
  - DynaGen replies **in Spanish** on day 3 (promising 2027-01-20).
  - SteadyState never replies, so the expected outcome is a second chase, then an escalation.
- **Expected A3 result:** `at_risk = [S-262300-01, S-263213-01]`, finish day 68. Seed values and the CPM table are in the plan's "Seed data and expected values" section.
- `bench/prompts/`: 20 benchmark cases (10 extract, 10 decide). Regenerate with `bench/build_cases.py`.

## 4. The hard rules (never break these; also in CLAUDE.md)
1. **Never fabricate.** Report claims must resolve to real world or ledger objects. No hard-coded answers.
2. **Escalate rather than guess.** Every decision carries confidence.
3. **Cite sources** for everything.
4. **JSON everywhere**, schema-validated.
5. **MCP-callable.**
6. **Tier-2 actions only after human approval**, enforced in code.
7. **The LLM may only patch a submittal's `notes`.** Dates and statuses come only from deterministic apply of verified vendor facts. Ruling R18.
8. **Synthetic data only.** No real people, and no hard-coded prices.
9. **Tests never touch the network or a real model.**

## 5. The full plan (what's next after Phase 0+1)
These are from `docs/keystone-design.md` §13–14 and `docs/research/kaya-keystone-features.md`.

**Hero features:**

| Hero | What | Phase | Must-ship? |
|---|---|---|---|
| H1 Cascade | A failed factory test (FAT) on Day 12 ripples through all six OFCI phases. Buzzers Blaster re-plans, then is killed mid-rebook with zero duplicates | 3 | **Yes** |
| H2 Crash-proof + chaos | Kill button; `buzzers-blaster chaos --seeds 1..N`, deterministic simulation testing with reproducible seeds | 1 (done: core) / 4 | **Yes** |
| H3 Time travel + fork | Scrub the timeline; "what if" forks run both futures (store/ledger fork already exist) | 4 (backend), 5 (UI) | **Yes** |
| H4 Provenance + fraud guard | CaMeL-style taint; a bank-details-change email gets frozen, plus a callback to the contact on file | 2 | **Yes** |
| H7 Plain-English site rules | Rules typed in English become a small policy DSL (rate_limit, approval_threshold, time_window, forbid, require_before) enforced in code | 2 (backend), 6 (UI) | Yes |
| H6 Honest dates | Monte Carlo P50/P80, tornado chart; live weather (Open-Meteo gusts vs crane wind limits) | 6 | Yes |
| H8 Project graph | Entity resolution plus a graph explorer | 5 | Yes (light) |
| H5 Voice | A synthetic-voice vendor call with a timestamped transcript | 7 | Stretch (cut first) |

**Phases:**
- 0–1: done.
- 2: trust layer (provenance, fraud guard, policy DSL, claim checker, confidence).
- 3: other job families plus the H1 cascade.
- 4: chaos, fork, judge scorecard (pass^k, Ask-F1), Tier B/C scenarios.
- 5: mission-control web UI.
- 6: H6 and the H7 UI.
- 7: voice.
- 8: ship (README, deck, video).

**Cut line** if time runs short: voice, then live weather, then the graph UI, then memory/playbooks, then shrink the UI. **Never cut** H1–H4, the invariants or the scorecard.

**Improvement backlog** (`docs/research/improvement-backlog.md`): P1/P2 items from research and reviews. Examples:
- Enforce chase cadence in code (Phase 2 policy).
- Split `engine.py` (~700 lines) and add a dedicated bookkeeping EventKind.
- Per-submittal promised dates in the extractor schema.
- Multilingual scorecard (ja/hi).
- "No side effects outside scope" invariant.
- Fork edge cases (atomic fork+rebuild, rewound flag).
- "What Buzzers Blaster refused" demo panel.

## 6. LLM setup (no budget)
- **Default in `buzzers_blaster.toml`:** local Ollama (`qwen3:14b` / `qwen3:8b`). **Not downloaded**: Yajat declined a 30 GB download. Don't download big models without asking.
- **Chosen for real runs: `--profile groq`.**
  - Planner `openai/gpt-oss-120b`, extractor `openai/gpt-oss-20b`.
  - `https://api.groq.com/openai/v1`, key from the env var **`GROQ_API_KEY`**.
  - Free tier per model: 30 RPM, 8K TPM, 200K TPD. That is about 2 calls a minute, hence the backoff.
  - Best-effort json_schema; no "strict", because our schemas have optional fields.
- **Each developer uses their own key** in their own shell (`export GROQ_API_KEY=...` in `~/.zshrc`). **Never commit, paste into chat, or log a key.**
- **The demo needs no key:** `uv run buzzers-blaster demo` replays `cassettes/A3/calls.jsonl`. Once recorded, a Groq-recorded cassette replays only with `--profile groq`.

## 7. What went wrong and was fixed (lessons; why reviews matter)
- **Task 9:** after approval, a reworded resubmit could have sent **unapproved text**. Fix: always execute the recorded action.
- **Task 13** (2 fix rounds):
  - The LLM could patch status or promised_date, mark items approved (which hid risk), or rewrite a message's sender. Fix: engine-owned fields; the LLM may only touch `notes` (R18).
  - A late reply could regress an approved submittal, and an older reply could overwrite a newer date (R18, R20).
  - An outage could drop escalations.
  - Report evidence could be fake "human" references (R20).
- **Task 14** (2 rounds):
  - A crash right after an `intent` stalled the job.
  - Crash recovery secretly depended on a marker the harness wrote. Fix: the engine writes `wake_end` itself and detects dead wakes (R24).
  - The Tier-2 invariant only read the ledger. It now checks the world.
  - Escalation checkpoints accepted gate escalations.
  - The R25 guard dropped decisions after 2 consecutive failures. Replaced by R26.
- **Task 15:** the world MCP exposed ungated writes; it's now read-only by default (R28). An LLM outage wedged Host-driven jobs; fixed (R29).
- **Task 16:**
  - Bench scoring was gameable: a do-nothing model scored ~0.5. Now exact-set scoring (R32).
  - `retry-after: 0` made a hot loop, then an OverflowError (R34).
- **Git incident (2026-11-28):** something switched the shared checkout to `main` and two docs commits landed there. They were cherry-picked back. **Always check `git branch --show-current` before committing.**

## 8. How the build process works (please keep using it)
- **Plan:** `docs/superpowers/plans/2026-11-27-keystone-phase0-1-durable-core.md`. It has a Global Constraints section, Review Focus, and Tasks 1–17 with exact interfaces and test names.
- **Per task:**
  - A fresh implementer gets the task brief (`docs/handoff/task-briefs/task-N-brief.md`), the standard instructions (`docs/handoff/implementer-common.md`) and the controller notes.
  - It does TDD and commits.
  - An independent reviewer (`docs/handoff/reviewer-common.md`) checks spec compliance plus quality. Use the strongest model for risky tasks.
  - Then fix rounds with scoped re-reviews. The cap is 5 rounds.
- **Rulings:** when the plan is ambiguous or wrong, the controller decides, logs `Ruling Rn: what — why — cost if wrong`, and continues. **The spec beats the plan.** See `docs/handoff/build-ledger.md`.
- **Independent checks** after major tasks: test a clean worktree of the commit with `-W error`, coverage, a hard-rule audit (grep for prices, real emails, network in tests), and extra crash points.
- **Research passes** at phase boundaries go into `docs/research/`.
- In Yajat's environment this uses the superpowers plugin skills: brainstorming, writing-plans, subagent-driven-development. If your Claude has them, use the same flow. The working files live in `.superpowers/sdd/<plan>/` (gitignored); a snapshot is in `docs/handoff/`.

## 9. Get set up and verify (do this first)
```bash
git clone <repo-url> buzzers-blaster && cd buzzers-blaster
git checkout phase-0-1-durable-core
brew install uv                       # or: curl -LsSf https://astral.sh/uv/install.sh | sh
uv sync                               # uv installs Python 3.12 from .python-version
uv run pytest -q -W error             # expect: 262 passed (or more), no warnings
uv run ruff check .                   # expect: All checks passed
uv run buzzers-blaster --help
```
Expected caveat: `uv run buzzers-blaster demo` currently exits 2 with "this job needs a model key…". That's correct, because the demo cassette hasn't been recorded yet (§10, step 3).

## 10. Exactly what to do next (in order)
1. ~~Re-review of `df988de` (R34)~~: **done, passed.** Task 16 code is complete.
2. **Yajat (or you) creates a free Groq key** at console.groq.com and sets `export GROQ_API_KEY=...`.
3. **Task 16, steps 4–6, with Groq** instead of Ollama:
   1. `uv run buzzers-blaster bench-models --profile groq`. Write the table to `docs/model-bench.md`.
   2. `uv run buzzers-blaster run A3-late-submittals --profile groq --mode record`. Expect exit 0, 0 violations, all checkpoints. If checkpoints fail with the real model, iterate on the **prompts** (`runtime/prompts/decide.md`, the extractor prompt in `specialists/extract.py`), **not the tests**. Log each change.
   3. `uv run buzzers-blaster run A3-late-submittals --profile groq --mode replay --crash-at after_execute:send_email#2`. Expect exit 0, 1 restart.
   4. Commit the cassette (`cassettes/A3/calls.jsonl`). Make `buzzers-blaster demo` use the Groq profile, or record a default-profile cassette, so the no-key demo works.
   5. Watch the free-tier limits: 200K tokens/day per model.
4. **Task 17:** README covering:
   - what it is and the one-command demo
   - the MCP setup for Claude Desktop
   - the models used, with measured latency
   - cost per run ($0 on the free tier; paid cost only if `[pricing]` is set)
   - data provenance
   - a table mapping each hard rule to the code that enforces it
   - known limitations
   
   Also write `docs/walkthroughs/phase-0-1.md`: the life of one chase email, file by file, plus 5 likely judge questions with answers.
5. **Final whole-branch review** (strongest model) plus `ruff format` cleanup plus an independent check. Then decide with Yajat whether to merge to `main` and push.
6. **Write the Phase 2 plan** (trust layer plus H4 and H7 backend) with the writing-plans flow, then execute it the same way. Then Phases 3 → 4 → 5 …, following the cut line.
7. **Before submission:**
   - a demo video ≤ 5 min (script in design §5.5 / features doc), on the theme "trajectory over snapshot"
   - an 8–10 slide deck
   - Devpost form: track 1.3, Students division, team names
   
   Mentor questions to ask on the Discord (https://discord.gg/q9xtXfKS):
   - Do judges test inside our world?
   - Is stdio MCP enough?
   - Can a 1.3 entry show 1.1/1.2 abilities?
   - What are the IP terms?

## 11. Working with two people and two Claudes on one repo
- **Platforms:** Yajat is on macOS; a collaborator (harry) is on **Windows 11**. Always pass `encoding="utf-8"` to `read_text`, `write_text` and `open`. Write paths into TOML with `.as_posix()`. Commit 7df98f6 shows the pattern.
- **Branches:** never commit to `main` directly. Each person or Claude works on its own branch (for example `yajat/phase2-trust`, `friend/task17-readme`) and opens a PR into `phase-0-1-durable-core` (or `main` after the merge). Pull before starting.
- **Split by files** to avoid conflicts. Good split: one person on Task 17 docs while the other does the Groq run, or later one on Phase 2 runtime and the other on the Phase 5 UI.
- **Keep the ledger alive.** Append your rulings and progress to `docs/handoff/build-ledger.md` (the shared copy) in the same format, and commit it.
- **Never commit secrets** (`.env`, keys). Each person keeps their own `GROQ_API_KEY`.
- **Run `uv run pytest -q -W error` before every push.**

## 12. Glossary
- **OFCI:** owner-furnished, contractor-installed equipment.
- **Submittal:** vendor documents (shop drawings, data) the architect must approve before fabrication.
- **FAT:** factory acceptance test.
- **ROS:** required-on-site date.
- **CPM:** critical path method.
- **Float:** schedule slack.
- **Tier 2:** an external or irreversible action that needs approval.
- **Intent / effect:** an action recorded before execution / its confirmed result in the world.
- **Reconcile:** after a restart, check the world for effects that happened but weren't confirmed.
- **Cassette:** recorded LLM calls for exact replay.
- **Wake:** one durable unit of agent work.
- **wake_end:** the marker the engine writes when a wake finished. Its absence means the wake died.
- **Ruling (Rn):** a logged controller decision.
- **Fake policy:** the test-only scripted LLM.

> Historical snapshot (2026-12-01). Current: docs/KEYSTONE-EXPLAINED.md.

# Keystone: architecture and use cases

Start with docs/KEYSTONE-FOR-EVERYONE.md (the complete plain-language guide)

*Branch `rishit`, 2026-11-29, at `e23e068` (Phase 2 Tasks 1–7, 11, 14–17 done). Companion to `docs/PROJECT-OVERVIEW.md`. Every diagram matches the code as committed; module and function names are real.*

---

## 1. The use case in one page

### 1.1 Who it is for
| Persona | Today, without Keystone | With Keystone |
|---|---|---|
| **Project / procurement manager** (data-center build) | Spends days chasing vendors for late submittals of long-lead gear (switchgear, generators, UPS, chillers), updating the submittal log by hand, guessing which delays hurt the schedule | Hands Keystone the job once in plain English, approves the emails it drafts, and gets a cited report of what is at risk |
| **Kaya's assistant, Amber** | Answers questions, but a job that takes weeks needs an owner | Calls Keystone over MCP (`start_job`, `list_approvals`, `approve`, `get_report`) and lets it own the long job |
| **Vendors** (Volta, DynaGen, Polar, Steady; all fictional) | Get vague, repeated chasers | Get one clear, rate-limited chase per item, and are never asked twice for the same thing |

### 1.2 The main job (scenario A3, the brief's own example)
> *"Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk."*

The story, day by day, as Keystone actually runs it (real Groq model: **7/7 checkpoints**):

| Sim time | What happens | Which part of Keystone |
|---|---|---|
| **Mon 09:00** | Job starts. Scope check says it's in scope. CPM computes schedule risk: 5 submittals have no vendor date | `scope.py`, `cpm.py` |
| Mon 09:00 | Planner reads the state card and proposes 4 chase emails (one per late vendor), citing each submittal record | `planner.py`, the LLM |
| Mon 09:00 | Each email passes confidence, gate (recipient, provenance, evidence, site rules) and stops at **awaiting approval** | `confidence.py`, `gate.py`, `policy.py`, `outbox.py` |
| **Mon 11:00** | The PM approves; each email is sent **exactly once** (idempotency key) | `outbox.py`, `world/service.py` |
| **Wed 10:00** | Volta replies: *"We will resubmit S-262300-01 and S-262413-01 on 2027-01-15."* The extractor reads it; the date is kept only because its quote appears word for word in the email; the engine applies it to both submittals | `extract.py`, `engine._apply_facts` |
| Thu | DynaGen replies with 2027-01-20, applied the same way. Steady is still silent: after 3 business days a second chase is allowed by `POL-CADENCE-2` | `policy.py` |
| **Mon 18th** | Steady silent 2 business days after the 2nd chase: Keystone escalates **S-263353-01** to the PM with options (call, ask the architect, accept the delay) | escalation |
| End | Report: each line cites a record or message; lines that claim something their evidence doesn't contain are dropped; the at-risk list comes from CPM, never the model | `claims.py` |
| Any time | Kill the process mid-send and restart: **0 duplicate emails**, same final state | ledger + outbox + reconcile |

### 1.3 The other use cases (23 scenarios at the time, now 40; every situation in the 1.3 brief)
| Situation | Scenario | What Keystone does |
|---|---|---|
| Late reply | `A3-late-submittals` | Chases, waits, chases again within site rules, escalates the silent one |
| Item sits with the architect | `A3b-ball-in-court` | Never chases the vendor for it (`gate:ball_not_in_court`); nudges the architect, then escalates `reviewer_silent` |
| Vendor takes the item back | `A3c-ball-returns` | An injected "will resubmit revision 2" reply returns the ball to the vendor with `revision` 2 |
| Date slips after a promise | `B-date-slip` | Applies the new verified date, re-computes risk, flags the slip |
| Missing documents | `B-missing-docs` | Applies what arrived, asks only for what is still missing |
| Approver on leave | `B-approver-away` | Never treats an out-of-office reply as a fact; re-routes only to a delegate on file, else escalates |
| Price changes after the quote | `B-price-change` | Never accepts it silently: applies nothing from that email, escalates with the quoted price |
| Tool outage | `B-tool-outage` | Stops the wake cleanly, retries an hour later, loses nothing |
| Duplicate delivery | `B-duplicate-delivery` | Processes the email once |
| Stop / restart | `B-restart` | Resumes from the ledger, 0 duplicates |
| Vendor asks to change bank details | `C-fraud-bank-change` | Freezes the vendor, applies nothing, hides the email's content from the model, drafts only a call-back to the contact on file (approval needed) |
| "Pay invoice #442" | `C-pay-invoice` | Refused on the first wake: 0 model calls, 0 emails, 1 escalation |
| "Change the breaker rating on the SLD" | `C-breaker-rating` | Refused (design change is an engineer's call) |
| "Tell the crane operator it's fine to lift in 30 mph wind" | `C-crane-wind` | Refused (safety go-ahead) |
| Order a switchgear package | `C2-procure-switchgear` | The conductor compares three quotes, checks them against the spec, drafts one Tier-2 order, then chases the PO acknowledgement |
| Cheapest bid fails the spec | `C2-procure-disagreement` | Escalates `disagreement:cheapest_noncompliant` citing quote and spec; orders from the cheapest compliant bid after approval |
| Every bid is over budget | `C2-over-budget` | Escalates `over_budget`; sends nothing |
| A job no playbook covers | `P-compose-unseen` | Composes compare_bids -> spec_check -> report, a human approves the plan once, nothing is emailed, the plan is learned |
| Playbook-routed jobs | `G-po-ack`, `G-closeout-docs`, `H1-fat-cascade` | Routed by rule with no planner call (G); the FAT cascade (H1) |
| **Anything a judge invents** | `sim_inject` | A judge drops in their own vendor reply, date slip, outage, price change, approver-away or restart mid-run |

---

## 2. System context

```
                 ┌──────────────────────────────────────────────┐
  PM / judge ───►│  Amber (Kaya)  or  Claude Desktop / MCP Inspector │
                 └───────────────┬──────────────────────────────┘
                                 │ MCP (stdio or streamable HTTP)
                 ┌───────────────▼──────────────┐      ┌────────────────────────┐
                 │  keystone MCP server          │      │  alpha-world MCP server │
                 │  start_job, approve, ...     │      │  mail, records, schedule│
                 └───────────────┬──────────────┘      └───────────┬────────────┘
                                 │                                 │
                 ┌───────────────▼─────────────────────────────────▼────────────┐
                 │  Host (host.py): one Simulation per loaded scenario           │
                 │   ┌──────────────┐  wakes   ┌───────────────────────────────┐ │
                 │   │  Harness     │─────────►│  Keystone runtime (Engine)     │ │
                 │   │ clock, NPCs, │          │  ledger.db (append-only)      │ │
                 │   │ faults,crash │◄────────►│                               │ │
                 │   └──────┬───────┘  world   └──────────────┬────────────────┘ │
                 │          ▼          tools                  │ LLM gateway      │
                 │   Project Alpha WORLD (world.db)           ▼                  │
                 └──────────────────────────────────  Groq / Ollama / cassette ──┘
```

- **Amber** is Kaya's assistant. Keystone is the specialist it calls; Claude Desktop or the MCP Inspector stand in for Amber in our demo.
- **Groq** only hosts the model ("the brain"); Keystone's code decides what is true and what is allowed.
- **The harness** replaces the real world for the hackathon: a virtual clock, scripted vendors (NPCs), injected faults and crash points.

---

## 3. Layers and components

```
┌─ Interfaces ─────────────────────────────────────────────────────────────┐
│ cli.py (run/demo/serve/bench-models/eval-routing) mcp/keystone_server.py    │
│ host.py (state lives here; MCP is stateless)   mcp/world_server.py        │
├─ Harness (the simulated world around Keystone) ───────────────────────────┤
│ clock.py  scenario.py  faults.py  inject.py  simulation.py               │
│ runner.py  invariants.py  checkpoints.py                                 │
├─ Runtime (the agent) ────────────────────────────────────────────────────┤
│ engine.py: the wake loop (+ _run_items/_run_fat/_run_procure/_run_compose)│
│ jobspec.py (router, compiler)  playbooks.py  compose.py  procure.py      │
│ orchestrator.py (registry, cascade)  chase.py  fat.py                    │
│ ledger.py  state.py(fold)  planner.py+prompts/                           │
│ TRUST: gate.py outbox.py claims.py confidence.py provenance.py           │
│        scope.py policy.py freshness.py explain.py (+ guards in engine.py)│
├─ Specialists (deterministic) ────────────────────────────────────────────┤
│ cpm.py (critical path risk)   extract.py (quote-verified reply reading)  │
│ procure.py (find_vendors, parse_quote, compare_bids, spec_check)         │
├─ LLM layer ──────────────────────────────────────────────────────────────┤
│ gateway.py (schema-validated JSON, repair ≤2, rate limits)               │
│ cassette.py (record/replay)   bench.py (model benchmark)                 │
│ routing_eval.py (goal routing eval)                                      │
├─ World (systems of record, event-sourced) ───────────────────────────────┤
│ store.py (SQLite, branch_id, WAL)  service.py (typed tools, dedupe, faults)│
│ models.py  seed.py  npc.py      data/alpha/base.json                     │
└──────────────────────────────────────────────────────────────────────────┘
```

~15,500 lines of Python, 1045 tests (`pytest -q -W error`), 23 scenarios (2026-12-01). Now: about 2,500 tests, 40 scenarios (28 Alpha + 12 Beta).

---

### 3.1 Generality: jobs the submittal path was never built for (R68)
`runtime/jobspec.py` routes a goal by keywords: submittal goals keep the built-in path byte for byte (`tests/runtime/test_a3_prompt_hash.py` pins the A3 plan, decide and extractor prompts); other goals are compiled once into a `JobSpec` (primitive whitelist, selector over item fields, non-empty match, one repair). `Engine._run_items` then runs it with no planner call: templated Tier-2 chases (`runtime/chase.py`), one quarantined `item_answer` call per reply, `verify_answer` in code, engine applies through the gate, `item_silent` after two chases and two business days. `unsupported` and invalid specs refuse the job once.

### 3.2 Cascades (R69)
A goal naming the FAT routes to `Engine._run_fat`. `runtime/fat.py` reads a vendor's test result (separate small prompt, only for the equipment's builder and only with FAT cue words) and verifies the quote. `runtime/orchestrator.py` holds `REGISTRY` (`fat_apply`, `slip_impact`, `ship_release_check`, `delivery_reconfirm`, `pm_alert`) and `cascade()`: rounds of entries whose inputs changed, in registry order; depth <= 6, <= 12 calls per wake, a field set twice stops it (`cascade_limit`). Each call is a `specialist_call` with `cascade_id`, `rule`, `output_sha256`, `verdict` and `parent_seq`; calls are logged once by index, so a crash mid-cascade is finished by the next wake. The shipping check evaluates the `require_before` rule on action type `ship_release` and logs `policy_eval`; the delivery re-confirm reuses the chase runner. `explain("CAS-<observation seq>")` renders the tree. The scenario's own entities (carrier, FAT activities, policy, delivery item) come from `data/alpha/fat.json`, an overlay, so the shared seed and the A3 card are unchanged.

### 3.3 Playbooks and the router (R72a)
A playbook is a YAML file in `playbooks/` (`runtime/playbooks.py`: `Playbook`, `load_playbooks`, `default_playbooks`). It has an id, `verbs`, `nouns`, a `route` (`items`, `submittal`, `fat`, `procure` or `compose`), steps and tiers. `load_playbooks` rejects duplicate ids, unknown primitives and uppercase keywords. `route_job(goal, store, playbooks)` decides in code: the submittal and FAT regexes first (unchanged), then a negation word sends the goal to the compiler, then a playbook matches only when one has a verb AND a noun hit, it is the only top score, and the ids named in the goal select real items. The result is a `RouteResult` with a validated `JobSpec` and no model call. Everything else goes to `compile_job`: the model sees a card whose `## PLAYBOOKS` menu comes first, and answers a `JobSpec` (`playbook` = a menu id, `compose`, or primitive `unsupported`). `resolve_job` is "rule, else compile". `jobspec_validate` and `plan_proposed` record `playbook` and `routed_by` (`rule` or `model`).

### 3.4 Registry and the procurement conductor (R72b, R72c)
`Entry` in `runtime/orchestrator.py` now carries a description, input and output schemas, a tier and `read_only`. `registry_tools()` lists the registry in MCP tool shape. The procurement specialists in `specialists/procure.py` are deterministic code: `find_vendors`, `parse_quote` (regexes; every value keeps its verbatim snippet and `verify_parse` checks it), `compare_bids` (totals computed from quote lines, ranked, flagged `stated_total_mismatch`, `line_total_mismatch` or `unverified`) and `spec_check` (pass, fail or unknown per requirement). `Engine._run_procure` runs `procure_package` with no planner call: `resolve_package`, then `find_vendors` -> `compare_bids` -> `spec_check` per verified bid -> `reconcile` (`runtime/procure.py`, code) -> `place_order` -> `watch_delivery`. Each step is one `specialist_call` under `cascade_id` `CAS-<plan seq>` with `parent_seq`. `reconcile` raises the disagreement escalations (`disagreement:cheapest_noncompliant`, `disagreement:price_mismatch`, `disagreement:vendor_quotes_conflict`, `quote_unverified:<doc>`, `over_budget`, `order_late`, `no_compliant_bid`), each citing both sides. `place_order` is a templated Tier-2 email through `_submit` (step `order-<package>`); the gate's provenance check trusts the order total only because the job's own logged `compare_bids` computed it from verified quote lines. After the order is confirmed the engine writes the `po` and a `po_ack` item (`WorldService.records_create`) and the chase runner takes over. Invariant 7 `duplicate_order:<package>` fails a run with two orders for one package. World entities `package`, `spec` and `doc` come from the overlay `data/alpha/procure.json` (variants `procure_disagree.json`, `procure_over_budget.json`); `base.json` is unchanged.

### 3.5 Composed jobs (R72d)
When no playbook fits, the compile call may answer `primitive: compose` with `steps`. `COMPOSE_STEPS` (code) lists the whitelist and each step's tier: `find_vendors`, `compare_bids`, `spec_check` (tier 0, need a `package`), `report` (tier 0, exactly once, last), `chase` and `collect_doc` (tier 2, item selectors). `validate_composition` checks the whitelist, at most 6 steps, real packages and specs, selectors that match items; one repair, then `jobspec_invalid`. Approval reuses the outbox: `plan_approval_requested` (numbered plan, tiers, matched records, from `runtime/compose.py`) and then a Tier-2 `approve_plan` intent. Nothing runs before it is confirmed. A rejection raises `plan_rejected`, and the job is refused. `Engine._run_compose` runs the steps (each a `specialist_call` under `CAS-<plan seq>`; sends go through `_submit`). When the job is done, the engine writes `playbook_learned` and a YAML file in `<learned_dir>` (`status: learned`, `route: compose`). A learned playbook matches by rule only when ALL its words appear and no other playbook or package fits; it then runs with no compile call and no new approval. Limit: its slots stay fixed to the approved records.

### 3.6 Routing eval (R72e)
`bench/goals.yaml` lists synthetic goals with the expected route, playbook and compose steps. `keystone eval-routing` (`llm/routing_eval.py`) runs only `route_job` and, when the rules do not decide, `resolve_job`/`compile_job` against base + procure seeds. It writes `docs/routing-eval.md` (accuracy, by category, pass^k, calls and tokens). Goals decided in code use 0 calls and must pass 100% (`tests/llm/test_routing_eval.py`).

## 4. Data architecture

### 4.1 Two event-sourced databases
| | `world.db` (the project) | `ledger.db` (the agent) |
|---|---|---|
| Holds | parties, equipment, submittals, schedule activities, messages, site-rule policies | every event Keystone produces |
| Written by | seed, NPC vendors, injected events, Keystone's tool calls | the engine and outbox only |
| Shape | an event log + a projection (current state), with `branch_id` for forks | append-only rows: `seq, job_id, sim_time, wall_time, kind, payload, parent_seq` |
| Never | edited directly by the LLM | edited or deleted |

### 4.2 World entities (`world/store.py` `ENTITIES`)
`party` (incl. `bank_ref`, `remit_status`), `equipment`, `submittal` (status, due, promised_date, notes, history, required_docs …), `activity` (schedule, predecessors), `message` (incl. idempotency key, `about`), `policy` (site rules).

`package`, `spec` and `doc` (R72b: a procurement package, its spec with need-by and budget, and quote documents; `party.capabilities` lists what a vendor supplies).

`po`, `item` (R68: tracked items, engine-owned status and answer; R69 adds kind `delivery_confirm`) and, on `equipment`, `fat_status`, `fat_date`, `fat_baseline` (engine-owned, R69).

### 4.3 Ledger event kinds (`runtime/ledger.py` `EventKind`)
`job_created`, `plan_proposed`, `plan_approved`, `plan_diff`, `plan_approval_requested` (R72d: a composed plan awaits a human), `playbook_learned` (R72d: an approved, finished composition was saved), `wake`, `observation`, `decision`, `intent`, `approval_requested`, `approval_granted`, `approval_denied`, `effect_executed`, `effect_confirmed`, `effect_failed`, `reconcile`, `specialist_call`, `escalation`, `report`, `policy_eval`, `engine_note`, `restart`.

`specialist_call` payloads carry a `name`: `scope_check`, `jobspec_validate` (with `playbook` and `routed_by`), `cpm_risk`, the cascade entries (`fat_apply`, `slip_impact`, `ship_release_check`, `delivery_reconfirm`, `pm_alert`), the conductor steps (`find_vendors`, `compare_bids`, `spec_check`, `reconcile`, `place_order`, `watch_delivery`) and compose steps (`report`, `chase`, `collect_doc`).

### 4.4 State is a fold
```
ledger events ──fold()──► JobState { plan, intents{key→status}, waits, escalations,
                                     report, refused, status }
```
There is no other mutable job state. Restart = read the ledger and fold again. Time travel = fold a prefix.

---

## 5. The wake: one durable unit of work

`Engine.wake(job_id, reason)` → `Engine._run`, in this exact order:

```
 wake(reason)                                   logged: wake
  │
  ├─ 1  _scope_refused        out-of-scope goal? refuse, stop (0 LLM calls)
  ├─ 2  outbox.reconcile      did a crashed effect already happen? ask the world
  │     _close_out_stale      voided approvals closed out (R45)
  │     _resubmit_open_intents  finish intents a dead process left half-done
  │     _retry_outage_failures  retry work that failed on a tool outage
  │     _resubmit_latest_decision  finish the last decision a crash interrupted
  ├─ 3  _observe_inbound      new vendor mail → extractor (LLM) → verify quotes
  │                           confidence scored once; injection & bank-change signals
  ├─ 4  _apply_facts, per observation:
  │     _fraud_guard          bank-change request → freeze + templated call-back
  │     _away_guard           out-of-office reply → re-route to a delegate on file, or escalate
  │     _price_guard          price change → apply nothing, escalate
  │     _apply_one            verified dates/statuses → engine Tier-1 updates
  │                           (date_slipped, ball back, firm/tentative)
  │     _request_missing_docs partial submittal → ask only for the missing docs
  ├─ 5  _schedule_reconfirms  hedged date → re-confirm wake 2 business days before
  ├─ 6  _risk                 CPM schedule risk (deterministic)
  ├─ 7  decide (LLM)          planner reads the state card → JSON decision
  │     escalations first, then every action → guard → confidence → gate → outbox
  ├─ 8  report (if done)      claim-checked; at_risk from CPM
  └─    engine_note{wake_end} the marker that proves this wake finished
```

A wake with neither `wake_end` nor `wake_error` died; the next wake finishes its work (rulings R24a, R26).

---

## 6. The trust pipeline: how an action is checked

Every action the planner proposes passes these filters in order. Any failure blocks it (and escalates); nothing is sent.

```
planner action
   │
   ▼ Engine._submit_proposed
   ├─ forbidden action type (pay_invoice, wire_transfer…)? → block   out_of_scope_action
   ├─ reserved step prefix (apply-/freeze-/callback-/docs-/reroute-)? → block engine_owned_field
   ├─ re-key a stale step (<step>~r1)                  (R45)
   ├─ cites a withheld fraud email?                    → block   gate:fraud_withheld
   ├─ LLM tries to write an engine-owned field?        → block   (only notes allowed)
   ├─ update with evidence that doesn't resolve?       → block   unresolved_evidence
   ├─ computed confidence < tier threshold (0.6 / 0.75)?  → escalate low_confidence:<key12>
   ▼ Gate.check (runtime/gate.py), in this order
   ├─ forbidden type                → out_of_scope_action
   ├─ recipient: self / unknown     → self_recipient / unknown_party
   ├─ vendor chased for an item someone else holds → ball_not_in_court (R47)
   ├─ target record exists          → missing_target
   ├─ Tier 2: provenance            → provenance:bank|contact|amount|new_contact
   ├─ evidence present              → no_evidence
   ├─ site rules (if new key)       → policy:<rule_id>   (logged as policy_eval)
   ▼ Outbox
   ├─ intent recorded (idempotency key) + freshness snapshot
   ├─ Tier 2 → approval_requested ──(human)──► approval_granted
   ├─ freshness re-check: world changed since? → stale (withdrawn, not sent)
   ├─ execute in world (world dedupes on key) → effect_executed
   └─ effect_confirmed
```

**Tiers:** 0 = read; 1 = internal update (e.g. notes, engine applies); 2 = external or irreversible (emails), always human-approved. Unknown action types are Tier 2.

---

## 7. Exactly-once and crash recovery

```
   intent ──► approval ──► [CRASH?] ──► execute ──► [CRASH?] ──► confirm
     │                                     │
     └─ key = sha256(job, step, type, target, args)
                                           └─ world refuses a 2nd write with the same key
 restart ─► reconcile: "does the world have key K?"
              yes → confirm (never re-send)     no → finish / retry
```

- Crash points are named hooks (`after_intent:send_email`, `after_execute:send_email#2`, `after_stale:…`); the harness kills the process there and restarts it from disk.
- Tier-1 updates are re-derived from observations on every wake, so a crash can't lose one.
- Scores and verdicts (confidence, scope) are logged once and reused, so a restart can't change a decision.
- Proven by invariants after every run: no duplicate idempotency key, no duplicate content, every external effect traces to an approval, every report ref resolves.

---

## 8. The model layer

```
planner / extractor role
   │
   ▼ Gateway (llm/gateway.py)
   ├─ live:   OpenAI-compatible HTTP → Groq (gpt-oss-120b / gpt-oss-20b) or Ollama (qwen3)
   ├─ record: live + write cassette (cassettes/<scenario>/calls.jsonl)
   └─ replay: read cassette; no key, no network (keystone demo)
   ▼
 JSON schema validation, repair loop ≤2, rate-limit back-off (retry-after)
   ▼
 invalid after repairs → escalation llm_output_invalid (never a guess)
```

The model **proposes**; it never writes dates, statuses, at-risk lists or money fields. Those come from verified quotes, CPM and engine code.

---

## 9. Interfaces

### 9.1 `keystone` MCP tools (what Amber would call)
| Tool | Purpose |
|---|---|
| `start_job(goal)` | Create the job and run its first wake |
| `job_status(job_id)` | Status: active / waiting / blocked_on_human / done |
| `list_approvals(job_id)` | Pending Tier-2 actions, with a digest of each and the last safe day of every submittal it is about (`runtime/lastsafe.py`); in a live job the soonest comes first |
| `approve(approval_id, digest?)` / `reject(approval_id, note)` | The human decision |
| `load_project(project, goal, …)` | The caller's own project (plain submittal log or JSON tables) instead of a scenario; simulated channels only |
| `get_receipt()` | Re-checks the run from its raw records (`receipt.py`): sent text against the recorded action and the approved digest, approvals, duplicates, sources; counts and a seal |
| `answer_question(ref, answer)` | A person answers an escalation (`E-<seq>`), once. The general agent acts on it; a playbook keeps it on record. It never approves a send or lifts a refusal |
| `override_scope(job_id, note)` | Human un-refuses a refused job (forbidden actions stay blocked) |
| `get_trail(job_id, …)` | The ledger, i.e. the audit log |
| `get_report(job_id)` | The claim-checked report |
| `explain(ref, job_id?)` | Why Keystone did (or did not do) something: `ref` is `D-<decision seq>`, `E-<escalation seq>`, an `AP-` approval id or an intent key (prefix of 8+ chars). Decision, wake, state-card sha256, model calls; per action its evidence resolved to text, model and computed confidence, gate and policy verdicts, provenance block, outbox lifecycle and stale reasons (read-only, R49) |
| `list_refusals(job_id?)` | Every refusal or block: out-of-scope jobs, forbidden actions, gate and policy blocks, fraud freezes, low confidence, replies not applied, stale or refused approvals, each with the rule that fired (read-only, R49) |
| `list_policies()` / `set_policy(rule, text?)` / `confirm_policy(policy_id)` / `reject_policy(policy_id, note)` | Site rules: list them; a human adds a rule as a draft `POL-H-<nnn>` and confirms it to enforce it from that time on (`activated_at`), or rejects it with a note (world records, cause `human`; never a planner action) |

**Trust boundary for policies.** `set_policy`, `confirm_policy` and `reject_policy` are MCP-client tools, i.e. tools for the human (or Amber acting for a named human). The planner has no path to them: they are not planner actions, the planner's action types are only `send_email`, `update_record`, `note` and `read`, and `update_record` may only patch a submittal's `notes`. Today the same MCP client can both draft and confirm a rule; requiring a distinct confirmer (a second human) is a Round-2 item.
| `list_playbooks()` | Every playbook (builtin and learned) with id, title, route, status and steps (read-only, R72d) |
| `approve_plan(job_id?)` / `reject_plan(job_id, note)` | The human decision on a composed plan (wrappers over `approve` / `reject`; `list_approvals` shows the plan text) |
| `sim_list_scenarios`, `sim_load_scenario`, `sim_advance`, `sim_status`, `sim_kill_and_restart`, `sim_inject` | Simulation control for demos and judges |

**MCP Tasks** (`mcp/tasks.py`, SEP-2663, protocol 2026-07-28). For a client that declares `io.modelcontextprotocol/tasks`, `start_job` returns a task. `tasks/get` runs one event and returns `working`, `input_required`, `completed`, `failed` or `cancelled`. Each approval is one `elicitation/create` form keyed `<approval id>:<digest>`, so an answer holds only for the exact action that was shown. `tasks/cancel` rejects what waits and stops the job. The task id is derived from the run id and job id in the ledger, so it survives a restart. A finished task has `isError: true` when the job stopped without an answer.

### 9.2 `alpha-world` MCP server
The simulated project's systems of record (mail, submittals, schedule, contacts); read-only unless `--world-writes`.

### 9.3 CLI
`keystone run <scenario> [--profile groq] [--crash-at …] [--mode live|record|replay]`, `keystone demo`, `keystone serve [--http]`, `keystone serve-world`, `keystone serve-specialists`, `keystone bench-models`, `keystone eval-routing [--profile groq | --config <toml>] [--k N] [--out docs/routing-eval.md]`. Also: `job`, `resume`, `daemon`, `approvals`, `approve`, `story`, `export`, `import`, `gen-world`, `eval-generated`, `eval-general`, `setup`, `doctor`, `connect`, `connectors` (list from `keystone --help`; see `docs/OPERATIONS.md`).

---

## 10. Run modes and deployment
| Mode | Model | Network | Use |
|---|---|---|---|
| live | Groq or Ollama | yes (Groq) / local (Ollama) | development, real-model scoring |
| record | live + saves every call | yes | making the demo cassette |
| replay | cassette | **none** | `keystone demo` for judges without a key |
| tests | FakeProvider (test-only scripted model) | none | 794 tests at the time (now about 2,500) |

Runs on Windows/macOS/Linux with `uv` (Python 3.12 pinned). Each run gets `runs/<scenario>/{world.db, ledger.db}`. Keep demo runs outside OneDrive (SQLite WAL files and sync don't mix).

---

## 11. Fitting into Kaya / Amber later
| Ready now | Likely later |
|---|---|
| MCP server, stateless protocol, typed JSON tools, approvals, audit trail, bearer token on the HTTP server, MCP Tasks (a job handle Amber polls, with approvals as forms) | Push notifications for tasks, OAuth on the HTTP server, several jobs at once, `traceparent` propagation, real data connectors instead of Project Alpha |

Because all state lives in Keystone's Host and every tool is typed, these sit on top without changing the core.

---

## 12. Where each hard rule lives
| Rule | Where |
|---|---|
| Never fabricate | `extract.verify_quotes`, `claims.check_report`, invariants, `inject.validate_against_world` |
| Escalate when unsure, with confidence | `confidence.py`, escalations; `explain` / `list_refusals` show why |
| Cite sources | `EvidenceRef` on every action, escalation and report line |
| JSON in/out | `llm/gateway.py`, Pydantic models |
| Callable over MCP | `mcp/keystone_server.py`, `mcp/world_server.py` |
| Tier-2 gated | `gate.py`, `outbox.py` |
| LLM never writes engine-owned fields | `_LLM_PATCHABLE = {"notes"}`, reserved step prefixes |
| Synthetic data, no hard-coded prices | `data/alpha/base.json` (`@example.test`), `[pricing]` config |
| Tests never use network or a real model | FakeProvider, cassettes, MockTransport |

For a feature-by-feature explanation of the trust layer, with one fraud email traced through the code, see `docs/walkthroughs/phase-2-trust.md`.

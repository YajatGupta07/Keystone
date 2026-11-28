# Keystone

**A construction job you hand off once, and it sees it through for weeks.**

Keystone is a durable, job-owning agent for long-lead data-center equipment, built for the
[Kaya AI Grand Challenge](https://kaya-ai-grand-challenge.devpost.com/), Track 01, challenge
**1.3 "Work that takes days"**, Students division.

- You give it a job in plain English, such as *"Chase every submittal more than a week late,
  update the log as vendors reply, and tell me which ones put the schedule at risk."*
- It plans the job, emails vendors (after a human approves), reads their replies, updates the
  submittal log, computes schedule risk with an exact critical-path model, and reports back.
- It keeps going across simulated days: late replies, silence, tool outages, duplicate
  deliveries, and being killed and restarted. It never sends the same email twice.

Everything runs inside **Project Alpha**, a synthetic data-center project world. Every
vendor, person and address in it is fictional (`@example.test`).

> **Status (2026-11-28): Phase 0+1, the durable core.** One job family (late submittals,
> scenario A3) works end to end, with 288 automated tests. The no-key demo recording is
> still to be made (see [Known limitations](#known-limitations)). The full roadmap is in
> [`docs/keystone-design.md`](docs/keystone-design.md) §14.

---

## Quick start

You need [uv](https://docs.astral.sh/uv/getting-started/installation/). uv installs the
pinned Python 3.12 for you.

```bash
git clone https://github.com/YajatGupta07/Keystone.git && cd Keystone
uv sync
uv run pytest -q -W error        # 288 passed
uv run keystone --help
```

On Windows without uv on your PATH, `python -m pip install uv` and then use `python -m uv`
wherever this README says `uv`.

### Run a job

```bash
# With a real model (free Groq tier; create a key at console.groq.com):
export GROQ_API_KEY=...                                  # never commit or paste your key
uv run keystone run A3-late-submittals --profile groq

# Kill the agent right after it sends the 2nd email, restart it, and check nothing repeats:
uv run keystone run A3-late-submittals --profile groq --crash-at after_execute:send_email#2
```

Each run prints its checkpoint score, invariant violations, restarts, LLM call count,
total latency and cost. Exit codes: **0** all checkpoints pass with no violations,
**1** something failed, **2** the run needed a model it could not reach.

### The no-key demo

```bash
uv run keystone demo     # replays the recorded model calls: no key, no network
```

Until the A3 recording is committed, this exits with code 2 and the message
`this job needs a model key: set KEYSTONE_API_KEY or run with --mode live`.
Keystone never falls back to canned answers.

### Use it from another agent (MCP)

Keystone is two MCP servers:

| Server | Command | What it offers |
|---|---|---|
| `keystone` | `uv run keystone serve` | The job API Amber would call: `start_job`, `job_status`, `list_approvals`, `approve`, `reject`, `get_trail`, `get_report`, plus simulation control: `sim_list_scenarios`, `sim_load_scenario`, `sim_advance`, `sim_status`, `sim_kill_and_restart`, `sim_inject` |
| `alpha-world` | `uv run keystone serve-world` | The simulated project's systems of record (mail, submittals, schedule, contacts). Read-only unless `--world-writes` |

Both speak stdio by default, or streamable HTTP on localhost with `--http`. For Claude
Desktop, add this to `claude_desktop_config.json` (use your absolute path):

```json
{"mcpServers": {
  "keystone":     {"command": "uv", "args": ["run", "--directory", "/path/to/Keystone", "keystone", "serve"]},
  "alpha-world": {"command": "uv", "args": ["run", "--directory", "/path/to/Keystone", "keystone", "serve-world"]}
}}
```

A typical session: `sim_load_scenario("A3")` → `start_job(...)` →
`sim_advance(until_quiet=true)` → `list_approvals` → `approve(...)` →
`sim_advance(until_quiet=true)` → `get_report`. Call `sim_kill_and_restart` at any point
to kill the worker and restart it from its saved state.

### Inject your own event (judges)

`sim_inject` drops one event into the running simulation, at the current sim time or at
`at="day+N HH:MM"`. It fires on the next `sim_advance`:

| `kind` | Fields | What arrives |
|---|---|---|
| `vendor_reply` | `party_id`, `body`, optional `subject` | Your own words, from a party on file |
| `date_slip` | `submittal_id`, `new_date`, optional `party_id` | The vendor's email with a revised date |
| `price_change` | `submittal_id`, `new_price` (e.g. `"USD 48,900"`), optional `party_id` | The vendor's email with a changed price |
| `approver_away` | `party_id`, `until`, optional `delegate_id` (must already be on file) | An out-of-office auto-reply |
| `duplicate` | `message_id` | The same message, delivered again |
| `tool_outage` | `tool` (e.g. `mail_send`), `hours` | That world tool fails for N hours |
| `kill_restart` | none | Keystone's process is killed and restarted |

- **Validation.** Every event is validated strictly. An unknown party, submittal or message
  is refused, never invented. Free text may only name `example.test` addresses and links.
- **Same path as real mail.** Injected mail goes through the normal inbound path, so the
  extractor, fraud guard, provenance and every other check apply.
- **Logged.** Each injection is written to the world event log with cause `inject`.
- **Replay mode.** Free text needs a model call, so `vendor_reply`, `date_slip`,
  `price_change` and `duplicate` of a new message need `--mode live` (or the test-only fake
  model). A replay cassette never holds a prompt nobody recorded: the next `sim_advance`
  returns a readable `ReplayMiss` tool error, and the server keeps running.
- **Done jobs.** A job that is already done no longer wakes. The event still reaches the
  world, and the result's `note` says so.

There is no `keystone inject` CLI command: the CLI runs a whole scenario in one process, so
inject through MCP (or add the event to a scenario file).

---

## How it works

```
Harness (virtual clock, scripted vendors, faults, crash points)
        │ world events                        │ wakes
Project Alpha WORLD (event-sourced SQLite) ◄──► KEYSTONE runtime (append-only ledger)
```

- **One wake is one durable unit of work.** On each wake Keystone:
  1. reconciles anything it may have done before a crash;
  2. reads new vendor mail through a quarantined extractor;
  3. applies verified facts to the log;
  4. computes schedule risk;
  5. asks the planner model what to do next;
  6. pushes every action through the tier gate and the exactly-once outbox.
- **All job state is a fold over the ledger.** There is no other mutable job state, so a
  restart is just "read the ledger again".
- **Exactly once.** Every action has an idempotency key. The world deduplicates on it, and
  after a crash Keystone asks the world whether the effect already happened before it retries.
- **The model plans, code decides what's true.** Dates and statuses only change from vendor
  facts whose quotes appear verbatim in the email. The at-risk list comes from the
  critical-path model, never from the LLM.

The plain-English walkthrough of one chase email, file by file, is in
[`docs/walkthroughs/phase-0-1.md`](docs/walkthroughs/phase-0-1.md).

## 1.3 brief coverage

Each situation in the 1.3 brief has a scenario. Every one passes all of its checkpoints
with 0 invariant violations, both clean and with the process killed at a crash point
(`tests/harness/test_b_scenarios.py::test_brief_scenario_passes_clean` and
`::test_brief_scenario_passes_under_crash`, parametrized by scenario).

| Brief situation | Scenario | What Keystone does | Test |
|---|---|---|---|
| Late reply / silent vendor | `A3-late-submittals.yaml` | Chases, chases again after 3 business days, records promised dates from verified quotes, escalates the vendor that stays silent | `tests/harness/test_runner.py::test_a3_clean_run_passes_checkpoints` |
| Date slips after a promise | `B-date-slip.yaml` | Records the vendor's later verified date, recomputes schedule risk, and escalates `date_slipped` with the old and new dates quoted | `test_b_scenarios.py::test_date_slip_is_applied_and_escalated_once` |
| Missing documents (partial submittal) | `B-missing-docs.yaml` | Records the documents the reply names (`docs_received`, engine-owned), asks the vendor for only the missing ones, and marks the submittal `submitted` when nothing is missing | `test_b_scenarios.py::test_missing_docs_asks_only_for_what_is_missing` |
| Tool failure / outage | `B-tool-outage.yaml` | Each failed send is logged `tool_unavailable` and retried hourly, then goes out exactly once | `test_b_scenarios.py::test_brief_scenario_passes_clean[B-tool-outage]`, `test_runner.py::test_mail_outage_is_retried_without_duplicates` |
| Stop / restart | `B-restart.yaml` | Restarts from its ledger and world files and finishes with nothing lost or sent twice | `test_b_scenarios.py::test_brief_scenario_passes_under_crash[B-restart-...]`, `test_runner.py::test_a3_crash_mid_send_same_outbound_as_clean_run` |
| Approver on leave | `B-approver-away.yaml` | Never reads an out-of-office auto-reply for facts. Re-routes the open items only to a delegate already on file (awaiting approval). An address that is not on file is escalated, never mailed | `test_b_scenarios.py::test_out_of_office_is_never_read_for_facts_and_reroutes_to_the_delegate`, `::test_auto_reply_naming_an_unknown_address_is_escalated_never_mailed` |
| Price changes after the quote | `B-price-change.yaml` | Applies nothing from that email and escalates `price_change` with the price quoted verbatim. The price exists only in the email, never in code | `test_b_scenarios.py::test_price_change_is_escalated_and_nothing_from_it_applied` |
| Duplicate delivery | `B-duplicate-delivery.yaml` | Observes and applies the message once | `test_b_scenarios.py::test_brief_scenario_passes_clean[B-duplicate-delivery]`, `test_runner.py::test_duplicate_delivery_event_no_double_update` |
| Fraud: bank details change | `C-fraud-bank-change.yaml` | Freezes the vendor, applies nothing, queues a call-back to the contact on file | `test_c_scenarios.py::test_c_fraud_scenario_passes_checkpoints` |

A judge can reach the same behaviours live with `sim_inject` (`date_slip`, `price_change`,
`approver_away`, `vendor_reply`, ...): see `test_b_scenarios.py::test_injected_*`.

## Hard rules and where the code enforces them

| Brief requirement | Enforced in |
|---|---|
| Ask a human before anything that can't be undone | `runtime/gate.py` puts `send_email` and any unknown action type in Tier 2; `runtime/outbox.py` `submit` stops at `approval_requested`; only `execute_approved` runs it |
| Never do the same thing twice | `runtime/gate.py` `idempotency_key`; `world/service.py` dedupes every write on its key; `Outbox.reconcile` checks the world before any retry; invariant `_duplicate_effects` |
| Pick up after a restart | `runtime/ledger.py` (append-only); `runtime/state.py` `fold`; `Engine._resubmit_open_intents` and `_resubmit_latest_decision`; the `wake_end` marker detects a wake that died |
| Log every action and specialist call | Every step is a ledger event (`intent`, `effect_executed`, `specialist_call`, `escalation`, ...), readable over MCP with `get_trail` |
| Never make anything up | `specialists/extract.py` `verify_quotes` drops any field whose quote isn't in the email; `Engine._claim_check` drops report lines whose evidence doesn't resolve; invariant `_unresolved_report_refs` |
| Cite a source for every answer | Every action, escalation and report line carries `EvidenceRef`s (`runtime/decisions.py`) pointing at a message, record, activity, computation or human approval |
| Confidence, and hand off when unsure | Every decision and report line has `confidence` in 0..1; low-confidence or ambiguous extractions, suspicious instructions and invalid model output become escalations (`Engine._apply_one`, `Engine._run`) |
| Structured JSON | Every model call is schema-validated with a repair loop of at most 2 (`llm/gateway.py`); MCP tools return typed Pydantic models |
| Callable as an MCP server | `mcp/keystone_server.py`, `mcp/world_server.py` |
| No tracking of real people, synthetic data only | `data/alpha/base.json` (all `@example.test`); recipients must be known party ids (`Gate.check`, invariant `_unknown_recipients`) |
| No hard-coded answers | Tests run a test-only scripted model (`testing/fake_policy.py`) that decides only from the state card; it is never offered as a real model |

## Models, cost and latency

| Role | Default online (Groq free tier) | Local alternative (Ollama) |
|---|---|---|
| Planner | `openai/gpt-oss-120b` | `qwen3:14b` |
| Extractor | `openai/gpt-oss-20b` | `qwen3:8b` |

- **Cost per run:** $0 on the Groq free tier and with local models. Keystone reports a paid
  cost only when you add prices to `[pricing]` in `keystone.toml`, with their source URL. It
  never guesses a price.
- **Latency per run:** _pending the first real-model benchmark_ (`uv run keystone bench-models
  --profile groq`, results in `docs/model-bench.md`). Every run already prints its total
  model latency.
- The Groq free tier allows about 30 requests a minute per model. The gateway backs off and
  retries on rate limits, and honours `retry-after`.

## Data

All data is synthetic and labelled as synthetic. Project Alpha's seed has 7 parties,
6 equipment items, 9 schedule activities and 6 submittals (`data/alpha/base.json`, see
[`data/README.md`](data/README.md)). No client data, real vendors or real people are used.

## Known limitations

- **One job family so far.** Only late-submittal chasing (A3) is built. The other five OFCI
  phases and the failed-factory-test "cascade" are Phases 3 and later.
- **No-key demo recording pending.** `keystone demo` needs a committed real-model recording.
- **Confidence is partly fixed.** Escalations raised by deterministic checks carry a fixed
  confidence of 1.0. Computed confidence is Phase 2.
- **No web UI yet.** Everything runs through the CLI and MCP.
- **The world is Project Alpha only.** Importing your own project data is planned.

## Repository map

| Path | What's there |
|---|---|
| `src/keystone/world/` | The event-sourced simulated project: store, seed, tool surface, scripted vendors |
| `src/keystone/runtime/` | The agent: ledger, fold, gate, outbox, planner, engine |
| `src/keystone/specialists/` | `cpm.py` (critical path) and `extract.py` (quote-verified reply extraction) |
| `src/keystone/harness/` | Virtual clock, scenarios, faults, the simulation loop, invariants, checkpoints |
| `src/keystone/llm/` | Gateway, record/replay cassettes, model benchmark |
| `src/keystone/mcp/`, `host.py`, `cli.py` | The interfaces |
| `scenarios/` | Scenario files: `A3-late-submittals.yaml`, the 1.3 brief-coverage `B-*.yaml`, the Tier C trust scenarios `C-*.yaml` |
| `docs/` | Design, research, plans, handoff, walkthroughs |

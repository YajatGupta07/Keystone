# Keystone: project guide for Claude

Keystone is a durable job-owning agent for Kaya AI's Grand Challenge (Track 01, challenge 1.3). It owns construction-procurement jobs for weeks of simulated time, never repeats an external action, survives crashes, and asks a human before anything irreversible.

- **Spec (binding):** `docs/keystone-design.md`
- **Current plan:** `docs/superpowers/plans/`
- **Research:** `docs/research/`, including `improvement-backlog.md`
- **Build ledger** (rulings R1–R118+ plus progress and review fixes; resume from here): `docs/handoff/build-ledger.md`
- **Current picture:** `docs/PROJECT-OVERVIEW.md` and `docs/ARCHITECTURE.md`

## Commands
- Run tests: `uv run pytest -q -W error`. Always use uv. The project pins Python 3.12; never use the system Python 3.15.
- Lint: `uv run ruff check .` (`ruff format` is pending a one-time cleanup).
- Demo, no keys: `uv run keystone demo` (replays `cassettes/<scenario>/calls.jsonl`).
- Any job, no scenario file: `uv run keystone job "<goal>" [--seed my.json] [--auto-approve]`
- A scenario: `uv run keystone run A3-late-submittals --mode live|record|replay [--crash-at after_execute:send_email#2]`
- MCP: `uv run keystone serve` (keystone server, stdio) and `uv run keystone serve-world` (alpha-world, read-only unless `--world-writes`).
- Model benchmark: `uv run keystone bench-models --models ...`

## Layout
- `src/keystone_agent/world/`: the event-sourced Project Alpha world (store, seed, service tools, scripted NPCs).
- `src/keystone_agent/runtime/`: the agent.
  - `ledger.py`: append-only events.
  - `state.py`: `fold`.
  - `gate.py`: reversibility tiers.
  - `outbox.py`: exactly-once intent → approval → execute → confirm, plus reconcile.
  - `planner.py` + `prompts/`: state card and decide.
  - `engine.py`: the wake loop, plus the fraud guard and the 1.3 brief cases.
  - `jobspec.py` + `chase.py`: the goal router/compiler and the tracked-item chase runner (R68).
  - `general.py` + `prompts/general.md`: the general agent for jobs no playbook fits (R78): read-only tools, then a decision through the same gate.
  - Trust layer (Phase 2):
    - `claims.py`: evidence resolution and the report claim check.
    - `confidence.py`: computed confidence and per-tier thresholds.
    - `provenance.py`: taint checks on Tier-2 actions; bank-change, auto-reply and price signals.
    - `scope.py`: out-of-scope goal refusal and forbidden action types.
    - `policy.py`: site rules (`rate_limit`, `require_before`) evaluated in the gate.
    - `freshness.py`: the approval freshness guard (`approval_stale`).
    - `explain.py`: read-only `explain(ref)` and `list_refusals` behind the MCP tools (R49).
- `src/keystone_agent/specialists/`:
  - `cpm.py`: deterministic schedule risk.
  - `extract.py`: quarantined reply extractor with quote verification.
- `src/keystone_agent/harness/`:
  - `clock.py`, `scenario.py`, `faults.py`
  - `simulation.py`: the one shared loop.
  - `inject.py`: the judge event injector behind MCP `sim_inject`.
  - `runner.py`, `invariants.py`, `checkpoints.py`
- `src/keystone_agent/llm/`: the gateway (schema-validated JSON, repair loop, record/replay cassettes).
- `src/keystone_agent/mcp/`, `host.py`, `cli.py`: the interfaces.
- `src/keystone_agent/testing/fake_policy.py`: a TEST-ONLY scripted LLM. Never offer it as a real model choice.

## Hard rules (from the Kaya brief; check every change against these)
1. **Never fabricate.** Don't invent vendors, dates, ids or sources, and never hard-code answers. Report claims must resolve to real world or ledger objects.
2. **Escalate instead of guessing.** Every decision carries confidence.
3. **Cite sources** for every update and report line.
4. **JSON in and out.** Every LLM output is validated against a schema.
5. **Callable over MCP.** The MCP protocol is stateless, so all state lives in the Host.
6. **Tier-2 actions are gated.** External or irreversible actions are blocked in code until a human approves.
7. **The LLM never writes engine-owned fields.** It may change only a submittal's `notes`. Dates and statuses come only from deterministic apply of verified vendor facts.
8. **Synthetic data only.** Use `@example.test` addresses and fictional names. No real people, and no hard-coded prices: cost comes only from `[pricing]` in config.
9. **Tests never touch the network or a real model.** Use FakeProvider, cassettes or MockTransport.

## How we work
- The workflow is subagent-driven: one implementer per task, an independent reviewer, fix rounds, and every ruling logged in the ledger. Strong reviewers have repeatedly found real bugs, so don't skip review.
- Yajat must be able to explain every part at the Mumbai finale. Keep the walkthroughs in `docs/walkthroughs/` up to date.
- Work on branch `rishit` (never commit to `main`). Commit after each green task.
- LLM runtime: there is no paid budget. The default online setup is the Groq free tier (key in `GROQ_API_KEY`, set by Yajat; never ask for it in chat). Don't download large local models without asking.

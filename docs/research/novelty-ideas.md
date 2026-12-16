# Novelty ideas (parked 2026-12-02, not built yet)

Honest status: Keystone's parts each have prior art (Temporal/Restate/DBOS durable execution,
LangGraph interrupts, dual-LLM / CaMeL quarantine and taint checks, Voyager / Agent Workflow
Memory skill learning, vcrpy-style cassettes, tau-bench / WebArena simulated benchmarks). The
uncommon part is the combination, proven by invariants and crash tests in a procurement domain.
These ideas would add something more distinctive. Run a prior-art search before claiming any.

1. **Counterfactual branches.** The ledger already has `branch_id`. Fork a job at event N, change
   one input (late reply, PM rejects, a quote +$20k), replay deterministically, show both
   outcomes side by side in `keystone ui` (superseded: keystone ui was removed, f332562). ~1 day. Recommended.
2. **Proof-carrying receipts.** (Built as `keystone receipt`, R123. Prior art exists: signed agent receipts and
   approvals bound to an action hash appear in IETF drafts and open-source projects, so never claim a first.) Every Tier-2 action exports a receipt (hashes of cited evidence,
   policy verdicts, the approved freshness digest, model call hashes). `keystone verify` checks it
   offline against ledger + world: anyone can confirm the agent did only what was approved, on the
   evidence it claimed. ~1 day. Recommended.
3. **Vendor reliability from our own ledger.** Promised vs actual dates across jobs → per-vendor
   score that tunes chase cadence and escalation thresholds. Cheap; needs more simulated history.
4. **Publish the harness as a benchmark.** Long-horizon, virtual weeks, crash injection,
   exactly-once and no-fabrication invariants, adversarial vendors. Medium effort, mostly packaging.

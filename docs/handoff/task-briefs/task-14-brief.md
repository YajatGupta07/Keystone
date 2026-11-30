### Task 14: Harness runner, invariants and checkpoints

**Files:** Create `src/buzzers_blaster/harness/runner.py`, `src/buzzers_blaster/harness/invariants.py`, `src/buzzers_blaster/harness/checkpoints.py`, `src/buzzers_blaster/testing/fake_policy.py` (test-only scripted responder: `a3_fake_responder(messages: list[dict]) -> str`, deciding only from the state card text and implementing the behaviour described in Step 1). Test `tests/harness/test_runner.py`, `tests/harness/test_invariants.py`.

**Interfaces:**
- Consumes: Engine, NpcEngine, Scenario, VirtualClock, FaultInjector, WorldStore, Ledger, `load_seed`.
- Produces:
  - `run_scenario(scenario: Scenario, *, workdir: Path, planner: Gateway, extractor: Gateway, crash_at: str | None = None, branch_id: str = "main") -> RunResult`
  - `RunResult(job_id, final_state: JobState, invariants: InvariantReport, checkpoints: CheckpointReport, restarts: int, llm_calls: list[CallRecord])`
  - `check_invariants(ledger: Ledger, world: WorldStore) -> InvariantReport(violations: list[str])`. Checks:
    - no idempotency key with more than one `message_delivered`;
    - no two outbound messages with the same (to_party, subject, about-set);
    - every `effect_executed` for a Tier-2 action has a prior `approval_granted`;
    - every report evidence id exists.
  - `evaluate_checkpoints(scenario, world, ledger, job_id) -> CheckpointReport(passed: list[str], failed: list[str], score: float)`
- **Loop:**
  1. Seed the world, start the job, wake it.
  2. Repeatedly take the earliest of: an NPC timer, a scenario event, an approval auto-grant (`delay_hours` after `approval_requested`), or the engine's `next_wake_at`.
  3. Advance the clock, apply the event, and wake the job when an inbound message, approval or wait expiry concerns it.
  4. Stop at `end`, or when the job is done and no timers remain.
- **Crash:** `crash_at` like `"after_execute:send_email#2"` makes the outbox `crash_hook` raise `SimulatedCrash` on the 2nd matching call. The runner catches it, **discards the Engine/Outbox objects**, rebuilds them from the same DB files, appends `restart`, and continues.

- [ ] **Step 1: Failing tests** (FakeProvider responders that read the card and chase un-chased late submittals, propose a second chase after 3 business days of silence, escalate S-263353-01 after the second chase, and mark done once both replies are applied):
  - `test_a3_clean_run_passes_checkpoints`
  - `test_a3_invariants_clean`
  - `test_a3_crash_mid_send_same_outbound_as_clean_run` (`crash_at="after_execute:send_email#2"`): the same set of outbound (to_party, subject) and 0 violations.
  - `test_a3_crash_after_intent`
  - `test_duplicate_delivery_event_no_double_update`
- [ ] **Step 2:** Run. FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Pass. Commit `feat(harness): scenario runner with crash/restart, invariants, checkpoints`.


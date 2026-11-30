### Task 9: Tier gate and exactly-once outbox

**Files:** Create `src/buzzers_blaster/runtime/gate.py`, `src/buzzers_blaster/runtime/outbox.py`. Test `tests/runtime/test_gate.py`, `tests/runtime/test_outbox.py`.

**Interfaces:**
- Consumes: `Ledger`, `WorldService`, `Action`, `JobState`, `SimulatedCrash`.
- Produces:
  - `Tier(IntEnum)`: `READ=0, INTERNAL=1, EXTERNAL=2`
  - `TIER_BY_ACTION`: `{"read":0, "update_record":1, "note":1, "send_email":2}`. Every other type is 2.
  - `Gate.check(action: Action, state: JobState, world: WorldService) -> GateResult(allowed: bool, needs_approval: bool, reason: str)`. Disallowed when `send_email`'s `target.party_id` isn't a known party, when `update_record`'s target entity/id doesn't exist, or when the action has empty evidence (Tier ≥ 1).
  - `idempotency_key(job_id: str, step_id: str, action_type: str, target: dict, args: dict) -> str` (sha256 of sorted-keys JSON; for `send_email`, `args` here means only `{"subject","about"}` so re-worded bodies still collapse)
  - `Outbox(ledger, world, crash_hook: Callable[[str], None] = lambda p: None)`:
    - `.submit(job_id, action, gate_result, sim_time) -> Outcome(status: Literal["executed","duplicate","awaiting_approval","blocked","failed"], key: str, approval_id: str | None)`
    - `.execute_approved(job_id, key, sim_time) -> Outcome`
    - `.reconcile(job_id, sim_time) -> list[str]` (keys newly confirmed)
  - Crash hook points: `"after_intent"`, `"after_execute"`, called with `f"{point}:{action.type}"`.
- **Protocol:** append `intent` → (Tier 2: append `approval_requested`, return) → call world with the key → `crash_hook("after_execute")` → append `effect_executed` + `effect_confirmed`. On `ToolUnavailable`, append `effect_failed` (retryable). `reconcile` asks for `world.effects_lookup(key)` on every intent in `recorded/approved/executed` and confirms the ones that exist.

- [ ] **Step 1: Failing tests.**
  - `test_tier_unknown_action_is_external`
  - `test_send_to_unknown_party_blocked`
  - `test_tier2_waits_for_approval`
  - `test_reconcile_after_crash_after_execute_confirms_without_resend`
  - `test_reconcile_after_crash_after_intent_resends_once`
  - `test_resubmit_same_key_is_duplicate`
- [ ] **Step 2:** Run. FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Pass. Commit `feat(runtime): tier gate and exactly-once outbox with reconcile`.


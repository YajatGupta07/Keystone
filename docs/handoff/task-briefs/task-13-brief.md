### Task 13: Engine wake loop

**Files:** Create `src/buzzers_blaster/runtime/engine.py`. Test `tests/runtime/test_engine.py`.

**Interfaces:**
- Consumes: everything from Tasks 5 and 7–12.
- Produces:
  - `Engine(ledger, world, gateway_planner: Gateway, gateway_extractor: Gateway, clock: VirtualClock, outbox: Outbox, gate: Gate, day0: date)` with:
    - `.start_job(goal: str) -> str` (job id `J-0001`…, appends `job_created`)
    - `.wake(job_id: str, reason: str) -> WakeResult(executed: list[str], awaiting: list[str], escalations: int, done: bool)`
    - `.approve(approval_id: str, by: str = "human") -> Outcome`
    - `.reject(approval_id: str, note: str) -> None`
    - `.next_wake_at(job_id: str) -> datetime | None`
    - `.state(job_id: str) -> JobState`
- **Wake steps** (design §7.3):
  1. Append `wake`.
  2. `outbox.reconcile`.
  3. Find new inbound messages from the world not in `seen_message_ids`. Run `extract_reply` + `verify_quotes` and append `observation` (one per message id; duplicates skipped).
  4. Apply Tier-1 updates the engine derives deterministically from verified facts. A `will_resubmit` with a promised_date patches the submittal to `status=resubmit_promised, promised_date`, with evidence = the message ref and quote.
  5. Compute `cpm` + `submittal_schedule_risk` and append `specialist_call`s.
  6. Build the card, then `plan_job` (first wake) or `decide`. Append `decision`.
  7. For each action: run `gate.check`. If blocked, convert it to an `Escalation` with reason `gate:<reason>`. Otherwise `outbox.submit`.
  8. Append escalations and waits. On `done`, run the **claim check**: drop any report line whose evidence ids don't exist in the world or ledger, and set `report.at_risk` from the deterministic `RiskItem`s (the LLM never decides the at-risk list). Then append `report` and mark the job done.
- **Error handling:**
  - `LLMOutputInvalid` → append an escalation with reason `llm_output_invalid`, and the job becomes `blocked_on_human` for this wake.
  - `ReplayMiss` / `LLMUnavailable` → re-raised to the caller.

- [ ] **Step 1: Failing tests** (FakeProvider responders):
  - `test_first_wake_plans_and_chases_four_late_submittals`: 4 `send_email` intents awaiting approval, none for S-236426-01.
  - `test_approve_sends_once`
  - `test_vendor_reply_updates_submittal_with_quote_evidence`
  - `test_at_risk_list_comes_from_cpm_not_llm`: the fake LLM claims S-262413-01 is at risk, but the report says otherwise.
  - `test_wake_escalates_on_llm_output_invalid`
  - `test_unknown_recipient_dropped_and_escalated`
  - `test_duplicate_inbound_processed_once`
- [ ] **Step 2:** Run. FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Pass. Commit `feat(runtime): engine wake loop`.


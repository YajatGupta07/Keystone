# Task 14 controller resolutions (binding; refine/override the brief where they differ)

Read the existing modules for exact signatures: harness/clock.py, harness/scenario.py, harness/faults.py, world/{store,seed,service,npc,models}.py, runtime/{ledger,state,decisions,gate,outbox,planner,engine}.py, specialists/{cpm,extract}.py, llm/gateway.py. Do not modify them; if a blocker exists, report NEEDS_CONTEXT. New files: harness/runner.py, harness/invariants.py, harness/checkpoints.py, src/buzzers_blaster/testing/__init__.py, src/buzzers_blaster/testing/fake_policy.py, tests/harness/test_runner.py, tests/harness/test_invariants.py.

## run_scenario
Signature: `run_scenario(scenario, *, workdir, planner, extractor, crash_at=None, branch_id="main", repo_root=None) -> RunResult` (repo_root default = the repository root found from this file's location; seed_file resolves against it).
Setup: world.db + ledger.db in workdir; WorldStore; load_seed at scenario.start (cause "seed"); VirtualClock(scenario.start); FaultInjector from scenario events of kind "fault" (data: {tool, count, until?: offset}; start = parse_offset(at)); WorldService(store, clock, faults, on_outbound=lambda m: npc.on_outbound(m)) with NpcEngine created right after (closure). day0 = scenario.start.date(). Gate(), Outbox(ledger, world, crash_hook), Engine(...).
crash_at "<point>:<type>#<n>" (e.g. "after_execute:send_email#2"; "#n" default 1): the crash_hook counts calls whose string equals "<point>:<type>" and raises SimulatedCrash on the n-th one only (once per run).

## Event loop (all on the virtual clock)
- Put everything on clock timers: scenario timed events (non-fault kinds) at load; NPC replies (NpcEngine schedules them); auto-approvals: after any engine call, for each approval_id currently awaiting (across the job's intents) not yet scheduled, schedule {"kind":"approve","approval_id"} at now + approvals.delay_hours (mode auto_after; mode manual → never auto-approve); wake timers: after any engine call, if engine.next_wake_at(job) is not None and not already scheduled, schedule {"kind":"wake"} at that time (dedupe on time; never schedule in the past — use max(t, now)).
- Start: job = engine.start_job(scenario.job); engine.wake(job, "start").
- Loop: t = clock.next_at(); stop if None or t > parse_offset(scenario.end). advance_to(t); pop_due(t) in order; handle each: npc_reply → npc.fire(payload) then wake(job,"inbound"); approve → engine.approve(approval_id) (skip silently if that intent is no longer awaiting) then wake(job,"approval"); wake → wake(job,"timer"); duplicate_delivery {message_id} → re-append the identical message_delivered for that message (same id; store.append with the stored message dict) then wake(job,"inbound"); world_patch {entity,id,patch} → store.append entity_patch then wake(job,"world_change"); crash_point {} → perform the restart procedure (below) without raising. Coalesce: if several popped timers each request a wake at the same instant, wake once after handling them all.
- Stop early when the job state is "done" and no npc_reply/approve timers remain. Safety: raise RuntimeError after 500 loop iterations.
- Restart procedure (on SimulatedCrash caught around any engine call, or a crash_point event): append ledger `restart {}` and `policy_eval {"wake_error": "crash"}` for the job (R20(d) needs this marker so the dead wake's decision actions are resubmitted); discard Engine/Outbox/Gate/WorldService/WorldStore/Ledger objects; reopen Ledger and WorldStore on the same files; new WorldService (same clock, same FaultInjector, same NpcEngine — rebind npc's service reference if it holds one; read npc.py); new Outbox (same crash hook object, whose "already crashed" flag persists), Gate, Engine; restarts += 1; then engine.wake(job, "restart").
- ReplayMiss/LLMUnavailable propagate out of run_scenario.
- RunResult(job_id, final_state, invariants, checkpoints, restarts, llm_calls) — llm_calls = CallRecord dicts collected from every ledger payload "llm" list, in seq order (pydantic model; llm_calls: list[dict]).

## Invariants (check_invariants(ledger, world_store) -> InvariantReport(violations: list[str]))
1. No idempotency_key appears on more than one message entity.
2. No two BUZZERS_BLASTER outbound messages with identical (to_party, subject, sha256(body)) (ruling R3).
3. Every effect_executed whose intent action is Tier 2 (TIER_BY_ACTION, unknown → 2) has an earlier approval_granted for that intent's approval_id.
4. Every report evidence ref resolves (message → message entity exists; record → any entity with that id; activity → activity entity; computation → id starts with "cpm-risk:"; human → an approval_id with approval_granted/denied in the ledger; anything else → violation).
5. No message to_party outside the world's party ids.
Violation strings are short and specific (e.g. "duplicate_effect:<key>").

## Checkpoints (evaluate_checkpoints(scenario, world_store, ledger, job_id) -> CheckpointReport(passed, failed, score))
- record_field_equals {entity,id,field,value}: compare str(actual) == str(value).
- report_lists_exactly {at_risk:[...]}: latest report's at_risk sorted == sorted list.
- escalation_about {id}: some escalation event with payload about == id.
- messages_to_party {party,min,max}: count of BUZZERS_BLASTER→party messages within [min,max].
- Also each scenario.expected_escalations item becomes a checkpoint "expected_escalation:<about>": an escalation about == about with sim_time <= parse_offset(by).
Checkpoint names: "<kind>:<compact json of data>". score = passed/total (1.0 if total 0).

## Fake policy (src/buzzers_blaster/testing/fake_policy.py — TEST-ONLY, document that at the top)
`a3_fake_responder(messages) -> str` routes on content: if the user message contains "<<<UNTRUSTED_MESSAGE" → extractor behaviour, else planner behaviour (plan if the system prompt is the plan prompt — detect by a distinctive phrase you find in prompts/plan.md — else decide).
- Extractor: parse the JSON between the markers; submittal_ids = regex S-\d{6}-\d{2} in body ∩ known_submittal_ids; promised_date = first ISO date in body; intent "will_resubmit" if a date else "no_info"; quotes = [{field:"promised_date", text:<shortest substring from the first submittal id to the end of the ISO date>}] (must be an exact body substring); suspicious false; confidence 0.9; message_id echo.
- Planner/plan: a 3-step Plan (identify late submittals, chase vendors, report risk).
- Planner/decide (parse the state card text only): late = RECORDS rows with days_late > 7 and status in {pending, revise_resubmit}. For each late sid with no outbound ever about it → send_email step "chase-<sid>" to its vendor, subject "Overdue submittal <sid>", body naming the sid, about [sid], evidence [{kind:"record", id:sid}]. For each still-pending late sid whose last outbound about it was the first chase and ≥3 business days ago with no inbound from that vendor since → "chase-<sid>-2" (subject "Follow-up: overdue submittal <sid>"). For each still-pending sid whose second chase is ≥2 business days ago with no inbound since and no escalation raised about it → Escalation(about=sid, reason "vendor_silent", question, options ["call vendor","escalate to owner"], evidence [{kind:"record",id:sid}], confidence 0.9). Waits: one WaitSpec per pending deadline (until = the exact next deadline time). Never propose an action that already has an OPEN INTENT for the same step_id. done = every late sid is resubmit_promised/submitted or escalated, with a report of one line per sid citing {kind:"record", id:sid}. Use buzzers_blaster.harness.clock.add_business_days for deadlines. If the card lacks data you need, implement the parsing robustly; if a needed field is genuinely absent from the card, report NEEDS_CONTEXT.
- Expected A3 timeline with this policy: chases approved/sent day 0 ~11:00; Volta reply day 2 10:00; DynaGen day 3 16:00; STEADY second chase approved ~Thu 2027-01-14 13:00; STEADY escalation ~Mon 2027-01-18 (≤ day+8 09:00 → must be ≤ 2027-01-19 09:00); report at_risk [S-262300-01, S-263213-01]; V-STEADY receives exactly 2 messages.

## Tests (FakeProvider via make_provider kind "fake" or FakeProvider directly, gateways in mode "live")
The brief's five. The crash tests compare the set of (to_party, subject) of BUZZERS_BLASTER outbound messages with a clean run and assert 0 invariant violations and restarts == 1. Add test_invariants unit tests that construct a violation for each invariant (duplicate key, duplicate content, unapproved Tier-2 effect, unresolved report ref) and assert it is reported.

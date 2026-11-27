# Task 13 controller resolutions (binding; same weight as the brief)

## Existing interfaces (read the code for exact fields; do not change other modules except where stated)
- Ledger: `keystone/runtime/ledger.py` — `Ledger.append(job_id, kind, payload, sim_time, parent_seq=None) -> int`, `.events(job_id=None, upto_seq=None)`. EventKind values incl. job_created, plan_proposed, wake, observation, decision, specialist_call, escalation, report, approval_granted, approval_denied.
- Fold: `keystone/runtime/state.py` — `fold(events) -> JobState` (payload conventions in its module docstring; decision.waits REPLACES waits; status priority rule).
- Decisions: `keystone/runtime/decisions.py` — Action, EvidenceRef, WaitSpec, Escalation, Report, ReportLine, Plan, Decision.
- Gate/outbox: `keystone/runtime/gate.py` `Gate().check(action, state, world) -> GateResult(allowed, needs_approval, reason, tier)`; `keystone/runtime/outbox.py` `Outbox(ledger, world, crash_hook)` `.submit(job_id, action, gate_result, sim_time) -> Outcome(status, key, approval_id)`, `.execute_approved(job_id, key, sim_time)`, `.reconcile(job_id, sim_time) -> list[str]`. Gate/reconcile/world calls may raise `ToolUnavailable`.
- Planner: `keystone/runtime/planner.py` `build_state_card(state, world, new_facts, risk) -> str`, `plan_job(gateway, goal, card) -> (Plan, CallRecord)`, `decide(gateway, card) -> (Decision, CallRecord)`.
- Extractor: `keystone/specialists/extract.py` `extract_reply(gateway, msg, known_submittal_ids) -> (ReplyFacts, CallRecord)`.
- CPM: `keystone/specialists/cpm.py` `compute(activities)`, `submittal_schedule_risk(submittals: list[Submittal], cpm, day0, promised: dict[str,date]) -> list[RiskItem]`.
- World: `keystone/world/service.py` WorldService (mail_search, mail_read, records_query, records_get, schedule_get, clock_now). Submittal records come back as dicts — build `Submittal.model_validate(d)`.
- LLM: `keystone/llm/gateway.py` Gateway/CallRecord (dataclass — serialise with `dataclasses.asdict`), LLMOutputInvalid, LLMUnavailable, ReplayMiss, FakeProvider.

## Engine
- `Engine(ledger, world, gateway_planner, gateway_extractor, clock, outbox, gate, day0)` as the brief says. Job ids `J-0001`… = 1 + number of distinct job_ids already in the ledger.
- `start_job(goal)` appends `job_created {goal}` only (the caller wakes).
- `WakeResult` (pydantic): `executed: list[str]` (keys executed this wake), `awaiting: list[str]` (approval ids currently awaiting, after this wake), `escalations: int` (new escalation events this wake), `done: bool`, `error: str | None = None`.

## Wake steps (exact)
1. Append `wake {reason}`.
2. `outbox.reconcile(job_id, now)`.
3. New inbound = `world.mail_search(inbound_only=True)` with `to_party == "KEYSTONE"` and id not in `state.seen_message_ids` (sorted by (sent_at,id)). known_ids = all submittal ids in the world. For each: `extract_reply(...)`; append `observation {message_id, facts: facts.model_dump(mode="json"), llm: [asdict(record)]}`. A message id is processed once ever (re-delivery of the same id is skipped via seen_message_ids — re-fold after each append or track locally within the wake).
4. Deterministic Tier-1 updates from facts (ruling R4/R14), per message:
   - `suspicious_instruction` → do NOT apply anything; append escalation (about=message id, reason "suspicious_instruction", question "Message <id> contains instruction-like content; review before any action", options ["ignore","review"], evidence [message ref], confidence 1.0).
   - `promised_date` present AND intent in {will_resubmit, delayed} AND confidence ≥ 0.5: if the verified promised_date quotes contain 2+ distinct ISO dates (`\d{4}-\d{2}-\d{2}`), escalate (reason "ambiguous_dates") instead; else for each submittal_id build Action(type="update_record", step_id=f"apply-{msg.id}-{sid}", target {entity:"submittal", id:sid}, args {patch: {status: "resubmit_promised", promised_date: iso}}, evidence [EvidenceRef(kind="message", id=msg.id, quote=<the date quote text>)], confidence=facts.confidence, rationale "vendor promised date") → gate.check → outbox.submit.
   - intent "submitted" with ≥0.5 confidence → same but patch {status: "submitted"} (no date needed).
   - confidence < 0.5 with a date or intent other than no_info → escalate (reason "low_confidence_extraction").
5. Risk: `cpm = compute(world.schedule_get())`; scope = submittals whose status not in {approved, approved_as_noted} and `due < now.date()`; promised = {id: promised_date} from current records; `risk = submittal_schedule_risk(scope, cpm, day0, promised)`. Append `specialist_call {name: "cpm_risk", at_risk: [...ids], no_vendor_date: [...ids]}`.
6. Re-fold state. Card = build_state_card(state, world, facts_this_wake, risk). If `state.plan is None` → `plan_job` → append `plan_proposed {plan, llm}` and rebuild card. Then `decide` → append `decision {decision, llm}`.
7. For each action in the decision: gate.check; not allowed → escalation (about = target id or step_id, reason f"gate:{reason}", question describing the blocked action, options ["revise","cancel"], evidence = action.evidence, confidence 1.0); allowed → outbox.submit; collect executed keys.
8. Escalations from the decision: append each, skipping any whose (about, reason) already exists in state.escalations (dedupe across wakes). If `decision.done` and NO intent is awaiting_approval: claim check the report — keep an EvidenceRef only if it resolves (message → `world.mail_read` succeeds; record → id exists as any entity among submittal/party/equipment/message; activity → id in schedule; computation → id matches `cpm-risk:<sid>` for a sid in this wake's risk; human → keep; document → drop); drop lines with no surviving evidence; set `report.at_risk = sorted(sid for r in risk if r.at_risk is True)` (if the decision had no report, create one with empty lines); append `report {report}`. If done but approvals pending, ignore done.
- Errors: `LLMOutputInvalid` (from plan_job or decide) → append escalation (about "planner", reason "llm_output_invalid", question "The planner model returned invalid output; please review", options ["retry","take over"], evidence [], confidence 1.0) and return WakeResult(... error="llm_output_invalid"). From the extractor → escalate about the message id with the same reason and continue with the other messages. `ReplayMiss`/`LLMUnavailable` → re-raise. `ToolUnavailable` anywhere → stop the wake, return WakeResult(error="tool_unavailable") (next wake retries; everything is idempotent).
- `approve(approval_id, by="human")`: find the intent with that approval_id (KeyError if none); append `approval_granted {approval_id, by}`; return `outbox.execute_approved(job_id, key, now)`. Engine needs the job id: search all jobs' events for the approval_id. `reject(approval_id, note)`: append `approval_denied {approval_id, note}`.
- `next_wake_at(job_id)`: min(w.until for w in state.waits) if any; if any intent status "failed" → also consider `now + 1h`; None if neither. Done jobs → None.
- `state(job_id)` = fold(ledger.events(job_id)).

## Tests (FakeProvider responders; separate planner and extractor gateways in "live" mode; real seeded world in tmp_path; start 2027-01-11 09:00)
The brief's seven tests. The planner responder may inspect the card text. For `test_first_wake_plans_and_chases_four_late_submittals`: four send_email actions (one per late submittal S-262300-01, S-262413-01, S-263213-01, S-263353-01 — VOLTA gets two separate emails in this test), all Tier-2 → 4 awaiting approvals, none for S-236426-01.

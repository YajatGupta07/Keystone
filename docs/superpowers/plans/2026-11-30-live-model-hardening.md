# Live-model hardening (Groq gpt-oss), spec plan, 2026-11-30

Designed by Opus from the live Groq runs of 2026-11-29/30; to be implemented by a Sonnet implementer, task by task, TDD, one green commit per task. Branch `rishit`. Hard rules 1–9 of CLAUDE.md apply to every task.

## 1. What went wrong (evidence)

| Run | Symptom | Root cause (verified in the run's ledger/world) |
|---|---|---|
| A3c, B-missing-docs (live run 3) | `provider returned HTTP 400` on the first `decide` call, right after `plan_proposed`; `engine_note {wake_error: LLMUnavailable}`, run exit 2 | With `response_format: json_schema`, Groq rejects a completion whose JSON misses the schema with HTTP 400 `json_validate_failed` (the model text in `error.failed_generation`). The gateway mapped every non-2xx to `LLMUnavailable`, so a *repairable* output ended the run. **Already fixed in `f7a0216`** (failed_generation goes to the repair loop; other HTTP errors print the provider's code and message). Re-running A3c on `f7a0216`: the first decide succeeded (3,649 in / 2,106 out tokens vs ~1,300 in for a clean call, consistent with one rejected attempt + one repair). Not yet proven: the 400 body was never captured. |
| B-date-slip | Follow-up chases on day+5 escalated `low_confidence:*` with computed confidence 0.00 instead of being sent; the follow-up went out 4 days later; `S-263353-01` escalation missed its `day+8` deadline; no report by `end` | The model cited the state card's COMMS line as evidence with an invented id (`{"kind": "message", "id": "COMMS-V-POLAR-2027-01-11", "quote": "outbound=1 last_outbound=2027-01-11T11:00:00"}`). COMMS lines carry no message id the model could cite, so the ref never resolves → evidence signal 0 → confidence 0. |
| A3b (live run 3, after R53) | 8/10; `expected_escalation` for S-263213-01 (by day+5) and S-263353-01 (by day+8) late | The model's own cadence is slow: it woke at its own wait (day+5, a Saturday) for the 2nd chase, so R53's "2 chases + 2 business days" fired on day+8 11:00, after the deadlines. For a reviewer (internal party) who already holds an overdue item, 2 full chase cycles before telling the PM is too slow; the test policy (and the scenario's design) escalates after one unanswered nudge. |

Common theme: the deterministic engine already knows *when* the next step is due (cadence rule, silence rule), but it leaves the timing to the model's free-text waits, and the model cannot cite what the card shows for communications.

## 2. Tasks (in order; rulings R54–R57)

### Task L1 (R54): LLM call observability
**Why:** we could not prove the 400 cause; the next live run must show it.
- `llm/gateway.py`: `OpenAICompatProvider` records, per `complete()` call, `provider_error` (the provider's `error.code`, or None) on the returned `RawCompletion` (add an optional field). `Gateway.complete_json` counts `repairs` (attempts − 1) and the provider error codes seen, and puts both into the `LLMCallRecord` that goes into the ledger's `llm` list.
- When `BUZZERS_BLASTER_LLM_DEBUG_DIR` is set, append each rejected attempt (`failed_generation` text, schema validation errors, provider error code) as one JSON line to `<dir>/llm_debug.jsonl`. Never write the API key or the request headers. Off by default; tests use `tmp_path`.
- Tests (MockTransport only): a 400 `json_validate_failed` then a valid response → one record with `repairs == 1` and `provider_errors == ["json_validate_failed"]`; debug file written only when the env var is set; key never in the file.
- Must not change any cassette key (the record is metadata, not part of the key).

### Task L2 (R55): citable communications on the card
**Why:** the model cites COMMS lines; they must be resolvable, not invented.
- `runtime/planner.py` COMMS section: each party line also shows `last_outbound_id=<M-id>` and `last_inbound_id=<M-id>` (or `none`) next to the existing counts and dates. Ids are real world message ids.
- `prompts/decide.md`: a follow-up chase cites the submittal record(s) and the last outbound message id from COMMS; never invent an id; COMMS text itself is not evidence.
- Tests: card line contains the real ids; a follow-up chase citing `last_outbound_id` resolves (evidence 1.0, not low_confidence); a fabricated `COMMS-…` id still does not resolve (unchanged safety). Fake policy unaffected (A3 and every scenario still pass with the fake).

### Task L3 (R56): the engine wakes the job when the next follow-up is allowed
**Why:** a model's free-text wait is often later than the cadence allows (A3b: woke on a Saturday, day+5).
- `Engine.next_wake_at` adds, for each open submittal whose holder has fewer chases than the active `rate_limit` cap (`POL-CADENCE-1` n) and has not written since the last chase, the earliest time the spacing rule (`POL-CADENCE-2`: n=1 per `window_days`, `business_days`) allows the next chase. Read the numbers from the active policy records (`policy.active_rules`), never hard-code 3. If no such rule is active, add nothing.
- Business-day aware: use `add_business_days`; a due time on a weekend becomes the next business day 09:00.
- Tests: after one chase on Mon 11:00 with a 3-business-day spacing rule, `next_wake_at` ≤ Thu 11:00; with a reply after the chase, no follow-up wake; with POL-CADENCE-2 removed, no follow-up wake; A3/A3b/A3c/B scenarios still pass with the fake.

### Task L4 (R57): a silent reviewer is escalated after one unanswered nudge
**Why:** reviewers are internal; an item they already hold overdue should reach the PM after one nudge, not two chase cycles (A3b deadline day+5).
- `Engine._silent_items` (R53): threshold = 1 chase for a holder that is not the vendor (`reviewer_silent`), 2 for the vendor (`vendor_silent`); due = last chase + 2 business days (unchanged). `next_wake_at` keeps waking for the due time.
- Tests: one nudge to ARCH and 2 business days of silence → `reviewer_silent`; one chase to a vendor → no `vendor_silent` yet; R53's existing tests still pass.

## 3. Acceptance
- `uv run pytest -q -W error` and `uv run ruff check .` green after each task; every scenario passes clean and under its crash point with the fake.
- No change to hard rules: the LLM still writes only `notes`; nothing invented; tests never touch the network.
- Then (Opus, not the implementer): live Groq rerun of A3b, A3c, B-date-slip, B-missing-docs and the B scenarios not yet run, on two team members' keys; every failure triaged from the ledger and `llm_debug.jsonl`.

## 4. Out of scope
Weekend-aware *sending* (we only move wake times), engine-side drafting of chase emails, the `engine.py` split, prompt rewrites beyond the two lines above, Tasks 8 and 12.

# Audit fixes, spec plan, 2026-11-30

Designed by Opus from the whole-repo audit of `db7a85a`; implemented by a Sonnet implementer, task by task, TDD, one green commit per task, branch `rishit`. CLAUDE.md hard rules 1–9 bind every task. Audit finding 1 (record the demo cassettes) is not code: it runs after the live Groq reruns, done by Opus.

## A1 (R58): every silence cycle can reach the PM
**Bug:** `Engine._silence_guard` escalates `vendor_silent` / `reviewer_silent` once per (submittal, reason) for the job's life (`_escalate` dedupe). A holder who replies once and later goes silent after a new chase is never escalated again.
- Make the reason carry the cycle: `f"{reason}:{max(chases):%Y%m%dT%H%M}"` (the last chase that went unanswered). A replay of the same wake gives the same reason, so it still dedupes.
- Every reader that matches these reasons by equality must match by prefix: `explain.refusal_category` / `EXCLUDED_REASONS` (and the reason-literal test in tests/mcp/test_servers.py), checkpoints `escalation_about` with a `reason` field (harness/checkpoints.py: compare `esc["reason"] == d["reason"] or esc["reason"].startswith(d["reason"] + ":")`), and the fake policy's own planner escalations (they keep the bare reason; the engine's now carries the suffix, so they no longer dedupe with each other: make sure no scenario's checkpoint counts escalations exactly).
- Tests: holder replies after chase 1, is chased again, stays silent 2 business days → a second escalation with a different suffix; replaying the same wake raises nothing new; A3b/A3c checkpoints with `reason: reviewer_silent` still pass.
- Also (review finding 2): extend `test_silent_reviewer_is_escalated_after_one_nudge` to assert there is no escalation 1 business day after the nudge.

## A2 (R59): the rate-limit error says why
- `llm/gateway.py` `_post_with_backoff`: when it gives up because the server's `retry-after` exceeds the remaining budget, the `LLMUnavailable` message names it, e.g. `rate limited: HTTP 429; retry-after 3600s exceeds the 300s wait budget (provider quota?)`. Keep the existing message shape for the attempt-cap case. One test with MockTransport returning 429 + `retry-after: 3600`.

## A3 (R60): no repeated full scans per wake-time check
- `Engine.next_wake_at`: call `_open_holders()` once and pass the result to `_silent_items` and `_follow_up_wakes` (give both an optional `holders` argument; default keeps current behaviour for other callers).
- `_closed`, `_note_confidence`, `_block`: where called in a loop inside one wake, read the job's events once per wake (cache on the `_Wake` ctx, invalidated when the engine appends). Behaviour must be identical; the full suite is the check. Record the suite time before/after in the ledger line.

## A4 (R61): one source for an observation's signals
- `Engine._observe_inbound`: compute the code-side `signals` dict once, before the extractor call, and use it in both the normal observation and the R50 "gave up" observation. No behaviour change; existing tests are the check.

## A5 (R62): split `engine.py` by job, behaviour unchanged
Move, do not rewrite. Each moved function keeps its body, error handling, docstring and rulings comments; `Engine` keeps thin methods (or calls module functions passing `self`/`ctx`) so every existing caller and test keeps working.
- `runtime/fraud.py`: `_fraud_guard`, `_withheld` / `withheld`, `_frozen_since`, `_bank_spans`, callback constants.
- `runtime/apply.py`: `_apply_facts`, `_apply_one`, `_superseded`, `_submitted_patch`, `_ball_back`, `_docs_named`, `_request_missing_docs`.
- `runtime/cadence.py`: `_open_holders`, `_silent_items`, `_silence_guard`, `_follow_up_wakes`, `_reconfirm_wakes`, `_schedule_reconfirms`.
- No import cycles (engine imports the modules; modules import only decisions/ledger/world/specialists/claims/confidence/policy and type-only Engine refs under `TYPE_CHECKING`).
- Check: full suite green with no test edits except imports; `ruff check`; every scenario 1.00 with the fake, clean and under crash; `git diff --stat` shows moves (similar line counts), not rewrites.

## Order and acceptance
A1 → A2 → A4 → A3 → A5 (A5 last, on a green tree, because it moves code the others touch). After each: `uv run pytest -q -W error`, `uv run ruff check .`, and with the fake config A3, A3b, A3c, B-date-slip, B-restart, C-fraud-bank-change at 1.00 with 0 violations. Ledger line per ruling.

Out of scope: new features, prompt changes, cassette recording, Tasks 8 and 12.

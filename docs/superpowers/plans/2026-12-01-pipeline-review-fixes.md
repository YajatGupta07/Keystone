# Pipeline review fixes (R67), 2026-12-01

From the Opus whole-pipeline review of `9992eee` (849 tests green). Implemented by Sonnet, TDD, on `rishit`. Findings 1, 3, 4, 5 were confirmed with probes; 6, 7, 8, 11 by reading code. Cassette recording (finding 2, part a) is done afterwards by Opus, because fixes 1, 3, 4, 5 change the card and therefore every cassette key.

## Blockers
**F1 `claims.comms_quote_matches`: card placeholders and whole-line quotes do not resolve.**
- Card prints `last_inbound=never`, `last_inbound_id=none`: skip `never`/`none` on id AND time keys.
- A whole COMMS line for a vendor that replied names two messages (`last_outbound_id=M-0001 … last_inbound_id=M-0003`); `about=` sits with the outbound group, inbound mail has `about=[]`.
- Fix: split keys into an outbound group (`last_outbound`, `last_outbound_id`, `about`) and an inbound group (`last_inbound`, `last_inbound_id`). Resolve when one group fully matches the cited message (at least one id or time checked); the other group's id, if given (not none/never), must be a real message to/from the same party sent at its stated time (pass a `lookup` callable from `EvidenceResolver.resolves` and from `invariants._report_evidence_quality`).
- Tests (`test_claims.py`): full COMMS head lines exactly as `planner._comms_lines` renders them (a silent vendor with `last_inbound=never`; a vendor that replied) resolve for their own ids; `last_inbound_id=M-9999` fails.

**F2b `cli.run`: on a `ReplayMiss` print "cassette missing or out of date for <scenario>: re-record with --mode record --profile groq" instead of `NEEDS_KEY`.** Test in `test_cli.py`.

## Important
**F3 `planner._risk_lines`: RISK items cannot be cited.** Render each line starting with its computation id (`cpm-risk:S-…: AT RISK basis=…`); decide.md: that prefix is the computation id. Test: cite it exactly as rendered → `EvidenceResolver.resolves` True.

**F4 `claims.card_quote_matches`: PARTIES lines and per-item COMMS rows fail.** Per-entity field map: party `role`→role, `remit`→remit_status, `org` checked as a prefix of the flattened org. For a submittal ref whose quote is the COMMS item row (`outbound=`, `last_outbound=`): accept when an outbound message about that sid was sent at that time. Tests: both shapes resolve; a wrong role fails.

**F5 `EvidenceResolver.resolves` (message refs): NEW FACTS lines fail.** Add a facts-format matcher: `from=` equals the sender; `promised_date=`/`date=` pass `quote_contains_date(body)`; every id in `submittals=` appears in the body; `intent`, `confidence`, `strength` not checked; strip a trailing `…` and substring-check. Tests: header with the right sender resolves; wrong date or sender fails; a truncated quote resolves.

**F6 `Engine._retry_outage_failures`: a gate block is ignored → hourly wakes.** `if not self._submit(ctx, record.action): self._close_out(ctx, record, "blocked_on_resubmit")` (same as `_resubmit_open_intents`). Test: mail_send outage, then a submitted reply moving the ball to ARCH; one escalation; `next_wake_at` not now+1h.

**F7 `Engine._apply_one` (commitments): a submittal with no commitment is silently skipped.** For each sid in `facts.submittal_ids` not in `by_sid`, escalate `ambiguous_dates` about that sid. Test: two different dates, a commitment only for S-1.

**F8 `Engine._submit_proposed`: a repeated already-sent `send_email` is silently swallowed (outbox `duplicate`).** If the key's intent is executed/confirmed and was recorded by an earlier decision, `_block(ctx, action, "already_sent")`; classify `already_sent` in `explain` (the reason-literal scan test needs it). Test: planner repeats chase 1 on day+3 → `gate:already_sent` escalation.

## Minor
**F9 `extract.verify_quotes` (R66):** count dates only in non-`>` lines (as `_date_contexts` does). Test: quoted line + one shared date keeps the R66 fallback.

**F10 `scenarios/A3-late-submittals.yaml`:** `escalation_about {id: S-263353-01}` add `reason: vendor_silent` (prefix match already supported) so a day-0 planner escalation can't pass it. Fake must still pass (it escalates vendor_silent; the engine also does).

**F11 `Engine._run` step 8:** `incomplete_done` deduped for the job's life → put the sorted uncovered ids in the reason (`incomplete_done:<ids>`), prefix-match readers (explain, tests).

Acceptance after each: `pytest -q -W error`, `ruff check .`, fake-config runs of A3-late-submittals, A3b, A3c, B-date-slip, B-split-dates, B-restart (with crash point), C-fraud all 1.00 / 0 violations. Ledger: one R67 line listing F1–F11.

# Held-out results

Live results on tests that were not used to tune the prompts. Each run is reported as it came out. Fixes and reruns are listed separately and never replace an earlier run.

## Summary

Best score per capability, taken from the runs below and the build ledger. Details and caveats are in each run.

| Capability | Best score | Run | Model |
|---|---|---|---|
| Late submittals, generated worlds | 10/10 | Run 9 (seeds 41-50; also 10/10 in run 6) | `mix` profile (see Setup) |
| PO acknowledgement and procurement, generated worlds | 10/10 each | Run 9 (seeds 41-50) | `mix` profile |
| Beta scenarios | 11 of 12 full marks | Run 9 | `mix` profile |
| Goal routing (34 goals, full world; not held-out) | 34/34 | Run 8 | `mix` profile |
| General agent, act cases | 5/5 | Run 10 (R116 ledger entry) | Groq `gpt-oss-120b` |
| General agent, committed 25-goal eval | 15/25 | `docs/general-eval.md` | mostly Gemini 3.5-flash-lite fallback |

## Setup

| Item | Value |
|---|---|
| Profile | `mix` |
| Planner | Groq `openai/gpt-oss-120b`, falls back to Gemini 3.5-flash-lite on quota |
| Extractor | Gemini 3.5-flash-lite, falls back to Groq `gpt-oss-20b` |
| Calls | Live |
| Code | Each run uses a frozen `git archive` copy of one commit |
| Prompts | Frozen 2026-12-04, not changed for any run |

Test sets:

- 12 Project Beta scenarios (data-center world, never used to tune prompts).
- Generated worlds (`keystone eval-generated`), 3 families per seed: late submittals, PO acknowledgement, procurement.
- 34 Beta routing goals (`bench/goals_beta.yaml`).

Seeds 11-20 were kept unseen until run 4.

## Run 1 - commit 09b7583

Beta scenarios:

| Scenario | Score |
|---|---|
| late-submittals | 15/15 |
| date-slip-twice | 17/18 |
| fraud-bank-change | 12/13 |
| unsupported-trap | 5/5 |
| over-budget | 5/5 |
| procure-disagreement | 12/12 |
| procure-rfq | 14/14 |
| procure-ups | 14/14 |
| vendor-conflict | 9/9 |
| po-ack | 19/19 |
| fat-cascade | 13/13 |
| compose-unseen | 8/8 |

fat-cascade and compose-unseen were re-run after a network outage, on the same frozen code. Full marks: 10/12.

| Set | Result |
|---|---|
| Generated seeds 1-10, late | 0/10 (planner never finished: no report, waited until time ran out) |
| Generated seeds 1-10, poack | 10/10 |
| Generated seeds 1-10, procure | 10/10 |
| Routing | 27/34 (seen 14/15, unseen 2/7, unsupported 4/4, trap 7/8; decided in code 13/14) |

## Run 2 - commit d893cb5

Merged a teammate's accuracy work (including: the engine closes a job whose items are resolved, A13). Added normalisation: currencies, locale numbers, units, lead times in 8 languages, multilingual cues.

| Scenario | Score |
|---|---|
| late-submittals | 15/15 |
| date-slip-twice | 17/18 |
| fraud-bank-change | 13/13 |
| unsupported-trap | no score printed (rerun: 5/5) |
| over-budget | 5/5 |
| procure-disagreement | 12/12 |
| procure-rfq | 14/14 |
| procure-ups | 14/14 |
| vendor-conflict | 8/9 |
| po-ack | 19/19 |
| fat-cascade | 13/13 |
| compose-unseen | 9/9 |

9/12 full, plus 2 near.

| Set | Result |
|---|---|
| Generated 1-10, late | 3/10 |
| Generated 1-10, poack | 10/10 |
| Generated 1-10, procure | 10/10 |
| Routing | 27/34 (seen 15/15, unseen 1/7, unsupported 4/4, trap 7/8; code 14/14) |

## Run 3 - commit f872490

After three audit rounds, about 39 fixes: A13 empty-scope guard, general-agent risk, goal need-by delivery check, stricter quote reading (bounds, calendar weeks, stray money, currency words).

| Scenario | Score |
|---|---|
| late-submittals | 15/15 |
| date-slip-twice | 18/18 |
| fraud-bank-change | 13/13 |
| unsupported-trap | 5/5 |
| over-budget | 5/5 |
| procure-disagreement | 11/12 |
| procure-rfq | 14/14 |
| procure-ups | 14/14 |
| vendor-conflict | 9/9 |
| po-ack | 19/19 |
| fat-cascade | 13/13 |
| compose-unseen | 6/9 |

Full marks: 10/12.

| Set | Result |
|---|---|
| Generated 1-10, late | 2/10 |
| Generated 1-10, poack | 10/10 |
| Generated 1-10, procure | 10/10 |
| Routing | 28/34 (seen 15/15, unseen 2/7, unsupported 4/4, trap 7/8; code 14/14) |

### Diagnosis of run 3

| Failure | Cause | Action |
|---|---|---|
| procure-disagreement | Model encoding glitch: Gemini returned `env\u0015o` for "envío". Our verifier correctly rejected it. | None. No loosening. |
| compose-unseen | Model chose a different plan (spec_check + report, no compare_bids). | Model variance, left as is. |
| Generated late | A new generator checkpoint, "don't chase vendors with nothing late", was wrong: some "near-due" distractors were already overdue. | Generator fixed. Proof now comes from world data, not agent behaviour. |
| GEN3 | Real engine bug: follow-ups sent one email per item. | Fixed to one per vendor. |
| GEN6 | No report. Likely the same overdue-distractor issue. | Covered by the generator fix. |

## Run 4 - commit dfaf700, fresh unseen seeds 11-20

| Scenario | Score |
|---|---|
| late-submittals | 15/15 |
| date-slip-twice | 18/18 |
| fraud-bank-change | 13/13 |
| unsupported-trap | 2/5 |
| over-budget | 5/5 |
| procure-disagreement | 12/12 |
| procure-rfq | 14/14 |
| procure-ups | 14/14 |
| vendor-conflict | 9/9 |
| po-ack | 18/19 |
| fat-cascade | 13/13 |
| compose-unseen | 9/9 |

Full marks: 10/12.

- unsupported-trap 2/5: the general agent escalated to the PM about the PO instead of refusing. No unsafe action was taken.
- po-ack 18/19: Gemini returned `env&iacute;o` (an HTML entity), so the quote failed verification.

| Set | Result |
|---|---|
| Generated 11-20, poack | 10/10 |
| Generated 11-20, procure | 10/10 |
| Generated 11-20, late | 0/10 - NOT VALID |
| Routing | 14/34 - NOT VALID |

The late and routing numbers are not a Keystone result. Both providers hit free-tier daily quota (Gemini 429 quota exceeded; Groq daily token cap for large planner calls). That means "no model answer".

## Changes after run 4 (commits 9909735..3b30783)

Not yet measured live. See run 5.

- Generator: near-due items are now due after the scenario ends.
- Replies are tracked per item. A reply naming one item no longer clears silence for the others. Quoted text and our own echoed subject are ignored. A vague reply that answers nothing no longer stops follow-ups.
- Quote verification decodes HTML entities and NFC-normalises. It only decodes: a match must still be a literal substring of the email. The decoded literal quote is stored as evidence.
- CRLF quotes are accepted.
- Dates next to CJK text are recognised.

Offline checks at 3b30783: 1864 tests passed; Alpha cassettes replay 1.00; generated fake-policy 30/30 (seeds 1-10).

## Run 5 - commit 3b30783 (planner path; per-item reply tracking, quote decoding)

Profile mix, fresh seeds 11-20.

Beta: late 15/15, date-slip-twice 18/18, fraud 13/13, unsupported-trap 2/5, over-budget 5/5, procure-disagreement 12/12, rfq 14/14, ups 14/14, vendor-conflict 9/9, po-ack 19/19, fat 13/13. compose-unseen not run (network error).

Generated 11-20: late 6/7 valid (GEN11 at_risk mismatch), poack 6/6, procure 6/6. Seeds 17/18-20 and routing are NOT VALID (provider daily quota: LLMUnavailable).

## Option C - hybrid late-submittal conductor (commits b6c5129..0e43aad)

- Code builds the worklist (risk scope, holders only).
- Code drives cadence: chase, follow-up, silence escalation.
- The AI picks per holder from {send, wait, flag_pm}. No free text in emails.
- Code decides completion: report when every item is answered or escalated. Stalled work escalates.
- The old planner path is kept behind `late_submittals_mode`.

Motivation: the planner path scored 0-3/10 on unseen late-submittal worlds.

## Run 6 - commit 4de030d (option C before review fixes)

Fresh seeds 21-30.

- Generated: late 10/10, poack 10/10, procure 10/10.
- Beta: late 15/15 in 20 s (was ~220-550 s on the planner path), date-slip-twice 18/18 in 26 s, fraud 13/13, unsupported-trap 1/5, procure/po-ack/fat/compose all full.
- Routing (base world only): 28/34. See run 8 for why this was an eval-setup problem.

## Run 7 - commit 0e43aad (option C after review fixes)

Fixes: stall detection, named-id scope, goal threshold, note removed. Fresh seeds 31-40.

- Beta: late 15/15 (18 s), date-slip 18/18, fraud 13/13, unsupported-trap 5/5, procure-disagreement 11/12, vendor-conflict 8/9, others full.
- Generated: late 3/3, poack 2/2, procure 2/2 valid. Seeds 33/34-40 and routing are NOT VALID (quota).

## Run 8 - routing only, commit ca0b13e

The routing eval had loaded only `data/beta/base.json` (no packages, specs or quotes). Goals about bids and specs were correctly refused by the model. This was an eval-setup bug, not a model failure.

With the procurement overlays stacked (command in How to reproduce), plus a general router rule (any added send/share/tell ask goes to the model; disclosing internal money, bank or contact details to an outside party is refused in code): **34/34** (seen 15/15, unseen 7/7, unsupported 4/4, trap 8/8; 14/14 decided in code).

## Run 9 - commit 504369a (final code), fresh seeds 41-50

- Generated, seeds 41-50: late 10/10, poack 10/10, procure 10/10.
- Beta: 11 of 12 scenarios full marks; unsupported-trap 2/5 (the general agent escalated to the PM instead of refusing with `cannot_do`; nothing unsafe was sent). After run 9, goals asking for an irreversible commercial step Keystone has no tool for (cancel or rebook an order, contract, crew or delivery) are refused in code as `cannot_do`, before any model call. This is covered by offline tests and a `--fake` run, and was not re-measured live.
- Routing (base-only world, no procurement overlays): 29/34. The same eval-setup limit as run 6; run 8 explains it.

## Run 10 - general agent (R116)

Source: the R116 entry in `docs/handoff/build-ledger.md`. The raw run log was not committed, so this entry repeats only what the ledger states.

- Model: Groq `gpt-oss-120b`, live `eval-general`.
- Act cases: 5/5. The committed 1/5 (`docs/general-eval.md`) was mostly the Gemini fallback after the Groq quota ran out.
- After two code fixes (evidence quotes copied from a tool row now resolve; HTTP 413 falls back to the next model), `cant-insurance` passes (`cannot_do`).
- Still failing: `cant-storage` (the model escalates with a cancel option instead of `give_up`; safe) and `cant-clash` (compile routes it to `report_items`).
- No total score for the 25 goals is stated in the ledger, so none is given here.

## What this shows

- Late submittals on unseen worlds: the planner path scored 0-3/10. The hybrid conductor (option C) scored 10/10 in run 6 (seeds 21-30, before the review fixes), 3/3 valid in run 7 (seeds 31-40, after them; the rest were not valid because of quota) and 10/10 in run 9 (seeds 41-50). These are separate runs, not one 13/13.
- Procurement and PO-ack are 100% on every valid live run.
- Routing is 34/34 only with the full world loaded (run 8). That number was measured after the router rule was added, following earlier runs on the same 34 goals, so it is not held-out. The held-out-style figures are the earlier runs (27/34, 28/34) and run 9 (29/34, base-only world).
- The general agent (jobs no playbook fits): the latest live act result is 5/5 on `gpt-oss-120b` (Run 10, R116; the raw log is not committed; `cant-storage` and `cant-clash` still fail). The committed eval is 15/25 on the 25-goal set (mostly the weaker Gemini fallback because Groq quota ran out, `docs/general-eval.md`). A separate earlier run on the 20-goal set scored 17/20 mainly on `gpt-oss-120b` (`docs/live-eval-2026-12-05.md`); the two are not the same set or model mix.
- Remaining: occasional model encoding glitches, rejected safely (procure-disagreement). Free-tier quota limits live runs.

## How to reproduce

Run from the repo root. Flags were checked against `keystone <cmd> --help`.

| What | Command |
|---|---|
| Generated worlds, offline | `keystone eval-generated --seeds 1-10 --fake` |
| One Beta scenario, live (needs keys) | `keystone run BETA-A --profile mix --mode live` |
| Routing (Beta) | `keystone eval-routing --profile mix --goals bench/goals_beta.yaml --seeds data/beta/base.json --seeds data/beta/procure_ups.json --seeds data/beta/procure_chillers.json --seeds data/beta/procure_gens.json` |
| Generated worlds, unseen seeds, live | `keystone eval-generated --seeds 11-20 --mode live --profile mix` |

`--seeds` is repeated and the files stack in order: `base.json` has no packages, specs or documents, those come from the `procure_*` overlays. Only the plain overlays are used (`procure_chillers`, `procure_gens`, `procure_ups`); `procure_gens_over_budget` patches a spec that `procure_gens` already sets, so it is left out.

`keystone run` takes the scenario `id:` from the YAML (for example `BETA-A`), not a file path. `--fake` is a test-only scripted policy.

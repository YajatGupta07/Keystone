# General-agent accuracy fixes (2026-12-07)

Branch `yajat/general-accuracy` from `main` @ 06a3f89. Planner/reviewer: Opus. Implementer: Sonnet.
Source: `docs/live-eval-2026-12-06.md` (15/25 and 18/25) and the model outputs in
`cassettes/general-eval/calls.jsonl`. Each fix is in code, with tests; no eval answers go into prompts
(`tests/llm/test_general_eval.py::test_general_prompt_holds_no_eval_goal_answers`).

## Root causes found

1. **Record quotes copied from TOOL RESULTS never resolve** (act-gen-pad, act-seismic -> low_confidence 0.5).
   The general agent's tools print a record as `_row()`: `equipment GEN-2A: {"fat_baseline": null, ...}`.
   The prompt tells the model to quote "text copied exactly". `EvidenceResolver.resolves` (claims.py) only
   accepts a substring of `flatten_record` (values only, no keys/JSON), `card_quote_matches`, or
   `field_quote_matches` (fails on the `entity ID:` prefix and on null fields). So an exact copy of the
   row fails and the action's evidence score drops.
2. **Missing data escalated instead of `give_up`** (cant-insurance, cant-storage, cant-meet-crane).
   The model returns only escalations with reasons `missing-insurance-records`, `missing-warehouse-records`,
   `missing-crane-operator`. Same meaning as `cannot_do`, but the job is not marked `cannot_do`, so a calling
   agent (Amber) gets no machine-readable "I can't".
3. **Done with a report on a nearby topic** (cant-clash). Searches for "crane", "crane slot" find nothing;
   the model then reports deliveries and A110 and sets done. The goal (clashes with crane slots) was never
   answered: a confident wrong answer.
4. act-arch-review: seed `S-263353-01` is `revise_resubmit` with ball in court V-STEADY; the model's
   give_up is arguably right. Eval expectation question for Yajat. NOT in this plan.

## Tasks (TDD: failing test first, then code)

### T1 Exact tool-row quotes resolve (claims.py, general.py)
- Add `record_row_text(entity: str, rec: dict) -> str` in `runtime/claims.py`: `f"{entity} {rec['id']}: " +
  json.dumps({k: v for k, v in rec.items() if k != "history"}, ensure_ascii=False, default=str)`, whitespace
  collapsed. `general._row` builds its text from it (then caps, then wraps untrusted entities as today), so the
  two can never drift.
- In `EvidenceResolver.resolves`, record branch: also True when the normalized quote, with a trailing "…" cut,
  is a substring of `normalize_text(record_row_text(entity, data))` for the entity that holds `ref.id`
  (iterate `RECORD_ENTITIES` like `_record`). Check `normalize_text` does not mangle JSON quotes/colons in a
  way that breaks equality between quote and row; if it does, compare both sides with the same function.
- Tests (tests/runtime/, next to existing claims tests): (a) the full GEN-2A row quote resolves; (b) a row
  quote cut mid-way and ending `"promised_firm"` (as in the cassette for S-236426-01) resolves; (c) the same
  row with one value changed (e.g. `"ball_in_court": "ARCH"`) does NOT; (d) a row for record X cited as
  record Y does NOT. Use real seed records.

### T2 Missing-data escalations become cannot_do (engine.py `_run_general`)
- After the turn is final: if no `give_up`, no actions, not `done`, at least one escalation, and EVERY
  escalation's reason (lowercased, `-`/space -> `_`) matches
  `^(missing|no|not_found|not_on_file|unavailable|lacks?|no_data)(_|$)`, handle it exactly like `give_up`
  (one `cannot_do` escalation + `general_gave_up` engine_note), with why = the escalations' questions joined.
  Factor the existing give_up block into one small helper used by both paths. Do not change anything else.
- Tests (tests/runtime/test_general*.py with the existing fake policy helpers): reason
  `missing-insurance-records` -> job blocked on `cannot_do`, nothing sent, no report; a mixed decision
  (one `missing-x` + one `vendor_silent`) keeps both escalations unchanged; a `missing-x` escalation alongside
  an action is unchanged.

### T3 A done report about something never found becomes cannot_do (engine.py `_run_general`)
- Compute `unfound`: words (use `general._words`) of every `search` call whose result starts with
  `no record or message contains`, that are also words of the job goal (`state.goal`), and that appear
  (casefold substring) in NO tool result text of this wake and in NO report line text. If the decision is
  `done`, has no actions, and `unfound` is non-empty: take the give_up path with why
  `Nothing on file mentions: <words>. Searched for: <queries>.` and append no report.
- Tests: (a) goal "Find deliveries that clash with crane slots.", searches "crane" and "crane slot" return
  nothing, report lines about IT-DEL-0001 -> cannot_do, no report; (b) a search for a goal word returns nothing
  but another tool result contains it -> report kept; (c) report line text names the word -> report kept;
  (d) all searches hit -> unchanged.

### T4 Prompt (prompts/general.md), two sentences only
- Rule 6 add: "Missing data is a give_up, not an escalation: escalate only a question a person can answer
  from what is on file."
- Rule 7 add: "Answer the GOAL as asked. If what it asks about is not on file, give_up; never report on a
  nearby topic instead."
- No eval goal words (crane, insurance, warehouse, clash ...) in the prompt.

### T5 Verify
- `uv run pytest -q` all pass; `uv run ruff check .` clean; the four committed replays still pass (see
  README for the commands: A3, G-po-ack, C2-procure-switchgear, C2-procure-disagreement).
- Commit per task, messages in the repo's style, NO co-author trailer.

## After (Opus)
Review the diff, then a live eval on Groq of the failing goals plus a few passing ones:
`uv run keystone eval-general --profile groq --mode live --only <ids> --out docs/general-eval-2026-12-07.md`.

## Round 2 (from the live Groq eval, `docs/general-eval-2026-12-07.md`, 8/11 on gpt-oss-120b)

Ledgers in `runs/general-eval/<goal>/ledger.db`.

### T6 Schedule dates are grounded (ans-fat-date)
The model answered right ("day 0 (2027-01-11)") but `check_report` dropped the line as
`ungrounded:2027-01-11`: the schedule tool prints only day offsets, and an `activity` ref's text is just
`<id> <name>`. Fix: (a) the general agent's `schedule` tool prints each start next to its offset, e.g.
`early_start=day 0 (2027-01-11)`; (b) an `activity` ref's resolver text also holds those ISO dates. Use the
codebase's existing day-offset -> date mapping (CPM / world calendar / scenario start). If there is none, or
it is ambiguous (calendar vs working days), STOP and ask. Test: the exact line from the ledger, citing
activity FAT-SWGR-2A, is kept; a line with a wrong date citing it is still dropped.

### T7 Row quotes ignore JSON spacing (act-seismic)
Quote `type": "seismic_certificate","status": "pending"` failed: the row has `", "` after the comma. In the
T1 row check, compare with all whitespace removed on both sides (still a contiguous substring of that
record's own row). Test with this exact quote on the real record it cited; a changed value still fails.

### T8 A model-compiled report_items with nothing selected goes to the general agent (cant-clash)
The LLM compiler returned `report_items` with `selector: {}` and `item_kind: null`, which matched all 11
items and reported them as the answer to "Find deliveries that clash with crane slots." When the compile
route is the model (`routed_by` model) and the spec is `report_items` with an empty selector and no
item_kind, hand the job to the general agent instead (the same `engine_note {general}` path used today for
specs nothing fits). Rule-routed jobs unchanged. Test: that spec from a fake compiler goes general; a
model spec with a selector still runs report_items.

### T9 An answer whose every line was dropped is not a silent "done"
When a general report had lines and the claim check dropped all of them, also raise one escalation
(reason `report_unverified`, about `job_scope`) listing the dropped line texts, so a person sees the
unverified answer instead of an empty report. Test with a line citing nothing that resolves.

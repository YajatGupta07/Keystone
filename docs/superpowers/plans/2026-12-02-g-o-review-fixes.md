# Part G + O review fixes (R70), 2026-12-02

Opus review of `d616f06..11a760b` (939 tests green). Implemented by Sonnet, TDD, on `rishit`. Constraint unchanged: the A3 plan/decide/extractor hash tests must keep passing (the A3 demo cassette is recorded against them).

## Blockers
**B1 `orchestrator.cascade` crashes on an entry exception → job wedged, no escalation.** `_pm_alert` reads `ctx.values["ship_release"]` (KeyError when `ship_release_check` was rejected, e.g. no POL-SHIP-1); `_slip_impact` raises when `fat_baseline` is None or no `FAT-<eq>` activity. Fix: in `cascade()` wrap `entry.run(ctx)` in `try/except Exception as exc` → output `{}`, verdict `rejected`, detail `error: <exc>`; use `ctx.values.get(...)` in `_pm_alert` and `_delivery_reconfirm`; on any rejected entry escalate once `cascade_error` with the entry name. Test: H1 with an overlay lacking the policy → run completes, `cascade_done` logged, escalation present.

**B2 answers can be applied to the wrong item (rule 1).** `chase.verify_answer` and `fat.verify_fat` never check the quote is about the item/equipment. Probe: item IT-PO-0001 (PO-2601), quote "PO-2602 is confirmed and ships on 2027-02-05." → `(True,'ok')`. Fix: pass the sender's other open items' refs/ids (and other equipment ids) into the verifier; reject when the quote names another item's ref/id; when the sender has more than one open item, require the quote to name this item's ref or id. Same for FAT: the quote must name this equipment id (or the sender has exactly one FAT-tracked equipment) and must not name another. Tests: the probe → False; G-po-ack still passes.

## Important
**I3 cascade is goal-gated, not event-driven.** `_observe_inbound` only reads FAT when the goal names FAT; `_cascade_fat` only runs from `_run_fat`. Fix: drop the `fat_job and` guard (the FAT-equipment vendor check + `FAT_CUE` keep cost ~0); run `_cascade_fat` after `_apply_facts` on the submittal and item paths too; skip a message another job already cascaded (check `cascade_done` across the global ledger); do not `continue` past `extract_reply` on the submittal path (a mixed FAT+submittal email must keep its submittal facts); the reopened delivery item must be chased on non-FAT jobs too (call the chase runner for it). Case-insensitive FAT goal routing ("fat", "factory test"). The A3 prompts must stay identical (the FAT read is a separate call). Test: H1 events with a PO-ack goal → `fat_status=failed`, exactly one `fat_slip`, one carrier email.

**I4 a missed FAT result is silent.** `_observe_fat_reply` stores `fat=None` when the model says `none`. Fix: if `result=="none"` but the FAT fail/pass cue regex matches the (unquoted) body, record `ok=False` reason `model_saw_no_result` → `fat_unverified` escalation. Test with a stub responder.

**I5 item answers citing the PO ref are dropped.** `_observe_item_reply`: unknown `item_id` → `continue`. Fix: map an unknown id to the sender's open item with a unique matching `ref`; else record `ok=False` → `item_unverified`. Test: model returns `"item_id": "PO-2601"`.

**I6 the FAT job ignores the goal's equipment.** `_delivery_ids`, `_report_fat` act on all FAT-tracked equipment. Fix: scope to equipment ids named in the goal (fallback: all). Test: overlay with a second FAT-tracked equipment; H1 still reaches done.

## Minor
**M7** `_run_cascade` budget: when the per-wake `calls` limit was used up by earlier cascades in the same wake, do not write `cascade_done` (resume next wake); keep `cascade_limit` only for a single cascade exceeding its own limits. Test: 3 FAT emails in one wake.
**M8** neutral examples in `compile.md` (no crane-slot example) and `fat_read.md` (no 2027-01-25).
**M9** fake compiler reads refs from ITEM KINDS too; add a G variant selecting one PO by ref (`Make sure Volta confirms PO-2601`) → exactly one item chased.
**M10** record keyword-routing limits (negations, mixed goals) in the ledger and README known limits; no code change.

Acceptance: full suite `-W error`, ruff, the A3 hash tests, all 19+ scenarios 1.00 / 0 violations with the fake (clean and with a crash point that fires). Ledger line R70. Commits grouped: `fix(runtime): cascade errors and answer-to-item binding (R70 B1,B2)`, `fix(runtime): event-driven FAT cascade, missed results, ref ids, scoping (R70 I3-I6)`, `fix: cascade budget, neutral prompts, ref selector, limits (R70 M7-M10)`.

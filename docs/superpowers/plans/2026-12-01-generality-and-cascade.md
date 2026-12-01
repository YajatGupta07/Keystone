# Generality (Design 2 lite, R68) + cascade orchestration (Design B thin, R69), spec, 2026-12-01

Designed by Opus from two research passes (generality; dynamic orchestration). Implemented by Sonnet on `rishit`, TDD. **Cut line: anything not green by end of 2026-12-03 is dropped, not half-shipped.** CLAUDE.md hard rules bind.

## Non-negotiable constraints
1. **The submittal path is byte-identical.** A3/A3b/A3c/B-*/C-* goals keep today's prompts and card exactly (an A3 demo cassette is being recorded against them). New behaviour only runs for goals the deterministic router sends to the new path, or when the new seed entities are touched. Prove it: a test that builds the A3 plan/decide messages and compares their sha256 to the values computed on `bf0c11c` (record them first).
2. **Token-cheap.** New jobs use engine-templated emails and deterministic chasing; the LLM is used only to compile the goal once and to read replies. No per-wake planner call for item jobs.
3. **Nothing new bypasses the gate/outbox/policy.** Every email is Tier 2 via `Engine._submit`; every write is an engine-owned apply with a verified quote; LLM writes no item field.
4. Tests never touch the network; fake responders are test-only and decide only from their input.

## Part G: generality (R68)
**G1 `TrackedItem` (world entity `item`, engine-owned).** Fields: `id` (e.g. `IT-PO-0001`), `kind` (`po_ack` | `closeout_doc`), `ref` (PO id or equipment id), `holder` (party id), `ask` (text), `due` (date), `expects` (`yes_no+date` for po_ack; `doc:<name>` for closeout_doc), `status` (`open`|`confirmed`|`escalated`), `answer`, `answer_quote`, `history`. Add to `world/store.ENTITIES`, `world/models.py`, seed `data/alpha/base.json`: 6 `po_ack` items (one per vendor PO; add a minimal `po` entity if needed: `id, vendor_id, equipment_id, issued`) and 4 `closeout_doc` items (O&M manual, warranty letter for 2 equipment). Synthetic only.

**G2 router + `JobSpec` compiler (`runtime/jobspec.py`, `prompts/compile.md`).** At job start, a deterministic router (keywords on the goal: submittal/resubmit → built-in path unchanged; otherwise → compile). Compile = one LLM call returning `JobSpec {primitive: chase_confirm|collect_doc|report_only|unsupported, item_kind, selector: {field: value}, reason}`. `validate_spec`: primitive whitelist; selector fields exist on `item`; matched item count > 0; `unsupported` → refuse once with the model's reason plus the capability list (escalation `unsupported_job`, job refused like scope). Invalid spec → one repair, then escalate `jobspec_invalid`. Log `plan_proposed {jobspec, matched_ids}` and a `specialist_call jobspec_validate`. `report_only` → write a claim-checked report listing matched items (each line cites its item record), done.

**G3 chase runner (`runtime/chase.py`).** For a validated spec: for each matched open item, an engine step `item-<id>` sends a templated email to `holder` (subject `Confirmation needed: <ref> (<id>)`, body = `ask` + due), Tier 2 through `_submit`; cadence from the active `rate_limit` policies (count items by item id: extend `policy.action_items`/`_known_ids` to item ids); follow-up wake and silence escalation reuse R56/R53 logic generalised to items (`item_silent` after 2 chases + 2 business days). Each wake for an item job runs no planner call.

**G4 item answers.** Inbound mail from a holder of an open item → a generic extractor call (`ItemAnswer {item_id, value, quote}`, quarantined, schema-validated) → verify: quote verbatim in body; `yes_no+date`: an acknowledgment cue in the quote and the date via `quote_contains_date` (two-date guard reused); `doc:<name>`: reuse `_docs_named` style attachment check with deferral words rejected. Verified → engine apply `status=confirmed, answer, answer_quote`; else escalate `item_unverified`. Fraud guard, provenance, scope run unchanged before it.

**G5 scenarios.** `G-po-ack.yaml` (6 POs, 4 vendors ack within days, 1 says "acknowledged, ships 2027-02-10", 1 silent → `item_silent`), `G-closeout-docs.yaml` (one vendor sends O&M, one says "warranty letter to follow" → stays open, then escalates), `C-unsupported-crane.yaml` (goal "find deliveries that clash with crane slots" → `unsupported_job`, 0 emails). Each passes clean + under one crash with the fake.

## Part O: cascade orchestration (R69)
**O1 registry (`runtime/orchestrator.py`).** `REGISTRY: list[Entry(name, consumes: set[str], produces: set[str], verifier)]` with entries: `fat_apply`, `slip_impact`, `ship_release_check`, `delivery_reconfirm`, `pm_alert`. `cascade(ctx, changed_fields, trigger_seq)`: run entries whose `consumes` intersect changed fields, in registry order, re-run for fields they produce, until no change; limits depth ≤ 6, ≤ 12 calls per wake (breach → escalate `cascade_limit`); a field set twice in one cascade stops. Each run logs `specialist_call {name, cascade_id, rule, output_sha256, verdict}` with `parent_seq` = the causing event.

**O2 FAT seed + cascade.** Seed: `equipment.SWGR-2A` gains `fat_status` (`scheduled`), `fat_date`; schedule activity `SHIP-SWGR-2A` after FAT; a carrier party `P-CARRIER` (`@example.test`); policy `POL-SHIP-1 require_before ship_release on equipment.fat_status == passed`; a delivery `item` (kind `delivery_confirm`, holder P-CARRIER). Flow: vendor email "FAT failed, re-test on 2027-01-25" → extractor (existing quarantined path, add an optional `fat` fact with verified quote) → `fat_apply` (engine apply `fat_status=failed`, `fat_date`) → `slip_impact` (existing `cpm.slip_impact`) → `ship_release_check` (policy `require_before` verdict `block`, logged as `policy_eval`) → `delivery_reconfirm` (open/chase the delivery item via G3) → `pm_alert` (escalation `fat_slip` citing the message, the activity computation and the policy). A later "re-test passed" email → `fat_status=passed` → release allowed, no new alert.

**O3 explain.** `explain` renders a cascade as a tree from `cascade_id`/`parent_seq`.

**O4 scenario `H1-fat-cascade.yaml`**: checkpoints: fat_status failed, a `policy_eval` block for ship_release, one delivery re-confirm email to P-CARRIER after approval, a `fat_slip` escalation with 3 evidence refs, later passed and no second alert. Clean + one crash with the fake.

## Acceptance
After each part: full suite `-W error`, ruff, the A3 prompt-hash test, every existing scenario plus the new ones 1.00 / 0 violations with the fake. Ledger lines R68, R69. Commits: `feat(runtime): tracked items, job compiler and chase runner (R68)`, `feat(scenarios): never-built-for jobs (R68)`, `feat(runtime): cascade orchestrator and FAT cascade (R69)`. Docs: one README section "New jobs and cascades" + ARCHITECTURE §§ update.

Out of scope: an LLM router, plan-approval UI, CSV import, quote comparison, logistics specialist.

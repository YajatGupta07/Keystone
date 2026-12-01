# Conductor (1.2) + playbooks (unseen jobs), spec, 2026-12-02 — DRAFT, awaiting approval

Designed by Opus. **Not to be coded until the team approves.** Builds on R68 (JobSpec, `item`, chase runner) and R69/R70 (registry + cascade). Track goal: Amber Computer handles jobs it has seen (playbooks) and jobs it has not (compose primitives → check → human approves once → saved as a playbook), and conducts specialist agents for a big goal (1.2), catching disagreements.

## Design principle: the model picks, code writes the plan
Free-tier gpt-oss cannot be trusted to author a multi-step, multi-specialist plan. So:
1. **Rules first.** A deterministic router maps the goal to a playbook when it is unambiguous (keywords + entity ids). No model call.
2. **Model picks from a menu.** Otherwise one compile call returns a small JSON with enums: `{playbook, slots, reason}`. It chooses; it never writes steps.
3. **Code writes the plan.** The playbook template (data) defines the steps, the specialist for each step, the verifier for each output, the tier of each action and the stop/escalate conditions.
4. **Code checks.** `validate_spec` resolves every slot against real records; one repair on failure; then escalate or deterministic fallback (router's guess, else refuse with the reason).
5. **Human approves new plans once.** First run of a new or composed playbook stops at `plan_approval` (Tier 2-like: nothing external until approved).
6. **Every step is logged** (`specialist_call` with `parent_seq`), explainable as a tree, replayable.

## Part P: playbooks (R71)
**P1 playbook format** (`playbooks/*.yaml`, data, loaded and validated at start):
```
id: chase_confirm_po          # unique
title: Confirm PO acknowledgments
matches: [acknowledg, PO, purchase order]   # router keywords (all lowercase match, plus entity hints)
slots: {selector: {entity: item, kind: po_ack}, filters: [vendor_id?, equipment_id?, ref?]}
steps:                         # executed by code, in order or as a cascade
  - {specialist: chase, on: matched_items}
done_when: all matched items confirmed or escalated
tiers: {chase: 2}
status: builtin | learned | proposed
```
Ship as data the existing jobs: `submittal_chase` (built-in A3 path, unchanged; the playbook just points at it), `chase_confirm_po`, `collect_closeout_docs`, `fat_watch`, `report_items`, and the new `procure_package` (Part C).

**P2 router + compiler change** (`runtime/jobspec.py`): the router scores goals against playbook `matches`; a confident single match → that playbook, no model call. Otherwise the compile prompt lists the playbook menu (id, title, slot names; a static, cacheable prefix) plus `compose` and `unsupported`. Output `{playbook: <id>|compose|unsupported, slots: {...}, steps?: [...], reason}` with enums in the JSON schema. The A3/submittal path stays byte-identical (hash tests).

**P3 compose (unseen jobs)**: `playbook: compose` returns `steps` drawn only from the primitive/specialist whitelist (`chase`, `collect_doc`, `report`, `compare_bids`, `spec_check`, `watch_delivery`) with slots. `validate_spec` checks every step is whitelisted, inputs resolve, tiers derive from the step (any send is Tier 2), max 6 steps. A valid composition is shown to the PM (`plan_approval_requested` with the human-readable plan and matched records). Approve → runs, and on `done` it is saved as `playbooks/learned/<slug>.yaml` with `status: learned` (a ledger event `playbook_learned`, the file written by the engine). Reject → job ends with the PM's note. Never auto-saved without approval.

**P4 MCP/Host**: `list_playbooks`, `approve_plan(job_id)`, `reject_plan(job_id, note)`. `explain` shows which playbook and why (router rule or model choice + validator result).

## Part C: conductor (R72)
**C1 specialist registry upgrade** (`runtime/orchestrator.py`): each specialist entry gets `input_schema`, `output_schema` (Pydantic), `tier`, `read_only`, `verifier`, `description` (MCP-tool shaped; mirrors `readOnlyHint`). Mock specialist agents are deterministic code over the world (this is allowed: "use mock ones").

**C2 new specialists** (all deterministic, all verified):
- `find_vendors(equipment_spec)` → vendors in the seed whose `capabilities` match the equipment class (seed adds a capability list per vendor and 2 extra synthetic vendors).
- `compare_bids(quotes)` → reads quote documents (seed `doc` entity: synthetic quote texts per vendor with line items); every number must appear verbatim in its quote (quote-verified, like `extract.verify_quotes`); totals computed in code; output a ranked table with citations.
- `spec_check(quote, spec)` → compares quote attributes (voltage, kA rating, delivery weeks) against a seed `spec` record for the package; returns pass/fail per requirement with quotes.
- `watch_delivery(po)` → reuses the chase runner on a delivery item (no new code).

**C3 `procure_package` playbook (the brief's 1.2 example)**: goal "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget X". Steps: `find_vendors` → (already have quotes in the seed, or `chase` vendors for quotes via `collect_doc`) → `compare_bids` → `spec_check` on each → **reconcile**: pick the cheapest compliant bid that meets the date and budget → **`place_order` is Tier 2** (an engine-drafted PO email to the chosen vendor, approval required; the PO record is written only after approval and send) → `watch_delivery`. Every step a `specialist_call` with parent links; the final report cites the bid table, the spec checks and the approval.

**C4 disagreement handling** (the brief: "disagreements between specialists are caught instead of passed on"): code rules, each producing a `disagreement` escalation with both outputs cited, and no order placed until a human picks:
- cheapest bid fails `spec_check`;
- two quotes for the same vendor disagree on a price or rating;
- `compare_bids` total ≠ sum of its verified line items;
- the best compliant bid misses the date or exceeds the budget.

**C5 scenarios**: `C2-procure-switchgear.yaml` (happy path: 3 quotes, cheapest compliant wins, PO approved, delivery watched), `C2-procure-disagreement.yaml` (cheapest bid fails spec → escalation, PM picks the second), `C2-over-budget.yaml` (all compliant bids over budget → escalate, no order). Each clean + one crash, 0 duplicate orders (invariant: at most one `place_order` per package).

## Part E: proof (R73)
**E1 routing eval**: `bench/goals.yaml` with ~20 goals in varied wording (seen playbooks, unseen-but-composable, unsupported), each with the expected playbook/steps. `keystone eval-routing --profile groq` runs only the router+compile step (one ~1k-token call per goal, ~20k tokens) and writes `docs/routing-eval.md` (accuracy, pass^k with k=2–3 if quota allows). Tests use the fake.
**E2 README / ARCHITECTURE / deck lines**: "seen jobs = playbooks; unseen = composed from whitelisted specialists, validated, approved once, learned"; "1.2 conductor with disagreement detection"; the honest limits.

## Constraints (unchanged)
A3 prompts byte-identical (hash tests); LLM never writes engine-owned fields (PO, item, bid, playbook files are engine-written); every external action Tier 2 through gate/outbox/policy; nothing fabricated (every number and claim verified against a seed document or record); tests never touch the network; synthetic data only (`@example.test`, fictional vendors, prices only in seed documents — no hard-coded prices in code).

## Effort and order (Sonnet, ~2–2.5 days)
1. P1–P2 (0.5 day) → 2. C1–C2 (0.75 day) → 3. C3–C4 (0.5 day) → 4. C5 (0.25 day) → 5. P3–P4 (0.5 day) → 6. E1–E2 (0.25 day). Each step: TDD, full suite, all scenarios 1.00 with the fake, an Opus review before the next big step.
**Cut line** (from the end): E1 live eval → P3 learned-playbook saving (keep compose + approval) → C2-over-budget scenario. Never cut C4 disagreement handling or the Tier-2 order gate.
**Prompt freeze**: Dec 4 morning; then record cassettes (A3, G-po-ack, H1, C2-procure-switchgear) on the team keys.

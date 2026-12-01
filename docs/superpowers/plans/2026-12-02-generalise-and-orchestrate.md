# Generalise + orchestrate (R75), spec, 2026-12-02 — APPROVED 2026-12-02 (user: "work on that generalised and orchestration part")

Designed by Opus. Builds on R72a–e (playbooks, compose, conductor). Two gaps, both judged against
the brief: (1) an unseen job learned once must be reusable on a *different* job of the same shape
(today a learned playbook is frozen to the records it was approved with, and matches only when
all goal words repeat); (2) the conductor assumes quotes already exist; the brief's 1.2 example
("find vendors → get quotes → compare → order") needs the agent to go and get the quotes, over
days, from several vendors, durably. Hard rules unchanged (CLAUDE.md). A3 prompts byte-identical
(hash tests). Every new external action is Tier 2 through gate/outbox/policy.

## Part L: learned playbooks generalise (R75a)
L1 **Parameterised slots.** When `_learn` saves a composition, each record id in the slots is
replaced by a typed placeholder: a package id → `"{package}"`, an item selector's `ref`/`holder`
→ `"{ref}"`/`"{holder}"` (only fields that came from the goal; fixed filters like `kind` stay).
The learned YAML gets `params: {package: package}` (name → entity kind) and keeps
`example: {package: PKG-SWGR-480}` (what it was approved with).
L2 **Matching.** A learned playbook stores `verbs` / `nouns` from the goal's content words MINUS
words that only described the filled records (package title/equipment-class words, vendor names,
ids). A goal matches a learned playbook by rule when its verbs+nouns match (same rule as item
playbooks: ≥1 verb and ≥1 noun, exactly one playbook qualifies, negation guard) AND every param
resolves from the new goal deterministically (`resolve_package` for `package`; an id or a unique
name for others). Unresolved or ambiguous → fall through to compile (the model may still pick the
learned playbook from the menu: add learned playbooks to the `## PLAYBOOKS` card section with
their params; the validator fills and checks params like any slot).
L3 **Re-approval rule.** Reusing a learned playbook on the SAME params as its example runs with no
new plan approval (unchanged). On DIFFERENT params, the read-only steps run without approval;
any Tier-2 step still needs its own per-action approval (unchanged gate). Log
`plan_proposed{routed_by: "learned", playbook: <id>, params: {...}}`; `explain` says "reused
learned playbook <id> (learned from job …, approved by …)".
L4 **Seed + scenario.** Overlay `data/alpha/procure_xfmr.json`: package `PKG-XFMR-15KV`
(15 kV transformer), spec `SPEC-XFMR-15KV` (voltage 15 kV, impedance or kVA field only if
`spec_check` already supports it, else reuse voltage/min_ka/max_weeks shapes honestly), 2–3
synthetic quote docs from capable vendors (new fictional vendors OK, `@example.test`). Scenario
`P-learned-reuse.yaml`: a learned playbook file pre-seeded via a new scenario field
`learned_playbooks: [path]` (copied into the run's learned dir at init; file in
`scenarios/fixtures/`), goal "Check the 15 kV transformer quotes against the spec and report which
comply." Checkpoints: routed_by learned (new checkpoint `plan_routed_by`), 0 planner calls, report
mentions the XFMR compliant docs, 0 outbound. Plus P-compose-unseen unchanged and green.

## Part Q: the conductor gets the quotes (R75b)
Q1 **When.** In `_run_procure`, after `find_vendors`: capable vendors with no quote `doc` for the
package get an RFQ. If every capable vendor has a quote, behaviour is exactly as today (C2
scenarios byte-identical in events).
Q2 **RFQ.** One templated Tier-2 email per vendor (step `rfq-<package>-<vendor>`, `rfq-` added to
`ENGINE_STEPS`), body from records (package title, spec requirements, need-by, "please reply with
a quote including total, voltage, rating and delivery weeks"). Through `_submit` (gate, policy,
outbox). After confirm, the engine writes a tracked `item` kind `quote` (holder vendor, ref
package, expects quote) via `records_create`, so the chase runner chases silence with the
existing cadence rules and escalates `vendor_silent` like any item.
Q3 **Reading a quote reply.** A vendor reply on an open `quote` item: the engine stores the message
body verbatim as a `doc` (`DOC-Q-<vendor>-<msg id>`, `source_message`, engine-written, never
model-written) and runs the deterministic `parse_quote` + `verify_parse` on it. Parse ok → item
`confirmed` (answer = doc id). Parse fails → item stays open and the engine escalates
`quote_unreadable:<vendor>` with the quote text (no guessing). The extractor model is NOT needed
for this path (no prompt change); if the shared inbound path calls it anyway, leave that as is.
Q4 **Gather rule (orchestration over time).** Compare waits until every RFQ item is confirmed or
escalated, OR the spec's quote deadline passes (`spec.quotes_due`, optional; default need_by − 21
days). Then `compare_bids` over the quotes in hand (seed docs + reply docs), then the unchanged
spec_check → reconcile → place_order (Tier 2) → watch_delivery. Fewer than 2 verified quotes →
escalate `too_few_quotes` (the PM decides; no order). Every step stays a `specialist_call` under
the plan's `CAS-` with `parent_seq`; logged once; crash-safe by waking.
Q5 **Disagreement between vendor sources** (C4 extended): a vendor that has both a seed quote and
a reply quote with different totals → existing `disagreement:vendor_quotes_conflict` (both cited).
Q6 **Provenance.** Totals from reply docs are verified values only through the job's own logged
`compare_bids` (as R72c); raw reply text never enters the trusted corpus.
Q7 **Seed + scenarios.** Overlay `data/alpha/procure_rfq.json`: same 480 V package but only one
seed quote; two capable vendors have none. `C2-procure-rfq.yaml`: both vendors reply with quotes
(NPC rules, synthetic text that `parse_quote` reads), one cheaper and compliant → RFQ ×2, compare
3 bids, order the cheapest compliant, ack. Checkpoints: 2 RFQ sends then 1 order, no duplicate,
reply docs exist with `source_message`, report cites them. `C2-procure-rfq-silent.yaml`: one
vendor never replies → chased per cadence, escalated `vendor_silent`, compare runs at quotes_due
with the quotes in hand, order still Tier 2. Each also green under a crash
(`--crash-at after_execute:send_email#2`).

## Constraints / order
TDD, Sonnet. Order: L (smaller) → Q. Full suite `-W error`, all scenarios 1.00 with the fake,
existing groq cassettes still replay 1.00 (A3, G-po-ack, C2-procure-switchgear,
C2-procure-disagreement), `keystone story` renders new runs. Docs: README conductor section,
`docs/walkthroughs/conductor-and-playbooks.md`, build ledger R75a/R75b. `bench/goals.yaml`: add
3–4 learned-reuse and RFQ goals with expected routes.

# Walkthrough: playbooks, the conductor and composed jobs (R72)

Phase 2 made Keystone trustworthy (`docs/walkthroughs/phase-2-trust.md`). R72 makes it
**general**. It can now run a job it has seen, a procurement job from start to finish, and a
job it has never seen. Every step below is a real function and a real event kind. The event
lists come from real runs of the two scenarios with the test-only fake model
(`keystone run <id> --mode live --config <fake.toml>`).

Read it next to `src/keystone_agent/runtime/jobspec.py` (router), `runtime/procure.py`
(reconcile), `runtime/compose.py` (plan text) and `Engine._run_procure` / `Engine._run_compose`
in `runtime/engine.py`.

---

## 0. The idea in four lines

1. **Seen job = playbook.** A YAML file in `playbooks/`. Rules pick it. No model call.
2. **Unseen job = composed.** The model proposes steps from a whitelist. Code validates.
   A human approves the plan once. Then it runs. Then it is learned.
3. **The conductor** (`procure_package`) runs the 1.2 job in code: vendors, bids, spec, order, delivery.
4. **Disagreement checks** stop it from ordering when the documents do not agree.

```
goal ─► route_job ─► submittal / fat  (built-in paths, unchanged)
                 ├─► procure          ─► Engine._run_procure   (conductor, no model call)
                 ├─► rule (playbook)  ─► Engine._run_items     (no model call)
                 └─► compile          ─► model picks a playbook, composes a plan, or says unsupported
                                            └─► compose ─► plan approval ─► Engine._run_compose ─► learned
```

---

## 1. Playbooks and routing

**What it is.** `playbooks/*.yaml`, typed by `Playbook` in `runtime/playbooks.py`. Built-ins:
`submittal_chase`, `chase_confirm_po`, `collect_closeout_docs`, `fat_watch`, `report_items`,
`procure_package`. A playbook only describes a path that already exists in code.

**How a goal is routed** (`route_job`):
1. The submittal and FAT regexes run first, as before.
2. A negation word (don't, do not, never, cancel, stop, without, unless) sends the goal to
   the model. Rules cannot read negation, so they do not try.
3. A playbook matches by rule only if the goal has one of its verbs AND one of its nouns, it
   is the only top score, and the ids in the goal match real items.
4. Anything else goes to `compile_job`. The model sees a menu of playbooks first.

**Why.** Seen jobs are cheap and repeatable, and they cannot be mis-compiled by a model.
Check: `G-po-ack` and `G-closeout-docs` make 0 planner calls.

**Limit.** Keywords. See section 6 for the goals it gets wrong.

---

## 2. The conductor, event by event: `C2-procure-disagreement`

Goal: *"Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within
budget."* The seed has three quotes (Volta, Arcline, Northgrid). In this variant
(`data/alpha/procure_disagree.json`) Volta's cheapest quote states **50 kA**, but the spec
needs at least **65 kA**. Result: 9/9 checkpoints, 0 invariant violations, 1 email, 1 model
call (the reply extractor).

The ledger, in order:

| seq | kind | What happened |
|---|---|---|
| 1-2 | `job_created`, `wake` | The job starts. |
| 3 | `specialist_call scope_check` | Scope check passes. |
| 4 | `plan_proposed` | `route_job` returned `procure`. The plan has six steps. No planner call. |
| 5 | `specialist_call find_vendors` | Vendors that supply the package's equipment class. |
| 6 | `specialist_call compare_bids` | Three quotes parsed. Totals are computed from quote lines. Ranked: Volta 155,500; Arcline 165,200; Northgrid 171,400. |
| 7-9 | `specialist_call spec_check` x3 | One per verified bid. Volta fails `min_ka`. |
| 10 | `specialist_call reconcile` | Code picks the cheapest **compliant** bid: Arcline. |
| 11 | `escalation` | `disagreement:cheapest_noncompliant`, confidence 1.0 (a rule fired). Cites the Volta quote line "Short-circuit rating: 50 kA" and `SPEC-SWGR-480`. |
| 12 | `specialist_call place_order` | The templated order email for Arcline. Tier 2. |
| 13 | `policy_eval` | Site rules (`POL-CADENCE-1/2`) pass. |
| 14-15 | `intent`, `approval_requested` | The order waits for a human. |
| 17-19 | `approval_granted`, `effect_executed`, `effect_confirmed` | The PM approves. The email is sent once. |
| 21 | `specialist_call watch_delivery` | The engine writes `PO-2607` and the item `IT-PO-2607`. The chase runner watches it. |
| 23-27 | `wake inbound`, `observation`, `intent`, `effect_executed`, `effect_confirmed` | Arcline's reply is read, its quote is checked, the item becomes `confirmed`. |
| 28 | `report` | Every line cites a quote or the spec. |

All of seq 5-12, 21 share `cascade_id` `CAS-4` (the plan's seq). `explain("CAS-4")` draws the tree.

**What each guard prevents**

| Guard | Prevents |
|---|---|
| `parse_quote` + `verify_parse` | Reading a number that is not in the quote text. Each value keeps its verbatim snippet. |
| Totals computed in code | Trusting a vendor's stated total. A wrong stated total is `disagreement:price_mismatch`. |
| `spec_check` (unknown is not a pass) | Ordering from a bid that never states its rating. |
| `reconcile` | Ordering from the cheapest bid when it fails the spec. It escalates with both sides cited. |
| Other reconcile reasons | `disagreement:vendor_quotes_conflict` (one vendor, two different quotes), `quote_unverified:<doc>`, `over_budget`, `order_late`, `no_compliant_bid`. |
| Gate provenance check | An order amount that is not in the records. The total is trusted only because this job's own `compare_bids` computed it from verified quote lines. |
| Tier 2 + outbox | Sending the order without a human, or sending it twice. |
| Invariant `duplicate_order:<package>` | Two orders for one package. |

The other C2 scenarios: `C2-procure-switchgear` (all clean, Volta is cheapest and compliant, so
there is no disagreement escalation) and `C2-over-budget` (every bid is over budget: `over_budget`, nothing is sent).

**Getting the quotes first (R75b): `C2-procure-rfq`.** Same goal, seed `procure_rfq.json`: only
Volta has a quote. After `find_vendors` the conductor logs `request_quotes` (the vendors with no
quote: Arcline, Northgrid) and sends each one templated RFQ (`rfq-PKG-SWGR-480-<vendor>`, Tier 2,
approved). Once an RFQ is sent, the engine writes the tracked item `IT-RFQ-<vendor>-<package>`
(`kind: quote`). A reply on an open quote item is not sent to the extractor: the engine stores the
body as `DOC-Q-<vendor>-<message id>` (`source_message` set), `parse_quote` verifies it, and the
item is confirmed with the doc id as its answer. When both items are settled (or at
`quotes_due`), the unchanged `compare_bids` -> `spec_check` -> `reconcile` -> `place_order` runs
over three bids and orders the cheapest compliant one (Arcline). In `C2-procure-rfq-silent`
Northgrid never answers: one chase (the RFQ was request 1), then `item_silent`, the item becomes
`escalated`, and the conductor compares the two quotes in hand. A reply that does not parse is
escalated `quote_unreadable:<vendor>`; fewer than two verified quotes is `too_few_quotes`.
Raw reply text never enters the trusted corpus: its totals reach an order only through the job's
own logged `compare_bids`.

---

## 3. An unseen job, event by event: `P-compose-unseen`

Goal: *"Check the 480 V switchgear quotes against the spec and report which comply."* No
playbook has these words, so `route_job` returns `compile`. The (fake) compiler composes
`compare_bids -> spec_check -> report` for `PKG-SWGR-480`. The scenario also crashes the process
once, to show the approval survives a restart. Result: 0 emails, job `done`.

| seq | kind | What happened |
|---|---|---|
| 3 | `specialist_call scope_check` | In scope. |
| 4 | `specialist_call jobspec_validate` | Verdict `ok`, `routed_by: model`, playbook `compose`. Code ran `validate_composition`. |
| 5 | `plan_proposed` | The plan, with the JobSpec. |
| 6 | `plan_approval_requested` | A numbered plan: each step, its slots, its tier, and the records it touches. |
| 7-8 | `intent`, `approval_requested` | A Tier-2 `approve_plan` intent. Nothing has run. |
| 10-11 | `restart`, `wake restart` | The process is killed and restarted. The approval is still pending. |
| 13-15 | `approval_granted`, `effect_executed`, `effect_confirmed` | The human approves the plan. The executor returns `{}`: approving sends no email. |
| 17-18 | `specialist_call compare_bids`, `spec_check` | The steps run under `CAS-5`. |
| 19 | `playbook_learned` | The approved plan is saved as YAML (`status: learned`, `route: compose`). |
| 20 | `report` | "Bids that comply with SPEC-SWGR-480: DOC-Q-VOLTA, DOC-Q-ARCLINE, DOC-Q-NORTHGRID". |

The checkpoint `event_before` proves `plan_approval_requested` comes before `compare_bids`.

**What each guard prevents**

| Guard | Prevents |
|---|---|
| Whitelist `COMPOSE_STEPS`, max 6 steps | The model inventing a specialist, or a long plan. |
| `validate_composition` | A plan with a package that does not exist, a selector that matches nothing, or a `report` that is not last. One repair call, then `jobspec_invalid`. |
| Tiers come from code | The model calling a sending step "read-only". |
| Plan approval before any step | Running an unseen plan without a human. A rejection (`reject_plan`) refuses the job (`plan_rejected`). |
| Sends still use `_submit` | A composed `chase` skipping the gate, policy or outbox. |
| Learning only on `done` | Saving a plan that never worked. |

**Seen next time.** Run the same wording again in a run directory that holds the learned file.
`route_job` finds a learned playbook only when ALL its words appear and no other playbook or
package fits. It then runs with no compile call and no new approval.

**Generalised (R75a).** When the plan is learned, `learned_playbook(goal, steps, store)` turns the
package id into `{package}` (`params: {package: package}`, `example: {package: PKG-SWGR-480}`) and
drops the words that only named that package. `route_job` then needs one verb and one noun and a
param that resolves from the new goal (`fill_params`: `resolve_package`, or the one holder/ref id
named). Scenario `P-learned-reuse` reuses a fixture playbook on `PKG-XFMR-15KV`: `plan_proposed`
says `routed_by: learned` with the new params, 0 planner calls, no emails; `explain CAS-<seq>`
says "reused learned playbook ...". Any send step on new records still waits for its own approval.

---

## 4. MCP and `explain`

- `list_playbooks`: every playbook (builtin and learned) with its steps.
- `approve_plan` / `reject_plan`: wrappers over `approve` / `reject`. `list_approvals` shows the plan text.
- `explain("CAS-<seq>")`: the cascade tree. `explain` also notes who chose the plan (rule or
  model), the validator verdict and the approval.

### 4.1 The specialists over MCP (R77a)

`uv run keystone run C2-procure-switchgear --specialists mcp` starts `keystone serve-specialists`
as a child process (stdio). The conductor asks it `tools/list` once, picks one tool per step by
the properties the tool declares, and calls it with plain JSON (the quote documents and the spec
travel in the request). Every `specialist_call` now says `transport`, `tool`, `input_sha256` and
`tool_output_sha256`. The engine does not trust the answers: it recomputes totals from the quote
lines with its own `parse_quote`, checks the ranking and the spec verdicts, and checks that the
bid `reconcile` chose is flag-free, compliant and in budget. A failed check is
`disagreement:specialist_output`; a missing tool or a dead server is
`specialist_unavailable:<step>`. Neither falls back to in-process, and neither orders anything.
The result is the same in process and over MCP (the events differ only in `transport`).

### 4.2 Vendor ship date vs freight date (R77b)

In `C2-procure-freight-conflict` the vendor acknowledges the order "we ship on 2027-04-19". That
confirms `IT-PO-2607`, so the conductor opens `IT-FRT-PO-2607` for the carrier on file and the
chase runner sends one email asking for the pickup date. The carrier answers "pickup for PO-2607 is
confirmed for 2027-04-29". Both answers are verified like any item answer (the quote must be in
the email). The conductor then calls `cross_check_dates`: pickup is 8 business days after the
ship date, more than the 2 allowed, so it logs the step and escalates
`disagreement:ship_vs_freight`, citing both replies, with the options "ask the vendor", "ask the
carrier", "accept the later date". It picks neither. The report says both dates and that they
disagree. In `C2-procure-freight-ok` the carrier says 2027-04-20, one business day later: the
report says the dates agree and nothing is escalated.

## 5. Checking routing: `keystone eval-routing`

`bench/goals.yaml` has 29 goals: seen playbooks in new wording, unseen but composable jobs,
unsupported jobs, and traps. The command runs only routing and the compile step against the
base + procure world. It writes a table to `docs/routing-eval.md`: accuracy by category, pass^k,
model calls and tokens. The goals decided in code (rule, submittal, FAT, procure) must pass
100% with 0 calls; `tests/llm/test_routing_eval.py` checks that. It has not been run on a live
model yet, so there is no real-model number to quote.

## 6. What it cannot do (be honest)

- **Keyword routing.** The negation guard runs first, so "Don't chase the late submittals" goes
  to the model. "Chase V-VOLTA about PO-2601 and report where it stands" fits two playbooks, so
  it also goes to the model. Both are traps in the eval. A negation in other words ("hold off on
  chasing") is not caught.
- **RFQ limits.** A late reply to an escalated request is ignored; one RFQ per vendor (a re-quote
  needs a human); a reply must name the package id; quote replies must follow the quote format.
- **Quote format.** `parse_quote` reads one format. Another layout is `unverified` and excluded.
- **Learned slots.** Only slots the goal named become params (package, holder, ref, by id); a
  reworded goal matches on one verb plus one noun; a name instead of an id does not resolve.
- **Freight check.** One carrier (the first on file), no transit time, and the on-site date check
  is dormant until a spec carries `on_site`.
- **MCP scope.** Only the procurement steps and the freight check use the specialists interface;
  `cpm_risk` is on the server but A3 calls it in process. The engine's re-check shares the quote
  parser with the specialist.
- **Free-tier model.** Groq free tier. The fake model is for tests only.

---

## 7. Likely judge questions

**1. "How does it handle a job it was never built for?"**
It composes a short plan from six whitelisted specialists. Code checks it, a human approves it
once, then it runs. If nothing fits, it says `unsupported` and lists what it can do.

**2. "Why not let the model run the plan directly?"**
Because the model can be wrong or be fooled. The model only chooses steps. Code checks the
steps, sets the tiers, and runs them. Any email still goes through the gate and a human.

**3. "What stops it ordering from the wrong vendor?"**
`reconcile`. The cheapest bid must pass every spec check, and "unknown" is a fail. If the
cheapest bid fails, it escalates with both documents cited and drafts the order for the next
compliant bid. The PM's approval is the pick.

**4. "Where do the prices come from?"**
Only from quote documents in the world. Totals are computed from the quote lines. No price is
in code. The order's total is accepted by the gate only because this job's own `compare_bids`
computed it.

**5. "What if two vendors, or one vendor twice, disagree?"**
`disagreement:vendor_quotes_conflict` excludes a vendor whose own quotes differ on total or kA.
`disagreement:price_mismatch` excludes a quote whose total is not quantity x unit price.

**6. "What is a learned playbook? Is it safe?"**
It is a YAML file the engine writes after an approved plan finishes. The model does not write it.
It matches only when every one of its words is in the goal, and its slots stay on the approved
records. Another package in the goal sends it back to the compiler.

**7. "Can it order twice?"**
No. The outbox sends each action once, and invariant `duplicate_order:<package>` fails a run
that sends two orders for one package. A crash test runs for every C2 scenario.

**8. "How do you know the routing is good?"**
`keystone eval-routing`. The code-decided half is tested at 100%. The model half is scored by
category and pass^k when we run it on Groq. We keep trap goals in the list, such as negations.

**9. "What if the model returns junk?"**
The gateway validates JSON and repairs up to twice. An invalid spec gets one repair, then the job
is refused (`jobspec_invalid`). Nothing runs.

**10. "What does it not do?"**
Free-text quotes in other formats, delivery tracking beyond the PO acknowledgement chase, a
rule for negation, and any job outside the specialists. It says so instead of guessing.

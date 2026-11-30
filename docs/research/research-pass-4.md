# Research pass 4: practitioner pain, approval safety, competitors (2026-11-28)

This pass was written by a research subagent in Rishit's session. It builds on passes 1–3
and the backlog, and leaves out ideas they already cover. Reddit (old. and www.) refused
automated fetches, and search engines returned no Reddit threads, so the practitioner quotes
come from forums (Archinect) and trade or vendor articles. Vendor sources are marked
**[vendor]** and unchecked claims **[unverified]**.

## Key findings
- **A direct Track 01 competitor makes Buzzers Blaster's headline claims.** Procura's README claims
  "0 duplicate sends across 5 forced restarts", exactly-once approvals, cited findings, and a
  no-key `procura demo`. It also has a web workspace with a mock WhatsApp approval phone and
  "Next day" and "Restart agent" buttons
  ([Procura](https://github.com/23f1002638/procura)). "Exactly once and crash-safe" alone is
  no longer a differentiator. Buzzers Blaster has to show *more rigorous* proof and *smarter* chasing.
- **Track 03 entries set the bar for honesty:** verified quotes, held-out sets and
  cross-family re-judging ([Keystone](https://github.com/OmiChrome/Keystone)). One repo calls
  itself a "1st-Place Winning Submission for Track 03"
  ([amber-veritas](https://github.com/ojha2iitian/amber-veritas)). It gives no edition or
  date, so it may be an Edition 1 winner, which would make its authors Round 1 judges
  **[unverified]**.
- **Buzzers Blaster has a gap: approval freshness.** `Outbox.execute_approved` runs the recorded
  action without checking whether the world changed after approval was requested
  (`src/buzzers_blaster/runtime/outbox.py`). The 2026 literature calls this commit-time
  authorization. Agents "mostly completed tasks through unauthorized effects" when an
  approval went stale ([CTA, arXiv 2607.10487](https://www.alphaxiv.org/abs/2607.10487)).
  Real frameworks let an approved action A be swapped for B
  ([Loopjacking, arXiv 2609.21081](https://www.alphaxiv.org/abs/2609.21081)). Buzzers Blaster already
  resists the swap, because it executes the recorded action. It does not handle staleness.
- **A "late submittal" is often not the vendor's fault.** Submittal tools track a *ball in
  court* field, and the holder may be the architect, a consultant or the GC
  ([Procore BIC](https://support.procore.com/products/online/user-guide/project-level/submittals/tutorials/change-the-ball-in-court-on-a-submittal),
  [Bexar County](https://pcmgr.bexar.org/exponline/help/58969.htm)). Buzzers Blaster's seed has no
  BIC or revision fields (`data/alpha/base.json`), so it would chase a vendor for an item the
  architect is holding.
- **Approval fatigue is now a named failure mode.** Guidance says to batch coherent units of
  work, track rejection rate and queue age, and alert when approvals near 100%
  ([Tian Pan](https://tianpan.co/blog/2026-06-25-approval-fatigue-how-human-in-the-loop-gates-decay-into-rubber-stamps),
  [WorkOS](https://workos.com/blog/curating-queues-beats-approving-actions)).
- **Resumption is now measured as a separate reliability axis.** In ContinuityBench,
  interruption cut success from 41.7% to 28.0%, and a structured summary beat a full history
  in 11 of 18 settings ([ICML 2026](https://icml.cc/virtual/2026/68364)). This independently
  supports Buzzers Blaster's deterministic state card.

## Ranked new ideas
Criteria: **A** = Accuracy (40), **CV** = Customer value (30), **T** = Trust (20),
**BQ** = Build quality (10). Effort: S ≤ half a day, M ≈ 1–2 days, L > 2 days.

| # | Idea | What it does | Criterion | Effort | Round | Sources |
|---|---|---|---|---|---|---|
| 1 | **Approval freshness guard** (commit-time recheck) | The approval binds a digest of the canonical action plus the world versions of its evidence entities. At execute time the outbox re-reads them, and if a vendor replied or the record changed, it voids the approval (`approval_stale`) and re-plans. Demo: Volta replies while the chase waits for approval, and Buzzers Blaster withdraws the chase instead of sending a pointless email | T, A | S–M | R1 | [CTA](https://www.alphaxiv.org/abs/2607.10487), [Auth leases](https://hackernoon.com/preventing-stale-approvals-in-agentic-workflows-with-authorization-leases), [Temporal forum](https://community.temporal.io/t/dealing-with-authorization-execution-drift-toctou-in-long-running-workflows-recommended-patterns/19610) |
| 2 | **Ball-in-court-aware chasing** | Adds `ball_in_court`, `revision` and `bic_since` to submittals. If the reviewer holds a late item, Buzzers Blaster nudges the reviewer or escalates to the PM, and never emails the vendor. A3 variant: one "late" item has sat with the architect for 11 days | A, CV | S–M | R1 | [Procore BIC](https://support.procore.com/products/online/user-guide/project-level/submittals/tutorials/change-the-ball-in-court-on-a-submittal), [AZ Big Media](https://azbigmedia.com/real-estate/commercial-real-estate/construction/the-three-week-submittal-review-trap-why-timing-matters-more-than-you-think), [AIA triage](https://www.aia.org/sites/default/files/2025-12/AIA_BestPractices_SubmittalTriage.pdf) |
| 3 | **Exhaustive crash-point sweep** | Upgrades H2. It enumerates every crash hook × every occurrence (e.g. `after_execute:send_email#1..n`, after intent, approval, apply, before `wake_end`), runs each, and prints a matrix: 0 duplicates, 0 lost effects, same final state as the uncrashed run. Answers "5 forced restarts" with "every one of N crash points" | T, BQ | S | R1 | [ContinuityBench](https://icml.cc/virtual/2026/68364), [Procura](https://github.com/23f1002638/procura) |
| 4 | **Commitment-strength grading** | The extractor tags each promised date `firm`, `tentative` ("targeting", "should") or `conditional` ("subject to drawings"), with a verbatim quote. A tentative date never clears at-risk status, lowers confidence and schedules a re-confirm. This differs from pass-3 #4, which covers the date's *type*, not how certain it is | A, T | S | R1 | [Build.inc](https://build.inc/insights/data-center-switchgear-procurement-ai) [vendor], [SourceDay](https://sourceday.com/blog/purchase-order-acknowledgement/) [vendor] |
| 5 | **Approval substitution test + digest on the card** | `list_approvals` shows a digest of the exact action, and `approve(id, digest)` must match it. A Loopjacking-style test mutates pending state after approval and checks that the run is rejected. This turns an existing strength into a cited proof | T, BQ | S | R1 | [Loopjacking](https://www.alphaxiv.org/abs/2609.21081) |
| 6 | **Oversight-health metrics** | The scorecard reports human touches per job, actions per approval card, oldest pending approval age, rejection rate and approval latency. One "chase round" card can cover N emails, each still individually rejectable. README line: "the PM clicked X times for Y actions" | CV, T | S | R1 | [Tian Pan](https://tianpan.co/blog/2026-06-25-approval-fatigue-how-human-in-the-loop-gates-decay-into-rubber-stamps), [WorkOS](https://workos.com/blog/approval-fatigue-agent-governance), [HackerNoon](https://hackernoon.com/the-oversight-fatigue-problem-why-hitl-breaks-down-at-scale-and-what-comes-after) |
| 7 | **Judge quick path + parity console** | Add `.devcontainer/` so "Open in Codespaces" runs `uv sync && buzzers-blaster demo` on any OS. Pull forward a thin console (Next day / Kill / Approve) to match Procura, plus one "how Buzzers Blaster differs" slide | BQ, CV | S–M | R1 | [Procura](https://github.com/23f1002638/procura), [Dynatrace devcontainer](https://dynatrace-oss.github.io/Perform-Hackathon-2026/deployment/devcontainer), [ETHGlobal](https://ethglobal.com/showcase/unvibe-hackathons-4zpce) |
| 8 | **Stamp codes + comment closure** | Models the review stamps (No exceptions taken / Approved as noted / Revise & resubmit / Rejected) as engine-owned transitions. R&R bumps `revision` and restarts the review clock. A resubmittal that leaves a prior comment id unaddressed is flagged before it goes back to the reviewer. Upgrades pass-2 F3 | A, CV | M | R1 lite / R2 | [Datagrid stamps](https://datagrid.com/guides/construction-submittal-stamp-action-codes) [vendor], [Procore notes](https://support.procore.com/products/online/user-guide/project-level/submittals/release-notes?mt-view=f1), [Nomic](https://www.nomic.ai/use-cases/submittal-review/ai-submittal-log-tracking-comment-closure) [vendor] |
| 9 | **PO-acknowledgment job** (held-out "never built for") | "Find every PO whose vendor hasn't confirmed date, quantity and price in writing, and chase it." Reuses the chase machinery to show generality for the 1.3 brief | A, CV | S–M | R1 | [SourceDay](https://sourceday.com/blog/purchase-order-acknowledgement/), [Project Materials](https://blog.projectmaterials.com/quick-answers/epc/what-is-expediting/) |
| 10 | **One email per vendor, one specific ask** | Batches all of a vendor's late items into one email that asks a dated question per item. That answers reviewers' "every single item... I get an email" complaint. Check first whether A3 already batches | CV | S | R1 | [Archinect](https://archinect.com/forum/thread/150135996/construction-administration-has-the-procoring-of-ca-fucked-ca-for-architects) |
| 11 | **Resume-fidelity ablation** | Resume with the state card (h1) vs. the raw trail (h2), measured in our own harness. A citeable result for the deck | BQ | M | R2 | [ContinuityBench](https://icml.cc/virtual/2026/68364) |
| 12 | **Single-use approval reservations + stateful property tests** | A COMMITGATE-style reservation consumed atomically by the world sink, with Hypothesis state-machine tests of fold and outbox. This adds a dependency, so it waits for Round 2 | T, BQ | M | R2 | [CTA](https://www.alphaxiv.org/abs/2607.10487) |
| 13 | **Reviewer-side triage job** | Within one day of receipt: route to consultants with deadlines and flag missing info. Shows Buzzers Blaster serves the architect side as well | CV | M | R2 | [AIA triage](https://www.aia.org/sites/default/files/2025-12/AIA_BestPractices_SubmittalTriage.pdf) |

**Suggested Round 1 picks:** #1, #2, #3 and #4 (code), #5 and #6 (tests and metrics), and #7
(packaging). Do #1, #2 and #4 **before** the A3 cassette is recorded, because they change the
seed, the extractor schema or the state card (the cassette-invalidation rule in the Phase 2
plan).

## Pain points heard from practitioners
- Reviewers are flooded: "Every single item that gets posted, I get an email."
  (senjohnblutarsky, [Archinect](https://archinect.com/forum/thread/150135996/construction-administration-has-the-procoring-of-ca-fucked-ca-for-architects))
- GCs pass sub submittals through unchecked: "GC's don't make the extra effort to review"
  (BulgarBlogger, same thread).
- Reviews stall: a submittal "might sit unopened for a week"
  ([AZ Big Media](https://azbigmedia.com/real-estate/commercial-real-estate/construction/the-three-week-submittal-review-trap-why-timing-matters-more-than-you-think), possibly vendor-influenced).
- Rejections compound: "Each rejection cycle adds another 10-20 days" (same source) **[unverified figure]**.
- False comfort: "The highest-risk items are the ones that look settled."
  ([Build.inc](https://build.inc/insights/data-center-switchgear-procurement-ai)) [vendor]
- "A sent PO is not a confirmed PO." ([SourceDay](https://sourceday.com/blog/purchase-order-acknowledgement/)) [vendor]
- "A one-week slip caught early can still be recovered."
  ([iRecruit](https://www.irecruit.co/insights/how-data-center-construction-project-managers-manage-equipment-lead-times))
- "Just tracking the delivery date isn't enough." (same source)
- The record is split "across email, spreadsheets, GC portals, and local folders"
  ([BuildOps](https://buildops.com/resources/construction-submittals)) [vendor]
- Subs won't use the portal, so submittals stall. This comes from a Capterra review seen only
  in a search snippet; the page returned 403 **[unverified]**
  ([Capterra](https://www.capterra.com/p/140631/RedTeam/reviews/?page=2)). This supports
  Buzzers Blaster working through email.

## Risks
- **Our differentiation is shrinking.** Procura covers exactly-once, restarts, citations and
  a no-key demo, and has a UI. If Buzzers Blaster's video opens on "never sends twice", it looks like
  parity. Lead instead with #1 (stale approval withdrawn), #2 (chases the right party) and #3
  (every crash point).
- **No Reddit evidence.** Reddit blocked fetches, and the practitioner voice here is thin and
  partly vendor-sourced. Don't put "PMs on Reddit say" in the deck. A teammate could read
  r/ConstructionManagers by hand.
- **Seed and schema changes invalidate cassettes.** Sequence #1, #2 and #4 before the Groq
  recording, or plan a re-record (about 200K tokens a day on the free tier).
- **The freshness guard can loop.** Repeated "world changed, re-ask" needs a cap and an
  escalation, as the Phase 2 Task 9 retry cap does.
- **Approval batching must not weaken Tier 2.** Each email inside a batch card stays
  individually approvable and digest-bound.
- **Secondhand numbers.** The approval-fatigue statistics are secondhand, and the stamp-code
  meanings vary by platform (Autodesk and Oracle define "approved as noted" differently).
  Model the codes per project config, and cite the codes rather than claiming one standard.
- **Judges may be competitors' peers.** If Edition 1 winners judge Round 1 and built similar
  MCP suites, expect them to try to break the demo. Ship #7 and the injector (pass-3 #1).

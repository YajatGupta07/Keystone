# Research pass 3: new feature ideas, demo tactics, rule risks (2026-11-28)

A web research pass by a research subagent, run from Rishit's session. It read the
official Devpost pages (Rules, Overview, Resources, Updates) in a browser, because a plain
fetch returns 403. Its links have not been re-checked one by one. Verify any claim before
it goes into the deck.

## Key findings
- **Judges run your agent themselves.** Round 1 is judged by "the Kaya team, together with
  Edition 1's winning teams", who try "each agent on realistic examples for its challenge".
  The weights 40/30/20/10 are confirmed. ([/resources](https://kaya-ai-grand-challenge.devpost.com/resources))
- **The 1.3 input is "a stream of events over simulated days".** The brief names late
  replies, dates slipping, missing documents, tool failures and stop/restart. Its examples
  also include "an approver is on leave" and "a price changes after the quote". The brief
  also says "the same agent should take on jobs it was never built for".
  ([overview](https://kaya-ai-grand-challenge.devpost.com/))
- **The buzzers-blaster MCP server has no way for a judge to inject an arbitrary event.** It only
  has `sim_load_scenario`, `sim_advance` and kill/restart. Idea #1 fills this gap.
- **The design already covers most of the obvious ideas:** order-by, logistics, disagree,
  pass^k, Ask-F1, world import, Tier B held-out jobs, multilingual, voice briefing, OTel.
  The ideas below are new, or are upgrades to those.

## Ranked feature ideas
Criteria: **A** = Accuracy, **CV** = Customer value, **T** = Trust, **BQ** = Build quality.
Effort: S ≤ half a day, M ≈ 1–2 days, L > 2 days.

| # | Feature | What it does | Why judges care | Effort | Round | Sources |
|---|---|---|---|---|---|---|
| 1 | **Judge event injector** (`sim_inject` MCP tool + YAML event stream) | A judge injects an event mid-run: a vendor reply in their own words, a date slip, a tool outage, an approver away, a price change. Buzzers Blaster reacts live, with no new scenario authoring | A: matches the 1.3 input exactly. BQ: unscripted inputs. Free-text replies need a model key or cassette | S–M | R1 | [Devpost 1.3](https://kaya-ai-grand-challenge.devpost.com/) |
| 2 | **1.3 brief-coverage matrix** | One scenario and test per brief perturbation. Adds **approver on leave** (backup approver, approval expiry and re-route) and **price changed after quote** (quote-validity check, escalate). Table goes in the README | A: covers every case the judges will try | M | R1 | [Devpost 1.3](https://kaya-ai-grand-challenge.devpost.com/) |
| 3 | **Naive-checkpoint baseline ablation** | Runs the same crash on a "re-run the node" baseline, which sends a duplicate email, then on Buzzers Blaster (0 duplicates). LangGraph's docs say nodes after a checkpoint re-execute, "including any LLM calls, API requests" | T and BQ: proves exactly-once against a named alternative. A strong video opener | S–M | R1 | [LangGraph time travel](https://docs.langchain.com/oss/python/langgraph/use-time-travel), [durable frameworks compared](https://www.developersdigest.tech/blog/durable-ai-agent-frameworks-compared-2026) |
| 4 | **Date-semantics normalizer** | Tags each vendor date as ship / ex-works / delivered / ROS / FAT. Flags mismatches, such as "ships 3/10" compared against an on-site date | A: a common extraction trap | S | R1 | [Build.inc procurement sequence](https://build.inc/insights/data-center-electrical-procurement-sequence-workflow) |
| 5 | **Early-warning-days metric** | The scorecard measures days between the first signal and Buzzers Blaster's risk flag, and days of warning before the impact date | CV: mirrors Kaya's Turner claim of risks found "2–4 weeks earlier" | S | R1 | [Turner case study](https://www.usekaya.ai/case-study/turner-case-study) |
| 6 | **"Confirmed / At risk / Needs action" board + daily text digest** | Triage view and digest in Kaya's own words. A text-first version of the planned voice briefing | CV: judges recognise their product | S | R1 | [Turner](https://www.usekaya.ai/case-study/turner-case-study), [Last Mile](https://www.usekaya.ai/products/last-mile) |
| 7 | **FAT evidence chain → release-to-ship gate** | Per asset tag: every FAT step passed, witness sign-off, punch items closed or owner-accepted. Otherwise ship release is blocked and the PM is asked. Strengthens H1 | A and T: a concrete, checkable rule | S–M | R1 | [Archdesk commissioning](https://archdesk.com/blog/data-center-commissioning-levels), [SGS FAT/SAT](https://www.sgs.com/en-us/news/2026/09/why-fat-and-sat-matter-more-than-ever-for-critical-data-equipment) |
| 8 | **Superload permit / route-survey timers** | Middle-mile waits with real validity windows, e.g. a MnDOT survey within 14 days of permit start, valid up to 60 days. The H1 slip then also triggers "permit/survey expires → re-survey" | A and CV: a realistic cascade with sources (verify the WA rule) | S–M | R1 | [MnDOT](https://dot.state.mn.us/cvo/oversize/route-survey.html), [WAC 468-38-405](https://lawfilesext.leg.wa.gov/law/WAC/WAC%20468%20%20TITLE/WAC%20468%20-%2038%20%20CHAPTER/WAC%20468%20-%2038%20-405.htm) |
| 9 | **Cited lead-time priors table** | Monte Carlo and order-by draw from cited ranges (e.g. transformers about 128 weeks, switchgear about 44 weeks, via secondary reporting of WoodMac Q2 2025), labelled with source and date | T: honest ranges with citations. CV: mirrors Kaya Atlas | S | R1 | [Simple Thread](https://www.simplethread.com/the-equipment-doesnt-wait-for-the-approval/), [Atlas](https://www.usekaya.ai/products/atlas) |
| 10 | **Hidden-gap scenarios (HiL-Bench style)** | Upgrade to Ask-F1. Held-out jobs hide 3–5 blockers; `ask_human` gives information only when the question targets one. Reports question precision as well as recall | T: models drop from 75–89% to 4–24% when they must decide when to ask | S–M | R1 | [HiL-Bench](https://arxiv.org/html/2604.09408v2), [Scale blog](https://scale.com/blog/hil) |
| 11 | **Calibration plot (reliability diagram / ECE)** | Stated confidence against actual correctness across scorecard claims. Confidence anchored to evidence type | T: shows confidence is "sensible" | S–M | R1 | [Confidence Dichotomy](https://huggingface.co/papers/2601.07264), [SMARTCAL](https://arxiv.org/pdf/2412.12151) |
| 12 | **Post-hoc-abstention metric** | Counts irreversible actions taken before an abstain trigger was noticed (target 0). Adds a pre-commit evidence re-check on Tier-2 actions | T: AgentAbstain's best agent reaches 59.5% | S | R1 | [AgentAbstain](https://arxiv.org/pdf/2607.10059) |
| 13 | **Reliability surface R(k, ε, λ)** | Upgrade to pass^k and chaos: sweeps instruction perturbation and fault rate, then charts how performance degrades | A and BQ: one strong deck chart | M | R1 chart / R2 | [ReliabilityBench](https://arxiv.org/html/2601.06112v1) |
| 14 | **Contract notice-deadline clock** | On a slip, computes the notice deadline (A201-2017 §15.1.3.1: 21 days) and drafts a notice for approval, never sends it. Framed as a reminder (legal stays out of scope) | CV: a gap in competitors | M | R2 | [Document Crunch](https://news.trimble.com/2026-06-09-Document-Crunch-Launches-Constructions-First-Project-Level-AI-Risk-Intelligence-Platform), [Amundsen Davis](https://www.amundsendavislaw.com/alert-notice-requirements-under-the-revised-a201-2017-aia-document-series-revisions-to-the-core-contract-documents-part-2) |
| 15 | **Recovery options card (cheapest vs fastest)** | After a FAT fail, 2–3 recovery options with cost, float used and P80 date; the human picks. Synthetic vendors only | CV: copies Kaya's own demo card | M | R2 | [Kaya Supply Chain](https://www.usekaya.ai/products/supply-chain) |
| 16 | **Bulk re-plan on gate/zone closure** | One event ("Gate B closed Tue") re-plans every affected booking under one plan-level approval | CV: a top logistics pitfall | M | R2 | [Veyor pitfalls](https://www.veyordigital.com/insights/9-pitfalls-that-break-construction-logistics-scheduling) |
| 17 | **MCP Tasks extension + MRTR approvals** | `start_job` returns a task handle polled with `tasks/get`; approvals appear as `input_required` | BQ: "closer to how Amber works" (Python support immature) | M–L | R2 | [MCP changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog), [AAIF Tasks](https://aaif.io/blog/handle-long-running-mcp-tool-calls-with-the-mcp-tasks-extension) |
| 18 | **Trace propagation from Amber** | Reads `traceparent` from request `_meta` and tags every specialist call with it | T: covers "log every specialist call" | S | R2 | [MCP changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog) |

**Suggested order (8 days left):** #1, #2, #3, #4, #5, #7, #9, #10, then #6, #11, #12. Save
H5 voice, H6 weather and the H8 graph for Round 2.

## Quick wins for the video and deck
1. **Show the failure first, then a working fix within 90 seconds.** Open on the baseline (#3)
   sending a duplicate email after a crash, then Buzzers Blaster with 0 duplicates.
   ([JetBrains](https://blog.jetbrains.com/ai/2026/06/how-to-win-a-hackathon-notes-from-the-judging-table/))
2. **Show a judge injecting an event live** (#1, #2).
3. **Use Kaya's vocabulary and UI patterns:** OFCI, ROS, "confirmed / at risk / needs action",
   delivery cards. ([Supply Chain](https://www.usekaya.ai/products/supply-chain))
4. **One scorecard slide:** pass^k, Ask-F1 with precision, 0 duplicate actions, 0 unsupported
   claims, early-warning days, cost and latency per run.
5. **A "what works / what doesn't" slide.** Judges reward being direct about limits.

## Risks and rule clarifications
- **Originality window: resolved.** The Rules require "original work created during the
  hackathon period"; Round 1 started Nov 9, 2026 and Buzzers Blaster started Nov 26.
- **Team size: confirmed.** 2 to 4 members; solo entries are not accepted.
- **IP terms: not published.** The Updates page is empty. Email hackathon@usekaya.ai.
- **Missing repo or video means ineligible.** A fabricated vendor, product or model number is
  "heavily penalized".
- **Judges probably won't have a model key.** Ship a key-free path, plus clear
  bring-your-own-key steps.
- **Round 2 rules go only to the top 10.** Round 2 gives extra weight to improvement.
- **Don't quote Kaya's site metrics.** Many render as "0%". The Turner numbers are
  vendor-reported; cite them as such.
- **Check leadership names before the deck.** It's unclear whether the CTO is Mukesh Jain
  (in HANDOFF) or someone else, and the assistant was called "Jarvis" in earlier coverage.
- **Kaya is hiring for agents, knowledge graphs, voice and multimodal work.** This supports
  the H8 graph and H5 voice ideas.
- **Gaps:** no Edition 1 winners list found; the ENR article on Procore returned 403.

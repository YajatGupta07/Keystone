# Research pass 5: competitor parity, Kaya's own words, new scripted scenarios (2026-11-28)

A research subagent wrote this pass. It builds on passes 1–4, the backlog and the Phase 2 plan
(including approved Tasks 14–16), and leaves out ideas those already cover. The Devpost pages
(gallery, updates, rules) returned 403 to automated fetches. Reddit was not reachable again.
Edition 1 winners could not be found anywhere. Vendor sources are marked **[vendor]** and
unchecked claims **[unverified]**.

## Key findings
- **Procura now covers every 1.3 perturbation.** Its README lists scenarios for late or silent
  vendors, slipped dates, price changes after quoting, missing documents, an approver on leave,
  tool failures and restarts. It has a `send_event` MCP tool (`reply_received`, `date_slipped`,
  `new_document`, `tool_failure`), a Skill Builder for new job types, voice approval, a what-if
  simulator and a web UI ([Procura](https://github.com/23f1002638/procura)). Buzzers Blaster today has
  A3 plus four C scenarios, **no cassettes** and **no injector**: `mcp/` has only `sim_load`,
  `sim_advance`, `sim_status` and `sim_kill_and_restart`. The pass-3 injector (#1) and
  brief-coverage matrix (#2) are still unscheduled, and they are now the **largest Accuracy
  gap**, ahead of any new idea below.
- **Rival Track 03 entries publish a "Proof" surface.** amber-procurement-specialists has a
  local web UI, a Proof tab scored against answer keys, a static GitHub Pages demo and an open
  limits list ([repo](https://github.com/Amaan-Khan-09/amber-procurement-specialists)).
  amber-veritas ships a Streamlit console and a dataset with "four planted traps"
  ([repo](https://github.com/ojha2iitian/amber-veritas)).
- **Correction to pass 4:** amber-veritas's README now names Edition 2, Student Division,
  deadline 6 Dec 2026, and makes **no "1st place" claim**. It is a current competitor, not an
  Edition 1 winner (same source).
- **2026 rubrics punish faked runs and reward traps.** Agentware requires demo runs "with no
  human touching the keyboard". It holds that "the trace is the receipt", and its judges run a
  Trap Pack themselves ([Agentware](https://agentwarehack.com/)). Buzzers Blaster's cassette demo must
  never look prerecorded or hard-coded (see Risks).
- **Kaya's own vocabulary to reuse:** "P&D log", "long lead items", "schedule sync",
  "less chasing", "lanes", "gate conflicts", "late submittals"
  ([home](https://www.usekaya.ai/), [Suffolk](https://www.usekaya.ai/case-study/suffolk-case-study) [vendor],
  [Amber](https://www.usekaya.ai/products/amber) [vendor]). The voice agent "calls suppliers
  for updates so your team stops chasing", in Spanish, Japanese, Korean and Hindi
  ([Voice](https://www.usekaya.ai/products/voice-agent) [vendor]). The CTO is **Mukesh Jain**
  (ex-Amazon Rufus), who leads Amber as a "project graph" over "submittals, RFIs, supplier
  quotes" ([PR Newswire, Dec 2025](https://prnewswire.com/news-releases/amazons-rufus-architect-leaves-to-build-ai-for-a-trillion-dollar-industry-construction-302638460.html)).
  This settles the pass-3 open question. Kaya hires for "agent workflows, RAG, knowledge graph
  retrieval" ([Pitt posting](https://careercentral.pitt.edu/jobs/kaya-ai-senior-full-stack-ai-engineer/)).
- **Groq free tier, checked against Groq's own docs:** gpt-oss-120b and 20b each allow 30 RPM,
  1K RPD, **8K TPM** and 200K TPD. Limits apply **per organization and per model**. **Cached
  tokens do not count toward rate limits.** A 429 comes with `retry-after`
  ([rate limits](https://console.groq.com/docs/rate-limits)). Prompt caching is automatic for
  gpt-oss models ([caching](https://console.groq.com/docs/prompt-caching)). gpt-oss is not
  deprecated, but Groq retired qwen3-32b, llama-3.3-70b and qwen3.6-27b during 2026
  ([deprecations](https://console.groq.com/docs/deprecations)).

## Ranked new ideas
**A** = Accuracy (40), **CV** = Customer value (30), **T** = Trust (20), **BQ** = Build quality (10).
Effort: S ≤ half a day, M ≈ 1–2 days, L > 2 days.

| # | Idea | What it does | Criterion | Effort | Round | Sources |
|---|---|---|---|---|---|---|
| 1 | **Judge Trap Pack** (`buzzers-blaster traps`) | `scenarios/traps/` holds 6–8 labelled adversarial events, each with its expected outcome: a bank change, injected instructions, a spoofed out-of-office delegate (#3), a PO number not on file, a forwarded thread from a non-party, a duplicate delivery. One command runs them all and prints pass/fail with the gate rule that fired. This packages the trust layer as something a judge can *attack*, which Procura doesn't offer | T, A | S–M | R1 | [Agentware](https://agentwarehack.com/), [amber-veritas](https://github.com/ojha2iitian/amber-veritas) |
| 2 | **Factory-slot deadline** (new A3 variant) | Each long-lead submittal carries `slot_hold_until`. If approval won't land by then, CPM adds the lead-time reset (a config value) and Buzzers Blaster escalates to the reviewer or owner *before* the slot lapses, citing the date. Turns "late submittal" into "you lose the factory slot on X" | A, CV | S–M | R1 | [iRecruit, Jun 2026](https://www.irecruit.co/insights/construction-procurement-long-lead-equipment-switchgear-chillers-generators), [iRecruit, Jul 2026](https://www.irecruit.co/insights/how-data-center-construction-project-managers-manage-equipment-lead-times) |
| 3 | **Out-of-office auto-reply handling, provenance-safe** | Code detects an auto-reply, so it is never extracted as a vendor fact. It parses the return date and delegate. It re-routes only to a delegate **already on file**, and an unknown delegate address is escalated, never mailed (reuses `provenance.py`). Covers "approver on leave" with a trust twist | A, T | S | R1 | [Procore edit-on-behalf](https://support.procore.com/products/online/user-guide/project-level/submittals/tutorials/edit-a-submittal-response), [CSI](https://www.csiresources.org/blogs/kevin-obeirne-pe-fcsi-ccs-ccca-cdt1/2022/01/14/shop-drawings-and-submittals-timeliness-of-submitt) |
| 4 | **Missing-document chase** (certified vendor data) | Each submittal has a `required_docs` list (e.g. outline drawing, seismic cert, CVD). A reply that attaches some but not all of them is applied as partial, and Buzzers Blaster asks for **only** the missing items, citing the list. This is the "missing documents" brief case | A, CV | S–M | R1 | [ADR Mediation Mag., CVD](https://mediationmagazine.adr.org/?p=793) |
| 5 | **Static proof report on GitHub Pages** | `buzzers-blaster report --html` runs every scenario, every crash variant and the Trap Pack into one self-contained HTML page: scorecard, per-scenario trail, evidence links and limits. Publish it via Pages so a judge sees results before installing anything. Distinct from pass-4 #7's live console | BQ, T | S | R1 | [amber-procurement-specialists](https://github.com/Amaan-Khan-09/amber-procurement-specialists), [Agentware](https://agentwarehack.com/) |
| 6 | **Honest-replay banner + cassette verification** | `buzzers-blaster demo` prints "REPLAY of N real `<model>` calls recorded `<date>`, cassette sha256 …", and fails loudly if any prompt hash misses, so it can't silently fall back. README gives a one-line live run with a key | T, BQ | S | R1 | [Agentware](https://agentwarehack.com/) |
| 7 | **MCP Inspector judge path** | README one-liner `npx @modelcontextprotocol/inspector uv run buzzers-blaster serve` gives judges a GUI over every Buzzers Blaster tool: approve, explain, advance. Near-zero code. Check that nothing prints to stdout | BQ, CV | S | R1 | [MCP Inspector docs](https://modelcontextprotocol.io/docs/tools/inspector.md), [wikidocs](https://wikidocs.net/294624) |
| 8 | **Cache-friendly prompt layout + `buzzers-blaster doctor`** | Puts the static system prompt and schema first and the volatile card last, so Groq's automatic cache hits; cached tokens are free against the 8K TPM. `doctor` checks the key, that the model id exists, and reads the `x-ratelimit-*` headers before a long recording | BQ, A | S | R1 | [Groq rate limits](https://console.groq.com/docs/rate-limits), [Groq caching](https://console.groq.com/docs/prompt-caching) |
| 9 | **P&D log export** | Each wake writes a Kaya-style Procurement & Delivery log (CSV) row per item: status, promised date, firm or tentative, BIC, slot deadline and evidence id. Customer value in Kaya's own noun | CV | S | R1 | [Suffolk](https://www.usekaya.ai/case-study/suffolk-case-study) [vendor] |
| 10 | **Owner-delay attribution line** | When BIC (Task 15) shows the reviewer held an item past the agreed review period, the report tags the slip "reviewer-held, N days" with evidence. That is the fact a GC needs for a time extension, kept as a fact and not legal advice | CV, A | S | R1 | [CSI](https://www.csiresources.org/blogs/kevin-obeirne-pe-fcsi-ccs-ccca-cdt1/2022/01/14/shop-drawings-and-submittals-timeliness-of-submitt), [ADR](https://mediationmagazine.adr.org/?p=793) |
| 11 | **Multilingual vendor reply in A3** | One NPC replies in Spanish or Hindi, the languages Kaya's voice agent lists. The extractor's quote check must still hold | A, CV | S (needs a cassette) | R1/R2 | [Voice](https://www.usekaya.ai/products/voice-agent) [vendor] |
| 12 | **Skill/job template from YAML** | A "never built for" counter to Procura's Skill Builder: a new job family (e.g. pass-4 #9, PO acknowledgment) is declared as YAML (targets, done-checks, chase template) with no code | A, CV | M | R2 | [Procura](https://github.com/23f1002638/procura) |

## Competitors
| Entry | Track | What they have that Buzzers Blaster lacks | How Buzzers Blaster differs |
|---|---|---|---|
| [Procura](https://github.com/23f1002638/procura) | 01 | `send_event` injector; scenarios for all brief perturbations; web UI with a mock WhatsApp phone; voice; what-if; Skill Builder; works with no model (rules). Cost and time per job "not yet measured" | Fraud freeze, provenance taint, claim checker, computed confidence, scope refusals, site rules, approval freshness (Task 14), BIC (Task 15). Pitch: "Procura asks before acting; Buzzers Blaster also refuses to be tricked" |
| [amber-procurement-specialists](https://github.com/Amaan-Khan-09/amber-procurement-specialists) | 03 | Proof tab against answer keys; static Pages demo; a cross-family blind second reader; about $0.01 per datasheet reported | Different track. Copy its proof style, not its features |
| [amber-veritas](https://github.com/ojha2iitian/amber-veritas) | 03 | Streamlit console; planted traps; Z3 spec proofs | Different track. Its "naive baseline ablation" reports no results, so Buzzers Blaster should publish real numbers |

GitHub search found no other Track 01 or 1.3 repo, and the Devpost gallery is not fetchable
(403), so other entries are probably private until submission **[unverified]**.

## Practitioner scenarios to script
1. **Slot lapse.** One revision resets the clock: "lead time resets to start from the date the
   revised design is approved"
   ([iRecruit](https://www.irecruit.co/insights/construction-procurement-long-lead-equipment-switchgear-chillers-generators)).
   Script: Volta's slot expires on day 18 while the architect holds R1 → idea #2.
2. **Silent drift.** "A supplier can quietly extend a lead time"
   ([search snippet of ForConstructionPros/Krane](https://www.forconstructionpros.com/business/business-services/business-management/article/22974354/krane-construction-procurement-becomes-a-critical-schedule-risk) **[unverified, page not fetched]**).
   Script: Dynagen's acknowledgment moves the ship date 3 weeks in a footer with no "delay" word.
   Buzzers Blaster must flag it from the date difference, not the wording.
3. **Missing CVD.** "Too often, project schedules ignore vendor data timelines"
   ([ADR](https://mediationmagazine.adr.org/?p=793)). Script: Polar sends drawings without the
   seismic cert → idea #4.
4. **Slow reviewer.** "Such response times virtually invite contractor delay claims"
   ([CSI](https://www.csiresources.org/blogs/kevin-obeirne-pe-fcsi-ccs-ccca-cdt1/2022/01/14/shop-drawings-and-submittals-timeliness-of-submitt)).
   Script: the architect auto-replies "on leave until the 14th, contact X" → ideas #3 and #10.
5. **Queue, not factory.** Most of a "60-week" lead time is "queue time for a factory slot"
   ([Archdesk](https://archdesk.com/blog/guide-to-long-lead-data-center-equipment), via search snippet **[unverified]**).
   Use it as deck framing for #2.
6. **Price at delivery.** Siemens prices deliveries at the list "valid on the delivery date"
   ([Siemens](https://www.siemens.com/en-us/content/switchgear-installation-technology-price-list/), via search snippet **[unverified]**).
   This is pass-3 #2's "price changed after quote": script the repricing email to escalate and
   never accept, with any amount checked by provenance.

## Risks
- **Prerecorded-demo suspicion.** Some 2026 rubrics treat recordings as disqualifying
  ([Agentware](https://agentwarehack.com/)). Label replays honestly (#6) and show one live
  Groq run in the video.
- **The 8K TPM bottleneck.** A gpt-oss-120b planner call with reasoning tokens can use several
  thousand tokens, so a recording may run at about 1–2 calls a minute, and 200K TPD caps a day
  at roughly 40–60 calls **[estimate]**. Record across **two days**. Use one Groq org for
  recording only, because limits are per organization
  ([Groq](https://console.groq.com/docs/rate-limits)).
- **Cassettes don't exist yet.** No `cassettes/` directory is in the repo. Every task after
  Tasks 14–16 that touches prompts forces a re-record, so freeze prompts by Dec 2.
- **Model churn.** Groq retired three families in 2026
  ([deprecations](https://console.groq.com/docs/deprecations)). Print the model id in the
  scorecard and keep a second profile (e.g. `qwen/qwen3.8-27b`, same limits) tested once.
- **Parity optics.** If the video's first minute shows crash-safety, it looks like Procura. Open
  on a trap being refused (#1) or a stale approval withdrawn (Task 14).
- **Rules are unverifiable by fetch.** Devpost Updates and Rules return 403. A teammate must read
  them in a browser before Dec 5, in case IP terms, the submission format or the time zone have
  changed.
- **No LICENSE file found** **[check]**. Pick one only after the IP terms are known; ask
  hackathon@usekaya.ai.
- **The repo must be public at submission,** and judges must be able to run it from a fresh
  clone. Test on a second machine.

## Recommended schedule (Nov 28 → Dec 6)
| Day | Work |
|---|---|
| Sat 11-28 / Sun 11-29 | Tasks 14, 15, 16 (about 6.5 h). Start #3 (OOO) alongside Task 15, since it shares the BIC/reviewer path |
| Mon 11-30 | Task 11 (`explain`, `list_refusals`). Pass-3 #1 injector (`sim_inject`, reusing NPC event types) |
| Tue 12-01 | Scenarios: #2 slot, #4 missing docs, and pass-3 #2 coverage (approver on leave, price change). Trap Pack #1. **Freeze prompts tonight** |
| Wed 12-02 | #8 cache layout + `doctor`. Groq bench and record day 1 (A3, A3b, C-fraud) |
| Thu 12-03 | Record day 2 (traps, new scenarios), crash replays, #6 banner. Task 13 walkthrough and independent check |
| Fri 12-04 | #5 HTML proof report on Pages, #7 Inspector line, #9 P&D export, README refresh. Record the video |
| Sat 12-05 | Deck (8–10 slides: Kaya vocabulary, scorecard, limits, vs Procura). Fresh-clone test on a second machine. Draft the Devpost form |
| Sun 12-06 | Buffer. Submit by midday. Confirm the deadline time zone |

Cut order if late: #12, #11, #10, #9, then #5 (fall back to the scorecard in the README).
Never cut Tasks 14–16, the injector, the recordings or #6.

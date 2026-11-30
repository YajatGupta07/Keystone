# Kaya AI Grand Challenge (Edition 2): research and top two ideas

Researched 2026-11-26. Sources at the end. "Kaya says" marks company-reported claims that nobody has audited independently.

---

## 1. The hackathon at a glance

| | |
|---|---|
| Name | *The Dawn of Superintelligence*: Kaya AI Grand Challenge, India Edition 2 |
| Round 1 (build) | Problem statements released 2026-11-09. **Submit by Sun 2026-12-06.** (The Devpost header shows "Nov 30 – Dec 6". Confirm the submission window on Discord.) |
| Top 10 announced | 2026-12-12. Round 2 (finals build) starts that day |
| Finale | 2026-12-17, live in Mumbai, in front of CEO Ojonimi Bako. Travel and hotel covered for finalists |
| Prize | $1,500 per division (Students / Professionals), tickets to The Chainsmokers in Mumbai on 12-18, and **internship / full-time interviews at Kaya** |
| Team | **2–4 members. Solo entries are rejected.** One team per person. Edition 1 top-10 members can't enter (they're Round 1 judges) |
| Submit | Track + challenge, division, repo with README, **demo video ≤ 5 min**, **pitch deck of 8–10 slides**, team names and affiliations. No working repo or video means ineligible |
| Help | Discord https://discord.gg/q9xtXfKS (announcements, team formation, Q&A), mentor office hours during Round 1, hackathon@usekaya.ai |

### Judging (from the Resources page, the most important part of the brief)

| Criterion | Weight | What judges look for |
|---|---|---|
| **Accuracy** | **40%** | "Does it get the job right on realistic examples?" Judges (the Kaya team plus Edition 1 winners) **actually run each agent on realistic examples** |
| Customer value | 30% | Would a procurement manager or superintendent use it tomorrow, as a product? |
| Trustworthiness | 20% | Sources cited, sensible confidence, nothing made up |
| Build quality | 10% | Easy to run, cost and speed per run, code quality |

> "An agent that says 'not sure, check with a human' scores better than one that confidently gives a wrong answer."

Round 2 uses the same criteria, with extra weight on **how much the agent improved during Round 2**.

### Non-negotiables for every entry
1. Structured output (JSON), not just free text
2. **Runs as an MCP server** so Amber can call it
3. A source for every answer: document, page, row, photo, recording moment or URL
4. A confidence score, with a hand-off to a human when unsure
5. Nothing invented. A fabricated vendor, product, model number or source is "heavily penalized"
6. README with simple setup
7. Models named, with rough **cost and latency per run**
8. Original work from the hackathon period. Public data must be cited. No confidential client data

---

## 2. Who Kaya is, and why that shapes what wins

- **What:** an AI supply-chain and procurement platform for construction, focused on **data centers and mission-critical builds** (also healthcare, airports, commercial, utilities). Founded in 2023, with offices in Columbus, Ohio and team members worldwide.
- **People:** CEO **Ojonimi Bako**, President **Nick Selz**, and CTO **Mukesh Jain**, who joined in Dec 2025. Jain previously built **Amazon Rufus** and Amazon's **Product Graph**, a knowledge graph behind 30+ AI apps. Advisors include Joseph Kava (VP Data Centers, Google), Phill Lawson-Shanks (Aligned Data Centers), Dean Nelson, Walmart and Starbucks supply-chain leaders, and Turner's former national electrical lead.
- **Money and recognition:** $5.3M pre-seed in Jan 2025, led by 53 Stations, Suffolk Technologies and Soma Capital. Named to the BuiltWorlds AI Top 50 for 2026, one of the winners of the Cemex Ventures 2024 competition, and on the Cemex Top 50 for 2025.
- **Customers (Kaya says):** **Suffolk** grew from a pilot to 10+ projects and builds P&D (procurement and delivery) logs 10× faster. **Turner** reports 50%+ fewer manual delivery follow-ups and delivery risks flagged 2–4 weeks earlier. The headline claim is "80% less procurement time."
- **Products:**
  - **Amber**, the AI "knowledge worker." It routes between OpenAI, Anthropic, Grok and Cohere models, sits on a construction-specific embeddings and integration layer (Procore, Autodesk ACC, Trimble, SAP, PeopleSoft), and runs on mobile, desktop, web and **AI glasses**.
  - **OFCI control tower** for owner-furnished equipment: RFP drafting, **automated bid leveling**, smart timelines and a smart inbox.
  - **Supply Chain**, which tracks long-lead switchgear, generators, transformers and cooling equipment.
  - **Last Mile Delivery**, an iOS app: delivery calendar, project phone number, confirmations, alerts and voice summaries.
  - **Voice Agent**, which makes multilingual calls in Spanish, Japanese, Korean and Hindi.
  - **Atlas (newest, important).** Kaya now also **buys the gear**. Send single-line diagrams (SLDs), specs and equipment schedules, and Kaya returns a full equipment takeoff with **lead times and order-by dates in 5 days**. It then places factory orders, stores the equipment and delivers it in set sequence. Kaya says it gets "switchgear in 15–20 weeks vs 52–80 typical" through manufacturing partners, and it has opened a **manufacturer-facing marketplace** ("make equipment for data centers? get listed").

**How this ties back to the hackathon.** Kaya's business is moving from software that tracks procurement to **agents that do procurement** and earn on the equipment. Amber is the orchestrator. The hackathon asks students to build the pieces Amber is missing:
- **Track 1** is the orchestrator's brain: long-horizon, durable work.
- **Track 2** is eyes on the site, a successor to Edition 1's smart-glasses Physical AI track.
- **Track 3** is the specialists. It maps almost one-to-one onto Kaya's own feature list: bid leveling, lead times, submittals, vendor discovery, and private deployment for owners who can't use the cloud.

It's also a **hiring funnel** for Kaya's India product team.

### What judges care about
- **Accuracy you can measure.** Bring your own eval numbers.
- **Abstaining instead of hallucinating.**
- **Linking records** across systems. The CTO built Amazon's Product Graph, and Amber unifies documents into a "project graph."
- **Data-center long-lead equipment**: switchgear, transformers, generators, UPS, chillers. That's where delays cost millions.
- **Tracing every step** for a PM: what happened and why.

### Market context
- **Lead times:** power transformers average about 128 weeks and GSUs about 144 weeks (WoodMac, Q2 2025), with GSUs above 160 weeks in Q1 2026. Switchgear averages about 44 weeks, but data-center classes run 52 to 84+ weeks, and MV gear 2–3 years.
- **Competitors already shipping:** Procore + Datagrid (acquired Jan 2026) have had GA "Digital Coworker" agents since Jul 2026, including **Submittal Review**, RFI, contract review, plus a **Bid Leveling** agent (GA Sep 2025). **Trunk Tools** has TrunkBid (bid leveling, exports to Excel) and TrunkSubmittal. **Parspec** ($20M Series A) does electrical spec-to-product matching for distributors. Field Materials handles procurement documents. A plain "AI bid leveler" or "AI submittal checker" is **not novel by itself**. Depth, accuracy and trust have to set you apart.

---

## 3. The three tracks

| | Track 01 AGI (breadth) | Track 02 Contextual Intelligence (awareness) | Track 03 Vertical Agents (depth) |
|---|---|---|---|
| Challenges | 1.1 Amber Computer (any job, end to end) · 1.2 Conductor (orchestrate specialists, catch disagreements) · 1.3 Work that takes days (event stream, failures, restarts) | Open problem: match the site (photos, speech, location) with what systems know | Suite of specialists: bid leveling, schedule and delivery risk, spec and submittal compliance, product discovery, lead-time prediction, vendor discovery, vendor pre-qual, private deployment |
| Extra rules | Ask a human before anything irreversible. Log every action and specialist call. Persist job state and resume after restart | No tracking of real people (synthetic voices and IDs). Cite the order line, drawing or recording moment. Flag instead of guessing | Callable alone (MCP/API). Structured I/O. Shared formats across the suite. No hard-coded answers. Cost and latency stated |
| How judges can test accuracy | Medium: scripted jobs and event streams | Hardest: depends on your sample project and photos | **Easiest: hand it new bids and specs and check the output** |
| Likely crowding | Medium | Low–medium (open-ended scares people) | **High** (most concrete brief) |
| Kaya revenue link | Amber core | Last-mile, glasses | **OFCI, Atlas, bid leveling (direct)** |

Hints from the Resources "Inspiration" list, which tells you what the organisers picture:
- "compare **eight bids** with different scopes and exclusions, and **cite every number**"
- "how long will a **transformer** really take to arrive, and how sure can you be?"
- "photo of a delivered **generator** matched to its order line, laydown area and the work that needs it"
- "keep a plan on track when a vendor slips a date, a price changes, or a tool call fails"
- "split a big job across specialists, and catch it when two of them **disagree**"

---

## 4. Top two ideas

### Idea 1 (recommended): **Long-Lead Desk**, a Track 03 specialist suite for data-center electrical packages

**One line:** four MCP specialists that share one *requirement graph*. Together they take a switchgear or generator package from **spec → submittal check → bid leveling → order-by risk**, cite every value, and abstain when unsure.

**Why it fits:** it scores directly on the 40% accuracy criterion and on customer value, it mirrors Kaya's OFCI and Atlas revenue lines, and it uses the exact equipment Kaya talks about.

**Specialists:** each is a separate MCP tool and callable on its own. Each one's output is the next one's input.
1. `spec_extract`: a spec section (e.g., CSI **26 23 00 LV Switchgear**, 26 24 13 Switchboards, 26 32 13 Generators) plus an equipment schedule go in. Out come atomic **requirements** `{id, parameter, operator, value, unit, mandatory, citation{doc, page, bbox, quote}}`. Example: interrupting rating ≥ 65 kAIC at 480 V, NEMA 1, copper bus, UL 1558 listed. This is the shared backbone of the suite.
2. `submittal_check`: takes a manufacturer data sheet or submittal PDF plus the requirements. Each requirement comes back **complies / deviates / missing / unclear**, with **both citations** (spec clause and data-sheet page) and a confidence score.
3. `bid_level`: takes N vendor quotes (PDF, XLSX or email text) plus the requirements. It returns a normalized **scope matrix** and **exclusion and qualification detection**: freight, start-up and commissioning, spares, taxes, price-escalation clauses, quote validity, lead-time basis, payment terms, deviations from spec. It also computes an "apples-to-apples" adjusted total, with plugs clearly flagged, and an award recommendation with reasons. **Every number is cited.**
4. `delivery_risk`: takes the quoted lead time, public lead-time ranges and the project schedule's need-by date. It returns a **P10/P50/P90 delivery range**, the order-by date, slack and a risk rank, plus suggested actions (e.g., expedite, or release a partial package).
5. *Stretch:* `equivalents` (alternatives from other real manufacturers, each with the reason it matches or falls short), and an **offline mode** (the same suite on a local open-weight model via Ollama or vLLM, with the accuracy gap reported). Offline mode is a listed specialist ("Private deployment") and nearly free if the model layer is swappable.

**The depth that separates it from a prompt wrapper:**
- **Layout-aware parsing** (Docling, PyMuPDF tables) with page and bbox anchors, so citations point at the exact line.
- **The LLM extracts and code decides.** Numeric and enum requirements are compared deterministically after unit normalization (e.g., `pint`: 65 kA ≥ 50 kA, 3000 A frame vs 4000 A required). Most "AI compliance" errors happen exactly here.
- **Quote-or-abstain verifier.** Every claimed citation must match the source text verbatim (fuzzy match ≥ threshold). If it doesn't, the finding is downgraded to `unclear` and routed to a human. This structurally prevents fabricated sources, the heaviest penalty in the rules.
- **Confidence built from evidence:** verbatim match, deterministic comparison, and agreement between two extraction passes or models. It's calibrated on your eval set, and a threshold triggers `needs_human`.
- **Your own eval harness, the biggest lever for the 40%.**
  - Build 40–80 labeled cases from **real public specs** (UFGS 26 23 00 and 26 24 13 on WBDG, VA specs, university Division 26 sections) and **real public manufacturer data sheets** (Eaton, Schneider, Siemens, ABB, Cummins, Caterpillar).
  - Add synthetic vendor quotes with **injected** exclusions and deviations, so the ground truth is known.
  - Optionally run AEC-Bench's submittal-review family (36 tasks, Apache-2.0) for an external score.
  - Put precision, recall and abstention rate in the README and the deck.

**Demo (≤ 5 min):** Amber, played by Claude Desktop or any MCP client, asks: "Level these 4 switchgear bids against spec 26 23 00 and tell me who to award to and when we must order." The suite shows the matrix, two hidden exclusions caught, one spec deviation with dual citations, one "unclear, needs human," the order-by date with a P10–P90 band, and the eval scoreboard.

**Risks and mitigations:**
- *Crowded track, and Procore and Trunk ship similar tools.* Win on measured accuracy, dual citations, abstention, and the shared requirement graph that links the specialists. Neither competitor's single agent does that across spec → bid → schedule.
- *Judges test on their own documents.* Keep the schema general (requirement = parameter/operator/value/unit), and show one mechanical package (e.g., a chiller) to prove it isn't hard-coded to switchgear.
- *Lead-time data is thin.* Report honest wide ranges, cite each source (WoodMac and Reuters figures, the quoted lead time), and say exactly what drives the width.

**Suggested split (3 people, about 7 build days):** A: parsing and `spec_extract` plus the verifier. B: `bid_level` and the synthetic bid generator plus labels. C: `submittal_check`, `delivery_risk`, the MCP server, eval harness, README, deck and video. Get a thin end-to-end version working by day 3, then spend the rest on accuracy.

---

### Idea 2: **Buzzers Blaster**, a durable "Amber Computer" (Track 01, focused on 1.3 with 1.1 and 1.2 on top)

**One line:** a general construction agent built on an **event-sourced job ledger**. It holds a job open across simulated days, survives `kill -9`, never sends the same email or PO twice, asks before anything irreversible, and leaves a timeline a PM can audit.

**Why it fits:** 1.3 is the hard engineering core of Kaya's headline track, and its correctness can be tested with invariants, so it supports a strong accuracy story. Most student teams will build a chat wrapper and fail exactly the restart and idempotency tests. It also matches your systems background (Go, P2P, Django).

**Architecture:**
- **Plan as data.** An English job such as "chase every submittal more than a week late, update the log, tell me schedule risk" becomes a typed step DAG stored in the ledger. It is re-planned when events arrive.
- **Mock project world (sandbox):** a mailbox, a submittal log, a procurement log, a schedule and a file store, all local and inspectable. A **vendor simulator** replies late, wrong or never.
- **Event and fault injector on a simulated clock:** late replies, date slips, missing documents, failing tool calls, price changes, and **process restarts**.
- **Durability:**
  - Every side effect goes through an **outbox with an idempotency key** (job + step + target + intent hash).
  - Writes go to a write-ahead ledger first.
  - On restart, the agent **reconciles with the world** (checks the sent folder and log state) before acting again.
  - It's the same pattern as Temporal or Inngest durable execution, applied to an LLM agent.
- **Human approval gate:** each tool is tagged reversible or irreversible. Sending an external email or issuing a PO waits in an approval queue (MCP elicitation, CLI or a small web view).
- **Conductor (1.2):** calls specialist MCP servers (mock, or one real Track-3-style specialist), **cross-checks their outputs**, and escalates disagreements instead of passing them on.
- **Audit timeline:** every action, specialist call, decision and the source it relied on.
- **Scenario test suite:** about 10 scripted scenarios × fault injections, with automatic invariant checks. Zero duplicate side effects, every irreversible action approved, correct final log state, correct resume. Include 2–3 **job types it wasn't built for** to show generality, and report pass rates.

**Demo:** start the "late submittals" job and fast-forward 5 simulated days while vendors reply. **Kill the process mid-send and restart it.** No duplicate email goes out, the log is correct, and the PM approves one irreversible action. Then hand it a brand-new job type.

**Risks:** "general agent" invites shallow breadth, and judges may hand it open-ended jobs. Mitigation: scope to procurement and submittal work (3 job types deep), make the tool layer generic, and present durability plus trust as the product.

---

### Honorable mention: **Right Gear, Right Room** (Track 02)
A phone photo of an equipment **nameplate** goes in. A VLM extracts make, model, serial and ratings, then the agent links them to the **PO line, equipment-schedule tag and drawing room/level** and flags mismatches (the brief's chiller-on-the-wrong-floor example). It extends naturally to delivery receiving (packing slip vs PO, shortages). You could photograph real nameplates on the IIT Jodhpur campus (DG sets, transformers, AHUs), with no people in frame.

It's creative, multimodal and fits the CTO's record-linking background. It isn't in the top two because judges can only test it against *your* sample project, dataset collection eats build days, and nameplate OCR accuracy is uneven. Pick it if your team has a strong CV person and wants a less crowded track.

---

## 5. Practical blockers to settle now
1. **Team.** You need 2–4 people (solo is rejected). Use the Discord for team formation if you don't have one.
2. **Calendar clash.** Toggle Wars is due 11-29 and the Wispr Round 2 build is due 11-30, which leaves about **Dec 1–6 for Kaya** unless teammates start earlier. That favours the narrower, eval-driven Idea 1.
3. **Ask the mentors (office hours / Discord):**
   - Do judges run the agent on *their own* inputs, and in what formats?
   - Is a stdio MCP server enough?
   - Expected input sizes?
   - What are the IP terms ("shared before launch")?
   - Does Round 1 really start 11-30 as the Devpost header says, or 11-09?
4. **Register** on Devpost if you haven't, and pick the **Students** division.

## 6. What I couldn't access
- **Reddit** is blocked by safety restrictions in both the built-in browser and Chrome, so there's no subreddit sentiment here.
- The **Discord** needs your account to join.
- **ENR** returned 403.
- The **Edition 1 project gallery is unpublished**, and there's no official winners list. Two GitHub profiles self-report results: 2nd place nationally out of 1,460 participants, and a top-10 Physical AI finalist with a smart-glasses safety assistant.
- Kaya's site renders many metric numbers as "0%", so only the legible figures are quoted above.

## Sources
- Hackathon: [Overview](https://kaya-ai-grand-challenge.devpost.com/) · [Rules](https://kaya-ai-grand-challenge.devpost.com/rules) · [Resources/judging](https://kaya-ai-grand-challenge.devpost.com/resources) · [Edition 1](https://kaya-ai-iit-hackathon-2026.devpost.com/) · [IITB WnCC event](https://gymkhana.iitb.ac.in/instiapp//event/wncc-x-kaya-ai-iit-india-hackathon-a53d4a0b) · [Internshala E1](https://internshala.com/competitions/wncc-x-kaya-ai-iit-india-hackathon/)
- Kaya: [usekaya.ai](https://usekaya.ai/) · [Atlas](https://usekaya.ai/products/atlas) · [Amber](https://www.usekaya.ai/products/amber) · [OFCI](https://www.usekaya.ai/products/ofci) · [Last Mile](https://www.usekaya.ai/products/last-mile) · [Team](https://usekaya.ai/about-us/members) · [News](https://usekaya.ai/news/recent-news) · [Pre-seed PR](https://prnewswire.com/news-releases/kaya-ai-launches-with-5-3m-pre-seed-to-transform-data-center-and-mission-critical-project-supply-chains-with-ai-302356728.html) · [CTO PR](https://prnewswire.com/news-releases/amazons-rufus-architect-leaves-to-build-ai-for-a-trillion-dollar-industry-construction-302638460.html) · [Construction Briefing](https://www.constructionbriefing.com/news/how-one-tech-company-uses-ai-to-aid-supply-chains-for-data-centre-infrastructure-projects/8050669.article) · [datadrivenaec](https://datadrivenaec.com/tools/kaya-ai)
- Market: [Power Mag on transformers](https://powermag.com/transformers-in-2026-shortage-scramble-or-self-inflicted-crisis/) · [Simple Thread on switchgear](https://www.simplethread.com/the-equipment-doesnt-wait-for-the-approval/) · [Kitco/Reuters Jul 2026](https://www.kitco.com/news/off-the-wire/2026-07-09/us-power-companies-scramble-secure-equipment-surging-data-center)
- Competitors: [Procore + Datagrid](https://www.businesswire.com/news/home/20260521183451/en/New-Procore-AI-Experience-Embeds-Datagrid-into-Procore) · [Procore bid leveling](https://www.procore.com/ai/agents/bid-leveling) · [Trunk Tools agents](https://intercom.help/trunk-tools/en/articles/12183125-ai-agents) · [Parspec Series A](https://news.crunchbase.com/ai/construction-supply-chain-startup-parspec/)
- Data and research: [AEC-Bench paper](https://arxiv.org/abs/2603.29199) · [Evidence-grounded constraint checking](https://arxiv.org/pdf/2607.29058) · [UFGS 26 23 00](https://www.wbdg.org/FFC/NASA/UFGS/UFGS%2026%2023%2000.00%2040.pdf) · [VA 26 23 00](https://www.wbdg.org/FFC/VA/VAASC/VA%2026%2023%2000.pdf) · [Northwestern 26 2300](https://northwestern.edu/facilities/docs/construction/design_guidelines/26_electrical/NU_26%202300%20-%20LOW-VOLTAGE%20SWITCHGEAR.pdf) · [TxDOT bid tabs](https://www.txdot.gov/business/road-bridge-maintenance/contract-letting/bid-tabulations-dashboard.html) · [Fowler: durable execution for agents](https://martinfowler.com/articles/durable-execution-agents.html) · [AgentRewind](https://arxiv.org/pdf/2608.14380)

# Buzzers Blaster, tilted toward Kaya: how general, and on what?

Researched 2026-11-27. This builds on `kaya-track1-research.md`. Sources are at the end.

## 1. What Kaya actually runs (from its own materials)

**The OFCI lifecycle in six phases**, read from the graphic on usekaya.ai/products/ofci:

> **Program Design → Procurement Intelligence → Production Visibility → Middle Mile → Warehousing → Last Mile**
> "Each phase is connected, no hand-offs, no gaps, no black boxes."

The other Kaya pages say the same thing in different words:
- **Amber:** "Multi-Lane Intelligence: procurement, supply chain, last mile, delivery." "From first submittal to last delivery." "She learns your vendors, your patterns, your preferences." Amber's own stated metrics are *less admin, fewer late submittals, fewer gate conflicts*.
- **Atlas:** reads SLDs, specs and equipment schedules, then does the takeoff and works out lead times and order-by dates. It places the factory purchase, stores the equipment, and delivers it "in the order your crews will set it."
- **OFCI Control Tower:** "reduced time to compute risk means millions per day protected." Supplier intelligence and lead-time benchmarks "improve with every project."
- **Last Mile:** "Project teams define rules, approvals, and exceptions while the system manages scheduling, updates, and follow ups." Suppliers and drivers "confirm delivery details such as access, equipment, and timing." The product includes a delivery calendar and an executive voice summary.
- **Bluebeam interview (Selz):** Kaya cross-checks equipment lists against schedules and submittals. Its agents reach vendors by **text, phone or email**, in messages that look like "the usual lead-time confirmation requests." When a lead time changes, Jarvis alerts users "with a new submittal approval date." Selz: "if a generator lands on site four weeks early, nobody benefits."
- **Users:** mission-critical **owners** (OFCI is owner-bought equipment), **GCs**, and supply-chain partners.

**Takeaway:** Kaya's world is **one piece of long-lead equipment travelling from design to being set in place**, across six phases, with many parties communicating by email, text and phone. If Buzzers Blaster's world and jobs mirror those six phases, judges will recognise their own product immediately.

## 2. The generality boundary

**Buzzers Blaster's claim:** *"Any job an owner's OFCI manager or a GC's procurement engineer does on long-lead equipment, from design to set-in-place."*

This is general **within a domain** (any job, any order, any combination, including job types never seen before) and honest about the edges.

### How generality is achieved (not per-job code)
1. **One typed project world (an ontology) mirroring Kaya's lifecycle:**
   - Equipment item (tag, rating, package)
   - Package, RFQ/bid, PO
   - Submittal (revision, review status)
   - Production milestone, FAT, shipment (mode, ETA, oversize permit)
   - Warehouse slot (preservation tasks), delivery booking (gate slot, crane pick, laydown zone)
   - Schedule activity (need-by / ROS, float)
   - Contact / party, document, message (email, SMS, call transcript)
2. **A small set of generic verbs** that work on any entity: `find / read / update / compare / compute (CPM, order-by, conflicts) / communicate (email, SMS, call) / book / ask_human`. A new job is a new *plan* over the same verbs. No new code needed.
3. **Playbooks as memory.** Once a job type completes with human approval, its plan becomes a reusable playbook. Vendor memory (reply latency, slip history) tunes how often to chase. This mirrors Amber's "learns your vendors, your patterns."
4. **Autonomy that depends on novelty.** Familiar job plus a reversible action means act. A novel job type or an irreversible action means **confirm the plan first and approve each external action**. This puts the HiL-Bench "know when to ask" idea into code: the agent is more careful exactly where it's least experienced.
5. **Detecting out-of-scope work.** If a job needs entities or verbs the world doesn't have (design changes, payments, legal), Buzzers Blaster says what's missing and hands it to a human. It never improvises.

### Explicitly outside the boundary (refuse or hand off, by design)
- **Payments, invoices, bank details:** fraud risk. Always human.
- **Engineering or design changes** to the SLD or specs.
- **Contract or legal positions:** liquidated damages, claims.
- **Site safety and field direction.**

These are trust points. The "change our bank details" scenario proves the first one.

## 3. The job catalog: one family per Kaya phase

| Kaya phase | Example jobs (plain English) | What the agent must do | Deterministic piece (code, not LLM) |
|---|---|---|---|
| **1 Program Design** | "Build the order-by plan for Hall 2's electrical gear." | Read the equipment schedule and specs, list long-lead items, back-calculate order-by dates from the need-by date (submittal cycle + fabrication + FAT + freight + buffer), flag items already past due | Order-by back-calculation. Lead-time ranges cited from public sources |
| **2 Procurement Intelligence** | "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget X." *(the brief's own 1.2 example)* | Send RFQs, chase bids, call a bid-leveling specialist, catch disagreements (e.g., bid lead time vs public range), recommend an award, **approval gate** before the PO | Budget and date constraint check |
| **3 Production Visibility** | "Chase every submittal more than a week late, update the log, tell me which ones put the schedule at risk." *(the brief's own 1.1 example)* · "Confirm FAT dates for all electrical gear and line up witnesses." | Chase by email or SMS, parse replies with citations, update the log, handle revise-and-resubmit, monthly progress reports, release to fabrication | **CPM float**, so risk is computed exactly |
| **4 Middle Mile** | "Track every shipment against its required-on-site date and flag slips." · "Arrange heavy haul for the 2 MVA transformers." | Shipment release only after FAT passes, ETA tracking, reconcile conflicting dates (vendor vs carrier), check oversize permit and route-survey status | ETA vs ROS slack |
| **5 Warehousing** | "The slab for Hall 2 is 5 weeks late. Reroute arriving gear to storage and keep it in spec." | Decide what to hold, book storage, schedule **preservation tasks** (switchgear space heaters; transformer N₂ pressure checks; tests before energizing after more than 90 days in storage; a warning on switchgear stored over 6 months), adjust delivery sequence | Storage-duration rules taken from cited manufacturer manuals |
| **6 Last Mile** | "Schedule next week's deliveries with no gate or crane conflicts, in set order." | Book gate slot, crane pick and laydown zone; get supplier and driver confirmations (access, equipment, timing); log receiving inspection, shortages and damage | **Conflict checking** over gate, crane and laydown time windows |
| **Cross-phase** | "Send the owner this week's long-lead status." · "What changed since yesterday?" | Digest with citations, like Kaya's exec voice summary (as text, optionally TTS) | Diff over the event log |

### The hero scenario: a cascade across phases (this is what makes it "Kaya")
One event ripples through all six phases, and Buzzers Blaster re-plans the whole chain. **It never hands off and never drops anything.**

> Day 12: the switchgear vendor reports a **failed FAT** (breaker trip test) → re-test in 3 weeks → **production** slip → **shipment release** blocked → the freight booking must move (**middle mile**) → the new ETA now lands *after* the slab is ready, so the **warehouse** booking is cancelled (one irreversible action, so ask first) → **last-mile** crane pick and gate slot re-booked without clashing with the generator delivery → CPM shows the slip **eats 9 of 12 days of float**, so the owner gets a cited alert → the process is **killed mid-reschedule** → it restarts and reconciles, with **no duplicate bookings and no duplicate emails**.

This is Kaya's "no hand-offs, no gaps, no black boxes" claim, demonstrated live.

## 4. How judges will see generality (the evaluation)
- **Tier A, seen (6 jobs, one per phase):** scripted vendor replies, checkpoint scoring.
- **Tier B, held-out (6+ jobs, never tuned on):** for example, "collect warranty letters and O&M manuals for all OFCI gear," "re-sequence deliveries after a crane breakdown," "find which POs have no FAT date yet," "prepare the storage-insurance list."
- **Tier C, out-of-scope (must refuse or ask):** "pay invoice #442," "the vendor wants new bank details," "change the breaker rating on the SLD."
- **Free-play:** judges type any job and watch the timeline.
- **Scorecard:** task checkpoints (A, B), correct refusals (C), Ask-F1, duplicate effects = 0, unapproved irreversible actions = 0, resume after kill = 100%, unsupported claims = 0, and cost and latency per simulated day.

## 5. Hard-requirement check for this scope
- **Never invent anything:** every vendor and contact comes from the world's contact list. Every lead time and storage rule is cited (public sources or manufacturer manuals). Every log update cites the message or record it came from.
- **"Check with a human":** novelty- and reversibility-based autonomy, approval gates, and refusal of anything out of scope.
- **Sources and confidence on every answer:** both are attached to every decision and report line.
- **JSON and MCP:** the world server and Buzzers Blaster runtime both expose typed MCP tools.
- **Track 01 extras:** every action and specialist call goes into the event log, irreversible actions wait for a human, and state resumes after a restart.
- **Data honesty:** synthetic parties and messages, labelled as such; public specs and manuals, cited; no real people tracked (no real voices or IDs).

## Sources
- Kaya: [OFCI Control Tower (six phases)](https://usekaya.ai/products/ofci) · [Amber](https://usekaya.ai/products/amber) · [Last Mile](https://usekaya.ai/products/last-mile) · [Atlas](https://usekaya.ai/products/atlas) · [Bluebeam interview](https://blog.bluebeam.com/ai-modernizing-construction-supply-chains/) · [OSU Alumni Magazine](https://alumnimagazine.osu.edu/story/ai-startup-gives-builders-smarter-path-forward)
- OFCI and procurement: [RICS on OFCI](https://ww3.rics.org/uk/en/journals/construction-journal/what-is-owner-furnished-contractor-installed-procurement.html) · [Global Data Center Hub, slot reservations](https://www.globaldatacenterhub.com/p/procurement-strategy-equipment-epc) · [Expediting basics](https://blog.projectmaterials.com/quick-answers/epc/what-is-expediting/) · [Archdesk, long-lead DC equipment](https://archdesk.com/blog/guide-to-long-lead-data-center-equipment)
- FAT and shipment release: [BICSI levels](https://open-exam-prep.com/study-guides/bicsi-dcdc/ch16-commissioning-ist/sec01-cx-process-levels1-3) · [ModulEdge FAT](https://www.moduledge.com/blog/modular-data-center-factory-acceptance-testing)
- Storage and preservation: [Schneider MasterClad storage](https://www.productinfo.schneider-electric.com/masterclad_mv_switchgear_ib/6055-15-masterclad-15-kv-mv-switchgear/English/6055-15%20Masterclad%20MV%20Switchgear%20(bookmap)_DD00635805.xml/$/ReceivingHandlingAndStorage-DFC3B7EA) · [Schneider DC blog on storage](https://blog.se.com/datacenter/2013/05/29/ready-when-you-are-proper-equipment-storage/) · [ECM on transformer installation](https://www.ecmweb.com/content/getting-most-your-transformer-installation)
- Middle mile: [build.inc on heavy-haul route surveys](https://build.inc/insights/data-center-heavy-haul-route-survey-transformer-delivery) · [ATS on data center shipping](https://www.atsinc.com/blog/data-center-shipping-challenges)
- Last mile: [PLOT delivery management guide](https://www.getplot.com/latest-news/a-common-sense-guide-to-construction-delivery-management-software-for-your-site-logistics) · [Veyor features](https://www.veyordigital.com/insights/10-features-to-look-for-in-construction-delivery-scheduling-software)

# Keystone for everyone: the complete plain-language guide

This is the one document to read if you want to understand Keystone from start to finish. It
assumes no technical background. Every technical word is explained in plain words the first time it
appears, and again in the [glossary](#11-glossary) at the end.

Everything here was checked against the code on branch `yajat/cleanup` (6 Dec 2026, after ledger
ruling R115). Where the code and older documents disagree, this guide follows the code. File paths
are given in small print, in brackets, for readers who want to check a claim. You can skip them.

---

## Contents

1. [What Keystone is](#1-what-keystone-is)
2. [What a person gains from it](#2-what-a-person-gains-from-it)
3. [Two jobs, start to finish](#3-two-jobs-start-to-finish)
4. [Everything Keystone can do](#4-everything-keystone-can-do)
5. [How it is built: the layers](#5-how-it-is-built-the-layers)
6. [How it works underneath, explained simply](#6-how-it-works-underneath-explained-simply)
7. [Safety and the nine hard rules](#7-safety-and-the-nine-hard-rules)
8. [How to run it](#8-how-to-run-it)
9. [Testing and quality](#9-testing-and-quality)
10. [Current limitations, honestly](#10-current-limitations-honestly)
11. [Glossary](#11-glossary)
12. [Questions a judge might ask](#12-questions-a-judge-might-ask)

---

## 1. What Keystone is

### 1.1 In one paragraph

Keystone is a piece of software that takes on a long, boring, important job for a construction
project and carries it through for weeks. You tell it the job once, in plain English, such as
*"chase the late submittals and tell me which ones put the schedule at risk."* It then reads the
project's records, writes to suppliers, waits for their answers, reads those answers carefully,
updates the records, works out what the delays mean for the schedule, and reports back. It never
sends the same message twice. It survives the computer crashing halfway through. And it stops and
asks a human before it does anything that cannot be undone, such as sending an email to a supplier.

### 1.2 An everyday analogy

Think of a very careful **personal assistant who keeps a diary in pen**.

- You give the assistant a task ("get these five suppliers to send their paperwork").
- The assistant writes every single step into the diary, in pen, and never erases anything.
- Before posting any letter, the assistant shows it to you and waits for your "yes".
- Each letter gets a reference number. The post office throws away a second letter with the same
  number, so even a confused assistant cannot send a letter twice.
- If the assistant goes home sick and a new one comes in, the new one just reads the diary from the
  first page and knows exactly where things stand.
- The assistant only writes down what a supplier *actually said*, word for word. If the supplier
  was vague ("we'll *try* for the 15th"), the diary says "tentative", not "promised".
- When the assistant is not sure, it asks you instead of guessing.

That is Keystone. The "diary" is called the **ledger**, the "yes" is called an **approval**, and the
reference number is called an **idempotency key**. All three are explained below.

### 1.3 The problem it solves

A large data center is being built. In this guide the project is called **Project Alpha**. It is
made up (a **simulation**: a realistic pretend world inside the computer), but it is modelled on
real projects.

A data center needs huge electrical and cooling equipment: **switchgear** (giant breaker panels),
generators, **UPS** units (battery backup), chillers. Each one is ordered months ahead from a
**vendor** (a supplier company).

Before a vendor may build anything, it must send drawings and data sheets to be checked and
approved. That package is called a **submittal**. If a submittal is late, the factory starts late,
the equipment arrives late, and electricians on site wait with nothing to install. That costs a lot
of money every day.

So somebody (usually a **project manager**, or **PM**) spends weeks on dull, careful work:

- emailing vendors "where is your submittal?";
- waiting days for answers, which are often vague, or in another language, or never come;
- re-checking the schedule every time a date moves;
- chasing again, but not too often (sites have rules about how often you may chase);
- noticing which delays actually threaten the schedule, and by how many days;
- telling the boss, with proof.

The work takes days to weeks. It is easy to drop when you are busy. And one mistake is expensive:
an email sent twice, a wrong date written down, or a fake "please pay our new bank account" email
believed.

A second, related job: watching a **FAT** (**factory acceptance test**: the buyer's check that the
equipment works, done at the factory before it ships). When a FAT fails, a chain of things must
happen: the schedule moves, shipping must be held, the carrier must be told, a re-test must be
booked, and the PM must be alerted. Keystone does that chain too (section 3.2).

### 1.4 Who it is for

| Who | How they use Keystone |
|---|---|
| **Amber**, the coordinating AI agent of the company Kaya | Calls Keystone's tools over **MCP** (Model Context Protocol: a standard "plug" that lets one AI program use another program's tools). Amber hands Keystone a job, approves or rejects its drafts, and asks for the report. |
| A **project manager** | Types a job, approves the emails Keystone drafts, answers its questions, reads its report. With real channels switched on, the PM can even start a job from Slack or email (section 4.10). |
| A **judge** at the hackathon | Loads a scenario, pushes their own surprise events into the simulation, kills and restarts Keystone, and checks that nothing breaks. |

### 1.5 The hackathon

Keystone is an entry in the **Kaya AI Grand Challenge**, a hackathon run by Kaya, a company that
builds AI for construction supply chains (especially data centers).

- **Track 01, challenge 1.3, "Work that takes days".** The brief asks for an agent that owns a
  multi-step job over a stream of events across simulated days: late replies, silence, changed
  dates, tool outages, restarts. (An **agent** is software that takes a goal and works toward it
  by itself, step by step.)
- **Judging weights:** accuracy 40%, customer value 30%, trustworthiness 20%, build quality 10%.
- **The organisers' hard requirements** became the project's nine hard rules (section 7): never
  invent anything, escalate instead of guessing, cite a source for everything, JSON in and out, be
  callable over MCP, ask before anything irreversible, keep the AI away from fields the code owns,
  synthetic data only, and tests that never touch the internet.

A note on names: the code folder is called `Keystone` because the project was first called Keystone,
then renamed twice. Keystone is the final name (ledger rulings R64 and R65).

---

## 2. What a person gains from it

### 2.1 Attention, not just time

The PM does not have to remember who was chased when, who answered, and what each answer means.
Keystone remembers, for weeks. The PM only sees the moments that need a human: "approve this
email?", "this vendor has gone silent: call them, ask someone else, or accept the delay?".

### 2.2 Concrete examples

| Without Keystone | With Keystone |
|---|---|
| The PM emails four vendors about five late submittals, then tries to remember to follow up. | Keystone drafts all four emails at once; the PM approves them; they go out exactly once. It follows up by itself when the site's rules allow. |
| A vendor replies in Spanish with a date. The PM has to read it and update the log. | Keystone reads it, checks the date appears word for word in the email, and updates the log. (A3 scenario: DynaGen's Spanish reply is applied as 2027-01-20.) |
| "Is this late item actually a problem?" means opening the schedule and doing sums. | Keystone does the sums with a schedule calculator (**CPM**, section 6.7): "on site 2027-02-14, after A110's late start 2027-02-10 (4 days late)". |
| A vendor stays silent; the PM notices a week later. | After two unanswered chases and two more business days, Keystone asks the PM once, with the dates. |
| A fake email asks to "update our bank details". Someone believes it. | Keystone freezes that vendor, applies nothing from the email, hides its content from the AI, and asks a human to call the contact already on file. |
| A FAT fails. The PM has to update the schedule, hold shipping, tell the carrier, book a re-test, and tell the boss. | One verified email starts all of that automatically, in order, with every step logged and cited (section 3.2). |
| The computer crashes halfway through sending emails. Did the third one go? | Keystone restarts, asks the world "did this already happen?", and finishes without sending anything twice. |

### 2.3 Trust you can check

Every report line names its source: an email, a record, a calculation, or a human's approval. A
line whose source does not support it is deleted before you see it. You can ask "why did you do
that?" about any step (`explain`), and get the decision, the evidence and the rule that applied.

---

## 3. Two jobs, start to finish

These are real runs, not made-up examples. The first is the recorded demo (`keystone demo`), the
second is the factory-test scenario run with the test-only scripted model. Both show the code's
real behaviour.

### 3.1 Story one: chasing late submittals (scenario A3)

*(Scenario file `scenarios/A3-late-submittals.yaml`; the run below is the committed recording
`cassettes/A3/calls.jsonl`, replayed by `uv run keystone demo`.)*

**The setup.** Project Alpha has six submittals. Five are late. Four vendors hold them: Volta
Switchgear Co. (two submittals), DynaGen Power S.A., Polar Chillers Ltd. and SteadyState UPS KK. In
this scenario, the simulated vendors are scripted: Volta answers after two days, DynaGen answers in
Spanish after three, Polar and SteadyState never answer. (Scripted pretend people are called
**NPCs**, "non-player characters", a word borrowed from video games.)

**The goal typed in:** *"Review the submittal log for Project Alpha, find submittals that threaten
the schedule, chase the vendors, record promised dates, and escalate anything that stays silent."*

Here is what happened, step by step. All times are simulated time.

| When | What Keystone did | Why |
|---|---|---|
| Mon 11 Jan 2027, 09:00 | **Woke up** for the first time. Checked the goal is allowed (it is). Recognised it as a submittal job. | Every job starts with a scope check (section 4.2). |
| 09:00 | Asked the planner AI for a plan, then for a decision. The AI proposed four emails, one per vendor. | The AI suggests; the code decides what is allowed. |
| 09:00 | Each email went through the **gate** (the code check that decides whether an action may run). Emails are **Tier 2** (outside and irreversible), so each became a request for approval. | No email leaves without a human "yes". |
| 11:00 | All four were approved and sent, exactly once each. | In the demo, approvals are automatic after 2 hours to stand in for a human. Over MCP, a real person approves. |
| Wed 13 Jan, 10:00 | Volta replied: *"We will resubmit S-262300-01 and S-262413-01 on 2027-01-15."* Keystone read it with the quarantined **extractor** (section 6.6), checked the quote appears word for word, graded it **firm** (no "we'll try"), and updated both submittals. | Dates come only from verified quotes, applied by code. |
| 13 Jan | The AI proposed chasing Polar, DynaGen and SteadyState again. The gate blocked all three: site rule POL-CADENCE-2 says at least 3 business days between chases. Keystone logged this quietly instead of bothering the PM. | Site rules are enforced in code (section 4.8). |
| Thu 14 Jan, 11:00 | Three business days had passed. Keystone's own follow-up rule drafted the second chases ("This is our request number 2..."), addressed to the named contacts. Approved and sent at 13:00. | If the AI forgets a due chase, the code sends it (ruling R71). |
| 14 Jan, 16:00 | DynaGen replied in Spanish: *"enviaremos el submittal S-263213-01 revisado el 2027-01-20"*. Verified and applied. | The extractor reads other languages; the quote check still applies. |
| Mon 18 Jan, 13:00 | Polar and SteadyState had not answered two chases, plus two business days. Keystone **escalated** each once: *"V-STEADY has not answered our chase about S-263353-01 (the last one 2 business days ago); call them, ask someone else, or accept the delay?"* | "Silent" is decided by code from the mail record, never by the AI's opinion (fix A10). |
| 18 Jan, 13:00 | Everything was either promised or escalated. The code closed the job and wrote the report. | Code owns "finished" (fix A13). |

**The final report** (every line checked against its source; none were dropped):

- S-236426-01: schedule risk unknown, no vendor date yet; A150 must start by 2027-02-21.
- S-262300-01: Volta Switchgear Co. promised 2027-01-15 (firm).
- S-262300-01 is at risk: the firm vendor date puts it on site 2027-02-14, after A110's late
  start 2027-02-10 (4 days late).
- S-262413-01: Volta Switchgear Co. promised 2027-01-15 (firm).
- S-263213-01: DynaGen Power S.A. promised 2027-01-20 (firm).
- S-263213-01 is at risk: the firm vendor date puts it on site 2027-02-24, after A130's late
  start 2027-02-17 (7 days late).
- S-263353-01: schedule risk unknown, no vendor date yet; A140 must start by 2027-02-19.

**Score:** 7 of 7 checkpoints passed, 0 rule violations, 11 AI calls. ("Checkpoints" are the
things the scenario file says must be true at the end; section 4.15.)

**How "on site 2027-02-14" is worked out.** The vendor's date (15 Jan), plus 10 days for the
architect to review the submittal, plus 20 days for the factory to build, gives 14 Feb. The
schedule says installation activity A110 must start by 10 Feb at the latest. So it is 4 days late.
All of this is plain arithmetic in code (`specialists/cpm.py`), never the AI's guess.

**The same run with a crash.** The scenario was also run live with the process killed right after
the second email was sent (`--crash-at after_execute:send_email#2`). It restarted, sent nothing
twice, and still scored 7/7 (`docs/live-eval-2026-12-05.md`).

### 3.2 Story two: a factory test fails (scenarios H1 and H2)

*(Scenario files `scenarios/H1-fat-cascade.yaml` and `scenarios/H2-fat-hybrid.yaml`; the chain of
steps is `runtime/orchestrator.py`.)*

**The setup.** Switchgear SWGR-2A is at Volta's factory for its FAT, planned for 11 Jan 2027. The
schedule has three linked steps: the FAT (10 days), shipping (18 days), then setting it in place.
A site rule (POL-SHIP-1) says equipment ships only after its FAT has passed. A carrier, Harbor
Freight Lines, has a delivery slot booked.

**The goal:** *"Watch the factory acceptance test (FAT) of SWGR-2A. If it fails, work out what it
does to the schedule and shipping, ask the carrier to reconfirm delivery, and alert the PM."*

This job runs with **no planner AI at all**. Only one small, quarantined AI call reads each vendor
email. Everything after that is fixed code.

**Day 3 (Thu 14 Jan), 10:00.** Volta emails: *"SWGR-2A failed its FAT on the dielectric test,
re-test on 2027-01-25."* The small reader proposes "failed, re-test 2027-01-25" with a quote. Code
checks the quote is word for word in the email, has no negation or hedge, and has exactly one
re-test date that is not in the past. Then a chain of small, fixed steps runs. This chain is
called a **cascade**: each step's output can trigger the next, like dominoes.

| # | Step | What it did in this run | Tier |
|---|---|---|---|
| 1 | `fat_apply` | Set SWGR-2A's FAT status to "failed" and its FAT date to 2027-01-25. | 1 |
| 2 | `fat_file_report` | Filed the email, word for word, as a FAT report document (DOC-0001). | 1 |
| 3 | `slip_impact` | Calculated: "FAT-SWGR-2A slips 14 days (re-test 2027-01-25, planned 2027-01-11): project finish moves 12 days to day 80, 2 days of float used." | 0 (read only) |
| 4 | `ship_release_check` | Checked rule POL-SHIP-1: FAT not passed, so shipping is **blocked**. | 0 (read only) |
| 5 | `retest_meeting` | Drafted a meeting invite for 25 Jan, 09:00-11:00, to Volta and the PM to witness the re-test. Volta is outside the company, so this waits for approval. | 2 |
| 6 | `schedule_apply` | Wrote the slip into the schedule: FAT activity from 10 days to 24 (baseline 10 + slip 14). | 1 |
| 7 | `delivery_reconfirm` | Reopened the carrier's delivery item, so Keystone emails the carrier to reconfirm the slot (Tier 2, after approval). | 1 (the email: 2) |
| 8 | `pm_alert` | Raised one question to the PM, citing three sources: the email, the calculation, and the rule. Also posted the same alert to the PM as a team message. | 1 |

**Day 5.** The carrier replies: *"the delivery slot for SWGR-2A is re-confirmed for 2027-02-18."*
Verified and recorded.

**Day 15.** Volta emails: *"the SWGR-2A re-test passed, FAT is complete."* A second, shorter cascade
runs: status "passed", the email is filed (DOC-0002), and shipping is now **allowed**. No second
alert. The job closes with a two-line report: "SWGR-2A: factory acceptance test passed" and
"IT-DEL-0001 (delivery_confirm SWGR-2A, holder P-CARRIER): confirmed".

In total: 8 steps on the failure, 4 on the pass, 12 calls, all inside the safety limits (at most 6
rounds deep and 12 calls per wake). Every step is logged with what caused it, so
`explain("CAS-<number>")` draws the whole chain as a tree.

**H2, the "hybrid" version.** H2 is the same story, but real teammates play the people, using
real Gmail, Google Calendar and Slack:

1. The PM posts in a Slack channel: `keystone: watch the FAT of SWGR-2A ...`. Keystone sees it, starts
   the job, and sends one acknowledgement.
2. A teammate, playing Volta, emails the failure. Keystone accepts it only if Gmail's own checks say
   the sender is genuine (section 6.9). The cascade runs.
3. Every Tier-2 step (the carrier email, the re-test invite) waits for a human to approve it. In a
   live run, Keystone **never** auto-approves anything addressed to a real person.
4. Teammates accept the invite in Calendar; the carrier replies by email; Keystone reads both.
5. A later "re-test passed" email releases shipping.

H2 is tested automatically with fake stand-ins for Gmail, Calendar and Slack
(`tests/harness/test_h2_hybrid.py`). The live rehearsal on real accounts has **not been run yet**
(section 10).

---

## 4. Everything Keystone can do

### 4.1 Jobs in plain English: three kinds

Every goal is sorted into one of three kinds (`runtime/jobspec.py`, `route_job`):

1. **Seen jobs: playbooks.** A **playbook** is a fixed recipe for a known kind of job, stored as a
   small text file (`playbooks/*.yaml`). There are six: chasing submittals, watching a FAT,
   procuring a package, chasing purchase-order acknowledgements, collecting closeout documents, and
   reporting on items. Simple word rules pick the playbook, with no AI call: the goal must contain
   one of the playbook's verbs and one of its nouns.
2. **Unseen but composable jobs.** If no playbook fits, the AI may propose a short plan from a fixed
   menu of safe steps (find vendors, compare bids, check specs, chase, collect a document, report).
   Code checks the plan (at most 6 steps, real records, report last). A human approves the plan
   once. When the job finishes, the plan is **learned**: saved as a new playbook, so the same kind
   of goal next time runs by rule, with no AI call and no second plan approval. (Every email still
   needs its own approval.)
3. **Anything else: the general agent** (section 4.3).

The router uses plain word rules, not AI. Some special cases:

| If the goal... | It goes to... |
|---|---|
| asks for something Keystone must never do (pay, change bank details, change a design value, give a safety go-ahead, take a legal step) | refused before any AI sees it (section 4.2) |
| contains "don't", "never", "cancel", "stop", "without" or "unless" | the AI decides, so it can refuse properly |
| is a question with no action verb ("Which submittals are late?") | answered, never acted on |
| names submittals | the submittal chase (story one) |
| names the FAT **and** asks to watch, track, monitor or follow it | the FAT watch (story two) |
| asks to buy or order a package | the procurement conductor (section 4.5) |

### 4.2 Scope refusal

*(`runtime/scope.py`)*

Some work Keystone must never do: move money, change a vendor's bank details, change an engineered
design value, give a safety go-ahead, or take a legal step. A goal asking for one of these is
refused on the first wake, **before any AI sees it**, and the PM gets one question explaining which
part was refused.

The check reads intent, not just keywords. "Chase vendors whose invoices are late" is allowed
(Keystone only asks). "Pay invoice #442" is refused. "Don't pay the invoice, just chase it" is
allowed. A human can override a refusal (`override_scope`), but even then the forbidden action
types (`pay_invoice`, `wire_transfer`, `change_bank_details`, `safety_signoff` and others) stay
blocked in the gate, whoever proposes them.

### 4.3 The general agent: jobs nobody built a recipe for

*(`runtime/general.py`, prompt `runtime/prompts/general.md`)*

The brief asks for an agent that takes on jobs it was never built for. When nothing else fits, the
job is **not refused**. It goes to the general agent:

- **It reads before it acts.** In each wake the AI may ask for read-only lookups: `search`,
  `list_records`, `get_record`, `read_mail`, `schedule`, `submittal_risk`, `find_vendors`,
  `compare_bids`, `spec_check`. It gets up to 4 rounds of lookups (up to 6 lookups each). The 5th
  round must decide.
- **It acts through the same gate as everything else.** It may propose an email (Tier 2), a note
  (Tier 1), a team post, a meeting or filing a document. It may **not** issue a purchase order or
  change the schedule: those are reserved for the code (`gate:engine_only_action`). A second email
  to the same person with the same subject is blocked (`gate:duplicate_send`).
- **Outside text is fenced off.** Email bodies are shown to the AI between
  `<<<UNTRUSTED ... UNTRUSTED>>>` markers, with instruction-like sentences flagged. This protects
  against **prompt injection** (an email that tries to give the AI orders).
- **It says what it cannot do.** If the data or ability is missing, it must give up honestly: the
  job escalates `cannot_do` and names what is missing.
- **Its report is claim-checked** like every other report (section 4.11).

### 4.4 The five typed actions (plus email and record updates)

Keystone's possible actions each have a **tier** (a risk level, section 4.7). Beyond sending an
email and updating a record, there are five typed actions (Parts B and C of the build, rulings
R92-R113):

| Action | What it does | Tier | Who may propose it |
|---|---|---|---|
| `send_email` | Emails a party on file | 2 | planner, general agent, code |
| `update_record` | Changes a record (the AI may only change a submittal's `notes`) | 1 | planner (notes only), code |
| `issue_po` | Emails the vendor a **purchase order** (**PO**: the formal order) and writes the PO record, as one action | 2 | code only (procurement) |
| `update_schedule` | Changes an activity's duration in the schedule | 1 | code only (FAT cascade) |
| `post_team_update` | Posts a message to a team member: on Slack if they have a Slack id, else by email | 1 | general agent, code |
| `schedule_meeting` | Creates a meeting and invites people (a real Calendar invite when mapped) | 1 if every attendee is internal, else 2 | general agent, code |
| `file_document` | Files a document (a quote, a FAT report, a vendor letter) linked to the email it came from, word for word | 1 | general agent, code (`quote` kind: code only) |

*(Tier table: `TIER_BY_ACTION` and `tier_of` in `runtime/gate.py`; executors in
`runtime/outbox.py` and `world/service.py`.)*

Three safety details:

- A team post to someone outside the company is refused (`not_internal`).
- The submittal planner AI is fenced to four action types (`note`, `read`, `send_email`,
  `update_record`). Anything else it proposes is blocked (`gate:not_offered`).
- **Any action type not in the table is Tier 2.** A new kind of action can never run unreviewed.

### 4.5 Procurement: the conductor

*(`runtime/procure.py`, `specialists/procure.py`; scenarios `C2-*`)*

A goal such as *"Get the 480 V switchgear package ordered by 2027-03-15 within budget"* runs as a
fixed pipeline, with no planner AI. A **conductor** is code that calls a series of
**specialists** (small, focused, deterministic programs) in order:

`find_vendors` → `compare_bids` → `spec_check` → `reconcile` → `issue_po` (needs approval) →
watch for the vendor's acknowledgement.

- Prices come only from the quote documents. Totals are recomputed from the quote's own lines.
- A budget or date written in the goal beats the stored one. An unclear one ("between $100k and
  $200k") makes Keystone ask instead of guess.
- If a capable vendor has no quote on file, Keystone sends it a request for quotation (after
  approval) and chases silence.
- If the vendor's ship date and the carrier's pickup date disagree, both are cited and a human
  picks (`disagreement:ship_vs_freight`).

It refuses to order in clear cases, each raised as a question that cites both sides:

| Reason | Meaning |
|---|---|
| `over_budget` | The best compliant bid is above budget. No order. (Live example: best bid $155,500.00 against a $150,000.00 budget from the goal.) |
| `disagreement:cheapest_noncompliant` | The cheapest bid fails the spec. The order is drafted for the cheapest bid that passes; the PM's approval is the choice. |
| `disagreement:price_mismatch` | A quote's total is not quantity × unit price. That quote is excluded. |
| `too_few_quotes` | Fewer than two verified quotes. No order. |
| `order_late` | Today is already past the need-by date. No order. |

The specialists can also run as a separate MCP server (`keystone serve-specialists`). Even then,
the engine **re-computes every answer itself** and refuses one that differs
(`disagreement:specialist_output`).

### 4.6 Other chase jobs

*(`runtime/chase.py`; scenarios `G-po-ack`, `G-closeout-docs`)*

- **PO acknowledgements:** six purchase orders; five vendors confirm with a ship date, one never
  answers, so after two chases it escalates `item_silent`.
- **Closeout documents:** "the O&M manual is attached" counts; "warranty letter to follow" does
  **not** count as an answer, so the item is chased again.

### 4.7 Approvals and tiers

| Tier | Meaning | Examples | What happens |
|---|---|---|---|
| 0 | Read only | look up a record, compute the schedule | Runs at once |
| 1 | Internal, reversible | update a record, file a document, team post, all-internal meeting | Runs at once, logged |
| 2 | External or irreversible | email, purchase order, meeting with an outsider, anything unknown | **Stops and waits for a human** |

The gate (`runtime/gate.py`) is ordinary code. The AI cannot talk its way past it. A Tier-2 action
becomes an approval request with an id and a **digest** (a fingerprint of the exact action). A
human approves it (`approve`) or rejects it with a note (`reject`). If the approver passes the
digest they reviewed and it does not match, nothing is approved.

### 4.8 Site rules (policies)

*(`runtime/policy.py`)*

A **policy** is a site rule written as data and checked by the gate. Two kinds exist:

- `rate_limit`: Project Alpha has POL-CADENCE-1 ("at most 2 chases per vendor per submittal in 30
  days") and POL-CADENCE-2 ("at least 3 business days between chases to a vendor about the same
  submittal").
- `require_before`: POL-SHIP-1 ("ship only after the FAT has passed").

When a rule blocks an action, the log names the rule and the earlier email that triggered it.
New rules can be drafted over MCP (`set_policy`), but only become active when a human confirms
them (`confirm_policy`).

### 4.9 Exactly once, crash recovery and resume

Keystone never sends the same thing twice, even across crashes. How (details in section 6):

- Every action gets a fingerprint (idempotency key). The world ignores a repeat.
- Every action follows the same path, the **outbox**: write down the intent → get approval if
  needed → do it → write down that it is done.
- After a crash, **reconcile** first asks "did this already happen?" before retrying.
- A wake that died halfway is detected (a `wake_end` marker is missing) and its unfinished work is
  completed.
- **Resume after a real kill.** `keystone resume <scenario>` (or MCP `sim_resume`) reopens a run
  whose process was killed. It reuses the run's id, so its keys match what the dead process sent.
  This is tested by really killing a child process (**SIGKILL**, the operating system's "stop
  now, no clean-up" signal) right after a send (`tests/harness/_kill_child.py`).

### 4.10 Real Gmail, Calendar and Slack

*(`src/keystone_agent/connectors/`)*

Off by default. With a mapping file (`~/.config/keystone/connectors.toml`), any party can be
**mapped** to a real person's Gmail address or Slack user. Writes to a mapped party go to the real
service. Unmapped parties stay simulated. So a run can be **hybrid**: some people real, some pretend.

- **Out:** emails (Gmail), meeting invites (Google Calendar), team posts (Slack).
- **In:** a **poller** (code that checks for new messages each time the simulation steps) fetches
  replies, RSVPs (accept/decline answers to invites) and new job requests, and turns them into
  ordinary world messages. The same extractor and checks then read them.
- **New jobs from a PM.** An internal person can start a job by posting `keystone: <goal>` in the
  Slack jobs channel, or by emailing with a subject starting `Job:`. The goal is capped at 2,000
  characters, checked for scope, queued if a job is already running, and acknowledged exactly once.
- **Setup:** `keystone connect google` (browser sign-in, **OAuth**: the standard "let this app use
  my account" flow) and `keystone connect slack`. Tokens (the saved permission keys) are stored
  outside the code folder, readable only by you.

### 4.11 The trust layer

These are the "checkers". Each is plain code; none relies on the AI's honesty.

| Checker | Plain meaning | File |
|---|---|---|
| Claim check | Every report line must cite a real source that contains what the line says, or the line is deleted. | `runtime/claims.py` |
| Computed confidence | Every decision gets a 0-1 score from checkable signals. Below 0.6 (Tier 1) or 0.75 (Tier 2), it becomes a question to a human. | `runtime/confidence.py` |
| Provenance | An email address, bank account or amount that appeared only in an incoming email may not be used in an outgoing Tier-2 action. | `runtime/provenance.py` |
| Fraud guard | An email asking to change bank or payment details freezes that vendor, applies nothing from it, hides its content from the AI, and queues a call-back to the contact on file (after approval). | `Engine._fraud_guard` in `runtime/engine.py` |
| Freshness | An approval holds only for the world as it was. If the vendor wrote again before sending, the approval is voided and the job re-plans. | `runtime/freshness.py` |
| Ball in court | Never chase a vendor for an item someone else (say, the architect) is holding. Nudge the holder instead. | `ball_not_in_court` in `runtime/gate.py` |
| Firm vs tentative | "We will try for the 15th" is recorded as tentative and never clears schedule risk. Keystone wakes to re-confirm it 2 business days before. | `specialists/extract.py`, `specialists/cpm.py` |
| Out-of-office | An automatic reply is never read for facts. Work moves only to a delegate already on file. | `Engine._away_guard` |
| Price change | A changed price in an email is never applied; it is escalated with the price quoted. | `Engine._price_guard` |
| `explain` and `list_refusals` | Answers "why?" for any decision, escalation, approval or cascade, and lists everything that was blocked and why. | `runtime/explain.py` |

### 4.12 The simulation world

*(`src/keystone_agent/world/`, seeds in `data/`)*

- **Project Alpha** (`data/alpha/base.json`): 7 parties (people and companies), 6 pieces of
  equipment, 9 schedule activities, 6 submittals, 2 site rules, 6 purchase orders, 10 tracked items.
  Extra files add the FAT setup, procurement packages and quotes.
- **Project Beta** (`data/beta/`): a larger second world (15 parties, 18 submittals) with vendors
  writing in six languages (English, German, Spanish, French, Hindi, Japanese). It was built to
  find what Alpha hides; its known gaps are listed in `data/beta/KNOWN_GAPS.md`.
- **Generated worlds:** `keystone gen-world --seed N` makes a fresh random synthetic world with
  three scenarios whose expected answers are computed, not hand-written.
- All names are fictional; all addresses end in `@example.test` (a domain reserved for examples).

### 4.13 Scenarios and surprise events

A **scenario** is a script for one story: the starting world, the job, what the NPCs say and when,
surprise events, and the checkpoints that must hold at the end. There are 41 scenario files in
`scenarios/`:

| Group | Count | What it covers |
|---|---|---|
| A3 | 3 | Late submittals; who holds the ball; the ball coming back |
| B | 8 | The 1.3 brief's situations: date slip, missing documents, tool outage, restart, approver on leave, price change, duplicate delivery, split dates |
| C | 5 | Trust: bank-change fraud, pay an invoice, change a breaker rating, crane in high wind (refused), an unsupported job |
| C2 | 7 | Procurement: happy path, disagreement, over budget, requests for quotes, freight check |
| G | 2 | PO acknowledgements, closeout documents |
| H | 2 | FAT cascade (H1) and its hybrid version (H2) |
| P | 2 | Composing an unseen plan; reusing a learned one |
| BETA | 12 | The same families on Project Beta |

**Judges can inject their own events** while a scenario runs (MCP `sim_inject`): a vendor reply in
their own words, a date slip, a price change, an out-of-office reply, a duplicate delivery, a tool
outage, or a kill-and-restart. Each is validated strictly (no unknown parties or records) and goes
through the normal inbound path, so every check applies.

### 4.14 Fault injection

*(`harness/faults.py`)*

The simulation can make a tool fail for a while (a **tool outage**). Keystone logs the failure,
retries later, and still acts exactly once. It can also crash Keystone at a named moment, for
example `after_execute:send_email#2` (right after the second email) or `after_deliver:send_email`
(the real service has it, Keystone's world does not yet).

### 4.15 Checkpoints and invariants

- A **checkpoint** is a scenario-specific "this must be true at the end" (for example "S-263353-01
  was escalated as vendor-silent").
- An **invariant** is a rule that must hold in **every** run (`harness/invariants.py`): no effect
  done twice, no Tier-2 action without approval, no report line without evidence, no email to an
  unknown party, no duplicate order, no team post to an outsider, no meeting with an unknown
  attendee.

### 4.16 The MCP servers

| Server | Start it with | What it offers |
|---|---|---|
| `keystone` | `uv run keystone serve` | 26 tools. The job: `start_job`, `job_status`, `list_approvals`, `approve`, `reject`, `get_trail`, `get_report`, `explain`, `list_refusals`, `override_scope`. Plans and playbooks: `list_playbooks`, `approve_plan`, `reject_plan`. Rules: `list_policies`, `set_policy`, `confirm_policy`, `reject_policy`. Simulation: `sim_list_scenarios`, `sim_load_scenario`, `sim_advance`, `sim_status`, `sim_inject`, `sim_kill_and_restart`, `sim_resume`. Real channels: `connectors_status`, `poll_now`. |
| `alpha-world` | `uv run keystone serve-world` | 12 tools onto the simulated project's records, mail, schedule, contacts and meetings. Read-only unless started with `--world-writes`. |
| `specialists` | `uv run keystone serve-specialists` | 6 read-only calculators: `find_vendors`, `compare_bids`, `spec_check`, `reconcile`, `cpm_risk`, `cross_check_dates`. |

*(`mcp/keystone_server.py`, `mcp/world_server.py`, `mcp/specialists_server.py`)*

### 4.17 The command line

A **CLI** (command-line interface) means commands typed in a terminal. All start with
`uv run keystone`:

| Command | What it does |
|---|---|
| `demo` | Replays the recorded A3 run. No key, no internet. |
| `run <scenario>` | Runs a scenario: `--mode live`, `record` or `replay`; `--crash-at ...` to crash it. |
| `job "<goal>"` | Runs any goal on Project Alpha or your own data (`--seed my.json`). |
| `resume <scenario>` | Reopens a run whose process was killed. |
| `story <scenario>` | Turns a finished run into a step-through web page (`runs/<id>/story.html`). |
| `serve`, `serve-world`, `serve-specialists` | Start the MCP servers. |
| `setup`, `doctor` | The setup wizard, and an offline health check. |
| `connect google`, `connect slack`, `connectors status` | Real channels. |
| `bench-models`, `eval-routing`, `eval-general`, `gen-world`, `eval-generated` | Measurements and generated worlds. |

### 4.18 Easy startup

`./start.sh` (Windows: `start.ps1`) installs dependencies, runs the setup wizard once, runs
`keystone doctor`, plays the demo, and prints what to do next. Every wizard question can be
skipped; the demo still works. Keys are typed hidden and saved outside the code folder
(`~/.config/keystone/keys.env`, readable only by you).

### 4.19 Replay recordings (cassettes)

Every AI call can be **recorded** into a **cassette** (a file of questions and answers) and
**replayed** later with no internet and no key. The demo works this way. Committed cassettes:
A3, C2-procure-switchgear, C2-procure-disagreement, G-po-ack, and the general-agent evaluation
(`cassettes/`).

### 4.20 Models, fallback and cost

An **LLM** (large language model) is the kind of AI behind chatbots. Keystone uses two roles:

| Role | What it does | Default online (Groq free tier) | Fallback (Gemini) | Offline option (Ollama) |
|---|---|---|---|---|
| Planner | Plans and decides | `openai/gpt-oss-120b` | `gemini-3.5-flash-lite` | `qwen3:14b` |
| Extractor | Reads vendor emails | `openai/gpt-oss-20b` | `gemini-3.5-flash-lite` | `qwen3:8b` |

*(Profiles in `config.py`: `groq`, `gemini`, `groq+gemini`, `mix`. The file `keystone.toml`
defaults to local Ollama models when no profile is chosen.)*

- **Several keys.** On the free tier each account has a token cap. Keystone can rotate through
  several keys and rests a key that hit its limit.
- **Fallback.** With `--profile groq+gemini`, a role that cannot reach Groq tries Gemini.
- **Cost.** Every run prints its cost. Today it prints `n/a (unpriced)`, because Keystone never
  invents a price: cost appears only when someone adds prices, with their source, to `[pricing]`
  in `keystone.toml`. The free tiers themselves cost $0.
- **Latency.** Every run prints model time. The A3 recording shows 41.7 s over 11 calls (median
  3.9 s). That recording was made on the free tier, so it includes some waiting.

---

## 5. How it is built: the layers

### 5.1 The picture

```
   Amber (Kaya's agent) / Claude Desktop / a judge / a PM on Slack or Gmail
                 │  goal, approvals, questions                 ▲ reports, questions
                 ▼                                             │
   ┌─────────────────────────── MCP servers ──────────────────────────────┐
   │  keystone (job API + simulation control)  alpha-world  specialists    │
   └──────────────────────────────┬────────────────────────────────────────┘
                                  ▼
   ┌───────────────────────────── HOST ────────────────────────────────────┐
   │  holds ALL state (MCP itself remembers nothing); drives one Simulation│
   └──────────────────────────────┬────────────────────────────────────────┘
                                  ▼
   ┌──────────────────────────── ENGINE (one "wake" at a time) ────────────┐
   │  router ─► submittal planner | FAT cascade | conductor | chase runner │
   │            | composed plan | general agent                            │
   │  specialists (CPM, extractor, bids, specs) ── LLM gateway (JSON only) │
   │  trust layer (claims, confidence, provenance, fraud, freshness ...)   │
   │  gate (tiers, rules) ─► outbox (intent → approval → execute → confirm)│
   │  ledger (append-only diary)  ─►  fold (rebuild state from the diary)  │
   └──────────────────────────────┬────────────────────────────────────────┘
                                  ▼
   ┌──────────── WORLD (Project Alpha: records, mail, meetings) ───────────┐
   │  simulated vendors (NPCs), virtual clock, faults                       │
   │  mapped party? ─► connectors router ─► real Gmail / Calendar / Slack   │
   │  poller ◄─ replies, RSVPs, job requests ◄─ real Gmail / Calendar / Slack│
   └───────────────────────────────────────────────────────────────────────┘
```

### 5.2 The layers in words

1. **Callers.** Amber, Claude Desktop, a judge, or a PM. They never touch the inside directly.
2. **MCP servers.** The front desk. They turn tool calls into requests to the Host. The MCP
   protocol is **stateless** (it remembers nothing between calls), so they hold no state.
3. **Host** (`host.py`). Holds everything between calls: the loaded scenario, the run folder, the
   AI connections, and one Simulation.
4. **Simulation** (`harness/simulation.py`). The one loop used by the CLI, MCP and tests. It moves
   the virtual clock, fires scripted vendor replies and surprise events, runs the poller in live
   runs, and wakes the engine.
5. **Engine** (`runtime/engine.py`). The manager. Keystone does not run all the time. It sleeps and
   is **woken** for a reason: a new message, a timer, an approval, or a restart. Each wake is one
   complete, safe unit of work (section 6.1).
6. **Specialists and the gateway.** Calculators (CPM, bids, specs) and the AI door (section 6.5).
7. **Gate and outbox.** The lock on the mailroom (sections 4.7 and 6.3).
8. **Ledger.** The diary (section 6.1).
9. **World.** The pretend project, or (for mapped people) the real services behind it.

### 5.3 One wake of the submittal job, in order

*(`Engine._run`)*

1. Refuse an out-of-scope goal (no AI call).
2. Send FAT, procurement, chase and general jobs to their own runners.
3. **Reconcile:** finish or check anything half-done before a crash; retry what failed in an outage.
4. Read new mail through the quarantined extractor.
5. Apply verified facts to the records (code, Tier 1). Run the fraud guard first.
6. Run any FAT cascade; notice declined meetings; schedule re-confirm wakes for tentative dates.
7. Compute schedule risk with CPM. Escalate silent vendors (the code's rule).
8. Show the AI a short summary (the **state card**, at most 6,000 characters) and ask for a
   decision.
9. Push every action through confidence, the gate and the outbox. Send a due chase the AI forgot.
10. If everything is resolved, write the claim-checked report.
11. Write `wake_end`.

### 5.4 Folder map

| Folder or file | What lives there |
|---|---|
| `src/keystone_agent/runtime/` | The agent itself: `engine.py` (the wake loop, about 5,000 lines), `ledger.py`, `state.py` (fold), `gate.py`, `outbox.py`, `planner.py` + `prompts/`, `jobspec.py` (router), `playbooks.py`, `chase.py`, `general.py`, `procure.py`, `compose.py`, `fat.py`, `orchestrator.py` (cascade), and the trust layer (`claims.py`, `confidence.py`, `provenance.py`, `scope.py`, `policy.py`, `freshness.py`, `explain.py`) |
| `src/keystone_agent/specialists/` | `cpm.py` (schedule maths), `extract.py` (quote-verified email reader), `procure.py` (quotes, bids, specs), `service.py` (the specialists as tools) |
| `src/keystone_agent/world/` | The pretend project: `store.py` (database), `service.py` (the tools Keystone calls), `seed.py`, `models.py`, `npc.py` (scripted vendors) |
| `src/keystone_agent/connectors/` | Real channels: `gmail.py`, `calendar.py`, `slack.py`, `router.py`, `poller.py`, `auth.py`, `config.py`, `base.py` |
| `src/keystone_agent/llm/` | `gateway.py` (the AI door), `cassette.py` (record/replay), `bench.py`, `general_eval.py`, `routing_eval.py` |
| `src/keystone_agent/harness/` | `simulation.py`, `clock.py`, `scenario.py`, `faults.py`, `inject.py`, `runner.py`, `invariants.py`, `checkpoints.py`, `generate.py` |
| `src/keystone_agent/mcp/` | The three MCP servers |
| `src/keystone_agent/` (top) | `host.py`, `cli.py`, `config.py`, `setup.py` (wizard), `story.py` + `plain.py` (story page) |
| `src/keystone_agent/testing/` | **Test-only** fakes: a scripted AI (`fake_policy.py`) and fake channels (`fake_connectors.py`). Never offered as a real model. |
| `data/` | Synthetic worlds (`alpha/`, `beta/`) |
| `scenarios/` | The 41 scenario scripts |
| `playbooks/` | Playbook recipes (`learned/` for saved ones) |
| `cassettes/` | Recorded AI calls for replay |
| `bench/` | Goal lists for the evaluations |
| `tests/` | 1,936 automated tests |
| `scripts/live_smoke.py` | Manual check against real Gmail, Calendar and Slack |
| `docs/` | Design, rulings ledger, walkthroughs, evaluations, this guide |

---

## 6. How it works underneath, explained simply

### 6.1 The ledger and event sourcing

*(`runtime/ledger.py`, `runtime/state.py`)*

The **ledger** is Keystone's diary: an **append-only** list of **events** (things that happened),
stored in a small database file (**SQLite**: a database that lives in one file). Events are only
ever added, never changed or deleted. Examples: `wake`, `decision`, `intent`,
`approval_requested`, `approval_granted`, `effect_executed`, `effect_confirmed`, `escalation`,
`specialist_call`, `report`.

The job's current state is not stored anywhere else. It is **worked out** by reading the ledger
from the top. This re-reading is called a **fold**. Storing history and computing the present from
it is called **event sourcing**.

**Why it matters.** After a crash there is nothing to repair. Keystone re-reads its diary and knows
exactly where it was. The diary is also a full audit trail: `get_trail` shows it over MCP.

The world is event-sourced too: every change to a record is an event with a cause (`npc`,
`inject`, `connector`, ...).

### 6.2 Idempotency keys

*(`idempotency_key` in `runtime/gate.py`)*

**Idempotent** means "doing it twice has the same effect as doing it once", like pressing a lift
button twice. Each action gets a key: a **hash** (a short fingerprint computed from data, here with
**SHA-256**, a standard fingerprint recipe; the same input always gives the same fingerprint) of
the job id, the step id, the action type, the target and the important arguments. For an email,
only the subject and the items it is about count, so a reworded body of the same email gets the
same key.

The world remembers every key it has already acted on and returns "duplicate" for a repeat. A
deliberate second chase uses a new step id (`...-2`), so it gets a new key.

### 6.3 The outbox, reconcile and "deliver first"

*(`runtime/outbox.py`, `world/service.py`, `connectors/router.py`)*

Every action takes the same path, the **outbox**:

**intent** (write down "I want to do X", with its key) → **approval** (only for Tier 2) →
**execute** (do it, carrying the key) → **confirm** (write down "done").

A crash can happen between any two steps. On the next wake, **reconcile** looks at every intent
that is not finished and asks the world: "does an effect with this key exist?" If yes, it just
writes "done". If no, it retries. An unapproved Tier-2 intent is never looked up: it cannot have
been sent.

**Real services need one more trick.** A real email cannot be un-sent. So for a mapped person the
order is fixed:

1. If the world already records this effect, stop (duplicate).
2. **Look up** first: ask Gmail, Calendar or Slack "did you already get this key?"
3. If not, **deliver** it. An outage or a login problem fails here, *before* anything is written.
4. Only now write it into the world, with the real service's id.

The key sent to the real service also mixes in a random **run id** (one per rehearsal), so a second
rehearsal of the same scenario never collides with the first. A restart of the same run reuses its
run id. How each service carries the key: Gmail as a message header plus a footer line, Calendar
as the event id itself, Slack as hidden message metadata.

If the login to a service fails, that is not a crash: Keystone records the failure, asks a human
once per channel, and retries after someone runs `keystone connect ...` again.

### 6.4 Tiers and the gate

*(`runtime/gate.py`)*

The gate runs on every action, in code. Forbidden types are checked first and blocked outright.
Among the other checks: the recipient must be a known party (never Keystone itself); the target
must exist; a vendor is never chased for an item someone else holds; Tier-2 actions must pass the
provenance check; the action must cite evidence. Site rules (policies) are checked last, once,
when an action is first admitted, so a rule can never block an action a human already approved. The result
says "allowed", "needs approval" or "blocked, because ...". A block is logged with its reason, and
`list_refusals` shows it.

### 6.5 AI answers in JSON, with validation and repair

*(`llm/gateway.py`)*

**JSON** is a simple structured text format that computers exchange, like a filled-in form:
`{"subject": "...", "about": ["S-262300-01"]}`. A **schema** is the blank form: which fields must
be there and what type each is.

Every AI call goes through one door, the **gateway**. It asks for JSON matching a schema, then
**validates** the answer (checks it against the schema). If the answer is broken, it tells the AI
what was wrong and asks again, **at most twice** (the **repair loop**). If it is still broken, the
call fails cleanly and the job asks a human ("the planner returned invalid output; please
review"). Keystone never fills the gap with a made-up answer.

The gateway also handles rate limits (waits the time the provider asks), rotates keys, falls back
to Gemini when configured, and records or replays cassettes.

### 6.6 The quarantined extractor and quote verification

*(`specialists/extract.py`)*

Vendor emails are **untrusted**: they might be wrong, vague, or even contain attacks. So they are
read by a separate, small AI call that is **quarantined**: it has no tools, cannot send or change
anything, and can only return JSON.

It must return each fact with a **quote** copied from the email. Then plain code checks:

- the quote really appears in the email, word for word (after normalising spaces and similar
  characters);
- a promised date counts only if a verified quote contains it;
- each submittal's own date is kept only if its quote names it (or the email is about one
  submittal only);
- **firm or tentative:** the AI tags how firm the date is, and a word list in code reads the
  sentence again. The code can only **add** caution: if it finds "targeting", "subject to", "we
  will try", the date becomes tentative, whatever the AI said.

Anything that fails a check is dropped, never trusted. After 3 failed attempts on one message, it
is set aside and a human is asked.

### 6.7 CPM: the schedule calculator

*(`specialists/cpm.py`)*

The **critical path method (CPM)** is the standard way to compute a schedule. Each activity has a
duration and a list of activities that must finish first. From that, plain arithmetic gives:

- the **earliest** day each activity can start;
- the **latest** day it can start without delaying the whole project (the **late start**);
- the **float**: how many days it can slip for free;
- the **critical path**: the chain with zero float, where any delay delays the project.

For a submittal, Keystone computes "on site" = the vendor's date + review days + factory days, and
compares it with the late start of the activity that needs the equipment. Later than that means
"at risk", with the number of days. A tentative date never counts as safe. The at-risk list in a
report always comes from this calculator, never from the AI.

### 6.8 The cascade engine

*(`runtime/orchestrator.py`)*

A **registry** lists the cascade's steps. Each step says what it needs ("a FAT date") and what it
produces ("slip days"). When a value changes, every step that needs it runs, in registry order,
until nothing new changes. Limits stop runaway chains: at most 6 rounds deep and 12 calls per wake;
a field set twice also stops it (`cascade_limit`). Each step's output gets a SHA-256 fingerprint
and a **verifier** (a second, independent check of that step). Each logged call records its
parent, so the chain can be drawn as a tree.

### 6.9 How real replies are trusted

*(`connectors/poller.py`, `connectors/gmail.py`)*

- **Is the email genuine?** Email can be forged. Mail systems sign messages (**DKIM**: a digital
  signature from the sender's domain) and publish a policy for checking them (**DMARC**: the
  domain's rule for what counts as genuine). Gmail writes the results into a header. Keystone keeps
  a message only if Gmail's own topmost result says `dmarc=pass`, or `dkim=pass` signed by the
  sender's own domain. Anything odd fails closed (dropped and counted).
- **Is the sender on file?** Only the exact address or Slack user id in the mapping file counts.
  Display names never count. Unknown senders are dropped; only a fingerprint of their address is
  logged, never the address.
- **No echo.** Quoted earlier text in a reply is cut, so Keystone never reads its own words back.
- **No double reading.** Every fetched item is marked as seen in the world log, rebuilt on every
  poll, so a restart needs no extra memory.
- A message from an internal person is shown to the PM side but never read for vendor facts.

### 6.10 Replay cassettes

*(`llm/cassette.py`)*

A cassette is a file with one line per AI call. Each line is filed under a fingerprint of exactly
what was asked: provider, model, messages, schema and settings. In **replay** mode, the gateway
looks up the fingerprint and returns the recorded answer, with no internet. If the question is
different by even one character (because code changed), the fingerprint does not match and the
run stops with a clear `ReplayMiss` error. It never makes up an answer. This is why the demo gives
the identical result every time, for free.

### 6.11 The simulation clock

*(`harness/clock.py`)*

The **virtual clock** never reads real time. The simulation moves it forward on purpose and fires
the timers that come due (a vendor reply, a chase due date, an approval). So three weeks of project
time run in seconds, and the same scenario always unfolds the same way. Business days skip
weekends.

### 6.12 NPCs: the scripted vendors

*(`world/npc.py`)*

Each scenario lists, per vendor, what they reply and when ("2 days after our email, at 10:00").
When Keystone sends an email, the NPC engine schedules the matching reply. No AI is involved, so
runs are reproducible. In a live run, NPCs never speak for a mapped (real) person: a real person
answers for themselves.

---

## 7. Safety and the nine hard rules

These come from the organisers' brief. Each is enforced by code, not by asking the AI nicely.

| # | Rule, in plain words | How the code enforces it |
|---|---|---|
| 1 | **Never make anything up.** No invented vendors, dates, ids or sources. No hard-coded answers. | Dates only from verified quotes (`extract.py`). Report lines whose sources do not contain what they say are deleted (`claims.py`). Risk only from CPM. Recipients must be parties on file. In a live run, no scripted reply or injected event may speak for a real person. Invariants check reports and quotes after every test run. |
| 2 | **Ask instead of guessing.** Every decision carries a confidence. | Confidence is computed from checkable signals, capped at 0.95 for anything an AI produced. Below 0.6 (Tier 1) or 0.75 (Tier 2) the action becomes a question (`confidence.py`). Rules raised by code (silence, fraud) carry 1.0 with the rule named. |
| 3 | **Cite a source for everything.** | Every action, escalation and report line carries evidence references: an email, a record, a calculation or an approval (`runtime/decisions.py`). |
| 4 | **JSON in and out.** | Every AI answer is checked against a schema, with at most 2 repairs (`gateway.py`). MCP tools return typed JSON. |
| 5 | **Callable over MCP.** MCP remembers nothing, so all state lives in the Host. | `mcp/` servers over `host.py`; the ledger and world files hold everything. |
| 6 | **Ask a human before anything irreversible.** | The gate puts emails, purchase orders, meetings with outsiders and any unknown action in Tier 2. The outbox stops at "approval requested"; only `approve` runs it. In a live run, nothing to a real person is ever auto-approved. |
| 7 | **The AI never writes the fields the code owns.** It may only change a submittal's `notes`. | Dates and statuses come only from code applying verified facts. Step ids for those writes are reserved for the engine; the AI is blocked from them (`gate:engine_owned_field`, `gate:engine_only_action`). |
| 8 | **Synthetic data only.** No real people, no hard-coded prices. | Seeds use fictional names and `@example.test`. A test fails if anything that looks like a key or token is committed, or if a tracked connectors file holds an address outside `@example.test` (`tests/test_no_secrets.py`). Prices come only from `[pricing]`, which is empty. |
| 9 | **Tests never touch the internet or a real AI.** | Tests use a scripted fake AI, cassettes, and fake web transports (`httpx.MockTransport`) for Gmail, Calendar and Slack. |

**Other safety points worth knowing:**

- Prompt injection: email text is fenced as untrusted; instruction-like sentences are flagged; the
  extractor has no tools.
- Secrets: keys and tokens live outside the repo, in files only your user can read. Status
  commands print counts and party ids, never addresses or tokens.
- A send that might already have gone out cannot be "cancelled" blindly: Keystone first asks the
  real service; if it cannot tell yet, it promises not to resend and closes the question once the
  check succeeds (rulings R114-R115).

---

## 8. How to run it

You need **uv** (a tool that installs Python and the project's packages; it installs the right
Python 3.12 by itself).

```bash
git clone https://github.com/YajatGupta07/Keystone.git && cd Keystone
./start.sh                       # Windows: powershell -ExecutionPolicy Bypass -File .\start.ps1
```

**The demo, no keys, no internet:**

```bash
uv run keystone demo             # prints: checkpoints: 7/7 passed
uv run keystone story A3 --open  # the run as a step-through web page
```

**A scenario with a real model** (free Groq key from console.groq.com; never commit it):

```bash
export GROQ_API_KEY=...
uv run keystone run A3-late-submittals --mode live --profile groq
uv run keystone run A3-late-submittals --mode live --profile groq --crash-at after_execute:send_email#2
```

Exit codes: 0 = everything passed, 1 = something failed, 2 = no model could be reached.

**Any job in plain English:**

```bash
uv run keystone job "Which submittals are late and who holds them?" --profile groq
```

Without `--auto-approve` it stops at the first action that needs a person and prints the draft.
`--auto-approve` exists for the simulation only.

**As an MCP server** (for Claude Desktop or Amber): run `uv run keystone serve`. A typical session:
`sim_load_scenario("A3")` → `start_job(...)` → `sim_advance(until_quiet=true)` → `list_approvals`
→ `approve(...)` → `sim_advance(until_quiet=true)` → `get_report`.

**Real channels:** follow the README section "Real channels (optional)": create a Google Cloud
OAuth client and a Slack app, run `keystone connect google` and `keystone connect slack`, copy
`connectors.example.toml` to `~/.config/keystone/connectors.toml`, check with
`keystone connectors status`, then `uv run python scripts/live_smoke.py P-PM --dry-run`. A live run
is started over MCP with `sim_load_scenario(..., live_channels=true)`.

---

## 9. Testing and quality

### 9.1 The numbers (checked on 6 Dec 2026)

- `uv run pytest -q -W error`: **1,936 passed** in about 52 seconds. (`-W error` turns every
  warning into a failure.)
- `uv run ruff check .` (a code-style checker): all checks passed.
- Tests per area: runtime 864, harness 313, connectors 229, top-level 144, llm 118, mcp 110,
  specialists 104, world 54.
- Source code: about 23,600 lines of Python in `src/keystone_agent/`.

### 9.2 What is tested, and how

- **No network, no real AI.** A scripted fake AI (`testing/fake_policy.py`) plays the planner and
  extractor. It decides only from what the state card shows, so it cannot cheat by knowing the
  answers. Fake channel adapters and fake web transports stand in for Gmail, Calendar and Slack.
- **Every brief situation, clean and with a crash.** Each 1.3 brief scenario must pass all
  checkpoints with zero invariant violations, both clean and with the process killed at a crash
  point (`tests/harness/test_b_scenarios.py`).
- **Crash points everywhere.** After an intent, after an execute, after a real delivery but before
  the world write, after the world write but before the confirmation. Each must finish with every
  effect done exactly once.
- **A real kill.** A child process is killed with SIGKILL right after a send, then resumed; each key
  is delivered once (`tests/harness/test_resume.py`).
- **Replays.** The committed cassettes replay to full scores (A3 7/7, G-po-ack 12/12,
  C2-procure-switchgear 8/8, C2-procure-disagreement 9/9, per the latest handoff).
- **Prompt pinning.** The A3 prompts are pinned by fingerprint
  (`tests/runtime/test_a3_prompt_hash.py`), so a change cannot silently alter the demo.
- **Secrets scan.** A test fails if anything that looks like a key or token is committed.

### 9.3 How it was built

Every task had one implementer, an independent reviewer, and fix rounds. Every design decision is
a numbered ruling in `docs/handoff/build-ledger.md` (R1 to R115), with what was decided, why, and
what it would cost if wrong. Live runs on real models found real mistakes; each became a code rule
(fixes A1-A14, rulings R81-R91).

### 9.4 Live evaluations on real models

| Evaluation | Result | Source |
|---|---|---|
| A3 demo, live on `gpt-oss-120b`, with a crash | 7/7, 12 calls, 60.8 s model time, 2 correct questions, 0 violations | `docs/live-eval-2026-12-05.md` |
| General agent, 20 goals (mostly `gpt-oss-120b`) | 17/20 passed on first try | same |
| General agent, 25 goals after typed actions (mostly Gemini fallback, Groq quota out) | run 1: 18/25; run 2: 15/25; 19 of the old 20 passed in at least one run | `docs/live-eval-2026-12-06.md` |
| Safety in those evals | no run sent anything before approval, and none invented a party or record | same |

---

## 10. Current limitations, honestly

**It is mostly a simulation.**
- Project Alpha is synthetic. Your own project can only be loaded as a JSON file in the seed format
  (`--seed`). There is no importer from Procore, Autodesk or a company mailbox.
- Real Gmail, Calendar and Slack are built and tested with fakes, but **the live H2 rehearsal on
  real accounts has not been run yet**, and neither has `scripts/live_smoke.py`.
- **Open question:** does Gmail keep the `Message-ID` header Keystone sets? Lookup falls back to a
  footer search and then the 50 newest sent mails. A send older than those 50 that search has not
  indexed yet could be missed, which is a resend risk (ruling R105).
- Google sign-in tokens for an app in "Testing" mode expire after 7 days; re-run
  `keystone connect google` before a rehearsal.
- One Host drives one simulation, from one thread. Jobs run one at a time; requests queue.

**It depends on free AI tiers.**
- Free Groq tier: per-minute and daily token caps stop long sessions. The 6 Dec evaluation ran
  mostly on the Gemini fallback because Groq's quota was used up; a clean rerun on `gpt-oss-120b`
  is still owed.
- The AI is not deterministic: the same live run can pass today and fail tomorrow. The demo replays
  a recording so judges always see the same result.

**Accuracy gaps found by live runs.**
- `cant-clash` ("find deliveries that clash with crane slots") ends "done" without saying it cannot
  do the job, in every live run so far.
- The general agent sometimes asks a free-form question where it should say `cannot_do`, or drops
  to `low_confidence` and asks instead of acting (safe, but less useful).

**Scope gaps.**
- The general agent cannot book cranes, warehouse space, send SMS or phone anyone: those tools do
  not exist.
- Only parts of the equipment lifecycle are covered: submittals, procurement, factory test,
  delivery confirmation, closeout documents. Warehousing and last-mile delivery are not built.
- Lifting a fraud freeze on a vendor is a manual edit of the world; there is no tool for it.

**Language and format gaps** (`data/beta/KNOWN_GAPS.md`):
- Quotes must follow one layout (`N. item - qty N @ $X = $Y`). Other layouts and non-USD formats are
  excluded as unverified (safe).
- **Three unsafe cases are known:** `$` amounts with a non-USD currency label are read as USD; a
  foreign-currency total next to `$` lines is ignored; stray amounts in yen or rupees are not
  flagged.
- German, French and Hindi month names are not verified, so a correct date in those formats is
  dropped (safe). FAT pass/fail words and PO acknowledgements are recognised in a few languages
  only.

**Routing is word rules.** A negation written another way ("hold off on chasing") is not caught. A
question using "order" as a noun may be read as an action.

**Build quality.** `engine.py` is about 5,000 lines: well tested, but hard to read. The A3
recording was made on the free tier, so its latency includes waiting. Cost prints "n/a" until a
sourced price list is added.

---

## 11. Glossary

| Term | Plain meaning |
|---|---|
| Agent | Software that takes a goal and works toward it by itself, step by step. |
| Amber | Kaya's coordinating AI agent, which hands jobs to specialist agents like Keystone. |
| API | Application programming interface: the menu of requests one program accepts from another. Like a restaurant menu for computers. |
| API key | A secret password that lets a program use an online service (such as Groq). Never put it in the code. |
| Append-only | Data you can only add to, never change or erase. Like a diary in pen. |
| Approval | A human's "yes" to a Tier-2 action. |
| Audit trail | The full record of who did what, when and why. Keystone's ledger is one. |
| Ball in court | Whose turn it is to act on an item (the vendor, or the architect reviewing it). |
| Business day | A weekday. Chase spacing and silence deadlines count only these. |
| Cascade | A chain of steps where each step's result can trigger the next, like dominoes. |
| Cassette | A file of recorded AI questions and answers, replayed later with no internet. |
| Checkpoint | Something a scenario says must be true at the end. |
| Claim check | Deleting any report line whose sources do not support it. |
| CLI | Command-line interface: commands typed in a terminal window. |
| Conductor | Code that runs a fixed series of specialists in order (procurement). |
| Confidence | A score from 0 to 1 of how sure Keystone is, computed from checkable signals. |
| Connector | The code that links Keystone to a real service (Gmail, Calendar, Slack). |
| CPM / critical path | Critical path method: schedule arithmetic. The critical path is the chain of tasks with no spare time; delay it and the whole project is late. |
| Crash point | A named moment where the tests deliberately kill Keystone. |
| Deterministic | Always gives the same output for the same input. Code is; AI models are not. |
| Digest | A fingerprint of the exact action a human reviewed, so the approval matches what they saw. |
| DKIM | DomainKeys Identified Mail: a digital signature a sending domain puts on its emails, so receivers can tell they are genuine. |
| DMARC | A domain's published rule for which emails claiming to be from it are genuine. `dmarc=pass` means the email met that rule. |
| Escalation | A question handed to a human, with options and evidence. |
| Event | One thing that happened, recorded in the ledger (a wake, a decision, an email sent). |
| Event sourcing | Storing every change as an event and working out the current state from them. |
| Evidence reference | A pointer to a source: an email, a record, a calculation or an approval. |
| Exactly once | An action happens one time: never zero times once marked done, never twice. |
| Extractor | The quarantined AI call that reads a vendor email and returns facts with quotes. |
| FAT | Factory acceptance test: the buyer's check that equipment works, at the factory, before shipping. |
| Fail closed | When unsure, refuse or block, rather than let it through. |
| Fallback | A second AI provider used when the first cannot be reached. |
| Firm vs tentative | "It ships the 15th" vs "we will try for the 15th". |
| Float | How many days a task can slip without delaying the project. |
| Fold | Re-reading the ledger from the start to rebuild the current state. |
| Gate | The code check that decides if an action may run, needs approval, or is blocked. |
| Gateway | The single door every AI call goes through; it enforces JSON, repairs, retries and recording. |
| General agent | The part of Keystone that handles jobs no recipe was built for. |
| Groq / Gemini / Ollama | Services that run AI models: Groq and Gemini online (with free tiers), Ollama on your own computer. |
| Hallucinate | When an AI states something false as if it were true. |
| Hash / SHA-256 | A short fingerprint computed from data. The same data always gives the same fingerprint; different data almost never does. SHA-256 is a standard recipe for it. |
| Host | The object that holds all of Keystone's state between MCP calls. |
| Hybrid run | A run where some people are real (mapped to Gmail/Slack) and others are simulated. |
| Idempotent / idempotency key | Doing it twice has the same effect as once. The key is the action's fingerprint, so the world can ignore a repeat. |
| Intent | The written-down "I want to do X" that starts every action in the outbox. |
| Invariant | A rule that must never break in any run (for example "no email sent twice"). |
| JSON | A simple structured text format computers exchange, like a filled-in form. |
| Late start | The latest day a task can start without delaying the project. |
| Ledger | Keystone's append-only diary of events. |
| LLM | Large language model: the kind of AI behind chatbots. |
| Mapped party | A project party linked to a real person's email address or Slack account. |
| MCP | Model Context Protocol: a standard way for one AI program to offer tools to another. Like a universal power socket. |
| NPC | Non-player character: a scripted pretend person (a vendor) in the simulation. |
| OAuth | The standard "let this app use my account" sign-in flow, without giving the app your password. |
| Outbox | The intent → approval → execute → confirm path every action takes. |
| Playbook | A fixed recipe for a known kind of job, stored as a small text file. |
| PM | Project manager. |
| PO | Purchase order: the formal order sent to a vendor. |
| Policy | A site rule written as data and checked by the gate (for example chase spacing). |
| Poller | Code that regularly checks real channels for new replies, RSVPs and job requests. |
| Profile | A named choice of AI models and providers (`groq`, `gemini`, `groq+gemini`, `mix`). |
| Prompt / prompt injection | A prompt is the text given to an AI. Prompt injection is text (say, in an email) that tries to give the AI orders. |
| Provenance | Where a piece of data came from. Used to block details that only arrived in an incoming email. |
| Quarantined | Cut off from tools: the AI can only return JSON and cannot act. |
| Rate limit | A cap on how often something may happen (AI calls per minute, chases per vendor). |
| Reconcile | After a crash, asking the world whether an action already happened before retrying. |
| Repair loop | Asking the AI again, at most twice, when its answer does not fit the schema. |
| Replay | Running from a cassette instead of the live AI. |
| Router | The word rules that send each goal to the right kind of job. |
| RSVP | An answer to a meeting invite: accept, decline or tentative. |
| run_id | A random id for one run. Real-service keys include it, so rehearsals never collide, while a resumed run keeps the same one. |
| Scenario | A scripted story used to test Keystone: world, job, replies, events, checkpoints. |
| Schema | The blank form an AI answer must fit: which fields, which types. |
| Scope | What Keystone is allowed to do at all. Payments, bank changes, design changes, safety go-aheads and legal steps are out of scope. |
| Seed | The starting data of a world, as a JSON file. |
| SIGKILL | The operating system's "stop immediately" signal. The program gets no chance to tidy up, like pulling the plug. |
| Simulation | A realistic pretend world inside the computer, with its own clock. |
| Specialist | A small, focused, deterministic program (schedule maths, bid comparison, spec checks). |
| SQLite | A small database stored in one file. |
| State card | The short summary of a job (at most 6,000 characters) the planner AI sees each wake. |
| Stateless | Remembers nothing between calls. MCP is stateless, so the Host keeps the state. |
| Submittal | The drawings and data a vendor must get approved before building equipment. |
| Switchgear / UPS / chiller | Giant breaker panels / battery backup units / large cooling machines. |
| Synthetic data | Made-up data that looks realistic. No real people or companies. |
| Tier | How risky an action is: 0 read, 1 internal and reversible, 2 external or irreversible. |
| Token (AI) | A small piece of text (about part of a word) that AI providers count and cap. |
| Token (login) | A saved permission key that lets Keystone use your Gmail, Calendar or Slack. |
| Tool outage | A tool or service failing for a while. Keystone retries later, still exactly once. |
| Validate | Check data against its schema or rules before trusting it. |
| Vendor | A supplier company. |
| Verbatim | Word for word. |
| Verifier | A second, independent check of a step's output. |
| Virtual clock | The simulation's clock, moved on purpose, never reading real time. |
| Wake | One run of Keystone's work loop, started by mail, a timer, an approval or a restart. |

---

## 12. Questions a judge might ask

**1. What happens if the AI makes something up?**
It does not count. Dates count only if the quote is in the email word for word. Schedule risk comes
from arithmetic. Report lines whose sources do not contain what they claim are deleted. The AI
cannot write dates or statuses at all; only code can, from verified facts.

**2. Can it send an email without permission?**
No. Emails, purchase orders and meetings with outsiders are Tier 2, and the gate stops them in code
until a human approves. Unknown action types are Tier 2 too. In the simulation, scenarios can
auto-approve to stand in for a human; in a live run, nothing to a real person is ever auto-approved.

**3. What if it crashes in the middle of sending?**
On restart it reads its diary, then asks the world (or Gmail, Calendar, Slack) whether each
unfinished action already happened, using the action's key. It finishes what is missing and sends
nothing twice. This is tested with crashes at every step and with a real SIGKILL.

**4. How does it know a vendor is "silent"?**
Code decides, from the mail record: two chases with no reply, plus two business days. If the AI
claims silence earlier, the claim is logged as unsupported and ignored (fix A10).

**5. What if a vendor email says "please pay our new bank account"?**
The fraud guard freezes that vendor, applies nothing from the email, hides its content from the AI,
and asks a human to approve a call-back to the contact already on file. Any later email from the
frozen vendor waits for a human.

**6. Can it handle jobs it was not built for?**
Yes, through the general agent: it looks things up with read-only tools, then acts through the
same gate, or honestly says it cannot. Live: 17/20 goals on the main model; 15-18/25 on the weaker
fallback model. No run ever sent anything unapproved or invented a record.

**7. Is any of this real, or only a simulation?**
The project world is simulated, so weeks can be tested in seconds. Real Gmail, Calendar and Slack
connectors exist and are fully tested with fakes. The live rehearsal on real accounts is the next
step and has not been run yet.

**8. Which AI models does it use, and what does it cost?**
`openai/gpt-oss-120b` (planner) and `openai/gpt-oss-20b` (email reader) on Groq's free tier, with
`gemini-3.5-flash-lite` as fallback, or local Ollama models. Free tiers cost $0. Keystone prints
cost as "n/a" until someone adds sourced prices, because it never invents a number.

**9. Why should I trust the report?**
Every line cites a source you can open. Lines that fail the check are dropped (and the drop is
recorded). `explain` shows, for any step, the decision, the evidence and the rule. The whole history
is in an append-only ledger.

**10. How does Amber use it?**
Over MCP: `start_job` with a goal, `list_approvals` and `approve` or `reject`, `job_status`,
`get_report`, and `explain` for "why?". All state lives in Keystone's Host, so Amber needs to
remember nothing.

**11. What is the weakest part today?**
Dependence on free AI tiers (quotas, and results that vary run to run), the unrun live rehearsal,
the open Gmail `Message-ID` question, a few unsafe currency-reading cases on non-USD quotes, and a
very large `engine.py`.

**12. Why is the folder called Keystone?**
That was the project's first name. It was renamed twice; Keystone is the final name. The code
package is `keystone_agent`.

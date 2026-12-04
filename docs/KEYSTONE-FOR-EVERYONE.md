# Keystone for everyone

A plain-language guide to what Keystone is, how every part works, where it falls short, how to set
it up on a new laptop, and why it fits the Kaya AI Grand Challenge. No prior knowledge assumed.
Hard words are in **bold** the first time and explained in the glossary at the end.

State of the code: branch `main`, 6 Dec 2026 (after the accuracy pass, ledger rulings up to R91).

---

## 1. The problem, in one story

A data center is being built. It needs huge electrical equipment: **switchgear** (giant breaker
panels), generators, chillers, **UPS** units (battery backup). Each one is ordered months ahead
from a vendor (a supplier company).

Before a vendor may build anything, it must send drawings and data sheets for approval. That package
is a **submittal**. If a submittal is late, the factory starts late, the equipment arrives late, and
the electricians standing on site with nothing to install cost the project a fortune.

So somebody on the project (a **project manager**, "PM") spends weeks doing dull, careful work:

- emailing five vendors "where is your submittal?";
- waiting days for answers, which are often vague ("we'll *try* for the 15th");
- re-checking the schedule each time a date moves;
- following up again, but not too often (sites have rules about how often you may chase);
- telling the boss which items now threaten the schedule, and why.

This work is slow, takes **days to weeks**, is easy to drop when you are busy, and one mistake
(an email sent twice, a wrong date written down, a fraudulent "please pay our new bank account"
email believed) is expensive.

**Keystone is a software agent that does this job for weeks on end, on its own, without ever
doing the same thing twice, and asks a human before anything that cannot be undone.**

---

## 2. What Keystone does, as a user sees it

You give it a job in plain English, for example:

> "Chase the late submittals for Project Alpha and tell me which ones put the schedule at risk."

Then Keystone:

1. Reads the project records and finds the five late submittals.
2. Drafts a chase email to each vendor and **asks you to approve** each one (sending an email
   cannot be undone, so it never sends without a yes).
3. Sends the approved emails, exactly once each.
4. Waits. Days pass (in a simulation, see section 4). Vendors reply, some clearly, some vaguely,
   some in Spanish, some not at all.
5. Reads each reply, pulls out only facts it can prove word-for-word from the email (a promised
   date, and whether it is firm or "tentative"), and updates the records.
6. Re-computes the schedule: does this date still let the equipment arrive in time?
7. Chases the silent vendors again, respecting the site's rules ("at most one email per vendor
   every 3 business days").
8. After two unanswered chases, stops chasing and **asks you** what to do ("call them? ask someone
   else? accept the delay?").
9. Writes a final report where every line names its source. Real output from a live run:

   - S-262300-01: Volta Switchgear Co. promised 2027-01-15 (firm).
   - S-262300-01 is at risk: the firm vendor date puts it on site 2027-02-14, after A110's late
     start 2027-02-10 (4 days late).
   - S-263353-01: schedule risk unknown, no vendor date yet; A140 must start by 2027-02-19.

If the computer running Keystone crashes in the middle of all this, you restart it, and it carries
on exactly where it stopped, without re-sending a single email.

It also handles other jobs: placing a purchase order with the best compliant bid (and refusing
when it is over your budget), watching a **factory acceptance test** and re-planning when it fails,
chasing purchase-order acknowledgements and closeout documents, answering questions ("which
submittals are late and who holds them?"), and, for jobs nobody built a recipe for, a careful
**general agent** that reads what it needs and either does the job, asks for approval, or honestly
says "I cannot do this, here is why".

---

## 3. The big ideas (read these first)

These six ideas explain almost everything else.

### 3.1 The model suggests, the code decides what is true
Keystone uses a **large language model** (LLM, the kind of AI behind chatbots) to *plan*: "what
should I do next?", "what does this email say?". But an LLM can be wrong or make things up
(**hallucinate**). So every fact the model reports is checked by ordinary code before it counts:

- A date from an email counts only if the exact words appear in the email (a **verified quote**).
- "Is this item at risk?" is never the model's opinion. A schedule calculator (the **critical
  path method**, CPM) works it out with arithmetic.
- "This vendor is silent" counts only if the mail record shows the chases and no reply (A10).
- A report line is deleted if its cited source does not contain what the line claims (the
  **claim check**).

### 3.2 Everything is written in a diary that is never erased
Every step Keystone takes is appended to a **ledger**: a log that is only ever added to, never
changed. "Decided to chase Volta", "asked for approval", "approved", "sent", "Volta replied",
"applied date 2027-01-15"... The job's current state is not stored anywhere else; it is *worked
out* by re-reading the ledger from the top (this re-reading is called a **fold**). This style is
called **event sourcing**. Why it matters: after a crash there is nothing to repair. Keystone just
re-reads the diary and knows exactly where it was.

### 3.3 Never do the same thing twice
Each outside action (like an email) gets a unique fingerprint, an **idempotency key**, built from
what the action is. The outside world remembers the fingerprints it has already seen and ignores
a repeat. And before retrying after a crash, Keystone first *asks the world* "did this already
happen?" (**reconcile**). Together this gives **exactly-once** behaviour.

The path every action takes is the **outbox**:
**intent** (write down "I want to do X") → **approval** (a human says yes, if needed) →
**execute** (do it, with the fingerprint) → **confirm** (write down "done").

### 3.4 Ask a human before anything that cannot be undone
Every action has a **tier**:

| Tier | Example | Rule |
|---|---|---|
| 0 | read a record | just do it |
| 1 | update a note on a record | do it, logged |
| 2 | send an email; anything unknown | stop and wait for a human's approval |

This check is the **gate**. It is code, not a request to the model, so the model cannot talk its
way past it.

### 3.5 When unsure, say so
Every decision carries a **confidence** score from 0 to 1, computed from checkable signals (did
the ids appear verbatim? is the email recent?), and capped at 0.95 for anything model-made.
Below a threshold (0.6 for Tier 1, 0.75 for Tier 2) the action becomes a question to a human
(an **escalation**). The judges' rule: "not sure, check with a human" beats a confident wrong
answer. Keystone is built around that rule.

### 3.6 Time is simulated
Real vendors take days to answer. To test weeks of work in seconds, Keystone runs inside a
**simulation**: a fake but realistic project ("Project Alpha") with a fake clock, fake mailboxes
and scripted fake vendors (**NPCs**) who reply late, vaguely, in Spanish, or not at all. A
**scenario** file describes one such story and the **checkpoints** that must come true (for
example "S-263353-01 escalated as vendor-silent"). All names and addresses are made up
(`@example.test`).

---

## 4. The parts, one by one

Think of Keystone as a small company:

```
 You / Amber (Kaya's agent)
        │  plain-English job, approvals
        ▼
 ┌──────────────── KEYSTONE ────────────────┐
 │ Router ─► the right "department"         │
 │ Engine (the manager who wakes up)        │
 │ Planner model / General agent (thinkers) │
 │ Specialists (calculators, readers)       │
 │ Trust layer (checkers)                   │
 │ Gate + Outbox (the mailroom with a lock) │
 │ Ledger (the diary)                       │
 └──────────────────────────────────────────┘
        │ reads records, sends mail
        ▼
 Project Alpha WORLD (simulated records, mail, vendors, clock)
```

### 4.1 The world (`src/keystone_agent/world/`)
The pretend project: parties (vendors, the architect), equipment, submittals, schedule activities,
purchase orders, quotes, mail. Stored in a small database file (`world.db`, **SQLite**) and also
event-sourced. The scripted vendors live here (`npc.py`). Keystone talks to it only through
**tools** (`read`, `search`, `mail_send`, ...), the same way it would talk to real systems.

### 4.2 The engine (`runtime/engine.py`) — the manager
Keystone does not run all the time. It sleeps and is woken up (a **wake**) by a reason: a new
email arrived, a timer went off, a human approved something, or it just restarted. Each wake is one
complete, safe unit of work:

1. **Reconcile**: finish or check anything half-done before a crash.
2. **Read new mail** through a quarantined reader (4.5).
3. **Apply** verified facts to the records.
4. **Compute risk** with the schedule calculator.
5. **Escalate** what the code's own rules say must be escalated (silent vendors, fraud signs).
6. **Ask the planner** what to do next.
7. **Push every action** through the gate and outbox.
8. **Write the report** when the job is done, or decide when to wake next.

A marker `wake_end` is written at the end of each wake, so a wake that died halfway is detected.

### 4.3 The router (`runtime/jobspec.py`) — the receptionist
Reads the goal and sends it to the right department, using plain word rules (not AI):

| If the goal... | It goes to... |
|---|---|
| asks for something forbidden (payments, bank details, legal, safety) | refused before any AI call (`scope.py`) |
| asks to watch/track a factory test | the **FAT watch** |
| asks to buy/order a package | the **procurement conductor** |
| matches a known recipe (a **playbook**) | that exact recipe |
| is a question with no action verb | the read-only general agent (A5) |
| is about late submittals | the submittal planner |
| fits nothing | the **general agent** |

### 4.4 The thinkers
- **Submittal planner** (`runtime/planner.py`): each wake it gets a compact summary of the job,
  the **state card** (max 6,000 characters; the least urgent items are trimmed first, A6), and
  answers in strict **JSON** (a structured text format) with actions, waits, escalations, report.
- **General agent** (`runtime/general.py`): for unfamiliar jobs. It may look things up in up to 4
  rounds of read-only tool calls, then must decide: act (through the same gate), ask, or give up
  honestly with `cannot_do`.
- **Procurement conductor** (`runtime/procure.py`): a fixed pipeline of specialists: find vendors
  → compare bids → spec check → reconcile disagreements → draft order → watch delivery. A budget or
  date written in your goal beats the stored one (A2); an unclear one ("between $100k and $200k")
  makes it ask instead of guess.

### 4.5 The specialists (`src/keystone_agent/specialists/`)
Small experts that the engine calls:
- `cpm.py`: the schedule calculator (critical path, **float**, **late start**, risk).
- `extract.py`: reads a vendor email with a small AI model, *in quarantine*: it may only return
  facts with quotes that are then checked word-for-word against the email. Also tells **firm**
  dates from **tentative** ones ("we will try for...").
- Procurement helpers: `find_vendors`, `compare_bids`, `spec_check`, `reconcile`.

### 4.6 The trust layer (`runtime/`) — the checkers
| File | Plain meaning |
|---|---|
| `claims.py` | every report line must point at a real source that says what the line says |
| `confidence.py` | turns checkable signals into a 0–1 confidence; thresholds per tier |
| `provenance.py` | a new email address, bank account or amount that only appeared in an incoming email may not be used in an outgoing action (anti-fraud) |
| `scope.py` | refuses jobs Keystone must never do |
| `policy.py` | site rules, e.g. "max 2 chases per vendor per item per 30 days", checked in the gate |
| `freshness.py` | an approval is for the world as it was; if the vendor wrote again before sending, the approval is voided and the job re-plans |
| `explain.py` | answers "why did you do that?" for any decision |
| fraud guard (in engine) | an email asking to change bank details freezes that vendor, is hidden from the planner, and a human is asked to call back the known contact |

### 4.7 The model gateway (`src/keystone_agent/llm/`)
One door for every AI call. It:
- forces JSON answers that match a **schema** (a strict template), and asks again up to 2 times if
  the answer is broken (the **repair loop**);
- rotates between several API keys and, on the `groq+gemini` profile, falls back to Gemini when
  Groq runs out of quota;
- treats Groq's `tool_use_failed` error as a broken answer to repair, not an outage (A11);
- can **record** every call into a **cassette** file and **replay** it later with no internet and
  no key. That is how the demo runs for free and gives identical results every time.

### 4.8 The interfaces
- **CLI** (command line): `keystone demo`, `keystone run`, `keystone job`, `keystone story`, ...
- **MCP servers**: **MCP** (Model Context Protocol) is the standard plug that lets one AI agent
  call another's tools. Keystone offers three servers: `keystone` (start a job, list approvals,
  approve, get report, explain, plus simulation controls for judges), `alpha-world` (the project
  records) and `specialists`. This is how Kaya's agent **Amber** would hire Keystone.

### 4.9 The test harness (`src/keystone_agent/harness/`, `tests/`)
About 1,480 automatic tests, run with no internet and no real AI (a scripted fake model is used,
only in tests). Plus 40+ scenarios, each run clean and with a crash injected at a chosen moment,
checked against checkpoints and **invariants** (rules that must never break, like "no email sent
twice", "no report line without a source").

---

## 5. What the accuracy pass added (5–6 Dec)

Live runs on the real model exposed mistakes; each became a rule in code:

| Fix | What it stops |
|---|---|
| A1 | jobs nothing fitted were refused; now the general agent tries them |
| A2 | a budget in your goal was ignored |
| A3 | after a restart, you were asked about an email already sent |
| A4 | the report did not say *why* an item was at risk, or by when a silent vendor matters |
| A5 | questions were treated as orders |
| A6 | when the state card was too long, the newest (often most urgent) items were cut |
| A10 | the model called a vendor "silent" who had replied, or too early |
| A11 | one odd Groq error stopped a job as if the service were down |
| A12 | you were asked "revise or cancel?" for an exact repeat of a sent email |
| A13 | the model kept waiting forever after everything was resolved; now the engine closes the job and writes the report |
| A14 | you were asked twice about the same silent vendor |

Result: the demo scenario passes 7/7 on a live run *and* with a crash, asks you exactly the 2
questions that matter, and writes a complete, sourced report. Details:
`docs/live-eval-2026-12-05.md`.

---

## 6. Current limitations (honest list)

**Scope**
- It is a simulation. There are no connectors to real email, Procore or Autodesk yet; your own
  project can only be loaded as a JSON file in the seed format (`--seed`).
- The general agent can read anything and send emails (with approval), but cannot book cranes,
  warehouse space, send SMS or phone anyone: those tools do not exist.
- Kaya's six equipment phases are only partly covered (procurement, production/FAT, delivery
  watch, closeout documents); warehousing and last mile are not built.

**Accuracy**
- The AI is not deterministic: the same live run can pass today and fail tomorrow. The demo uses
  a recorded run so judges always see the same result.
- General-agent eval: 17 of 20 goals pass on the first try. One open failure: "Find deliveries
  that clash with crane slots" ended "done" with no question, though there is no crane-slot data.
- Quotes in currencies other than USD are refused (A7, deferred). English-centred word lists for
  dates, acknowledgements and test results (A8, deferred), though the reader does handle Spanish
  emails.
- The router uses word rules: a question containing "order" or "record" as a noun may be treated
  as an action.

**Running costs and limits**
- Free Groq tier: a daily token cap stops long sessions. Several keys only help if they come from
  different Groq accounts. `--profile groq+gemini` falls back to Gemini.
- Cost per run is printed as "n/a (unpriced)": Keystone never invents a price, and no price list
  with a source has been added to `keystone.toml` yet. The Devpost asks for cost per run.
- The no-key demo replays only Groq recordings.

**Build quality**
- `engine.py` is very large (~4,500 lines); it works and is well tested but is hard to read.
- Outgoing emails are generic ("Dear Vendor") rather than addressed to the named contact.
- Unfreezing a vendor after a fraud alert is a manual edit.

**Security**
- An old Groq API key was once committed (in `.gitignore`, commit `6a4d8f4`). It is not in the
  current files; it must be revoked in the Groq console. A test now fails if any key-like string
  is committed again.

---

## 7. Setting it up on a new laptop

### 7.1 What you need
- **git** (to download the code). On macOS: `xcode-select --install`.
- **uv**, a Python package manager. It installs the right Python (3.12) by itself.
  - macOS/Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh` (or `brew install uv`)
  - Windows: `powershell -c "irm https://astral.sh/uv/install.ps1 | iex"`
- Access to the GitHub repo `YajatGupta07/Keystone` (it is private: ask Yajat for an invite).
- Optional: a free Groq API key (console.groq.com) and/or a Gemini key (aistudio.google.com) for
  live runs. Not needed for the demo.

### 7.2 Download and install
```bash
git clone https://github.com/YajatGupta07/Keystone.git
cd Keystone
uv sync                          # creates .venv and installs everything from uv.lock
```

### 7.3 Check it works (no key, no internet needed)
```bash
uv run pytest -q -W error        # all tests should pass
uv run keystone demo             # replays the recorded A3 run: "checkpoints: 7/7 passed"
uv run keystone --help           # every command
```

### 7.4 Run with a real AI model
Put keys in your shell, **never in a file inside the repo**:
```bash
export GROQ_API_KEYS=key1,key2   # one or more Groq keys, comma-separated
export GEMINI_API_KEY=...        # optional fallback
```
To keep them across terminal sessions, add those lines to `~/.zshrc` (macOS) or `~/.bashrc`.

Then:
```bash
# the demo scenario, live
uv run keystone run A3-late-submittals --mode live --profile groq+gemini

# the same, but kill the agent after the 2nd email and restart it
uv run keystone run A3-late-submittals --mode live --profile groq+gemini --crash-at after_execute:send_email#2

# any job in plain English
uv run keystone job "Which submittals are late and who holds them?" --profile groq+gemini

# see a finished run as a step-by-step HTML story
uv run keystone story A3 --open
```
Exit codes: 0 = all checkpoints passed, 1 = something failed, 2 = no model reachable.

No internet keys at all? Install **Ollama** (a local AI runner) and the default `keystone.toml`
uses `qwen3:14b` / `qwen3:8b` on your machine (large downloads, several GB).

### 7.5 Use it from Claude Desktop or another agent (MCP)
Add to `claude_desktop_config.json` (use your own absolute path):
```json
{"mcpServers": {
  "keystone":    {"command": "uv", "args": ["run", "--directory", "/path/to/Keystone", "keystone", "serve"]},
  "alpha-world": {"command": "uv", "args": ["run", "--directory", "/path/to/Keystone", "keystone", "serve-world"]}
}}
```
Then ask the assistant to: `sim_load_scenario("A3")` → `start_job(...)` →
`sim_advance(until_quiet=true)` → `list_approvals` → `approve(...)` → `get_report`.

### 7.6 Working on the code
- Lint: `uv run ruff check .`
- Never commit to `main` directly; make a branch. Commit after each green task.
- Every design decision is logged as a ruling in `docs/handoff/build-ledger.md`; read the last
  entries before changing behaviour.
- Tests must never call the internet or a real model.

---

## 8. Why it matters, and how it fits the hackathon

### 8.1 The utility
- **Saves a PM's attention, not just time.** The dull chasing, re-checking and remembering run
  by themselves for weeks; the PM only sees the decisions that need a human, each with its reason
  and source.
- **Protects money.** Late long-lead equipment idles crews and delays a data center's opening;
  Keystone states early, with dates, which items threaten the schedule and by how many days.
- **Safe by construction.** It cannot send twice, cannot send without approval, cannot invent a
  date, and catches the classic "new bank details" fraud email.
- **Auditable.** Every action, reason and source is in the ledger; `explain` answers "why?" for
  any step.

### 8.2 Kaya's challenge, rule by rule
Kaya builds AI for construction supply chains, especially data centers; its coordinating agent is
**Amber**, which hires specialist agents. Keystone is entered in **Track 01, challenge 1.3 "Work
that takes days"**, and also touches 1.1 (any job in plain English) and 1.2 (a conductor splitting
a goal across specialists).

| Hackathon rule | How Keystone meets it |
|---|---|
| Callable as an MCP server | three MCP servers; Amber can start jobs, approve, get reports |
| JSON in and out | every AI answer is schema-checked; MCP tools return typed JSON |
| A source for every answer | every report line and action carries evidence; unsourced lines are deleted |
| Confidence, hand off when unsure | computed confidence on every decision; escalations below thresholds |
| Never invent vendors, dates, sources | verified quotes; CPM-computed risk; claim check; synthetic data only |
| Ask before anything irreversible | Tier-2 gate in code |
| Log every action and specialist call | the append-only ledger |
| Resume after a restart without repeating | event sourcing + idempotency keys + reconcile; crash scenarios pass |
| Name models, cost and latency | `openai/gpt-oss-120b` + `gpt-oss-20b` on Groq; every run prints latency; cost "n/a" until a sourced price list is added |
| README with simple setup | README quick start; section 7 above |

### 8.3 Judging criteria
| Criterion (weight) | Keystone's case |
|---|---|
| Accuracy (40%) | live A3 7/7 with and without a crash; general eval 17/20; fixes A1–A14 each came from a real failure |
| Customer value (30%) | a real, expensive, multi-week PM chore, done end to end with a dated risk report |
| Trustworthiness (20%) | the gate, exactly-once outbox, claim check, provenance, fraud guard, `explain` |
| Build quality (10%) | ~1,480 tests, invariants, crash scenarios, a ruling for every design decision |

---

## 9. Glossary

| Term | Meaning |
|---|---|
| Agent | software that takes a goal and works toward it by itself, step by step |
| Amber | Kaya's coordinating AI agent that hands jobs to specialist agents |
| API key | a secret password that lets a program use an online service (e.g. Groq) |
| Approval | a human's "yes" to a Tier-2 action |
| Cassette | a recorded file of AI calls, replayed later with no internet |
| Checkpoint | something a scenario says must be true at the end |
| Claim check | deleting report lines whose sources do not support them |
| CLI | command-line interface: commands typed in a terminal |
| Confidence | a 0–1 score of how sure Keystone is |
| CPM / critical path | the chain of schedule tasks with no slack; a delay on it delays the whole project |
| Escalation | a question handed to a human |
| Event sourcing | storing every change as an event and working out the current state from them |
| Exactly once | an action happens one time, never zero after "done", never twice |
| FAT | factory acceptance test: the buyer checks the equipment at the factory before shipping |
| Float | how many days a task can slip without delaying the project |
| Fold | re-reading the ledger from the start to rebuild the current state |
| Gate | the code check that decides if an action may run, needs approval, or is blocked |
| General agent | the part that handles jobs no recipe was built for |
| Groq / Gemini | online services that run AI models; both have free tiers |
| Hallucinate | when an AI states something false as if true |
| Idempotency key | a fingerprint of an action so the world can ignore a repeat |
| Invariant | a rule that must never be broken in any run |
| JSON | a simple structured text format computers exchange |
| Late start | the latest day a task can start without delaying the project |
| Ledger | Keystone's append-only diary |
| LLM | large language model, the kind of AI behind chatbots |
| MCP | Model Context Protocol, a standard way for AI agents to offer tools to each other |
| NPC | a scripted fake person (vendor) in the simulation |
| OFCI | owner-furnished, contractor-installed equipment: the owner buys it, the contractor installs it |
| Outbox | the intent → approval → execute → confirm path every action takes |
| Playbook | a fixed recipe for a known kind of job |
| PO | purchase order |
| Profile | a named choice of AI models and providers (`groq`, `gemini`, `groq+gemini`, `mix`) |
| Provenance | where a piece of data came from; used to block details that only arrived in an email |
| Reconcile | after a crash, asking the world whether an action already happened before retrying |
| Repair loop | asking the AI again when its answer breaks the template |
| Replay | running from a cassette instead of the live AI |
| Scenario | a scripted story of a project used to test Keystone |
| Schema | a strict template an AI answer must match |
| SQLite | a small database stored in one file |
| State card | the short summary of a job the planner sees each wake |
| Submittal | the drawings and data a vendor must get approved before building equipment |
| Switchgear / UPS | large electrical breaker panels / battery backup units |
| Tentative vs firm | "we will try for the 15th" vs "it ships the 15th" |
| Tier | how risky an action is (0 read, 1 internal update, 2 outside/irreversible) |
| Wake | one run of Keystone's work loop, triggered by mail, a timer, an approval or a restart |

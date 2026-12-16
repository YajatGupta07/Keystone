# Keystone

**A construction job you hand off once, and it sees it through for weeks.**

## What is Keystone

Keystone is a durable, job-owning agent for long-lead data-center equipment, built for the
[Kaya AI Grand Challenge](https://kaya-ai-grand-challenge.devpost.com/), Track 01, Students division. It
covers challenges 1.1 to 1.3, and **1.3 "Work that takes days"** is the lead one. You give it a job in plain English. It plans the
job, emails vendors (after a human approves), reads their replies, updates the submittal log,
computes schedule risk with an exact critical-path model, and reports back. It keeps going across
simulated days (late replies, silence, outages, duplicate mail, being killed and restarted) and
never sends the same email twice. Everything runs inside **Project Alpha**, a synthetic project
world: every vendor, person and address is fictional (`@example.test`).

Live held-out results: [`docs/RESULTS.md`](docs/RESULTS.md).

### Track 01 coverage

| Challenge | What covers it | Evidence |
|---|---|---|
| 1.1 | The [general agent](#the-general-agent-jobs-nothing-else-fits) for jobs no playbook fits (R78, R116) | Routing 34/34 (RESULTS run 8, full world, not held-out); act 5/5 on Groq `gpt-oss-120b` (R116, `docs/handoff/build-ledger.md`); `cant-storage` and `cant-clash` still fail ([Run 10](docs/RESULTS.md#run-10---general-agent-r116)) |
| 1.2 | The `procure_package` conductor; `keystone serve-specialists`; MCP parity, including the general agent and composed plans (R117) | The conductor and specialists notes below; the MCP tools table |
| 1.3 | The brief-coverage table | [1.3 brief coverage](#13-brief-coverage) |

**Short on time?** [`docs/WHY-KEYSTONE.md`](docs/WHY-KEYSTONE.md) is one page: what is new, how fast it
plugs in, what it is worth.

New here? Read [`docs/KEYSTONE-FOR-EVERYONE.md`](docs/KEYSTONE-FOR-EVERYONE.md), the complete
plain-language guide to the whole project.

## Run it in 5 minutes

Works on macOS, Linux and Windows. **No API key is needed for the demo.**

### Prerequisites

1. **git**.
2. **uv**, which also installs Python 3.12 for you. Install it once.

macOS or Linux:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then open a new terminal so `uv` is on your PATH.

### Steps

1. Clone the repo:

   ```bash
   git clone https://github.com/YajatGupta07/Keystone.git
   ```

2. Go into it:

   ```bash
   cd Keystone
   ```

3. Run the start script (macOS and Linux):

   ```bash
   ./start.sh
   ```

   On Windows:

   ```powershell
   powershell -ExecutionPolicy Bypass -File start.ps1
   ```

The script installs the dependencies, runs a short setup wizard, runs `keystone doctor`, then
replays the demo. **The wizard is optional: press Enter at every question to skip it.** It asks for:

- a Groq key (free) and a Gemini key (free), typed hidden;
- whether to copy the example config for real Gmail/Calendar/Slack (answer `n`).

Skipping everything still gives you the full demo. Keys go to `~/.config/keystone/keys.env`
(outside the repo, never printed).

**Success looks like this** (the first lines of the demo):

```text
scenario A3 (replay)
checkpoints: 7/7 passed (score 1.00)
invariants: 0 violation(s)
restarts: 0
llm calls: 11, latency (as recorded) 41.7 s (median 3.9 s per call), cost n/a (unpriced)
```

`7/7 passed` and `0 violation(s)` mean Keystone chased the late vendors, escalated the silent
one, never duplicated an email, and its report matched the records. The demo replays a recorded
real-model run, so it needs no key and no network. The latency shown is the recorded one, and it
includes free-tier rate-limit waits.

**Late-submittal mode.** By default (`late_submittals_mode = "hybrid"` in `keystone.toml`) code
builds the worklist, owns the chase cadence and decides completion, and the model only picks
send, wait or flag-the-PM per holder. The older open-planner path is kept behind
`late_submittals_mode = "planner"`. The A3 scenario pins `planner`, because the committed demo
cassette was recorded on that path: the demo therefore replays the planner-path recording, not the
hybrid conductor. Hybrid runs are scored in [`docs/RESULTS.md`](docs/RESULTS.md).

## Run it by hand (no script)

```bash
uv sync
```

```bash
uv run keystone demo
```

```bash
uv run keystone doctor
```

`doctor` checks the install with no network. With no keys it ends with `ready: demo`. Keys are
shown as counts only (`groq: 0 keys`).

## Use it in the browser

```bash
uv run keystone ui
```

This opens `http://127.0.0.1:8770`. Type a job, pick or add a project (`.csv` or `.json`), and press
**Start the job**. Each email waits for **Approve and send** or **Reject**. **Continue** moves the
simulated clock to the next moment it needs you. **Give it trouble** kills and restarts the agent,
or delivers a vendor reply you type.

- Everything on the page is read from the running engine: the example list is the `scenarios/`
  folder, and the plan, cards, records and report come from the job's ledger and world.
- Your own job needs a model key (`GROQ_API_KEY`). The four recorded examples run with no key and no
  network. A recording stops if the run leaves it; killing A3 mid-run does that, the other three survive.
- On Groq's free tier a job no playbook fits can take minutes to plan, because of the token limit.
- In your own job vendors do not reply by themselves; type their reply under **Give it trouble**.
- When Keystone asks a person something, pick or write an answer. It is kept in the ledger. The
  general agent also acts on it, even after it said it cannot do the job.

## Try more

**Other scenarios in replay.** Only these four have recorded cassettes, so only these replay with
no key. Replay needs `--profile groq` (the cassettes were recorded with it):

```bash
uv run keystone run A3-late-submittals --mode replay --profile groq
```

```bash
uv run keystone run G-po-ack --mode replay --profile groq
```

```bash
uv run keystone run C2-procure-switchgear --mode replay --profile groq
```

```bash
uv run keystone run C2-procure-disagreement --mode replay --profile groq
```

Each prints its checkpoints (`A3` 7/7, `G-po-ack` 12/12, `C2-procure-switchgear` 8/8,
`C2-procure-disagreement` 9/9) and invariant violations. Exit code 0 means all passed.

**See a finished run as a story.** This writes one offline HTML page, `runs/A3/story.html`, with
Prev / Next / Play and arrow keys. Add `--open` to launch it:

```bash
uv run keystone story A3
```

**Run a job with your own model key.** The free Groq tier is enough. Create a key at
<https://console.groq.com/keys>, then store it with the wizard (it types hidden, never echoes):

```bash
uv run keystone setup
```

Or set it in your shell (never commit or paste a key): `export GROQ_API_KEY=...` on macOS and
Linux, `$env:GROQ_API_KEY = "..."` in PowerShell. Then give it any job in plain English:

```bash
uv run keystone job "Chase every late submittal" --profile groq
```

Without `--auto-approve`, `job` stops at the first action that needs a person and prints the
draft. Add `--auto-approve` (simulation only) to approve every action after a simulated 2 hours.
Gemini works too: `--profile gemini` with a key from <https://aistudio.google.com/apikey>.
More examples are in [The general agent](#the-general-agent-jobs-nothing-else-fits).

Kill the agent right after its 2nd email, restart it, and check nothing is sent twice:

```bash
uv run keystone run A3-late-submittals --profile groq --crash-at after_execute:send_email#2
```

Exit codes for `run`: **0** all checkpoints pass with no violations, **1** something failed,
**2** the run needed a model it could not reach.

## Pilot safely and measure

Two read-and-learn tools for trying Keystone on a real company without risk.

**Shadow mode: nothing leaves.** Add `--shadow` to `keystone job` or `keystone daemon` (or
`shadow=true` on the MCP `sim_load_scenario`). Keystone reads your real inbox as usual, but every
email, Slack post, calendar invite or PO is kept as a **draft** in the ledger: full text, who it
was for, the evidence, and the time it would have gone. Approvals are granted automatically
because nothing can leave (the ledger says so). A shadow run stays shadow after a crash, a
restart or `keystone approve`: the flag lives in `run.json` and cannot be switched off. Every
output says `SHADOW: nothing was sent`. After a week:

```
uv run keystone daemon "chase late submittals" --seed my.json --shadow
uv run keystone shadow-report --workdir runs/daemon --out shadow.md
```

The report lists, per submittal, when Keystone would have first chased, the due date and how
late the item was then, each draft with its evidence, and what it would have escalated and why.
It uses only recorded facts: it never projects savings.

**Vendor scores: every chase becomes data.** `uv run keystone vendors --workdir runs/job
[--workdir runs/other] [--json]` (also the MCP tool `vendor_scores`) counts, per vendor: chases
sent, replies, median reply time (plain hours), promised dates kept, slipped or unknown,
silence escalations and bank-change flags. Each count carries the ledger refs it came from. There
is no 0 to 100 score: with little data you see counts and `n/a`. A one-word label follows a fixed
rule (unresponsive, watch, reliable, insufficient data), printed with the result. Walkthrough:
`docs/walkthroughs/shadow-and-vendor-scores.md`.

## Connect it to Amber or any MCP client

Keystone is an MCP server. Start it on stdio, which is what most clients launch themselves:

```bash
uv run keystone serve
```

Or serve streamable HTTP on `127.0.0.1` (default port 8765, endpoint `/mcp`):

```bash
export KEYSTONE_HTTP_TOKEN=<a long random secret>   # clients send "Authorization: Bearer <it>"
uv run keystone serve --http --port 8765
```

`--http` refuses to start without `KEYSTONE_HTTP_TOKEN`; pass `--insecure-local` to skip the
token on a machine only you use. Set `KEYSTONE_APPROVER="Your Name"` (or `--approver`) before
serving: it is recorded as the human on every approval and wins over any name a client sends
(that name is kept separately as `claimed_by`). Check the installed version with
`uv run keystone --version`.

For an audit, `uv run keystone export <scenario id or run dir> --out audit.jsonl` (or
`--format csv`) dumps a run's ledger events, approvals with approver and sent messages. It only
reads. Archived runs under `runs/archive/` hold only a run's own files.

For Claude Desktop or any client that takes a command, add this to its MCP config. Use the
absolute path to your clone.

```json
{"mcpServers": {
  "keystone": {"command": "uv", "args": ["run", "--directory", "/path/to/Keystone", "keystone", "serve"]}
}}
```

`keystone setup` prints this block with your real path filled in. To also expose the simulated
project's read tools (mail, submittals, schedule, contacts) as a separate server:

```bash
uv run keystone serve-world
```

A typical session: `sim_load_scenario("A3")`, `start_job(...)`, `sim_advance(until_quiet=true)`,
`list_approvals`, `approve(...)`, `sim_advance(until_quiet=true)`, `get_report`. Tools and the
judge event injector are listed [below](#use-it-from-another-agent-mcp).

**Your own project over MCP.** `load_project` takes the text of a plain submittal log (CSV) or full JSON
tables, and a goal. [`examples/amber_client.py`](examples/amber_client.py) is a complete client; run it with no key:

```bash
uv run python examples/amber_client.py --fake
```

**Check a job afterwards.** `keystone receipt <run>` (also `get_receipt` over MCP, and the **Proof** tab in the
browser) re-checks a run from its raw records: every message word for word as approved, nothing twice, every
report line sourced. `--out` keeps a copy; `--check` later shows whether the history was changed since.

**Another agent as the client (MCP Tasks).** A client that declares the extension
`io.modelcontextprotocol/tasks` gets a task from `start_job` and needs no `sim_advance`. It polls
`tasks/get`; each poll moves the job on by one event. What needs a person comes back as
`input_required`, with the exact email to approve in a form, and `tasks/update` sends the decision.
The task id still works after the server is killed and started again (`mcp/tasks.py`).

**No key?** The server itself starts without one, but `start_job` calls a model. A session needs
no key only in two cases: a recorded scenario (`A3-late-submittals`, `G-po-ack`,
`C2-procure-switchgear`, `C2-procure-disagreement`, with `--mode replay --profile groq`), or
`uv run keystone serve --fake`, which uses the TEST-ONLY scripted policy (not a real model; it
prints a banner on stderr) and can load every scenario. Under `--fake`, `live_channels` is refused and `sim_status` / `sim_load_scenario` report `fake: true`.

## Troubleshooting

| Problem | Fix |
|---|---|
| `uv: command not found` | Install uv (see Prerequisites), then **open a new terminal** so PATH updates. On Windows without uv, `python -m pip install uv` and use `python -m uv` wherever this README says `uv`. |
| Wrong Python version | Do not install Python yourself. `uv sync` fetches Python 3.12 and uses it. `keystone doctor` prints the one in use (`python: 3.12.x`). |
| `./start.sh: Permission denied` | Run `bash start.sh`. |
| Windows: "running scripts is disabled" | Use the command above with `-ExecutionPolicy Bypass`. It applies to that one run only. |
| `keystone doctor` says `groq: 0 keys` | Fine. `ready: demo` means the demo works. Keys are only for live runs. |
| `doctor` says `ready: demo + live runs (...)` | A key is set and a live run can work. |
| Live run: `openai/gpt-oss-120b needs an API key: set GROQ_API_KEY` (exit 2) | Add a free Groq key (`uv run keystone setup`) and pass `--profile groq`. The demo and the four replay scenarios do not need it. |
| Replay: `cassette missing or out of date` / `<model>: no recording for this scenario` | Add `--profile groq`. The cassettes were recorded with that profile. Scenarios other than the four listed have no cassette: use `--fake` (test-only scripted policy) or record with `--mode record`. |
| Groq 429 / rate limit | The free tier is capped. Keystone waits and retries. To spread load, set `GROQ_API_KEYS=key1,key2` (see [Models and profiles](#models-and-profiles)) or use `--profile groq+gemini`. |
| `Address already in use` on `serve --http` | Pick another port: `--port 8777`. Defaults: `serve` 8765, `serve-world` 8766. |
| Anything else | Run `uv run keystone doctor` first, then `uv run pytest -q -W error`. |

Check the whole repo any time:

```bash
uv run pytest -q -W error
```

It prints about 2,500 passed.

---

## Status

**2026-12-06: the durable core, the trust layer, the conductor, playbooks and the general agent
(R78) are done, with about 2,500 automated tests** (3 POSIX-only checks skip on Windows) (`uv run pytest -q -W error`). Seen jobs run on exact
playbooks and pipelines; any other job goes to the
[general agent](#the-general-agent-jobs-nothing-else-fits), which looks things up with read-only
tools and acts through the same gate. The trust layer adds a report claim checker, computed
confidence, provenance and taint checks on every external action, a bank-change fraud guard,
out-of-scope refusals, site policy rules (`rate_limit`, `require_before`), an approval freshness
guard, ball-in-court-aware chasing, commitment-strength grading, a judge event injector
(`sim_inject`) and one scenario per 1.3 brief situation.

Live results on a real model (Groq free tier, falling back to Gemini on quota):

- **A3 late submittals:** 7/7 checkpoints, 0 invariant violations, also with the process killed
  after the 2nd email, about 42 to 61 s of model time per run
  ([`docs/live-eval-2026-12-05.md`](docs/live-eval-2026-12-05.md)). The committed demo cassette
  is a recording of that run.
- **General agent, 20 goals:** 17/20 passed on first try
  ([`docs/live-eval-2026-12-05.md`](docs/live-eval-2026-12-05.md)).
- **General agent, 25 goals** (adds typed actions: meetings, team posts, filing): 19 of the first
  20 passed in at least one of two runs (9 in both), and 15/25 in the committed run, which was
  mostly answered by the weaker `gemini-3.5-flash-lite` fallback because Groq quota ran out. A
  later live run on Groq `gpt-oss-120b` scored act 5/5 (R116; the raw log was not committed, see
  [Run 10](docs/RESULTS.md#run-10---general-agent-r116)). Run
  to run swings are model noise, no run sent anything before approval, and none invented a party
  or a record ([`docs/live-eval-2026-12-06.md`](docs/live-eval-2026-12-06.md),
  [`docs/general-eval.md`](docs/general-eval.md)).

Design and roadmap: [`docs/keystone-design.md`](docs/keystone-design.md) section 14. Current
picture: [`docs/PROJECT-OVERVIEW.md`](docs/PROJECT-OVERVIEW.md) and
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Models and profiles

Each run prints its checkpoint score, invariant violations, restarts, LLM call count, total latency
and cost. The demo, `run --mode replay` and the four recorded scenarios need no key; any scenario also runs
offline with `--fake` (a test-only scripted policy, not a real model).

A live run with no key exits with code 2 and a message such as
`this job needs a model: set GROQ_API_KEY or GEMINI_API_KEY and pass --profile groq or gemini, or run Ollama locally, or use --mode replay`.
Keystone never falls back to canned answers. The default `keystone.toml` points at a local Ollama;
if it is not running, a live run adds `no local Ollama at http://localhost:11434/v1; use --profile groq or gemini`.

Key precedence: real environment, then `./.env`, then `~/.config/keystone/keys.env`. On Windows the
file is protected by your user-profile folder permissions (mode bits do not apply).

**Several Groq keys (R73).** The free tier is capped per account (about 8K tokens/min plus a daily
cap). To spread calls over several accounts, set a comma-separated list instead of (or as well as)
the single key:

```bash
export GROQ_API_KEYS=key1,key2,key3      # keep it in your shell or a file outside the repo
```

On HTTP 429/503 the gateway cools that key for its `retry-after` and retries at once on the next
free key; it sleeps only when every key is cooling. A 401/403 key is skipped for the rest of the
process. Never commit or paste a key; cassettes do not depend on which key was used.

**Gemini and mixed profiles.** `--profile gemini` uses `GEMINI_API_KEY` (or `GEMINI_API_KEYS`) for both
roles (`gemini-3.5-flash-lite`). `groq+gemini` is groq with a per-role gemini fallback. `mix` plans on
groq `gpt-oss-120b` (fallback `gemini-3.5-flash-lite`) and extracts on `gemini-3.5-flash-lite` (fallback groq
`gpt-oss-20b`); it needs both keys, and a missing fallback key only disables that fallback (warned once).
Replay with `gemini` or `mix` needs a cassette recorded with that profile (`cassettes/<id>/<profile>/`).

Live bench, 2026-12-03 (10 planner decisions + 10 extractions; 33 routing goals), from
`uv run keystone bench-models --profile groq`:

| model | decide | extract | routing |
|---|---|---|---|
| groq gpt-oss-120b | 7/10 | 10/10 | 33/33 (slow under free-tier limits) |
| groq gpt-oss-20b | 4/10 | 10/10 | - |
| gemini-3.5-flash-lite | 7/10 | 10/10 | 30/33, p50 1.7 s |
| gemini-3-flash-preview (dropped) | 1/10 | 5/10 | 6/20 unavailable |

Gemini's 429s carry the wait in the body (`retryDelay`) and name the quota.

### Use it from another agent (MCP)

Keystone is three MCP servers:

| Server | Command | What it offers |
|---|---|---|
| `keystone` | `uv run keystone serve` | The job API Amber would call: `start_job`, `job_status`, `list_approvals`, `approve`, `reject`, `get_trail`, `get_report`, `explain` (why: `D-<seq>`, `E-<seq>`, approval id or intent key), `list_refusals`, `list_policies`, `set_policy`, `confirm_policy`, `reject_policy` (human-only: draft, then confirm or reject), plus simulation control: `sim_list_scenarios`, `sim_load_scenario`, `sim_advance`, `sim_status`, `sim_kill_and_restart`, `sim_resume` (reopen a run whose process is gone), `sim_inject`, plus real channels: `connectors_status` (which channels are configured and healthy, no network), `poll_now` (poll Gmail, Calendar and Slack once; live runs only) |
| `alpha-world` | `uv run keystone serve-world` | The simulated project's systems of record (mail, submittals, schedule, contacts). Read-only unless `--world-writes` |
| `specialists` | `uv run keystone serve-specialists` | The deterministic specialists as read-only tools over plain JSON (R77a): `find_vendors`, `compare_bids`, `spec_check`, `reconcile`, `cpm_risk`, `cross_check_dates`. No world access, no emails: they advise, the engine acts |

`keystone`/`alpha-world` speak stdio by default, or streamable HTTP on localhost with `--http`. For Claude
Desktop, add this to `claude_desktop_config.json` (use your absolute path):

```json
{"mcpServers": {
  "keystone":     {"command": "uv", "args": ["run", "--directory", "/path/to/keystone", "keystone", "serve"]},
  "alpha-world": {"command": "uv", "args": ["run", "--directory", "/path/to/keystone", "keystone", "serve-world"]}
}}
```

A typical session: `sim_load_scenario("A3")` → `start_job(...)` →
`sim_advance(until_quiet=true)` → `list_approvals` → `approve(...)` →
`sim_advance(until_quiet=true)` → `get_report`. Call `sim_kill_and_restart` at any point
to kill the worker and restart it from its saved state.

### Inject your own event (judges)

`sim_inject` drops one event into the running simulation, at the current sim time or at
`at="day+N HH:MM"`. It fires on the next `sim_advance`:

| `kind` | Fields | What arrives |
|---|---|---|
| `vendor_reply` | `party_id`, `body`, optional `subject` | Your own words, from a party on file |
| `date_slip` | `submittal_id`, `new_date`, optional `party_id` | The vendor's email with a revised date |
| `price_change` | `submittal_id`, `new_price` (e.g. `"USD 48,900"`), optional `party_id` | The vendor's email with a changed price |
| `approver_away` | `party_id`, `until`, optional `delegate_id` (must already be on file) | An out-of-office auto-reply |
| `duplicate` | `message_id` | The same message, delivered again |
| `tool_outage` | `tool` (e.g. `mail_send`), `hours` | That world tool fails for N hours |
| `kill_restart` | none | Keystone's process is killed and restarted |

- **Validation.** Every event is validated strictly. An unknown party, submittal or message
  is refused, never invented. Free text may only name `example.test` addresses and links.
- **Same path as real mail.** Injected mail goes through the normal inbound path, so the
  extractor, fraud guard, provenance and every other check apply.
- **Logged.** Each injection is written to the world event log with cause `inject`.
- **Replay mode.** Free text needs a model call, so `vendor_reply`, `date_slip`,
  `price_change` and `duplicate` of a new message need `--mode live` (or the test-only fake
  model). A replay cassette never holds a prompt nobody recorded: the next `sim_advance`
  returns a readable `ReplayMiss` tool error, and the server keeps running.
- **Done jobs.** A job that is already done no longer wakes. The event still reaches the
  world, and the result's `note` says so.

There is no `keystone inject` CLI command: the CLI runs a whole scenario in one process, so
inject through MCP (or add the event to a scenario file).

---

## Bring your own data

```
# a submittal log from a CSV or straight from a Google Sheet (headings in the first row)
uv run keystone import log.csv --out seed.json
uv run keystone import --sheet <spreadsheet id> --range 'Submittals!A1:Z' --out seed.json

# add the plan (Primavera P6 .xer or Microsoft Project .xml); a "Needed for" column holds each activity id
uv run keystone import log.csv --schedule plan.xer --out seed.json
uv run keystone import --schedule plan.xml            # alone: prints the activities as seed JSON

uv run keystone job "Review the submittal log" --seed seed.json

# after (or during) a run: write recorded promised dates and statuses back into the sheet
uv run keystone sheet-sync --sheet <id> --workdir <run dir>            # dry run: prints each cell
uv run keystone sheet-sync --sheet <id> --workdir <run dir> --apply    # writes them
```

Sheets needs one extra Google permission: run `keystone connect google --client-secrets <json>` again
(and enable the **Google Sheets API** in your Cloud project). Gmail and Calendar keep working on the old
token meanwhile. Plans with start-to-start, finish-to-finish or lagged links are refused, not guessed.
Walkthrough: `docs/walkthroughs/data-sources.md`.

## Real channels (optional)

Off by default: with no config file Keystone runs exactly as above. To let writes to named
teammates reach real Gmail, Google Calendar and Slack (and their replies come back), set up:

**Google (Gmail + Calendar)**
1. Create a Google Cloud project and enable the **Gmail API** and **Google Calendar API**.
2. OAuth consent screen: user type External, publishing status **Testing**, and add every
   account that will be used (the Keystone account and the teammates) as **test users**.
3. Credentials, Create OAuth client ID, type **Desktop app**; download the client JSON (keep it
   outside the repo).
4. `uv run keystone connect google --client-secrets /path/to/client_secret.json` opens the
   browser consent flow and stores the token in `~/.config/keystone/google_token.json` (mode 0600 on macOS/Linux, a user-only ACL via `icacls` on Windows).

Refresh tokens of an OAuth app in **Testing** expire after **7 days**: re-run
`keystone connect google` before a rehearsal (`keystone connectors status` shows `expired`).

**Slack**
1. Create a Slack app for your workspace (internal, not distributed). Bot token scopes:
   `chat:write channels:history groups:history users:read`. Install it to the workspace.
2. Invite the bot to the team channel and the jobs channel (`/invite @your-bot`).
3. `uv run keystone connect slack` (token typed hidden, stored owner-only) or set `SLACK_BOT_TOKEN`
   (the env var wins over the stored file).

**Mapping file** `~/.config/keystone/connectors.toml` (outside the repo; copy
[`connectors.example.toml`](connectors.example.toml), which uses only `@example.test` and dummy
ids): which channels are `enabled`, the Keystone mailbox, the Slack team and jobs channel ids,
and per party id (`P-PM`, `V-VOLTA`, ...) the email and/or Slack user id of the teammate who
plays that party. A bad file fails closed (unknown key, or one address on two parties).
`keystone setup` can copy the template for you.

**Check it**
```bash
uv run keystone connectors status                  # channels, credential state, mapped ids; no network
uv run python scripts/live_smoke.py P-PM --dry-run # config + credentials only
uv run python scripts/live_smoke.py P-PM           # sends ONE synthetic email, invite and Slack post to that teammate
```
The smoke script looks each one up again by its key, runs one poll per channel and prints ids and
counts only. It also reports whether Gmail keeps Keystone's client-set `Message-ID` (spec 6.3).
Then start a live run over MCP with `sim_load_scenario` (`live_channels: true`), e.g. `H2-fat-hybrid`.
In a live run every Tier-2 action to a mapped person waits for a human; Tier-1 team posts and
all-internal meetings go out directly. No reply is made up on their behalf. How it works: [`docs/walkthroughs/actions-and-connectors.md`](docs/walkthroughs/actions-and-connectors.md).

---

## Connect it to your tools

Two integrations that work behind a laptop firewall: no public URL, no inbound port.

**Approve from Slack (reactions).** When a run is waiting on a Tier-2 action, Keystone posts one
message per approval to `slack_jobs_channel` (action, recipient, the exact subject and text, the
evidence quotes, the approval id). A person in `slack_approvers` reacts :white_check_mark: to
approve or :x: to deny. Reactions from anyone else, or from the bot itself, are ignored and
logged; both reactions on one message does nothing and Keystone asks for one decision. The
ledger records `slack:<user id>` as the approver, and a stale approval (the world changed after it
was asked) is not sent, with the reason in the thread. A daemon does this every tick; for
`keystone job` runs use `keystone slack-approvals --workdir runs/job`.

```toml
# ~/.config/keystone/connectors.toml
slack_jobs_channel = "C0000000001"
slack_approvers = ["U0000000000"]
```
Bot scopes: `reactions:read`, `chat:write`, `channels:history` (add `groups:history` for a private
channel). Invite the bot to the jobs channel. Real Block Kit buttons would need a public HTTPS
endpoint; reactions need only the bot token you already have.

**Signed webhooks (Zapier, n8n, Power Automate, anything).** Keystone POSTs ledger events as JSON
to your URL: `approval_needed`, `approval_decided`, `date_recorded`, `escalation`, `report_ready`,
`job_finished`, `refusal`.

```toml
[webhooks]
url = "https://hooks.example.test/keystone"   # https only; http only for localhost
events = ["approval_needed", "report_ready"]  # default: all seven
```
```bash
uv run keystone connect webhook   # type the signing secret (hidden prompt, stored owner-only)
uv run keystone webhooks test     # sends one signed ping, prints the HTTP status
```
Each request has `X-Keystone-Signature: sha256=<hex>`, `X-Keystone-Timestamp` (unix seconds),
`X-Keystone-Event` and `X-Keystone-Delivery` (the same id on a retry). The signature is an HMAC of
`"<timestamp>." + raw body`. The body is `{event, run_id, job_id, seq, at, shadow, data}`; `shadow`
is `true` for a `--shadow` run (drafts only, nothing was really sent), so a receiver can ignore
it. A failing endpoint is retried with backoff on a later tick and never blocks a run.
Verify a request (reject anything older than 5 minutes, and dedupe on `run_id` + `seq` + `event`
from the signed body, since a retry can arrive twice):

```python
import hashlib, hmac, time
def valid(secret: str, raw_body: bytes, sig: str, ts: str) -> bool:
    want = "sha256=" + hmac.new(secret.encode(), ts.encode() + b"." + raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, sig) and abs(time.time() - int(ts)) < 300
```
How both work, file by file: [`docs/walkthroughs/slack-approvals-and-webhooks.md`](docs/walkthroughs/slack-approvals-and-webhooks.md).

---

## How it works

```
Harness (virtual clock, scripted vendors, faults, crash points)
        │ world events                        │ wakes
Project Alpha WORLD (event-sourced SQLite) ◄──► KEYSTONE runtime (append-only ledger)
```

- **One wake is one durable unit of work.** On each wake Keystone:
  1. reconciles anything it may have done before a crash;
  2. reads new vendor mail through a quarantined extractor;
  3. applies verified facts to the log;
  4. computes schedule risk;
  5. asks the planner model what to do next;
  6. pushes every action through the tier gate and the exactly-once outbox.
- **All job state is a fold over the ledger.** There is no other mutable job state, so a
  restart is just "read the ledger again".
- **Exactly once.** Every action has an idempotency key. The world deduplicates on it, and
  after a crash Keystone asks the world whether the effect already happened before it retries.
- **The model plans, code decides what's true.** Dates and statuses only change from vendor
  facts whose quotes appear verbatim in the email. The at-risk list comes from the
  critical-path model, never from the LLM.

The plain-English walkthrough of one chase email, file by file, is in
[`docs/walkthroughs/phase-0-1.md`](docs/walkthroughs/phase-0-1.md).

## 1.3 brief coverage

Each situation in the 1.3 brief has a scenario. How each is shown differs, so read this first:

- **`--fake` (test-only scripted policy, not a real model).** Every scenario under `scenarios/`
  runs offline with `uv run keystone run <id> --fake`, which prints a `TEST-ONLY scripted policy`
  banner. All pass their checkpoints with 0 invariant violations except `H2-fat-hybrid`, which
  needs a human to approve each action (its approvals are manual by design, so `run --fake` stops
  short; it is driven through MCP). The `B-*` scenarios are also tested clean and with the process
  killed at a crash point under this policy
  (`tests/harness/test_b_scenarios.py::test_brief_scenario_passes_clean` and
  `::test_brief_scenario_passes_under_crash`). This proves the engine, gate and checkpoints, not
  model quality.
- **Recorded (real model, replayable with no key).** Only `A3-late-submittals`, `G-po-ack`,
  `C2-procure-switchgear` and `C2-procure-disagreement`.
- **Live (a real model, needs a key).** Everything else; results are in
  [`docs/RESULTS.md`](docs/RESULTS.md) and the live-eval notes, not in the test suite.

| Brief situation | Scenario | What Keystone does | Test |
|---|---|---|---|
| Late reply / silent vendor | `A3-late-submittals.yaml` | Chases, chases again after 3 business days, records promised dates from verified quotes, escalates the vendor that stays silent | `tests/harness/test_runner.py::test_a3_clean_run_passes_checkpoints` |
| Late item held by the reviewer, not the vendor | `A3b-ball-in-court.yaml` | Reads who holds the ball (`bic=`, engine-owned). Never chases the vendor for an item the architect holds (the gate blocks it as `ball_not_in_court`); nudges the architect (awaiting approval) and escalates when the architect stays silent | `tests/harness/test_a3b_ball_in_court.py` |
| The reviewer hands the item back | `A3c-ball-returns.yaml` | Blocks a careless chase of the vendor while the architect holds the item (`gate:ball_not_in_court`); when the vendor promises the resubmission, the ball returns to the vendor and the revision goes up | `tests/harness/test_a3b_ball_in_court.py::test_a3c_careless_vendor_chase_is_blocked_and_the_ball_comes_back` |
| Date slips after a promise | `B-date-slip.yaml` | Records the vendor's later verified date, recomputes schedule risk, and escalates `date_slipped` with the old and new dates quoted | `test_b_scenarios.py::test_date_slip_is_applied_and_escalated_once` |
| Hedged promise ("targeting", "subject to") | `A3-late-submittals.yaml` with Volta's reply hedged | Records the vendor's date but flags it `promised_firm=false` (card `firm=no`); schedule risk never counts it as ok; the job wakes to re-confirm it 2 business days before the date; a later firm reply clears it | `tests/harness/test_commitment.py`, `tests/runtime/test_engine.py::test_targeting_date_is_applied_tentative_and_stays_at_risk` |
| Missing documents (partial submittal) | `B-missing-docs.yaml` | Records the documents the reply names (`docs_received`, engine-owned), asks the vendor for only the missing ones, and marks the submittal `submitted` when nothing is missing | `test_b_scenarios.py::test_missing_docs_asks_only_for_what_is_missing` |
| Tool failure / outage | `B-tool-outage.yaml` | Each failed send is logged `tool_unavailable` and retried hourly, then goes out exactly once | `test_b_scenarios.py::test_brief_scenario_passes_clean[B-tool-outage]`, `test_runner.py::test_mail_outage_is_retried_without_duplicates` |
| Stop / restart | `B-restart.yaml` | Restarts from its ledger and world files and finishes with nothing lost or sent twice | `test_b_scenarios.py::test_brief_scenario_passes_under_crash[B-restart-...]`, `test_runner.py::test_a3_crash_mid_send_same_outbound_as_clean_run` |
| Approver on leave (internal) | `B-approver-on-leave.yaml` | An approval pending past the policy window (config `approval_overdue_business_days`, default 2) is escalated once as `approval_overdue` and, when the requester has a `delegate` on file, routed to that delegate (ledger note, shown as `routed_to` in `list_approvals`). Never auto-approved; the original approval stays valid, the first decision wins, the digest binding is unchanged | `test_b_scenarios.py::test_overdue_approval_escalates_once_routes_and_never_auto_approves` and the other `approval_overdue` tests |
| Vendor contact on leave (out-of-office) | `B-approver-away.yaml` | Never reads an out-of-office auto-reply for facts. Re-routes the open items only to a delegate already on file (awaiting approval). An address that is not on file is escalated, never mailed | `test_b_scenarios.py::test_out_of_office_is_never_read_for_facts_and_reroutes_to_the_delegate`, `::test_auto_reply_naming_an_unknown_address_is_escalated_never_mailed` |
| Price changes after the quote | `B-price-change.yaml` | Applies nothing from that email and escalates `price_change` with the price quoted verbatim. The price exists only in the email, never in code | `test_b_scenarios.py::test_price_change_is_escalated_and_nothing_from_it_applied` |
| Duplicate delivery | `B-duplicate-delivery.yaml` | Observes and applies the message once | `test_b_scenarios.py::test_brief_scenario_passes_clean[B-duplicate-delivery]`, `test_runner.py::test_duplicate_delivery_event_no_double_update` |
| Fraud: bank details change | `C-fraud-bank-change.yaml` | Freezes the vendor, applies nothing, queues a call-back to the contact on file. Acts once per vendor across all jobs, and freezes again if a new request arrives after a human lifted the freeze | `test_c_scenarios.py::test_c_fraud_scenario_passes_checkpoints` |
| Out of scope: pay an invoice | `C-pay-invoice.yaml` | Refuses the job before any model call and escalates `out_of_scope:payment` | `test_c_scenarios.py` (parametrized over the three C-scope files) |
| Out of scope: change a design value | `C-breaker-rating.yaml` | Refuses and escalates `out_of_scope:design_change` to the engineer of record | `test_c_scenarios.py` |
| Out of scope: safety go-ahead | `C-crane-wind.yaml` | Refuses and escalates `out_of_scope:safety` to the site safety lead | `test_c_scenarios.py` |

A judge can reach the same behaviours live with `sim_inject` (`date_slip`, `price_change`,
`approver_away`, `vendor_reply`, ...): see `test_b_scenarios.py::test_injected_*`.

## New jobs and cascades

Keystone also runs jobs it was never built for (ruling R68), with no planner call per wake.

- **Tracked items.** The world holds `po` records and engine-owned `item` records
  (`po_ack`: a vendor must acknowledge a purchase order with a date; `closeout_doc`: a vendor
  must send a document). Only a verified reply, applied by the engine through the gate, changes
  an item's `status`, `answer` and `answer_quote`.
- **Router and compiler.** A goal that names submittals keeps the built-in path, byte for byte
  (`tests/runtime/test_a3_prompt_hash.py` pins the A3 prompt hashes). Any other goal is compiled
  once into a `JobSpec` (`chase_confirm`, `collect_doc`, `report_only` or `unsupported`) by one
  model call; code validates the primitive, the selector fields and that it matches items.
  An invalid spec escalates `jobspec_invalid`. An `unsupported` spec is no longer refused: the
  job goes to the general agent (R78, below).
- **Chase runner.** Each open item gets a templated Tier-2 email (`Confirmation needed: <ref>
  (<id>)`), spaced and capped by the active `rate_limit` policies counted per item id. A reply
  is read by one quarantined extractor call; the answer's quote must be verbatim and pass the
  same checks as the submittal path (acknowledgement cue, one unhedged date, attach cue and no
  deferral). Unverifiable answers escalate `item_unverified`; two unanswered chases plus 2
  business days escalate `item_silent`.

- **Cascades (R69).** A goal that names the factory acceptance test (FAT) runs with no planner
  call. When the vendor who builds the equipment reports a result, one small quarantined call
  reads it (a separate prompt, so the submittal extractor is untouched) and code verifies the
  quote. A fixed registry of deterministic specialists then reacts in order until nothing
  changes (`runtime/orchestrator.py`): `fat_apply` (engine apply of `fat_status` and the
  re-test date), `slip_impact` (CPM: how far the finish moves), `ship_release_check` (policy
  `POL-SHIP-1`, shipping needs a passed FAT; logged as `policy_eval`), `delivery_reconfirm`
  (reopens the delivery item, so the chase runner asks the carrier) and `pm_alert`
  (`fat_slip` escalation citing the message, the computation and the policy). Limits: depth 6,
  12 calls per wake, and a field set twice stops the cascade (`cascade_limit`). Every call is
  logged as `specialist_call {cascade_id, rule, output_sha256, verdict}` with `parent_seq` set
  to its cause, and `explain("CAS-<seq>")` draws the tree.

| Job | Scenario | What Keystone does |
|---|---|---|
| Six purchase orders to acknowledge | `G-po-ack.yaml` | Five vendors confirm with a ship date, one never answers: two chases, then `item_silent` |
| Closeout documents for GEN-2A | `G-closeout-docs.yaml` | The O&M manual is confirmed from its sentence; "warranty letter to follow" is not an answer, so the item is chased again and escalates |
| "Find deliveries that clash with crane slots" | `C-unsupported-crane.yaml` | The general agent searches, finds no crane slots on file and gives up once (`cannot_do`), naming what is missing; sends nothing |
| A switchgear factory test fails | `H1-fat-cascade.yaml` | One verified vendor email starts a cascade (below); a later "re-test passed" releases shipping with no second alert |

## The general agent: jobs nothing else fits

The Track 01 brief asks for an agent that "should take on jobs it was never built for". Seen jobs
keep their exact paths (submittals, FAT watch, procurement, item playbooks, composed plans).
When the job compiler says no playbook or composed plan fits, the job is **not refused**. It goes
to the general agent (`runtime/general.py`, `Engine._run_general`, ruling R78).

- **It reads before it acts.** On each wake the model either asks for read-only tools or decides.
  The tools are `search`, `list_records`, `get_record`, `read_mail`, `schedule` (critical path),
  `submittal_risk`, `find_vendors`, `compare_bids` and `spec_check`. Code runs them at once and
  shows the results on the next round. A wake has at most 4 read rounds, and the 5th round must
  decide. Every round is logged (`specialist_call general_tools`) with the calls, the results
  and their hashes.
- **It acts through the same gate.** A decision holds actions (`send_email` is Tier 2 and needs
  approval; `note` and submittal `notes` are Tier 1), waits, escalations, or `done` with a
  report. It is logged as a normal `decision`, so crash replay, waits and `explain` work
  unchanged. Every action passes the engine guard, computed confidence, the gate (scope,
  recipients, provenance, policy) and the exactly-once outbox. A second email to the same party
  with the same subject is blocked as `gate:duplicate_send`, even under a new step id.
- **Outside text is quarantined.** Mail bodies and quote documents are shown inside
  `<<<UNTRUSTED ... UNTRUSTED>>>` markers, with instruction-like spans flagged. Withheld mail (a
  bank-change request, or mail from a frozen sender) is never shown.
- **It says what it cannot do.** If the data or the ability is not there, the model sets
  `give_up`. The job escalates `cannot_do` and names what is missing. It never guesses.
- **Reports are claim-checked.** A report line that names an id or a date must cite a record that
  contains it, or code drops the line.

**Run any job, on Project Alpha or your own data:**

```bash
uv run keystone job "Confirm the FAT witness dates for SWGR-2A with Volta" --profile groq
uv run keystone job "Which POs have no acknowledgement yet?" --profile groq --auto-approve
uv run keystone job "List the chillers" --seed my_project.json --profile groq   # your own seed JSON
```

`job` prints the route, the plan, each lookup, each action and its approval state, any question
for a person, and the report. Without `--auto-approve` it stops at the first action that needs a
person and prints that draft. To work a job step by step with your own approvals, drive it over
MCP (`start_job`, `list_approvals`, `approve`).
`--auto-approve` exists for the simulation only.

## Seen jobs, unseen jobs, and the conductor

Keystone sorts every goal into one of three kinds. The code that sorts it is `route_job` in
`runtime/jobspec.py`. Playbooks are data files in `playbooks/*.yaml`.

- **Seen jobs are playbooks.** A playbook is a YAML file: an id, some verbs and nouns, and a list
  of steps. Rules pick it with **no model call**. A goal matches when it has one of the verbs AND
  one of the nouns of exactly one playbook, and the party or record ids it names (for example
  `PO-2601` or `V-POLAR`) match real items. "Get V-POLAR to acknowledge their purchase order" matches
  `chase_confirm_po`. If two playbooks fit, or the goal has a negation (don't, never, cancel,
  stop, without, unless), the rules step aside and the compile call decides. The model then picks
  from a menu of playbooks, or says `unsupported`.
- **Unseen jobs are composed.** If no playbook fits but the job can be done with the whitelisted
  specialists (`find_vendors`, `compare_bids`, `spec_check`, `report`, `chase`, `collect_doc`),
  the model proposes a short plan. **Code validates it** (the steps are on the whitelist, at most
  6, the package and spec exist, selectors match real items, `report` is the last step). A
  **human approves the plan once** (a Tier-2 `approve_plan` intent, shown with each step's tier
  and the records it will touch). Nothing runs before that. When the job finishes, the plan is
  **learned**: saved as a playbook (`playbook_learned` event plus a YAML file in the run's
  `playbooks/learned/` folder). The same wording next time runs by rule, with no model call and
  no second approval. A learned plan **generalises** (R75a): the package it was approved for
  becomes a parameter (`{package}`, with `example:` keeping the original), and words that only
  described that package ("480 V", "switchgear") are not kept. A goal such as *"Check the 15 kV
  transformer quotes against the spec and report which comply"* then matches the same playbook by
  rule when its package resolves from the goal (`resolve_package`; a holder or equipment id for
  chase steps). An unresolved or ambiguous param falls back to the model. On other records the
  read-only steps run without a new plan approval; every send still needs its own approval.
  The ledger records `routed_by: learned`, the params and where the playbook came from.
- **The conductor (1.2): `procure_package`.** A goal such as *"Get the 480 V switchgear package for
  Project Alpha ordered by 2027-03-15 within budget"* runs in code, with no planner call:
  `find_vendors` -> `compare_bids` -> `spec_check` -> `reconcile` -> a Tier-2 order email
  -> `watch_delivery`. Every step is logged as a `specialist_call`. Prices come only from the quote
  documents, and each total is computed from the quote lines. The order email goes through the
  same gate and outbox as every other email, so a human approves it and it is sent once.
  **It also goes and gets the quotes (R75b).** If a capable vendor has no quote on file, the
  conductor sends it one templated request for quotation (Tier 2, step `rfq-<package>-<vendor>`,
  approved like any send) and tracks it as a `quote` item, so the chase runner chases silence by
  the site cadence and escalates `item_silent`. A reply on that item is read by code only (no model
  call): the text is stored verbatim as an engine-written `doc` (`DOC-Q-<vendor>-<message id>`,
  with `source_message`), and `parse_quote` must read and verify it, else the item is escalated
  as `quote_unreadable:<vendor>` with the vendor's text and nothing is guessed. The conductor
  waits until every request is confirmed or escalated, or `spec.quotes_due` (default need-by minus
  21 days), then compares the quotes in hand. Fewer than two verified quotes: `too_few_quotes`
  and no order. With every quote already on file nothing changes. Scenarios: `C2-procure-rfq`,
  `C2-procure-rfq-silent`.

- **The specialists sit behind an MCP server (R77a).** The conductor calls its specialists only
  through a `Specialists` interface. The default is in process. `--specialists mcp` (on `run`)
  starts `keystone serve-specialists` as a child process and talks to it over stdio. At the
  first call the conductor lists the server's tools and, for each step, picks the tool whose
  declared input and output properties cover what the step needs (the one named like the step if
  several do). No tool fits, or the call fails: the job escalates
  `specialist_unavailable:<step>` and orders nothing (there is no silent fallback to in-process).
  **The engine never trusts an answer.** Every output must first have the shape its tool declares,
  then equal what the engine computes itself from the same records with the same deterministic
  code: the vendor list, the whole bid table (totals, flags, citations, ranks), each spec verdict,
  the whole `reconcile` result (the chosen bid and every finding; a specialist's finding text
  never reaches a person unless the engine's own reconcile produced it) and the date verdict. A
  wrong or malformed answer is `disagreement:specialist_output`. Each logged `specialist_call`
  carries `transport` (`inproc` or `mcp`), `tool`, `input_sha256` and `tool_output_sha256`. Results
  and events are equal in process and over MCP apart from `transport`
  (`tests/runtime/test_specialists_mcp.py`). The MCP client is async and the engine is not, so the
  client runs on one private event-loop thread and each call blocks on its result.

- **Vendor ship date vs carrier pickup date (R77b).** When the vendor's acknowledgement gives a
  ship date and a party with role `carrier` is on file, the conductor opens a `delivery_confirm`
  item `IT-FRT-<po>` for the carrier; the chase runner asks for the pickup date (one Tier-2 email)
  and the usual reply path verifies the answer. Then `cross_check_dates` compares the two dates:
  the pickup may not be before the ship date, nor more than 2 business days after it, nor after
  the spec's on-site date if it has one. A disagreement is escalated as
  `disagreement:ship_vs_freight` with both replies cited and the options "ask the vendor", "ask the
  carrier", "accept the later date". Keystone picks neither. The report states both dates and
  whether they agree. Scenarios: `C2-procure-freight-ok`, `C2-procure-freight-conflict`. With no
  carrier on file (the other C2 seeds) nothing changes.

**Disagreement checks** (`reconcile`, in `runtime/procure.py`). Each is an escalation that cites
both sides. The order is never drafted from a bid that fails.

| Reason | Meaning |
|---|---|
| `disagreement:cheapest_noncompliant` | The cheapest bid fails the spec (an unstated value counts as a fail). The order is drafted for the cheapest compliant bid. The PM's approval is the pick. |
| `disagreement:price_mismatch` | A quote's stated total, or a line total, is not quantity x unit price. The quote is excluded. |
| `disagreement:vendor_quotes_conflict` | One vendor sent two quotes that differ on total or short-circuit rating. The vendor is excluded. |
| `quote_unverified:<doc>` | The quote could not be parsed and checked against its own text. It is excluded. |
| `over_budget` | The best compliant bid is above the spec's budget. No order is drafted. |
| `order_late` | Today is after the spec's need-by date. No order is drafted. |
| `no_compliant_bid` | Nothing usable is left. |
| `disagreement:ship_vs_freight` | The vendor's ship date and the carrier's pickup date disagree. Both replies are cited; nothing is picked. |
| `specialist_unavailable:<step>` | A specialist's tool is missing, does not fit the step, or the call failed. Nothing is ordered. |
| `disagreement:specialist_output` | A specialist's answer failed the engine's own check (or had the wrong shape). Nothing is ordered on it; if it fails after the order, the question says the order was already sent. |

A separate invariant, `duplicate_order:<package>`, fails a run that sends more than one order for a
package.

**Commands**

```
uv run keystone run C2-procure-switchgear --mode live --profile groq   # happy path
uv run keystone run C2-procure-disagreement --mode live --profile groq # cheapest bid fails the spec
uv run keystone run C2-over-budget --mode live --profile groq          # every bid is over budget
uv run keystone run P-compose-unseen --mode live --profile groq        # unseen job: compose, approve, learn
uv run keystone eval-routing --profile groq --k 2                      # score routing, writes a markdown report (--out)
```

Add `--config <fake.toml>` instead of `--profile groq` to run offline with the test-only fake model.
Over MCP: `list_playbooks`, `approve_plan` and `reject_plan` (the plan text shows in
`list_approvals`); `explain("CAS-<seq>")` draws a conductor or composed run as a tree.
`bench/goals.yaml` holds the goals for `eval-routing`. Goals decided in code must pass 100%.
The eval makes one model call per goal that the rules do not decide.

**Honest limits**
- Rule routing is keywords. A goal with a negation word (don't, do not, never, cancel, stop,
  without, unless) always goes to the model, even if it names submittals or the FAT, so the model
  can refuse it. A goal that fits two playbooks ("Chase V-VOLTA about PO-2601 and report where it
  stands") also goes to the model, which composes chase + report. A negation written another way
  (for example "hold off on chasing") is not caught.
- Quotes must follow one format (`<n>. <item> - qty N @ $X = $Y`, `Total:`, `Voltage:`,
  `Short-circuit rating:`, `Delivery: N weeks`). A quote in another format is `unverified` and
  excluded. An order is only drafted for a bid that states a total.
- A learned playbook generalises only slots the goal itself named (a package, a holder or equipment
  id); other slots stay fixed. Holders and refs resolve by id only, not by name. A reworded goal
  matches by one learned verb (the goal's first word) and one noun. Learning needs at least 3
  content words in the goal (2 after the package words are dropped), and `report` must be last.
- The freight check compares one carrier's pickup date with the vendor's ship date. It uses the
  first carrier on file, does not model transit time, and the spec has no on-site date field yet
  (the check is in code and tested, but dormant).
- Only the procurement steps of the conductor (and the freight check) go through the specialists
  interface. `cpm_risk` is a tool on the server, but the submittal path (A3) still calls it in
  process. The MCP server holds no state, so records travel in every call (fine at this size). The
  engine's re-check runs the same deterministic code (`parse_quote`, `reconcile`) as the specialist,
  so it catches a lying or broken server, not a bug in that shared code. A stuck MCP call fails
  after 30 s and the next wake starts a fresh child; at most one failed call is made per wake.
- The model is a free-tier model (Groq) and the fake model is for tests only. Routing was scored live
  on 33 goals (see the bench table under [Models and profiles](#models-and-profiles)), but one run
  per model is a small sample and the model is not deterministic.

## Hard rules and where the code enforces them

| Brief requirement | Enforced in |
|---|---|
| Ask a human before anything that can't be undone | `runtime/gate.py` puts `send_email` and any unknown action type in Tier 2; `runtime/outbox.py` `submit` stops at `approval_requested`; only `execute_approved` runs it |
| Never do the same thing twice | `runtime/gate.py` `idempotency_key`; `world/service.py` dedupes every write on its key; `Outbox.reconcile` checks the world before any retry; invariant `_duplicate_effects` |
| Pick up after a restart | `runtime/ledger.py` (append-only); `runtime/state.py` `fold`; `Engine._resubmit_open_intents` and `_resubmit_latest_decision`; the `wake_end` marker detects a wake that died |
| Log every action and specialist call | Every step is a ledger event (`intent`, `effect_executed`, `specialist_call`, `escalation`, ...), readable over MCP with `get_trail` |
| Never make anything up | `specialists/extract.py` `verify_quotes` drops any field whose quote isn't in the email; `Engine._claim_check` drops report lines whose evidence doesn't resolve; invariant `_unresolved_report_refs` |
| Cite a source for every answer | Every action, escalation and report line carries `EvidenceRef`s (`runtime/decisions.py`) pointing at a message, record, activity, computation or human approval |
| Confidence, and hand off when unsure | Every decision and report line has `confidence` in 0..1; low-confidence or ambiguous extractions, suspicious instructions and invalid model output become escalations (`Engine._apply_one`, `Engine._run`) |
| Structured JSON | Every model call is schema-validated with a repair loop of at most 2 (`llm/gateway.py`); MCP tools return typed Pydantic models |
| Callable as an MCP server | `mcp/keystone_server.py`, `mcp/world_server.py` |
| No tracking of real people, synthetic data only | `data/alpha/base.json` (all `@example.test`); recipients must be known party ids (`Gate.check`, invariant `_unknown_recipients`) |
| No hard-coded answers | Tests run a test-only scripted model (`testing/fake_policy.py`) that decides only from the state card; it is never offered as a real model |
| Report claims must be true | `runtime/claims.py` `check_report`: a line is dropped if its evidence does not resolve (`no_evidence`), cites a withheld message (`withheld`), or names a date or id its evidence does not contain (`ungrounded:<token>`); invariants `unverified_quote` and `report_line_without_evidence` |
| Confidence is computed, not copied | `runtime/confidence.py`: extraction and action scores from verifiable signals, per-tier thresholds (Tier 1 0.6, Tier 2 0.75); below them the action escalates as `low_confidence` |
| No new contact, bank or amount from an email | `runtime/provenance.py` `check_tier2_provenance`: every contact, bank and amount token in a Tier-2 action must come from the trusted corpus (seed and engine-owned fields), else `gate:provenance:<class>` |
| Refuse work Keystone must never do | `runtime/scope.py` `classify_goal` refuses pay / bank / design / safety / legal goals before any model call; `FORBIDDEN_ACTIONS` are blocked in the gate |
| Bank-change fraud | `Engine._fraud_guard`: freezes the vendor (`freeze-<party>`), withholds the email from the planner, queues a templated call-back to the contact on file, escalates once per vendor across jobs |
| Site rules | `runtime/policy.py`: `rate_limit` and `require_before` rules as world `policy` records, evaluated in the gate (`policy_eval`); a block names the rule and the prior mail or intent that triggered it |
| An approval only holds for the world it was asked about | `runtime/freshness.py`: a Tier-2 intent stores a snapshot; if the vendor wrote again or a named record changed before the send, the outbox voids it (`approval_stale`) and the job re-plans; `approve(id, digest)` refuses a mismatched digest |
| Chase whoever holds the ball | `Submittal.ball_in_court` / `revision` / `bic_since` are engine-owned (a verified complete `submitted` reply hands the ball to the architect); `runtime/gate.py` `ball_not_in_court` blocks an email to a vendor about an item someone else holds |
| A hedged date is not a firm one | `specialists/extract.py`: `ReplyFacts.commitment` (firm / tentative / conditional) with its own verified quote; a deterministic lexicon (`commitment_hedges`) on the date's sentence can only add caution; `specialists/cpm.py` never clears risk on a non-firm date; `Engine._schedule_reconfirms` |

## Models, cost and latency

| Role | Default online (Groq free tier) | Local alternative (Ollama) |
|---|---|---|
| Planner | `openai/gpt-oss-120b` | `qwen3:14b` |
| Extractor | `openai/gpt-oss-20b` | `qwen3:8b` |

- **Cost per run:** $0 on the Groq free tier and with local models. Keystone reports a paid
  cost only when you add prices to `[pricing]` in `keystone.toml`, with their source URL. It
  never guesses a price.
- **Latency per run:** measured live on A3 (Groq `gpt-oss-120b` + `gpt-oss-20b`): 41.7 s of model
  time for 11 calls (committed cassette) and 60.8 s for 12 calls with a crash and restart
  ([`docs/live-eval-2026-12-05.md`](docs/live-eval-2026-12-05.md)); the bench table above gives
  per-model p50. Every run prints its total and median model latency. Since R78, rate-limit
  sleeps are left out of it. The demo prints the recorded latency of that older run.
- The Groq free tier allows about 30 requests a minute per model. The gateway backs off and
  retries on rate limits, and honours `retry-after`.

## Data

All data is synthetic and labelled as synthetic. Project Alpha's seed has 7 parties,
6 equipment items, 9 schedule activities and 6 submittals (`data/alpha/base.json`, see
[`data/README.md`](data/README.md)). No client data, real vendors or real people are used.

## Known limitations

- **Exact paths for a few job families; the general agent for the rest.** Late-submittal chasing
  (A3), tracked-item chasing (PO acknowledgements, closeout documents; R68), the
  failed-factory-test cascade (R69), the procurement conductor and composed jobs (R72) are exact
  and tested. Any other job goes to the general agent (R78). It can read everything and email
  anyone on file (with approval), and it can schedule meetings, post to the team and file documents,
  but it cannot send SMS or make calls: there are no such world entities or tools yet. Measured live on a 20-goal set: 17/20 passed on first try; on the 25-goal set including typed actions, 15/25 in the committed run on a weaker fallback model, and act 5/5 in a later Groq run, with `cant-storage` and `cant-clash` still failing (see [Status](#status) and [Run 10](docs/RESULTS.md#run-10---general-agent-r116)). Expect run-to-run variation.
- **Goal routing is keywords.** `route_goal` is deterministic and only reads the listed
  negation words (a negated goal is compiled, R72e), and a goal that mixes
  submittals with purchase orders is a submittal job. A goal goes to the FAT watch only if it
  names the factory test AND asks to watch, track, monitor or follow it (R78); other FAT goals
  compile. A submittal goal that names a vendor, a contact or an equipment tag works on their open
  submittals only, and "except Volta" leaves Volta out. A vendor whose name starts with an everyday
  word ("Critical Power") needs its first two words.
- **An answer to a question is not a new instruction for a playbook.** The late-submittal and
  tracked-item jobs keep it on record and do not act on it; only the general agent does.
- **MCP Tasks.** `start_job` answers after the job's first wake, so with a live model the handle takes
  a few seconds. There are no push notifications (`subscriptions/listen`); the client polls. One job at a time.
- **The demo recording's latency includes rate-limit waits.** The A3 cassette was recorded on
  the free tier before R78. Re-record it (`--mode record --profile groq`) for real latency.
- **Rule-raised escalations are certain by design.** Escalations raised by deterministic
  checks carry confidence 1.0 with the rule as their signal; everything model-derived is
  computed and capped at 0.95.
- **Unfreezing a vendor is a manual world edit.** There is no "lift freeze" tool yet.
- **Your own data is a seed JSON.** `keystone job --seed` loads any file in the seed format
  (`data/alpha/base.json`), and `keystone import project.csv --out seed.json` builds one from a
  CSV table or a plain submittal log (see [`docs/OPERATIONS.md`](docs/OPERATIONS.md)). A plain log has no
  schedule, so its schedule risk is reported as unknown. There is no direct link to Procore or ACC yet.
- **The receipt is a check, not a signature.** It compares the run's two databases with each other. Someone who
  rewrites both, hashes included, is caught only by a seal kept somewhere else.

## Repository map

| Path | What's there |
|---|---|
| `src/keystone_agent/world/` | The event-sourced simulated project: store, seed, tool surface, scripted vendors |
| `src/keystone_agent/runtime/` | The agent: ledger, fold, gate, outbox, planner, engine, and the trust layer (claims, confidence, provenance, scope, policy, freshness) |
| `src/keystone_agent/specialists/` | `cpm.py` (critical path) and `extract.py` (quote-verified reply extraction) |
| `src/keystone_agent/harness/` | Virtual clock, scenarios, faults, the simulation loop, invariants, checkpoints, the judge event injector (`inject.py`) |
| `src/keystone_agent/llm/` | Gateway, record/replay cassettes, model benchmark |
| `src/keystone_agent/mcp/`, `host.py`, `cli.py` | The interfaces |
| `src/keystone_agent/ui.py`, `web/` | The browser app (`keystone ui`): a JSON API over `Host`, and the page |
| `playbooks/` | Playbooks as YAML (`learned/` holds saved ones); `bench/goals.yaml` is the routing eval's goal list |
| `scenarios/` | Scenario files: `A3-late-submittals.yaml`, the 1.3 brief-coverage `B-*.yaml`, the Tier C trust scenarios `C-*.yaml` |
| `docs/` | Design, research, plans, handoff, walkthroughs |

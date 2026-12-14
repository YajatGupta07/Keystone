# Keystone operations

## State directory

`KEYSTONE_HOME`, when set, holds all runtime state: `runs/` (ledger and world per job), `cassettes/`
(new `record`-mode recordings; `replay` prefers one there, else the repo's), `config/`
(`connectors.toml`, tokens; read when the process starts) and `logs/`. Unset, nothing changes:
`runs/` and `cassettes/` in the repo, `~/.config/keystone`, `~/.keystone/logs`. Prompts, scenarios
and seeds always load from the package/repo.

## One writer per run directory

`keystone job`, `keystone serve`, `keystone daemon` and `keystone approve` take an OS lock on
`<run dir>.lock` (for example `runs/daemon.lock`, next to the run directory) before they touch the
ledger. `serve` locks its own work directory (`runs/serve`), and `serve-world` locks `runs/serve-world`. A second process exits with code 2 and
"another keystone process holds ...". The OS drops the lock when the process dies, so a crash leaves
nothing to clean up. Use another `KEYSTONE_HOME` or `--workdir` to run two jobs side by side.
`run` and `resume` take the same lock (R118).

## Importing your project

`keystone import project.csv --out seed.json`, then `keystone job "<goal>" --seed seed.json`.
CSV has a `table` column (`party`, `equipment`, `activity`, `submittal`, `po`, `package`, `spec`,
`item`) and one column per field of that record; empty cells are unset, list fields use `;`.
JSON uses the seed shape (`{"party": [...], ...}`). The import checks required fields, ISO dates
(YYYY-MM-DD), email shape, unknown columns, and that submittal/PO vendor and equipment ids exist,
and lists every problem. Include a `KEYSTONE` party (role `agent`): the agent's own mailbox.
See `examples/project.csv` (fictional data).

A CSV with no `table` column is read as a plain submittal log, one submittal per row. It needs the number, vendor,
email and due date; contact, status, title, spec section and equipment are used when present. The import prints which
heading it used for what. Name a heading it cannot match with `--col due="Final Due Date"`, and the date format
with `--date-format %m/%d/%Y`. See `examples/submittal_log.csv`. There is no schedule in a log, so risk is unknown.

## Time

`keystone job` runs on a simulated clock: it starts at `--start` (default 2027-01-11T09:00) and
steps `--days` forward as fast as the work allows. `--clock real` starts that clock at the current
wall-clock time (UTC) instead (exclusive with `--start`). The clock still steps, it does not wait; the
`daemon` below is what wakes a job as real time passes.

## Daemon

`keystone daemon "<goal>" --seed seed.json --interval 300` starts one standing job on the wall
clock (UTC). Its run lives in `runs/daemon` (or `--workdir`), and `daemon.json` there keeps the goal,
seeds, start and length (`--days`, default 365), so a restart keeps the same start and end. Run it
again without a goal to resume. A new daemon on a run that another daemon owns is refused at start-up.

Each tick takes the run's lock, reopens the run from disk, polls the real channels (when
`connectors.toml` exists), wakes what is due, and lets go. Between ticks the run is free for
`keystone approve`. A tick that finds the lock taken is skipped. A tick that fails is logged
(scrubbed; one ERROR per streak) and retried with a doubling wait, capped at 1 hour.
Ctrl-C stops it after the current tick (SIGTERM does too, on POSIX only; on Windows use Ctrl-C or
stop the process). `--max-iterations N` stops after N ticks. The first tick after the process starts recovers like a restart
(reconciles anything a crash left half done); later ticks reopen quietly: with nothing due and no
new mail they add no ledger events and call no model.

## Install

`uv sync` in the repo (Python 3.12 is pinned), then `uv run keystone setup` for the first-run
wizard (keys optional, default profile, connectors optional). Check with `uv run keystone demo`
(replays a recording, needs no key).

## Environment variables (names only; never put values in docs, tickets or logs)

| Variable | Use |
|---|---|
| `KEYSTONE_HOME` | State directory (see above). |
| `KEYSTONE_APPROVER` | Who the ledger records as approving. Unset: "unidentified". |
| `KEYSTONE_HTTP_TOKEN` | Bearer token required by `serve --http` (unless `--insecure-local`). |
| `KEYSTONE_PROFILE` | Default model profile. |
| `GROQ_API_KEY`, `GEMINI_API_KEY` | Model keys (a trailing `S`, e.g. `GROQ_API_KEYS`, takes a comma-separated list). |

## Starting it

- `keystone serve` (stdio) or `keystone serve --http --port 8765` (127.0.0.1 only; needs the token):
  the MCP server a person or agent client talks to.
- `keystone daemon "<goal>" --seed seed.json`: the standing background job (below).
- `keystone job "<goal>" --seed seed.json`: one run, stops at the first action that needs a person.

## Approving Tier-2 actions

Anything external or irreversible (sending mail, issuing a PO) waits in the ledger until a person
approves it. For a job or daemon run:

    keystone approvals [--workdir DIR]            # what waits (read only)
    keystone approve <approval_id> [--workdir DIR] [--deny --note "why"]

`approve` waits up to 30 s (`--wait`) for a running tick to let go of the lock and applies the decision.
A daemon run continues at the daemon's next tick. A `keystone job` run has no daemon, so `approve` itself
takes it to its next stop, with the job's own model. The ledger records `KEYSTONE_APPROVER` as the
approver (else the OS user); a different OS user is kept as `claimed_by`. An action whose world
changed since it was asked comes back `stale`: nothing is sent and Keystone asks again.
Through the MCP server (`keystone serve`) the same decisions are the `approvals`, `approve` and
`reject` tools, with an optional digest that makes a changed action fail instead of being approved.

## Where things live

Under `$KEYSTONE_HOME` (or the repo default): `runs/<name>/ledger.db` (every decision and action,
append-only), `runs/<name>/world.db`, `runs/archive/<UTC time>/<name>` (earlier runs moved aside
when a new one starts; the newest `archive_keep` are kept), `logs/keystone.log` (rotating,
secret-scrubbed), `cassettes/`, `config/connectors.toml` and tokens (owner-only).

## Backup and export

Stop the process (or copy while no writer holds `<run>.lock`) and copy the whole `$KEYSTONE_HOME`.
`keystone export <run dir or scenario id> --out audit.jsonl [--format csv]` writes events, approvals
(with approver) and sent messages for an auditor; it only reads.

## Upgrading

Databases carry a schema version (`PRAGMA user_version`, `dbversion.py`). A newer Keystone migrates
an older file when it opens it. An older Keystone refuses a newer file ("upgrade Keystone"), and a
SQLite file that is not Keystone's is refused. Back up first; there is no downgrade.

## Common errors

| Message | Fix |
|---|---|
| "another keystone process holds ...lock" | Another `job`/`serve`/`daemon` owns that run. Stop it, or use another `KEYSTONE_HOME` / `--workdir`. A crash never leaves a stale lock. |
| `LLMUnavailable` (quota, 429, unreachable) | The provider refused or is down. Keystone retries on a schedule; set the other vendor's key (the profile falls back) or wait. Nothing was sent. |
| `ReplayMiss` | `--mode replay` has no recording for this exact request. Use `--mode live` (needs a key) or `record`. |
| `stale` approval / digest mismatch | The world changed after the action was asked. Re-read `approvals` and approve the new one. |
| 401 from `serve --http` | The bearer token is missing or wrong (`Authorization: Bearer <token>`). |
| "needs a model: set ..." | No key for the chosen profile; set the variable or run `keystone setup`. |

## Google OAuth

While the Google Cloud OAuth consent screen is in "Testing" status, Google expires the refresh
token after 7 days: Gmail/Calendar then report `auth_error` and you must run the Google login
again. Publish the app (or use an internal Workspace app) to avoid the weekly re-login.

## Not yet

- `approve` works on `job` and daemon runs, not on `serve` runs (use the MCP tools there).
- The lock covers `job`, `run`, `resume`, `serve`, `serve-world`, `daemon`, `approve` and `ui`.
- `ui` binds 127.0.0.1 only and has no login: anyone using this computer can approve. Its runs are in
  `runs/ui`, uploaded projects in `runs/ui/projects`. It never uses real Gmail, Calendar or Slack.
- No service wrapper (systemd / Windows service); run the daemon under your own supervisor.
- `import` covers the seed tables only (no policies or documents); no incremental re-import.
- `KEYSTONE_HOME/config` is read when the process starts; changing the variable needs a restart.

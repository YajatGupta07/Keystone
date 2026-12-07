# Keystone operations

## State directory

`KEYSTONE_HOME`, when set, holds all runtime state: `runs/` (ledger and world per job), `cassettes/`
(new `record`-mode recordings; `replay` prefers one there, else the repo's), `config/`
(`connectors.toml`, tokens; read when the process starts) and `logs/`. Unset, nothing changes:
`runs/` and `cassettes/` in the repo, `~/.config/keystone`, `~/.keystone/logs`. Prompts, scenarios
and seeds always load from the package/repo.

## One writer per state directory

`keystone job` and `keystone serve` (and `daemon`) take an OS lock on `<run dir>.lock` (for example
`runs/serve.lock`, next to the run directory) before they touch the ledger. A second process exits
with code 2 and "another keystone process holds ...". The OS drops the lock when the process
dies, so a crash leaves nothing to clean up. Use another `KEYSTONE_HOME` or `--workdir` to run two
jobs side by side. Not locked yet: `run`, `resume`, `serve-world`.

## Importing your project

`keystone import project.csv --out seed.json`, then `keystone job "<goal>" --seed seed.json`.
CSV has a `table` column (`party`, `equipment`, `activity`, `submittal`, `po`, `package`, `spec`,
`item`) and one column per field of that record; empty cells are unset, list fields use `;`.
JSON uses the seed shape (`{"party": [...], ...}`). The import checks required fields, ISO dates
(YYYY-MM-DD), email shape, unknown columns, and that submittal/PO vendor and equipment ids exist,
and lists every problem. Include a `KEYSTONE` party (role `agent`): the agent's own mailbox.
See `examples/project.csv` (fictional data).

## Time

`keystone job` runs on a simulated clock: it starts at `--start` (default 2027-01-11T09:00) and
steps `--days` forward as fast as the work allows. `--clock real` starts that clock at the current
wall-clock time instead (exclusive with `--start`). The clock still steps, it does not wait; the
`daemon` below is what wakes a job as real time passes.

## Daemon

`keystone daemon "<goal>" --seed seed.json --interval 300` starts one standing job on the wall
clock; every tick polls the real channels (when `connectors.toml` exists) and wakes what is due.
Run it again without a goal to resume the same run (`runs/daemon`, or `--workdir`). Ctrl-C or
SIGTERM stops it after the current tick. `--max-iterations N` stops after N ticks. A failing tick
is logged (scrubbed) and retried next interval. It takes the single-writer lock, so `serve`
cannot touch the same run at the same time.

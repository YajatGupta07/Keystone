# Keystone operations

## State directory

`KEYSTONE_HOME`, when set, holds all runtime state: `runs/` (ledger and world per job), `cassettes/`
(new `record`-mode recordings; `replay` prefers one there, else the repo's), `config/`
(`connectors.toml`, tokens; read when the process starts) and `logs/`. Unset, nothing changes:
`runs/` and `cassettes/` in the repo, `~/.config/keystone`, `~/.keystone/logs`. Prompts, scenarios
and seeds always load from the package/repo.

# Changelog

## 0.1.0

First tagged release of Keystone, a durable procurement agent for construction subcontract buying.

- Event-sourced agent: append-only ledger, exactly-once outbox (intent, approval, execute,
  confirm, reconcile), crash recovery from the ledger and world files.
- Reversibility tiers: external or irreversible actions wait for a human approval bound to the
  exact action digest (stale approvals are withdrawn, not sent).
- Playbooks for late submittals, PO acknowledgement and procurement, plus a general read-only
  agent for other goals; the LLM never writes engine-owned fields.
- Trust layer: claim checking against ledger and world evidence, computed confidence, scope
  refusal, site policies, `explain` for any decision.
- Project Alpha simulated world with scripted parties; optional real Gmail, Calendar and Slack
  channels; generated worlds and scenario evals; record/replay model cassettes.
- Interfaces: `keystone` CLI (`run`, `job`, `demo`, `story`, `export`, `serve`, `serve-world`)
  and MCP servers. `serve --http` requires a bearer token (`KEYSTONE_HTTP_TOKEN`).
- Audit: previous runs are archived, never deleted; the approver is recorded in the ledger
  (`--approver` / `KEYSTONE_APPROVER`); `keystone export` writes events, approvals and sent
  messages as JSONL or CSV; SQLite schemas are versioned; a rotating log lives under
  `KEYSTONE_HOME` (default `~/.keystone/logs`).
- Windows: secret files get a user-only ACL; CI runs on Linux, Windows and macOS.

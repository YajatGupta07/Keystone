# Slack approvals and outgoing webhooks

Two ways to connect Keystone to the tools a company already uses. Neither needs a public URL.

## 1. Approve from Slack with reactions

**The problem.** A Tier-2 action (an email to a vendor) waits for a human. Today that human runs
`keystone approve`. In a company people live in Slack, so we ask there.

**Why reactions, not buttons.** Slack buttons call back to a public HTTPS endpoint we would have to
host. Reactions are read with the bot token we already use, so it works from a laptop.

**Files.**
- `connectors/slack.py`: four small additions to the Slack adapter: `bot_user` (who are we, so we
  ignore our own reactions), `post` (a plain message tagged with a key), `find` (look a message up
  by that key, only if our bot wrote it), `reactions` (who reacted with what).
- `connectors/slack_approvals.py`: the logic, one function `run_pass`. Per pass:
  1. For each waiting approval with no entry in our state: look for our message by key
     (`find`); if there is none, post it. The key is a hash of the approval id, so a crash between
     posting and saving the state means the next pass finds the message instead of posting twice.
  2. Save `{approval id: message ts}` plus the `run_id` to `slack_approvals.json` in the run dir
     (message keys are run-scoped, and a different run id resets the file; shadow runs never post). A file, not a
     ledger event: it is bookkeeping about Slack, not a fact about the job. The ledger stays
     exactly what the engine wrote.
  3. For each open message read the reactions. Drop the bot and anyone not in `slack_approvers`
     (logged). Check mark only: `sim.approve(id, by="slack:<user>")`. X only: `sim.reject`.
     Both: reply once asking for a single decision. Then reply in the thread with the outcome.
  4. If the approval was already decided elsewhere (CLI, UI), stop watching it.
- `connectors/config.py`: `slack_approvers` (a list of Slack user ids, validated).
- `connectors/__init__.py`: `build_approvals_slack`, which builds the adapter when both
  `slack_jobs_channel` and `slack_approvers` are set. It is a separate switch from `enabled`.
- `cli.py`: the daemon tick calls the pass after it steps the job; `keystone slack-approvals` does
  one pass for `keystone job` runs (and carries the job on afterwards, like `keystone approve`).

**Trust boundary.** Only the jobs channel; only messages whose ts we recorded or whose key matches
and which carry a `bot_id`; only allow-listed users. Message text is escaped so model text cannot
ping a channel, and nothing is ever executed from text someone typed. The approval goes through
the same `sim.approve` as the CLI, so the freshness guard still applies: a stale approval is not
sent, and the thread says so.

**Slack scopes:** `reactions:read`, `chat:write`, `channels:history` (`groups:history` for a
private channel).

## 2. Outgoing webhooks

**The problem.** Zapier, n8n and Power Automate can fan Keystone's news out to Teams, Jira, a
sheet, anything, if Keystone can call a URL.

**Files.**
- `webhooks.py`: `deliver_pending` reads the ledger (read-only), turns events into seven webhook
  events, and POSTs each after a cursor.
  - Mapping: `approval_requested` becomes `approval_needed`; granted or denied becomes
    `approval_decided`; a confirmed `update_record` with a `promised_date` becomes `date_recorded`;
    an escalation is `refusal` if the engine classifies it as a refusal (same classifier as
    `keystone refusals`), else `escalation`; a stale approval is a `refusal`; the report is
    `report_ready` and `job_finished`.
  - Signing: HMAC-SHA256 of `"<ts>." + body`, headers `X-Keystone-Signature: sha256=<hex>` and
    `X-Keystone-Timestamp` (unix seconds). The receiver rejects requests older than 5 minutes
    (a captured request cannot be replayed later) and dedupes on `run_id` + `seq` + `event`.
  - Every body carries `"shadow": true/false` from `run.json`; shadow runs have drafts only.
  - The cursor file also stores the `run_id`; a different run in the same dir starts from seq 1.
  - Delivery id: a hash of run id, ledger seq and event name, so a re-send has the same id.
  - Cursor and backoff: `webhooks.json` in the run dir stores the last fully delivered seq. It
    moves only after a 2xx. The first failure stops the pass (order is kept) and sets a wait of
    30 s doubling to an hour. A crash after a POST but before the cursor write re-sends the same
    delivery id (at-least-once; the receiver dedupes).
  - `push` is the safe wrapper the CLI uses: it never raises.
- `connectors/config.py`: the `[webhooks]` table; https only (http for localhost); unknown keys
  rejected, so a `secret = ...` line in the toml is an error, not a silent leak.
- `connectors/auth.py`: `webhook_save` and `webhook_secret`, the same owner-only file handling as
  the Slack token. The secret is never printed or logged.
- `cli.py`: `_push_webhooks` runs after `keystone job`, `keystone approve`, `keystone slack-approvals`
  and each daemon tick; `keystone connect webhook` stores the secret; `keystone webhooks test`
  sends a signed `ping`.

**What is not in the payload:** nothing that is not already in the ledger. The first delivery on
an existing run sends its whole history, so a new receiver sees everything once.

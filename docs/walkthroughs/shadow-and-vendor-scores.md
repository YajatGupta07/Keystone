# Walkthrough: shadow mode and vendor scores

Two features for a pilot on a real company. Shadow mode lets a contractor run Keystone on their
real submittal log and inbox with nothing ever leaving. Vendor scores turn what the runs recorded
into plain per-vendor facts. Neither invents anything: both read the ledger and the world.

## 1. Shadow mode: what it is and why it is safe

**The promise:** in a shadow run no email, Slack post, invite or PO is ever delivered. The job still
reads real inbound mail (reads are allowed) and still plans, drafts and escalates.

**Where it is enforced (one choke point, two guards):**

- `src/keystone_agent/runtime/outbox.py`. Every action that touches the outside goes through
  `Outbox._execute`. With `shadow=True` it does not call the world for any type outside
  `SHADOW_LOCAL_TYPES` (`read`, `note`, `approve_plan`, `update_record`, `update_schedule`,
  `file_document`: these only change the local copy of the company's data). Every other type, and
  any unknown type, becomes a draft: `_shadow_draft` returns the full text, recipient, evidence and
  the time it would have gone, and that is written to the ledger as the normal `effect_executed`
  result with `"shadow": true`. The rest of the outbox (exactly-once keys, approval, confirm) is
  unchanged, so a draft is never made twice.
- `src/keystone_agent/connectors/shadow.py`. `ShadowRouter` wraps the real router. It still lets the
  poller read, but `deliver_once` raises `ShadowViolation` and `lookup_once` finds nothing. If a bug
  ever bypassed the outbox, a real send would still fail loudly.

**Staying shadow:** `Simulation` writes `"shadow": true` into `run.json` when the run starts.
`Simulation.resume` reads it back and overrides whatever the caller passes, so a crash restart,
the daemon's next tick and `keystone approve` all reopen the run as shadow. Nothing can turn it off.

**Approvals:** in shadow, `Simulation` approves automatically (including for parties mapped to real
people, which normal auto-approve never does) with the approver name `shadow-auto (nothing is sent)`.
This is safe only because nothing leaves, and the ledger and story say so.

**No invented replies:** because nothing is sent, the simulated vendors never receive a message and
never answer. Only real inbound mail can move a shadow job.

**Where it shows:** CLI lines and the receipt print `SHADOW: nothing was sent`; the story page has a
banner and each draft card says it was drafted, not sent; `keystone export` starts with a run record
that says shadow; the receipt counts `shadow_drafts` and does not complain that sends have no message.

## 2. `keystone shadow-report`

`src/keystone_agent/shadow.py`. For each submittal named by a draft or an escalation: the first
`send_email` draft (when Keystone would have first chased), the submittal's `due` date and the days
late at that moment, every draft with its text and evidence, and every escalation with its reason.
Refs: `AP-...` for a draft, `E-<seq>` for an escalation (both work with `keystone explain`). It
does not compute savings. `--out shadow.md` writes Markdown, `--json` prints data.

## 3. Vendor scores

`src/keystone_agent/vendors.py`, read-only, over one or more run folders.

| Number | Where it comes from |
| --- | --- |
| chases sent | executed `send_email` intents to the vendor that name submittals (callbacks and acks excluded). Shadow runs count `chases_drafted` instead. |
| replies, median reply time | vendor messages to Keystone in the world. Hours are plain clock hours from a sent chase to the next reply (same thread first), not business hours. A chase is matched once. No reply: `n/a`. |
| promises | applied `update_record` of a submittal's `promised_date` from the vendor's message |
| kept / slipped / unknown | slipped: a later, different date was recorded for the same submittal, or it was delivered after the date. kept: recorded submitted or approved on or before the date. unknown: no outcome recorded yet |
| silence escalations | `item_silent` escalations for the vendor's submittals |
| bank-change flags | `fraud_guard:bank_change` escalations about the vendor (the fraud guard saw a bank-change request in its mail) |

Each number comes with its refs (`<run>:ledger:<seq>`, `<run>:message:<id>`, `<run>:E-<seq>`) in
`--json` and in the MCP result, so any figure can be checked in the ledger.

**The label** is a transparent rule, not a score: `unresponsive` when 2 or more chases were sent and
nothing came back; else `watch` when any promise slipped or there is a silence escalation or
bank-change flag (a bank-change request is often a fraud attempt, so it means watch, not blame);
else `reliable` with 2 or more promises kept; else `insufficient data`. The rule is printed with
every result.

Use it: `keystone vendors --workdir runs/job [--workdir runs/more] [--json]`, or the MCP tool
`vendor_scores` (read-only; `runs` names folders under the workdir, nothing outside is read).

## 4. How to explain it in one minute

"Shadow mode proves Keystone is safe to try: the outbox turns every outgoing action into a ledger
draft, a second guard makes real delivery impossible, and the flag is stored in the run so nothing
restarts it live. The report then shows exactly what it would have done and when. Vendor scores take
the same ledger and count how vendors actually behaved, with a reference for every number."

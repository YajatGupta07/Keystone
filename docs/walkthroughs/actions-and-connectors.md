# Walkthrough: typed actions and real channels (Parts B and C)

Keystone used to have two ways to touch the world: send an email, or update a record. Parts B and
C add three more typed actions, and let the world's writes reach real Gmail, Google Calendar and
Slack. Everything below is checked against the code; file paths are given so you can open the
function while you explain it. Design: `docs/superpowers/specs/2026-12-05-actions-and-connectors-design.md`.
Rulings: `docs/handoff/build-ledger.md` R94 to R113.

---

## 0. The idea in five lines

1. Every external or irreversible thing the agent does is an **action** with a tier. The gate
   decides, in code, whether it needs a human (Tier 2) or may run at once (Tier 1).
2. Five typed actions beyond `send_email`/`update_record` exist: `issue_po`, `update_schedule`,
   `post_team_update`, `schedule_meeting`, `file_document`.
3. If a party is **mapped** in `connectors.toml`, the world write goes to the real service
   **first**, and only then is it written to the world. Nothing mapped: the old simulated path.
4. Each real send carries a key, so after any crash Keystone can ask the service "did this
   already go out?" and never sends twice.
5. Real replies come back through a **poller** and enter the world as ordinary messages, so the
   quarantined extractor reads them exactly like a simulated reply.

```
action ─► gate (tier) ─► intent ─► [approval if Tier 2] ─► outbox.execute ─► WorldService write
                                                                              │ mapped party?
                                              no ─► simulated world write ◄───┤
                                              yes ─► router.deliver_once (lookup, then send)
                                                     ─► world data event ─► effect_recorded
real Gmail/Slack/Calendar ─► Poller.poll ─► world message / rsvp / job request ─► wake ─► extractor
```

---

## 1. The five typed actions

Tier table: `TIER_BY_ACTION` in `src/keystone_agent/runtime/gate.py`. Executors:
`Outbox._execute` in `runtime/outbox.py`. World writes: `world/service.py`.

| Action | What it does | Tier | Why that tier |
|---|---|---|---|
| `issue_po` | Emails the vendor a purchase order and writes the PO record, as one idempotent effect (`WorldService.po_issue`). Only the engine's procurement path makes it. | 2 | It commits money outside the company. A human approves the PO text. |
| `update_schedule` | Sets an activity's `duration_days` (and keeps `baseline_duration_days`). The FAT cascade uses it to write the slip into the schedule. | 1 | Internal and reversible: it only edits our own plan, and the record history shows who changed it. |
| `post_team_update` | Posts a message to a team member, on Slack if they have a Slack id mapped, else by email. | 1 | Internal people only. A post to a non-internal party is refused by the gate (`not_internal`), and an invariant (`team_post_not_internal`) double-checks. |
| `schedule_meeting` | Creates a meeting and invites attendees (a real Calendar invite when mapped). | 1 or 2 | `tier_of` makes it Tier 1 only when every attendee is on file with an internal role; any external or unknown attendee makes it Tier 2, because an invite is mail sent outside. |
| `file_document` | Files a document record (a quote, a FAT report) linked to the message it came from. Text is the message body verbatim. | 1 | Internal bookkeeping, never leaves the system, and never routes to a real channel. |

Two guards you can mention:
- The playbook planner is fenced to `PLANNER_ACTIONS` (`note`, `read`, `send_email`,
  `update_record`) in `Engine._submit_proposed`. Anything else it proposes is blocked as
  `gate:not_offered`. Only the general agent (`runtime/general.py`) may propose `post_team_update`,
  `schedule_meeting` and `file_document`. `issue_po` and `update_schedule` are engine-only
  (`gate:engine_only_action`).
- An action type with no table entry is Tier 2 (fail safe), so a new type can never run unreviewed.

---

## 2. Deliver first, then record: exactly-once on real services

The problem: a real email cannot be un-sent. If Keystone wrote "sent" to its world and then
crashed before sending, the world would lie. If it sent and crashed before writing, a restart
would send again. So the order is fixed (`WorldService.mail_send`, `team_post`, `po_issue`,
`meeting_create`, and `_deliver_external` in `world/service.py`):

1. If the effect is already recorded, return it (a duplicate).
2. Ask the service whether this key was already delivered: `router.deliver_once` calls
   `adapter.lookup(...)` first (`connectors/router.py`).
3. If not, `adapter.deliver(...)`. An outage or auth failure raises here, **before** anything is
   written to the world. The outbox records `effect_failed` and the next wake retries.
4. Only now write the world data event (carrying `external {channel, id}`), then
   `effect_recorded`.

**The key.** `external_key(run_id, key) = sha256(f"{run_id}:{key}")` (`connectors/base.py`). The
ledger key is deterministic (good for tests and cassettes); the key sent to Google or Slack also
mixes in a random `run_id`, stored in `run.json` in the run directory. A second rehearsal of the
same scenario gets a new run id, so it never collides with the first rehearsal's email, event or
post, while a restart of the same run reuses its run id and stays exactly-once.

**How each service holds the key** (`connectors/gmail.py`, `calendar.py`, `slack.py`):
- Gmail: header `Message-ID: <{key}@keystone.invalid>` plus a footer line `Keystone ref: {key[:20]}`.
  `lookup` tries `rfc822msgid:` search, then a quoted footer search, then scans the 50 newest SENT
  messages comparing the header. Whether Gmail keeps a client-set Message-ID is still unverified:
  `scripts/live_smoke.py` prints the answer (spec 6.3).
- Calendar: the event id **is** the key (64 lowercase hex). A 409 `duplicate` on insert means it
  exists; `lookup` is `events.get`.
- Slack: `chat.postMessage` carries `metadata.event_payload.key`; `lookup` scans channel history
  (and the thread, for a threaded post) for that key.

Honest limit to know: a Gmail send older than the 50 newest sent mails that search has not yet
indexed would be missed by the last fallback (resend risk; ledger R105).

---

## 3. How a crash is repaired

Three layers, all in code you can open:

1. **Reconcile** (`Outbox.reconcile`, `runtime/outbox.py`): runs at the start of a restart wake.
   For every intent it asks "does the effect exist?" It looks at the effect record, then the world
   data events, and, for a mapped write that has neither, asks the adapter (`_finish_adapter_only`).
   If the real service holds the key, it finishes the world write with the id it found
   (`WorldService.adopt_external`, so it cannot send again on an eventually consistent miss) and
   confirms. An unapproved Tier-2 intent is never looked up: it cannot have been sent.
2. **Crash points.** `after_deliver:<type>` (sent, nothing in the world yet) and
   `after_data:<type>` (world message written, effect not yet recorded) are injectable
   (`--crash-at`, `Simulation`'s `CrashHook`). Both are repaired by reconcile without a second
   send. Tests: `tests/world`, `tests/harness`.
3. **Resume after a real kill.** `keystone resume <scenario>` (`cli.py`) calls
   `Simulation.resume` (`harness/simulation.py`). It reads `run.json` back, so the **same run_id**
   is reused (otherwise the keys would not match what the dead process sent), restores the clock,
   timers and faults from `sim_state.json` (written atomically after every engine call), re-asks
   the scripted NPCs about every message, then runs a `restart` wake, which reconciles first. A
   live run without connectors is refused, so it can never resume as a simulation by accident.
   Test: `tests/harness/_kill_child.py` is SIGKILLed after `after_deliver:send_email`, resumed,
   and every key is delivered once.

A failed credential is not a crash: it becomes `effect_failed {error: connector_auth, channel}`,
one escalation per channel (`connector_auth:<channel>`), and the engine retries once a human
re-runs `keystone connect ...`.

---

## 4. How a real reply reaches the extractor

`connectors/poller.py`, `Poller.poll()`. It runs at the start of every `Simulation.step_until` in a live run, also
before any job exists (that is how a job request gets seen).

- **Fetch.** Each enabled adapter's `fetch_new(cursor)`. One channel failing is recorded as
  `poll_error` (once per distinct text) and never stops the others.
- **Gmail trust gate** (`gmail._authenticated`): only mail whose topmost `Authentication-Results`
  header comes from `mx.google.com` and shows `dmarc=pass`, or `dkim=pass` signed by the sender's
  own domain, is kept. Anything else is counted in `skipped_unauthenticated` and dropped. It also
  fails closed on odd headers (address literals, non-ASCII, comments that could fake a result).
  Quoted history is cut so Keystone never reads its own words back (`_clean_body`).
- **Party map.** The sender becomes a party only through `ConnectorConfig.party_for_email` /
  `party_for_slack` (bare address or user id, case-insensitive; display names never count).
  Everyone else is written as `inbound_unmapped` with a SHA-256 of the sender, never the address,
  and dropped.
- **Thread linking.** A reply lands in the world thread of our own post whose external id equals
  the Gmail `threadId` / Slack `thread_ts`, or in the thread of an earlier inbound with the same
  ref. Our reply goes out threaded: `WorldService._reply_to` adds `In-Reply-To`/`References`
  or `thread_ts`.
- **Dedupe.** `external_seen {channel, id}` events plus any connector-caused data event that
  already carries the external id. Every poll rebuilds this from the world log, so a restart
  needs no extra state, and a crash between the message and its marker never repeats it.
- **Into the world.** The reply becomes a `message_delivered` event (cause `connector`). The
  next wake's inbound observer hands it to the quarantined extractor
  (`specialists/extract.py`), which must quote the evidence, exactly as for a simulated reply.
- **Calendar RSVPs** patch `meeting.rsvps[party]` only for a party already in the attendee list.
  A decline escalates once (`meeting_declined:<meeting>:<party>`).

---

## 5. New jobs from Slack and Gmail

Also in `Poller._handle`, from an **internal-role** party only (`INTERNAL_ROLES`):
- Slack: a message in the **jobs channel** starting `keystone:`; the rest is the goal.
  Other chatter in that channel is dropped.
- Gmail: a subject starting `Job:`. Only the subject is the goal; the body is never read as one.
- A goal is capped at 2000 characters; an empty goal becomes a refused request.

The request is stored as a `job_request` record. `Simulation._process_requests` refuses
out-of-scope goals (`classify_goal`, same scope rules as always), starts the oldest queued
request when no job is running, and sends exactly one acknowledgement (step `ack-<request id>`, text frozen at first attempt so
a retry has the same key). The ack is a `post_team_update`, so it is a Tier-1 team post: it goes
to the Slack team channel when the requesting party has a `slack_user`, else by Gmail. It does
not necessarily go back into the jobs channel the request came from.

---

## 6. Live-run safety

A live run is `sim_load_scenario(live_channels=True)` over MCP. It needs
`~/.config/keystone/connectors.toml`, otherwise it is a tool error. Rules in force:

- **Never auto-approve a real recipient.** `Simulation._schedule_followups` skips the
  auto-approval timer for any intent whose recipient or any attendee is a mapped party
  (`_real_party`), and `until_quiet` treats it as waiting on a human. Only `Host.approve` by a
  person moves it. The approve timer re-checks `_real_party` when it fires, so a timer made
  before a party became real still never approves.
- **No fabricated events from a mapped party** (hard rule 1). In a live run, scripted `inject`
  events, NPC replies and scripted RSVPs for mapped parties are skipped, and `sim_inject` raises
  for `vendor_reply`, `approver_away`, `date_slip`, `price_change` or a duplicate that would
  speak as a mapped party (`Simulation._refuse_fabricated`). `tool_outage` and `kill_restart`
  stay allowed, because they invent nothing.
- **Mapped writes never touch the simulated NPCs** (`on_outbound` is skipped when the write
  carries an external id).
- **Fail closed config**: unknown keys, unknown channels or one address mapped to two parties
  is a load error (`connectors/config.py`). `connectors status` and `keystone doctor` print
  counts and party ids, never addresses, Slack ids or tokens.
- **Credentials** live outside the repo, mode 0600 (`connectors/auth.py`). Tests never touch
  the network (adapters run on `httpx.MockTransport`, and `FakeAdapter` for the world tests).

---

## 7. The new FAT report filing (R112)

The spec said the FAT cascade files a report, but the cascade had no such step. R112 added
`fat_file_report` right after `fat_apply` (`runtime/orchestrator.py`). For each verified FAT message it
submits one Tier-1 `file_document` with step id `docs-fat-<message id>`, args
`{kind: fat_report, about: [equipment]}`, and text equal to the message body. The step id is
keyed by message, so a second wake or a crash files nothing twice. Both the failure mail and the
pass mail file one (the H2 checkpoint allows 1 to 2). It makes no model call, so the H1 cascade
is now 8 + 4 calls.

---

## 8. The H2 hybrid demo (`scenarios/H2-fat-hybrid.yaml`)

Same story as H1, but teammates play the people. Mapped in `connectors.toml`: `V-VOLTA`, `P-PM`
(Gmail and Slack) and `P-CARRIER`.

1. The PM posts in the Slack jobs channel: `keystone: watch the FAT of SWGR-2A ...`. The poller
   makes a job request, a job starts, and the PM gets one acknowledgement.
2. A teammate, as Volta, emails that SWGR-2A failed its FAT with a re-test date. The Gmail gate
   accepts it, the extractor reads it, and the cascade runs: `fat_apply`, `file_document`
   (fat_report), `slip_impact`, `update_schedule` (Tier 1), `ship_release_check` (shipping
   blocked), `delivery_reconfirm` (email to the carrier, Tier 2), `retest_meeting` (invite to
   Volta and the PM, Tier 2), `pm_alert` (escalation plus a Slack post).
3. Each Tier-2 action waits for a human to approve over MCP. After approval it is delivered to
   Gmail or Calendar. Teammates accept the invite, the carrier replies by email, and the poller
   applies both.
4. A later "re-test passed" email: shipping is allowed, no second alert, final report.

Offline, the same scenario runs in CI with `FakeAdapter` playing the teammates
(`tests/harness/test_h2_hybrid.py`), so the checkpoints are tested without any network.
The live rehearsal itself is run by hand after `scripts/live_smoke.py` passes.

---

## 9. If asked "how would you prove it works for real?"

`uv run python scripts/live_smoke.py <party id>` sends one synthetic email, invite and Slack post
to a mapped teammate, looks each up again by its key, and runs one `fetch_new` per channel. It
uses a fresh run id, so it cannot collide with a real run, and prints ids and counts only.

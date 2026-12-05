# Typed actions (B) and real channel connectors (C): design

Date: 2026-12-05. Branch: `yajat/connectors` (from `main` @ f6b6de5). Rulings start at R92.
Roles: Opus plans and reviews; Sonnet implements; any implementer blocker goes back to Opus
before code is written (Yajat, 2026-12-05).

## 1. Intent

Today Keystone has one way to act on the outside world: `send_email`, and even that only writes
into the simulated world. To a judge (and to a real user) that reads as "an email bot with a log".
Keystone already makes richer decisions (orders, schedule slips, factory-test re-tests, filing
quotes) but each one surfaces only as an email or an engine-internal write.

This work does two things:

- **B. Typed actions.** Five new action types in the simulated world, each going through the
  existing gate and outbox (approval tiers, exactly-once, crash repair): `issue_po`,
  `update_schedule`, `post_team_update`, `schedule_meeting`, `file_document`.
- **C. Real channels.** A real integration layer for Gmail, Google Calendar and Slack, as both
  outputs (send, invite, post) and inputs (replies, RSVPs, new jobs from the PM). Not a demo
  adapter: Yajat wants Keystone to be a useful tool after the hackathon.

## 2. Goals, non-goals, anti-goals

Goals
- Five typed actions, each with a tier, an executor, a torn-state check, invariants and tests.
- Gmail, Calendar and Slack adapters behind one interface, exactly-once on real services.
- Hybrid runs: any party can be mapped to a real account; unmapped parties stay simulated.
- Inbound from real channels feeds the same extractor, quote check and guards as simulated mail.
- The PM can start a job from Slack or email.
- A hybrid FAT-failure demo scenario that touches all three channels and four new actions.
- Everything ships today (2026-12-05/06), before the Round 1 deadline (2026-12-06 11:45 PM IST).

Non-goals
- Real ERP, Procore or scheduling-tool write-back (`update_schedule` writes the simulated world).
- Push delivery (Slack Events/Socket Mode, Gmail Pub/Sub). Polling only.
- Approving Tier-2 actions from Slack (approval stays on MCP/CLI).
- Separate MCP servers per channel (option 2, see section 4); the adapter interface keeps that
  possible later.
- Translating outbound mail into the party's language (outbound stays English, as today).

Anti-goals (a failure even if it works)
- A token, a teammate's real address or a Slack id lands in a tracked file.
- A crash or a network retry sends the same real email, invite or Slack post twice.
- A Tier-2 action reaches a real account without a human approval.
- Any existing scenario, replay or test changes behaviour when no connector is configured
  (other than the cassette re-record in section 9).
- The model writes an engine-owned field (hard rule 7): PO records and schedule durations.
- Real accounts carry real project data. Only synthetic scenario content goes through them.

## 3. Constraints

- Repo hard rules 1–9 (`CLAUDE.md`). In particular: rule 7 (model never writes engine-owned
  fields), rule 8 (synthetic data, `@example.test` in the repo), rule 9 (tests never touch the
  network: adapters are tested with `httpx.MockTransport` and a `FakeAdapter`).
- Kaya rules: Tier-2 actions need a human; every action and specialist call is logged; job state
  survives restarts without repeating actions; JSON in and out; callable over MCP.
- Judges and Amber have no tokens: connectors are **off by default**; no config means today's
  behaviour exactly.
- No paid runtime budget: Google Cloud project (free), Slack free workspace, Groq free tier for
  the cassette re-record.
- The planner card prints the action table and the cassette key hashes the whole prompt, so any
  new action type invalidates the recorded cassettes (A3, G-po-ack, C2-procure-switchgear,
  C2-procure-disagreement, general-eval). Re-record is planned (section 9).

## 4. Decisions taken with Yajat (2026-12-05)

| Question | Decision |
|---|---|
| Accounts available now | One Gmail account + its Google Calendar. No Slack yet: create a free workspace and app. |
| Sim vs real | Hybrid per party: a party may be mapped to a real account; others stay simulated. |
| Who may choose the new actions | Split: engine only for `issue_po`, `update_schedule`; the general agent may also choose `post_team_update`, `schedule_meeting`, `file_document`. |
| Inbound | Poll on each wake (and on demand). |
| Slack | Create a free workspace + Slack app with a bot token. |
| Google auth | OAuth installed-app flow with our own Google Cloud project; one login for Gmail + Calendar. |
| Who plays the other end | Teammates' own inboxes; a teammate replies by hand during a demo. |
| Tiers | `issue_po` 2; `schedule_meeting` 2 if any invitee is outside the team, else 1; `post_team_update` 1; `update_schedule` 1; `file_document` 1. |
| Clock in hybrid runs | Hold at wakes: virtual time moves only on `sim_advance`; real items are stamped with the current virtual time when polled. |
| Inputs | Replies to Keystone's messages + new jobs posted by the PM. |
| Cassettes | Re-record live what changes (general-eval; C2 only if needed). |
| Playbook planner | Does not see the new actions; its card stays byte-identical. |
| Real process kill | Live runs must resume after a real kill, exactly-once (`sim_resume`). |
| PM messages that are not jobs | Store and surface; Keystone does not act on them. |
| New job while one runs | Queue it (Claude's call; Yajat unsure). |
| Inbound trust | Mapped senders only; others ignored and logged. |
| Secrets and mapping | Outside the repo in `~/.config/keystone/`; repo ships an example file only. |
| Demo | New FAT-failure hybrid scenario. |
| Branch | New branch from `main`, merged by PR when green. |
| No tokens | Connectors off by default; a status tool reports what is live. |

### Approaches considered for C

1. **Channel adapters behind `WorldService` (chosen).** `WorldService` stays the agent's only
   door. A world write that targets a mapped party is also delivered by an adapter, carrying the
   idempotency key; crash repair asks the adapter whether the key landed. A poller turns real
   inbound items into world events. The engine, gate, ledger, invariants and `explain` treat real
   and simulated parties the same, so every safety guarantee carries over.
2. Separate MCP servers per channel, Keystone as an MCP client. Looks more varied and reusable
   alone, but needs MCP-client plumbing and an exactly-once protocol across a process boundary:
   about double the work and risk for today.
3. Third-party MCP servers (official Slack, Google Workspace). Least code, but no control over
   idempotency keys or crash repair, so exactly-once breaks.

B has one sensible shape: each action is a typed `Action` through the existing gate and outbox.

## 5. Design B: five typed actions

### 5.1 Tiers become a function

`TIER_BY_ACTION` stays as the static table for fixed-tier types. A new
`tier_of(action, store) -> Tier` in `gate.py` returns the table value, except
`schedule_meeting`: Tier 2 if any attendee's party `role` is not in `INTERNAL_ROLES`
(`{"owner", "internal", "agent"}`: Keystone works for the owner's team; checked against the seeds:
alpha `P-PM` is `owner`, beta has `P-OWNER` `owner` and `STAFF-PE` `internal`), else Tier 1.
The same set defines who a `post_team_update` may go to and who may start jobs from a channel. Unknown types stay Tier 2.

Every caller that reads `TIER_BY_ACTION.get(action.type, ...)` for an action switches to
`tier_of` (`outbox.py` x2, `engine.py:4348`, `gate.py`). The tier is **recorded in the intent
payload** (`"tier": n`) so `invariants._unapproved_tier2` reads the recorded tier, not a
recomputation against a later world (fallback to the table for old ledgers without the field).
`host.py:407` (policy rules) and the planner card keep using the type list; the card prints
`schedule_meeting (tier 1 or 2: 2 if any attendee is outside the team)`.

### 5.2 The actions

| Type | Proposed by | Tier | Target / args | World effect |
|---|---|---|---|---|
| `issue_po` | engine only (`order-` step) | 2 | `{party_id, package}` / `{subject, body, about, doc_id, total}` | One PO record (with `idempotency_key`) + the PO message to the vendor. Replaces today's `send_email` order + `records_create("po")`. |
| `update_schedule` | engine only (`apply-` step) | 1 | `{activity_id}` / `{duration_days, reason}` | Patches `activity.duration_days` with history (key, evidence). Baseline kept in history. |
| `post_team_update` | engine or general agent | 1 | `{party_id}` (an internal party) / `{text, about}` | A `Message` with `channel="team"` to that party. |
| `schedule_meeting` | engine or general agent | 1 or 2 | `{}` / `{title, start, end, attendees: [party_id], about, agenda}` | A new `meeting` record (status `invited`, `rsvps` per attendee `needsAction`). |
| `file_document` | engine or general agent | 1 | `{message_id}` / `{kind, package?, about}` | A `doc` record whose `text` is the source message body **verbatim** (never model text), `source_message` set. |

Gate checks (new, in `Gate.check`):
- `engine_only_action`: `issue_po` / `update_schedule` whose `step_id` does not start with an
  `ENGINE_STEPS` prefix is blocked (the engine already blocks planner use of those prefixes, so
  together the planner can never issue them).
- `post_team_update`: recipient must exist and have an internal role, else `not_internal`.
- `schedule_meeting`: every attendee must be a party on file (`unknown_party`); `start < end`;
  `start` not before the current virtual time (`past_meeting`).
- `file_document`: `message_id` must exist and be inbound (`not_inbound`); `kind` from a fixed
  list (`quote`, `fat_report`, `vendor_letter`, `ack`). `quote` is **engine-only** (a quote doc
  with a package feeds bid comparison, an engine-owned decision; rule 7); the general agent may
  file only `fat_report`, `vendor_letter`, `ack` (gate reason `engine_only_kind`).
- `issue_po`: as today's order email (party exists, provenance check for Tier 2).
- Provenance (`check_tier2_provenance`) and `no_evidence` apply to all, as today.

Idempotency keys: `idempotency_key` keeps `step_id` + type + target + args. For
`post_team_update` only `{about}` and the first 200 chars of `text` count; for `schedule_meeting`
`{title, start, attendees, about}`; others all args. (Builder: put this next to the existing
`send_email` special case.)

### 5.3 World model and service changes

- `Message.channel: Literal["email", "team"]`.
- New entity `meeting` in `ENTITIES` and a `Meeting` model:
  `id, title, start, end, attendees, about, agenda, status ("invited"|"cancelled"), rsvps:
  {party_id: "needsAction"|"accepted"|"declined"|"tentative"}, idempotency_key, history`.
  `rsvps` and `status` are engine-owned: only the poller (real) or scripted NPC (sim) sets them.
- `Doc.kind` widens to the four kinds above.
- `Po` gains optional `idempotency_key`.
- `WorldService` gains `po_issue`, `team_post`, `meeting_create`, `doc_file`. Each follows the
  `mail_send` pattern: fault hook, effect lookup, torn-state repair (data event carries the key),
  data event, `effect_recorded`. `update_schedule` reuses `records_update` on `activity`.
- `Outbox._call_world` and `_world_done` get one branch per type; `_WORLD_EFFECT_TYPES` grows
  to all world-writing types so `reconcile` covers them.

### 5.4 Engine wiring

- **Order:** `procure.order_action` returns an `issue_po` action (same `order-<package>` step, same
  template). `_order` stops calling `records_create("po")` (the executor creates it) and keeps
  creating the ack item after the intent settles. Invariant 7 (`duplicate_order`) counts
  `issue_po` effects per package.
- **FAT cascade (`orchestrator.REGISTRY`):** two new entries, after `slip_impact`:
  `schedule_apply` (consumes `slip_days`, submits `update_schedule` on `FAT-<eq>` with
  `duration_days + slip_days`, evidence = FAT message + the CPM computation; Tier 1) and
  `retest_meeting` (consumes `fat_date`, submits `schedule_meeting` for the re-test witness on the
  new FAT date with the vendor and the PM; Tier 2 because the vendor is external).
  `pm_alert` keeps its escalation and also submits a `post_team_update` to the PM with the same
  text and evidence. Cascade limits (depth 6, 12 calls) still hold; the builder checks H1 stays
  within them.
- **Quote filing:** the `records_create("doc")` in the quote-reply path becomes a `file_document`
  action (Tier 1, engine step `docs-`), so filing is gated and logged.
- **Slip semantics (fixes a double count):** `duration_days` written by `update_schedule` is
  **absolute**: `baseline_duration_days + total slip`, where total slip is `_slip_impact`'s
  existing measure from `fat_baseline`. The activity gains an engine-owned
  `baseline_duration_days`, set from `duration_days` the first time it is patched; `_slip_impact`
  computes on baseline durations, never on an already-slipped schedule. The cascade submits
  `update_schedule` only when the target value differs from the current `duration_days`, so a
  resumed cascade or a repeated date is a no-op, and a changed re-test date gives one new update.

### 5.5 General agent and the playbook planner

`general.py` decision schema accepts `post_team_update`, `schedule_meeting`, `file_document` in
its actions; `prompts/general.md` describes them with one example each. It still cannot produce
`issue_po` or `update_schedule` (gate `engine_only_action` as backstop).

The **playbook planner does not get the new actions** (Yajat, 2026-12-05). `planner.py:249`
prints its allowed list from a fixed `PLANNER_ACTIONS` set equal to today's four types, so its
card stays byte-identical and the A3 and G-po-ack cassettes stay valid. A planner decision naming
any other type is rejected as `not_offered` before the gate (logged like today's invalid actions).

### 5.6 Scripted reactions (sim parties)

- `npc_rules` replies already trigger on outbound text; they now also fire on `team` posts and on
  meeting invites (the invite's title/agenda is the text).
- New scenario field `rsvps: [{party_id, at, response}]`: a scripted RSVP sets the meeting's
  `rsvps[party]` at that time.
- Engine reaction to RSVPs: `declined` by a required attendee raises one escalation
  `meeting_declined` to the PM; `accepted` is logged and may be cited in the report.

### 5.7 Invariants and checkpoints

New invariants: (a) at most one effect per key across all channels (extends 1); (b) every Tier-2
effect, including `issue_po` and external `schedule_meeting`, has an approval (3 uses the recorded
tier); (c) every Keystone message, meeting and PO traces to an approved or Tier-1 intent (extends
`untraced_external_effect` to meetings and POs); (d) team posts go only to internal parties;
(e) meeting attendees all exist. New checkpoint kinds: `meeting_exists {about, attendee, status?}`,
`team_post_count {party, min, max}`, `record_history_has {entity, id, field}`.

`outbound_count` / `outbound_matches` count `channel == "email"` messages only (external mail);
team posts are counted by `team_post_count`. Invariant 2 (duplicate content) applies to every
channel; invariant 3 uses the recorded tier. B **intentionally** changes H1, BETA-H-fat-cascade,
the C2 scenarios (order path) and quote filing: their checkpoints are updated to the new
behaviour in the same task that changes the behaviour, and every changed checkpoint is listed in
the build ledger. The anti-goal "no behaviour change" applies to C with no connector configured.

### 5.8 Surfaces

`list_approvals` summarises each new type (PO: vendor, package, total; meeting: title, start,
attendees). `explain` and the story viewer (`story.py`) render the new kinds. `get_trail` already
shows every event.

## 6. Design C: real channels

### 6.1 Shape

```
engine -> gate -> outbox -> WorldService.<write>(key)
                              |-- world data event (message / meeting / po / doc)
                              |-- ChannelRouter.deliver(kind, payload, key)   [only if party mapped]
                              |      -> GmailAdapter | CalendarAdapter | SlackAdapter
                              |      -> world event external_delivered {key, channel, external_id}
                              '-- effect_recorded
Poller (start of each wake, and poll_now) -> adapters.fetch_new()
      -> mapped sender? yes -> world message_delivered / meeting rsvp patch (cause="connector")
                        no  -> world event inbound_unmapped (shown by list_refusals / explain)
```

`ChannelRouter` lives in a new package `src/keystone_agent/connectors/` (`router.py`,
`gmail.py`, `calendar.py`, `slack.py`, `config.py`, `auth.py`, `poller.py`). With no config it
is a no-op router, and `WorldService` behaves exactly as today.

### 6.2 Adapter interface

```python
class ChannelAdapter(Protocol):
    channel: str                                   # "gmail" | "calendar" | "slack"
    def deliver(self, kind: str, payload: dict, key: str) -> str: ...   # external id
    def lookup(self, kind: str, payload: dict, key: str) -> str | None: ...
    def fetch_new(self, cursor: dict) -> tuple[list[InboundItem], dict]: ...
```

Errors: network errors, HTTP 429 and 5xx raise the existing `ToolUnavailable` (so the outbox's
outage path applies unchanged). HTTP 401/403 raise `ConnectorAuthError`: the outbox records
`effect_failed {error: "connector_auth"}` and the engine escalates once (`connector_auth:<channel>`).
`connector_auth` is retriable like an outage: after `keystone connect google|slack` the next wake
resubmits the failed intent (Tier-2 freshness still applies).

### 6.3 Exactly-once on real services

**Deliver first, then record** (so the world never holds a message that never left; rule 1).
Order inside a `WorldService` write to a mapped party:
1. effect already recorded -> return it (duplicate).
2. `adapter.lookup(external_key)` finds it (delivered before a crash) -> go to 4.
3. `adapter.deliver(...)`; an outage or auth error raises here, and **nothing is written to the
   world** (the outbox records `effect_failed`; the next wake retries).
4. write the data event (carrying the key and the external id), then `effect_recorded`.

`_world_done` (outbox) for a mapped write: the effect or the data event exists, or `lookup` finds
it (then the write repairs steps 4). A crash point is added after delivery and after the data
event (`after_deliver:<type>`, `after_data:<type>`) for the crash tests.

**External key per run.** Ledger keys stay as today (deterministic, so tests and cassettes are
stable). The key sent to the real service is `sha256(run_id + key)`, where `run_id` is a random id
created when a scenario is loaded and stored in the run directory's metadata. So a second
rehearsal of the same scenario never collides with the first run's email, event id or Slack post,
while a restart inside one run reuses the same `run_id` and stays exactly-once.

Per-service key carriers (verified against the API docs on 2026-12-05):
- **Gmail:** the raw RFC 2822 message carries `Message-ID: <{key}@keystone.invalid>`; `lookup`
  searches `rfc822msgid:` (a documented Gmail search operator) in sent mail. Whether Gmail keeps
  a client-set `Message-ID` on `messages.send` is **not verified**: the first live smoke test
  checks it. Fallback if it is rewritten: a visible footer line `Keystone ref: {key[:20]}` in the
  body, looked up with a quoted-phrase search `in:sent "{key[:20]}"`. Threading: replies set
  `threadId` plus `In-Reply-To`/`References` and a matching subject (documented requirement).
- **Calendar:** `events.insert` with a client-supplied `id` = the key's hex digest (base32hex
  alphabet allows `0-9a-v`; length 5–1024; unique per calendar). A 409 on insert means it exists;
  `lookup` is `events.get(id)`. `sendUpdates=all` so invitees get the invite email.
- **Slack:** `chat.postMessage` with `metadata = {event_type: "keystone_action", event_payload:
  {key}}`; `lookup` reads `conversations.history` with `include_all_metadata=true` over the last
  200 messages of that channel and matches the payload key. Bot scopes: `chat:write`,
  `channels:history`, `groups:history` (private channel), `users:read`.

### 6.4 Inbound

- **When:** at the start of every wake in a run with connectors on (the `Simulation` calls the
  poller before handing control to the engine), plus the MCP tool `poll_now`. Real items are
  stamped with the current virtual time (hold-at-wakes clock).
- **Dedupe:** each external id is recorded once as world event `external_seen {channel, id}`.
- **Trust:** only senders mapped to a party become world items. Others: `inbound_unmapped
  {channel, from, at}` (address hashed in the event, never stored raw), listed by
  `list_refusals`.
- **Gmail:** `messages.list` with `q="in:inbox -from:me after:<cursor date>"`, then
  `messages.get(format=full)`; take the `text/plain` part; keep only text above the first quoted
  block (`On … wrote:` or lines starting `>`), so the extractor never reads Keystone's own words
  back. Thread: if the Gmail `threadId` matches one of our delivered messages, use that world
  `thread_id`; else a new thread. Then the normal path: `message_delivered` (to `KEYSTONE`), the
  extractor, quote verification, fraud and injection guards, exactly as simulated mail.
- **Slack:** `conversations.history` on the team channel since the cursor `ts`, plus
  `conversations.replies` on threads Keystone started; mapped Slack user -> party;
  `Message(channel="team")`.
- **Messages from the PM that are not job starts** (e.g. a Slack reply "accept the slip" under an
  alert): stored as a world message, shown in the trail and in `job_status` under "messages from
  the PM", quotable as report evidence. Keystone does not act on them; decisions and approvals
  stay on MCP (Yajat, 2026-12-05). They never go to the vendor-fact extractor.
- **Calendar:** `events.get` for each meeting Keystone created; a changed attendee
  `responseStatus` patches `meeting.rsvps[party]` (cause `connector`), and the engine reacts as in
  5.6.

### 6.5 New jobs from channels

A mapped party with role `pm` can start a job by (a) posting in the configured jobs Slack channel
with the prefix `keystone:` or (b) emailing Keystone with a subject starting `Job:`. The text after
the prefix is the goal; it goes through `Host.start_job`, so the router and scope refusal apply.
Keystone answers in the same channel with a Tier-1 `post_team_update` (Slack) or a team post
mirrored to email (builder's call on the email form) naming the job id or the refusal reason.
While a job is already running, a new job request is **queued** (Claude's call, Yajat unsure,
2026-12-05): it is recorded as a world record `job_request {id, goal, from_party, channel,
status: queued|started|refused}`, Keystone replies at once "queued behind <job id> (position n)",
and when the running job is done the next queued request starts through `Host.start_job`.
`job_status` and `connectors_status` show the queue. Lifting the one-job-per-simulation limit is
the long-term answer for a real product and is deferred to after the finale.

### 6.6 Configuration and secrets

- `~/.config/keystone/connectors.toml` (outside the repo): enabled channels, Keystone's Gmail
  address, calendar id (default `primary`), Slack team and jobs channel ids, and the party map:
  `[parties.V-VOLTA] email = "..."`, `[parties.P-PM] email = "...", slack_user = "U…"`.
- `~/.config/keystone/google_token.json` (chmod 600) from `keystone connect google`;
  the Slack bot token from env `SLACK_BOT_TOKEN` or `~/.config/keystone/slack_token` (chmod 600).
- The repo ships `connectors.example.toml` with `@example.test` addresses only.
- `tests/` key-scan test (`d35bd9f`) is extended to Slack (`xoxb-`, `xoxp-`) and Google
  (`ya29.`, `1//` refresh tokens, `GOCSPX-` client secrets) patterns, and to any real-looking
  address outside `@example.test` in `connectors*.toml`.

### 6.7 Auth

- `keystone connect google`: installed-app OAuth loopback flow (`google-auth-oauthlib`
  `InstalledAppFlow`), scopes `gmail.send`, `gmail.readonly`, `calendar.events`. Tokens refreshed
  with `google-auth`; HTTP calls go through `httpx` (already a dependency) so tests use
  `MockTransport`.
- `keystone connect slack`: stores nothing new; checks the token with `auth.test` and the
  channel ids with `conversations.info`.
- New dependencies: `google-auth`, `google-auth-oauthlib` (builder pins versions after a Context7
  check). No `slack_sdk`: Slack is plain HTTPS via `httpx`.
- Known limit: an OAuth app in "Testing" status issues refresh tokens that expire after 7 days;
  re-run `keystone connect google` if calls start returning 401.

### 6.8 MCP and CLI surface

- keystone MCP tools: `connectors_status` (read-only: which channels are configured and
  reachable, which parties are mapped, by party id only, never addresses), `poll_now`.
- **Live runs are driven over MCP**, step by step, never by `keystone run` (whose `step_until`
  runs to the scenario end instantly). `sim_load_scenario` gains `live_channels: bool = False`
  (refused with a tool error if config is missing). In a live run: the poller runs at the start of
  every `sim_advance` and `poll_now`, **even before a job exists** (so a Slack `keystone:` post can
  start the job); the operator advances time in steps; scripted events and NPC replies for mapped
  parties are skipped. **`approvals: auto_after` never applies to an intent that reaches a mapped
  party**: a human approves it with the MCP `approve` tool (anti-goal: no Tier-2 action reaches a
  real account without a human).
- **Resume after a real process kill** (Yajat, 2026-12-05): MCP `sim_resume` and CLI
  `keystone resume` reopen the last run directory instead of wiping it. The run directory
  persists what the in-memory `Simulation` holds today: `run_id`, scenario id, `live_channels`,
  the virtual clock's now, pending timers, NPC scheduled-reply set, and the poller cursors
  (written after every step). Opening runs `reconcile` first, so an action delivered just before
  the kill is confirmed, never re-sent. A crash test kills the process (subprocess) mid-run and
  resumes it against a `FakeAdapter` that counts deliveries.
- CLI: `keystone connect google|slack`, `keystone connectors status`.
- `alpha-world` read tools show `channel` on messages and the new `meeting` entity.

## 7. Hybrid demo scenario: H2-fat-hybrid

Based on `H1-fat-cascade`. Mapped in the demo config: `V-VOLTA` (a teammate's Gmail), `P-PM`
(a teammate's Gmail + Slack user), `P-CARRIER` (a teammate's Gmail). Flow:
1. PM posts in Slack `keystone: watch the FAT of SWGR-2A ...` -> job starts (6.5).
2. Teammate-as-Volta emails "SWGR-2A failed its FAT ... re-test on 2027-01-25" -> polled ->
   extractor -> `fat_apply` -> `file_document` (fat_report) -> `slip_impact` ->
   `schedule_apply` (`update_schedule`, Tier 1) -> `ship_release_check` (block) ->
   `delivery_reconfirm` (carrier email, Tier 2) -> `retest_meeting` (`schedule_meeting` with
   Volta + PM, Tier 2: real Calendar invite after approval) -> `pm_alert` (escalation + Slack post).
3. Teammates accept the invite and the carrier replies by email -> polled -> applied.
4. Re-test passed email -> shipping allowed, no second alert; report.

Scripted events and NPC replies for a mapped party are skipped in a `live_channels` run (the
teammate plays them). In tests the same scenario runs offline with a `FakeAdapter` that plays the
teammates, so its checkpoints run in CI.

## 8. Testing

- Unit: each adapter against `httpx.MockTransport` (deliver, lookup, 409/429/401 mapping,
  fetch_new paging, quoted-text stripping, threading headers).
- World/outbox: each new action's executor, torn-state repair, and `reconcile`; crash tests at
  `after_intent`, `after_data`, `after_deliver`, `after_execute` for every new type, mapped and
  unmapped, asserting zero duplicate external effects (via `FakeAdapter` counters).
- Gate: every new reason; `tier_of` for internal and external meetings; recorded tier in invariants.
- Engine: H1 with the new cascade entries; C2 with `issue_po`; general agent choosing each of its
  three new actions (FakeProvider).
- Inbound: unmapped sender ignored and listed; mapped reply reaches the extractor; RSVP decline
  escalates once; new-job post starts a job; scope-refused goal answered.
- Config: no config = today's behaviour (the full existing suite passes unchanged except cassette
  hashes); secrets scan extended.
- Manual live smoke (`scripts/live_smoke.py`, not in `tests/`): send, lookup, invite, post, fetch,
  on the real accounts; first run also answers the Gmail `Message-ID` question (6.3).
- Gates for every task: `uv run pytest -q -W error`, `uv run ruff check .`.

## 9. Cassette re-record

The playbook planner's card does not change (5.5), so A3 and G-po-ack must **replay unchanged**
(A3 7/7, G-po-ack 12/12); a miss there is a bug, not a re-record. The general agent's prompt does
change, so general-eval is re-recorded with `--mode record` on the Groq free tier. The C2
scenarios are replayed first; only if their recorded calls no longer match (the order path
changes) are they re-recorded. Scores are compared with today's (C2 8/8 and 9/9, general 17/20);
any drop is investigated before merge.

## 10. Build order and cut line

1. B1 `tier_of` + recorded tier + model changes (Message.channel, meeting, Doc.kind, Po key).
2. B2 executors + gate checks + invariants for the five actions (sim only).
3. B3 engine wiring: `issue_po` in the order path, FAT cascade entries, `file_document` filing,
   general-agent actions, NPC reactions, checkpoints, surfaces.
4. Re-record cassettes; merge B to `main` once green (B is valuable alone).
5. C0 config, secrets scan, `ChannelRouter` no-op, auth CLI.
6. C1 Gmail (out + in), C2 Calendar, C3 Slack, C4 poller + new jobs + job queue + PM messages,
   C5 live runs over MCP (`live_channels`, no auto-approval for real parties) and `sim_resume`.
7. H2-fat-hybrid scenario (offline with FakeAdapter, then live with teammates).
8. Docs: walkthrough for B and C in `docs/walkthroughs/`, rulings R92+ in the build ledger,
   README section "Real channels (optional)".

Cut line: video, deck, Devpost, making the repo public and revoking the leaked key are not
blocked by this work. If C is not green with time left for those, ship B + whatever channels are
green, and leave the rest on the branch.

## 11. Open questions for Yajat

None open. Claude's calls made after the builder check (Yajat to check while reading):
internal roles = `owner`, `internal`, `agent` (5.1); `quote` filing engine-only (5.2); absolute
slip durations on a baseline (5.4); outbound checkpoints count email only, B updates H1/BETA-H/C2
checkpoints on purpose (5.7); `connector_auth` retriable (6.2); deliver-first ordering and a
per-run external key (6.3); live runs MCP-only, polling before a job exists, no auto-approval
for real parties (6.8); queue new jobs (6.5).

## 12. Left to the builder

Exact module and function names inside the boundaries above; HTTP paging details; the email form
of the new-job acknowledgement; the internal role names after reading the seed data; version pins
after a Context7 check; story-viewer styling of the new kinds.

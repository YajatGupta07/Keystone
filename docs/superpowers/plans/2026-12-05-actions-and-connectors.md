# Typed Actions and Real Channel Connectors Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give Keystone five typed actions in the simulated world (B) and a real Gmail / Google Calendar / Slack integration layer for inputs and outputs (C), keeping every existing safety guarantee.

**Architecture:** B adds action types that ride the existing gate → outbox → `WorldService` path (tier, approval, idempotency key, torn-state repair, invariants). C adds a `connectors` package: adapters behind a `ChannelRouter` that `WorldService` calls for parties mapped to real accounts (deliver first, then record), and a poller that turns real inbound items into world events at each step. Live runs are driven over MCP and can resume after a real process kill.

**Tech Stack:** Python 3.12, uv, pydantic 2, httpx (+ `MockTransport` in tests), sqlite world store and ledger, MCP python SDK, `google-auth` + `google-auth-oauthlib` (new), pytest, ruff.

**Spec:** `docs/superpowers/specs/2026-12-05-actions-and-connectors-design.md` (read it before any task; section numbers below refer to it).

## Global Constraints

- Branch `yajat/connectors`. Commit after each green task. Commit messages: plain conventional commits, **no `Co-Authored-By` line** (Yajat's rule).
- Gates for every task: `uv run pytest -q -W error` and `uv run ruff check .` (line length 100). Never use the system Python.
- Repo hard rules 1–9 in `CLAUDE.md` hold for every line. Rule 9: tests never touch the network or a real model; adapters are tested with `httpx.MockTransport`, the engine with `testing/fake_connectors.FakeAdapter`.
- Rule 7: the model never writes `po` records, `activity.duration_days`, `activity.baseline_duration_days`, `meeting.rsvps`, `meeting.status`.
- Synthetic data only in the repo: `@example.test` addresses, fictional names. No token, real address or Slack id in any tracked file.
- No connector config ⇒ behaviour identical to today, except where B changes behaviour on purpose (spec 5.7).
- `tests/runtime/test_a3_prompt_hash.py` must pass unchanged in every task (the playbook planner's card is frozen, spec 5.5).
- Rulings are logged in `docs/handoff/build-ledger.md` starting at **R92**; each task that makes a ruling or changes a checkpoint adds a line there.
- Implementers: if a step conflicts with the code or the spec, stop and report the conflict; do not improvise (Opus answers, then you continue).

## Review Focus

1. **Gmail rewrites the client `Message-ID`.** Lookup must still find the sent message (footer fallback). Test: `test_gmail_lookup_falls_back_to_footer` (Task 14).
2. **A real reply quotes Keystone's own email below it.** The extractor must see only the new text. Test: `test_gmail_strips_quoted_history` (Task 14).
3. **The same scenario is rehearsed twice on the same real accounts.** No collision with run 1's email, event id or Slack post. Test: `test_external_key_differs_per_run` (Task 12).
4. **The Google token expires mid-run (401).** One `connector_auth` escalation, nothing written to the world, retried after re-login. Test: `test_auth_error_escalates_once_and_retries` (Task 12).
5. **A stranger writes from an unmapped address, or spoofs a mapped display name.** Ignored and listed as unmapped; matching is on the address/user id only, case-insensitive. Test: `test_poller_ignores_unmapped_and_spoofed_display_name` (Task 17).

---

## Part B: typed actions (simulated world)

### Task 1: Tiers as a function, recorded tier, frozen planner card

**Files:**
- Modify: `src/keystone_agent/runtime/gate.py` (add `INTERNAL_ROLES`, `tier_of`; use it in `Gate.check`)
- Modify: `src/keystone_agent/runtime/outbox.py` (`submit`, `_execute`: use `tier_of`; record `"tier"` in the `intent` payload)
- Modify: `src/keystone_agent/runtime/engine.py:4348` (use `tier_of`)
- Modify: `src/keystone_agent/runtime/planner.py:247-250` (print from `PLANNER_ACTIONS`)
- Modify: `src/keystone_agent/harness/invariants.py` (`_unapproved_tier2` reads the recorded tier)
- Test: `tests/runtime/test_gate.py`, `tests/runtime/test_outbox.py`, `tests/harness/test_invariants.py`

**Interfaces:**
- Produces: `INTERNAL_ROLES: frozenset[str] = frozenset({"owner", "internal", "agent"})`; `tier_of(action: Action, store: WorldStore) -> Tier`; `PLANNER_ACTIONS: tuple[str, ...] = ("note", "read", "send_email", "update_record")` in `gate.py`; intent payload gains `"tier": int`.

- [ ] **Step 1: Write failing tests**

```python
# tests/runtime/test_gate.py
def test_tier_of_meeting_internal_only_is_tier1(store_with_parties):
    a = Action(type="schedule_meeting", step_id="s", args={"attendees": ["P-PM"]}, confidence=1, rationale="r")
    assert tier_of(a, store_with_parties) == Tier.INTERNAL

def test_tier_of_meeting_with_vendor_is_tier2(store_with_parties):
    a = Action(type="schedule_meeting", step_id="s", args={"attendees": ["P-PM", "V-VOLTA"]}, confidence=1, rationale="r")
    assert tier_of(a, store_with_parties) == Tier.EXTERNAL

def test_tier_of_unknown_type_is_tier2(store_with_parties):
    assert tier_of(Action(type="wire_money", step_id="s", confidence=1, rationale="r"), store_with_parties) == Tier.EXTERNAL

def test_tier_of_fixed_types():
    # issue_po 2, update_schedule 1, post_team_update 1, file_document 1, send_email 2, note 1, read 0
    ...

# tests/runtime/test_outbox.py
def test_intent_payload_records_tier(...):
    # submit a note -> the intent event payload has "tier": 1
```

```python
# tests/harness/test_invariants.py
def test_unapproved_tier2_uses_recorded_tier():
    # an intent with payload tier 2 of type "schedule_meeting" executed without approval
    # -> "unapproved_tier2_effect:<key>"; same with tier 1 -> no violation
def test_unapproved_tier2_falls_back_to_table_for_old_ledgers():
    # intent payload without "tier", type send_email, no approval -> violation
```

`store_with_parties` is a fixture (in the test file) that loads `data/alpha/base.json` into a temp `WorldStore`.

- [ ] **Step 2: Run them, expect FAIL** (`uv run pytest tests/runtime/test_gate.py tests/runtime/test_outbox.py tests/harness/test_invariants.py -q`)
- [ ] **Step 3: Implement.** `TIER_BY_ACTION` gains `issue_po: 2, update_schedule: 1, post_team_update: 1, file_document: 1, schedule_meeting: 2` (2 is the table value; `tier_of` lowers it to 1 when every attendee's party role is in `INTERNAL_ROLES`; an attendee not on file counts as external). Replace every `TIER_BY_ACTION.get(action.type, Tier.EXTERNAL)` on an action with `tier_of(action, store)`. Planner card loop iterates `PLANNER_ACTIONS` with the table tier (output must be byte-identical to today). `host.py:407` keeps validating against `TIER_BY_ACTION` keys.
- [ ] **Step 4: Run the three files plus `tests/runtime/test_a3_prompt_hash.py`, expect PASS**; then the full gates.
- [ ] **Step 5: Commit** `feat(gate): tier_of, recorded intent tier, frozen planner action list`

### Task 2: World model and executors for the five actions

**Files:**
- Modify: `src/keystone_agent/world/models.py` (`Message.channel`, `Meeting`, `Doc.kind`, `Po.idempotency_key`, `Activity.baseline_duration_days`, `JobRequest`)
- Modify: `src/keystone_agent/world/store.py` (`ENTITIES` += `"meeting"`, `"job_request"`)
- Modify: `src/keystone_agent/world/service.py` (`po_issue`, `team_post`, `meeting_create`, `doc_file`)
- Modify: `src/keystone_agent/runtime/outbox.py` (`_WORLD_EFFECT_TYPES`, `_call_world`, `_world_done`)
- Modify: `src/keystone_agent/runtime/gate.py` (`idempotency_key` special cases)
- Test: `tests/world/test_service.py`, `tests/runtime/test_outbox.py`

**Interfaces:**
- Consumes: Task 1 `tier_of`.
- Produces (models): `Message.channel: Literal["email", "team"]`; `Meeting(id, title, start: datetime, end: datetime, attendees: list[str], about: list[str], agenda: str, status: Literal["invited","cancelled"]="invited", rsvps: dict[str, Literal["needsAction","accepted","declined","tentative"]], idempotency_key: str | None, external_id: str | None = None, history: list[dict] = [])`; `Doc.kind: Literal["quote","fat_report","vendor_letter","ack"]`; `Po.idempotency_key: str | None = None`; `Activity.baseline_duration_days: int | None = None`; `JobRequest(id, goal, from_party, channel: Literal["slack","email","mcp"], status: Literal["queued","started","refused"], job_id: str | None = None, reason: str | None = None, received_at: datetime)`.
- Produces (service, all idempotent on `idempotency_key`, same structure as `mail_send`):
  - `po_issue(party_id: str, package: str, subject: str, body: str, about: list[str], idempotency_key: str, issued: date) -> PoResult` (`PoResult(po_id: str, message_id: str, duplicate: bool)`); PO id `PO-<n>` as `engine._order` computes today; writes the PO message (channel email) then `entity_upsert po` (with the key), then `effect_recorded`.
  - `team_post(party_id: str, text: str, about: list[str], thread_id: str | None, idempotency_key: str) -> SendResult` (Message channel `"team"`, subject `"Team update"`).
  - `meeting_create(title: str, start: datetime, end: datetime, attendees: list[str], about: list[str], agenda: str, idempotency_key: str) -> MeetingResult` (`MeetingResult(meeting_id: str, duplicate: bool)`, id `MTG-<n:04d>`).
  - `doc_file(message_id: str, kind: str, package: str | None, idempotency_key: str) -> DocResult` (`DocResult(doc_id: str, duplicate: bool)`, id `DOC-<n:04d>`, `text` = the message body verbatim, `party_id` = sender, `source_message` = message id, `received` = message date).
  - `update_schedule` uses `records_update("activity", ...)` (no new method).
- Produces (keys): `idempotency_key` keyed args — `post_team_update`: `{"about": sorted(about), "text": text[:200]}`; `schedule_meeting`: `{"title", "start", "attendees": sorted, "about": sorted}`; others: all args.

- [ ] **Step 1: Write failing tests** in `tests/world/test_service.py`, one per method:
  `test_po_issue_creates_po_and_message_once` (second call with same key → `duplicate=True`, still one PO, one message), `test_po_issue_repairs_torn_state` (append the message and PO events by hand without `effect_recorded`, call → `duplicate=True`, effect recorded), `test_team_post_is_team_channel`, `test_meeting_create_once`, `test_doc_file_copies_body_verbatim` (doc `text == message["body"]`), `test_doc_file_rejects_unknown_message` (`KeyError`).
  In `tests/runtime/test_outbox.py`: `test_reconcile_confirms_each_new_type` (parametrize over the five types: execute, drop the `effect_confirmed`/`effect_executed` ledger events to simulate a crash, `reconcile` confirms, world unchanged).
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** the models, entities, service methods, outbox branches (`_call_world` maps `issue_po`→`po_issue`, `post_team_update`→`team_post`, `schedule_meeting`→`meeting_create`, `file_document`→`doc_file`, `update_schedule`→`records_update("activity", target["activity_id"], {"duration_days": ..., "baseline_duration_days": ...})`; `_world_done` finds each by key: message key, `po` with key, `meeting` with key, `doc` with key, activity history key).
- [ ] **Step 4: Run, expect PASS; full gates.**
- [ ] **Step 5: Commit** `feat(world): executors for issue_po, update_schedule, team posts, meetings, filed documents`

### Task 3: Gate checks for the new actions

**Files:** Modify `src/keystone_agent/runtime/gate.py` (`Gate.check`, `ENGINE_STEPS` += `"ack-"`); Test `tests/runtime/test_gate.py`.

**Interfaces:** Produces gate reasons `engine_only_action`, `not_internal`, `unknown_party`, `bad_meeting_time`, `past_meeting`, `not_inbound`, `engine_only_kind`, `bad_doc_kind`. Produces `AGENT_DOC_KINDS = frozenset({"fat_report", "vendor_letter", "ack"})`.

- [ ] **Step 1: Write failing tests** (one each): `test_issue_po_needs_engine_step` (`step_id="x"` → `engine_only_action`; `step_id="order-PKG"` → allowed), `test_update_schedule_needs_engine_step`, `test_team_post_to_vendor_blocked` (`not_internal`), `test_meeting_unknown_attendee_blocked`, `test_meeting_end_before_start_blocked` (`bad_meeting_time`), `test_meeting_in_past_blocked` (`past_meeting`, against `world.clock_now()`), `test_file_document_outbound_message_blocked` (`not_inbound`), `test_agent_cannot_file_quote` (`kind="quote"`, non-engine step → `engine_only_kind`; `step_id="docs-…"` → allowed), `test_file_document_unknown_kind` (`bad_doc_kind`).
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** the checks in `Gate.check` before the provenance check, in the order listed in spec 5.2; `issue_po` also gets the `send_email` party checks (exists, not self).
- [ ] **Step 4: Run, expect PASS; full gates.**
- [ ] **Step 5: Commit** `feat(gate): checks for the new action types`

### Task 4: Invariants and checkpoint kinds

**Files:** Modify `src/keystone_agent/harness/invariants.py`, `src/keystone_agent/harness/checkpoints.py`, `src/keystone_agent/harness/scenario.py` (`Checkpoint.kind` literal); Test `tests/harness/test_invariants.py`, `tests/harness/test_runner.py` (or the checkpoints test file that exists for `_check`).

**Interfaces:** Produces violations `duplicate_effect:<key>` (now across messages, meetings, POs, docs), `untraced_external_effect:<kind>:<id>` (messages, meetings, POs), `team_post_not_internal:<message id>`, `unknown_attendee:<meeting id>:<party>`; checkpoint kinds `meeting_exists {about, attendee, status?}`, `team_post_count {party, min, max}`, `record_history_has {entity, id, field}`; `outbound_count` / `outbound_matches` / `messages_to_party` / `no_outbound_contains` count only `channel == "email"`.

- [ ] **Step 1: Write failing tests** for each violation (build a world + ledger by hand as the existing invariant tests do) and each checkpoint kind; plus `test_outbound_count_ignores_team_posts`.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** `_duplicate_orders` counts `issue_po` effects per package (step `order-<pkg>`), messages and POs both. Untraced: a Keystone message, meeting or PO whose key has no intent, or (tier 2 recorded) no earlier grant.
- [ ] **Step 4: Run, expect PASS; full gates** (existing scenario tests still green: no behaviour changed yet).
- [ ] **Step 5: Commit** `feat(harness): invariants and checkpoints for the new actions`

### Task 5: Scripted reactions and RSVPs (sim parties)

**Files:** Modify `src/keystone_agent/world/npc.py`, `src/keystone_agent/harness/scenario.py` (`ScriptedRsvp`, `Scenario.rsvps`), `src/keystone_agent/harness/simulation.py` (`_handle` kind `rsvp`, `_on_outbound` for team posts and meetings), `src/keystone_agent/world/service.py` (`on_outbound` also called for team posts; new `on_meeting` callback), `src/keystone_agent/runtime/engine.py` (new `_observe_meetings(ctx)` called in `_run` and `_run_general` right after `_cascade_fat`); Test `tests/world/test_npc.py`, `tests/runtime/test_engine.py`.

**Interfaces:**
- Produces: `ScriptedRsvp(party_id: str, at: str, response: Literal["accepted","declined","tentative"], about: list[str])`; `Scenario.rsvps: list[ScriptedRsvp] = []`; timer kind `"rsvp"` patches `meeting.rsvps[party]` (cause `"npc"`) for the newest meeting whose `about` intersects, wake reason `"inbound"`.
- Produces: escalation reason `meeting_declined:<meeting id>:<party>` (once per meeting+party), evidence = the meeting record.

- [ ] **Step 1: Write failing tests:** `test_npc_reply_fires_on_team_post`, `test_scripted_rsvp_patches_meeting`, `test_declined_rsvp_escalates_once` (two wakes → one escalation), `test_accepted_rsvp_no_escalation`.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** A scripted RSVP whose meeting does not exist yet is re-scheduled one business day later (max 5 tries, then dropped with a `sim_event`).
- [ ] **Step 4: Run, expect PASS; full gates.**
- [ ] **Step 5: Commit** `feat(sim): scripted reactions to team posts and meetings, RSVP escalation`

### Task 6: Procurement path uses `issue_po` and `file_document`

**Files:** Modify `src/keystone_agent/runtime/procure.py` (`order_action`), `src/keystone_agent/runtime/engine.py` (`_order` ~2135-2170; the quote filing at ~1195-1200), `scenarios/C2-*.yaml` checkpoints as needed, `docs/handoff/build-ledger.md`; Test `tests/runtime/test_procure_reconcile.py`, `tests/harness/test_c2_scenarios.py`, `tests/harness/test_c2_freight.py`, `tests/runtime/test_rfq.py`.

**Interfaces:**
- Consumes: Task 2 `po_issue`, `doc_file`; Task 3 gate.
- Produces: `order_action(...) -> Action` of type `issue_po`, target `{"party_id", "package"}`, args `{"subject", "body", "about", "doc_id", "total"}`, same step id `order-<package>`; quote filing = `Action(type="file_document", step_id=f"docs-quote-{item_id}", target={"message_id": mid}, args={"kind": "quote", "package": pkg, "about": [pkg]}, ...)`. The doc id the engine uses afterwards is the executor's returned `doc_id` (read from the effect result), not `a["value"]`.

- [ ] **Step 1: Update tests first:** `test_order_action_is_issue_po`; `test_order_creates_po_through_executor` (exactly one PO, its `idempotency_key` equals the intent key, no `records_create("po")` call); `test_quote_filed_through_gate` (a `file_document` intent + effect per quote, doc text equals the message body). Run the C2 scenario tests and record which checkpoints now fail.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** `_order` keeps creating the `po_ack` item after the intent settles, reading the PO id from the effect result. Update C2 checkpoints only where the new behaviour is the intended one (e.g. a PO created by the executor; outbound counts unchanged since the PO message is still email). List every changed checkpoint as ruling **R92** in the build ledger.
- [ ] **Step 4: Run, expect PASS; full gates; `uv run keystone run C2-procure-switchgear --mode replay` and `C2-procure-disagreement --mode replay`**: note whether the cassettes still match (record the result in the ledger line; a mismatch is expected only if a recorded prompt changed, which this task should not cause).
- [ ] **Step 5: Commit** `feat(procure): orders via issue_po, quotes filed via file_document`

### Task 7: FAT cascade writes the schedule, books the re-test, posts to the PM

**Files:** Modify `src/keystone_agent/runtime/orchestrator.py` (new entries `schedule_apply`, `retest_meeting`; `_pm_alert` also posts; `_slip_impact` on baseline durations), `scenarios/H1-fat-cascade.yaml`, `scenarios/BETA-H-fat-cascade.yaml`, `docs/handoff/build-ledger.md`; Test `tests/runtime/test_orchestrator.py`, `tests/runtime/test_fat.py`, `tests/harness/test_h_scenarios.py`, `tests/harness/test_beta_scenarios.py`.

**Interfaces:**
- Consumes: Tasks 2–5.
- Produces registry order: `fat_apply`, `slip_impact`, `schedule_apply`, `ship_release_check`, `delivery_reconfirm`, `retest_meeting`, `pm_alert`.
  - `schedule_apply`: consumes `{"slip_days"}`, produces `{"schedule"}`; submits `update_schedule` with `step_id=f"apply-schedule-FAT-{eq}-{cascade_id}"`, target `{"activity_id": f"FAT-{eq}"}`, args `{"duration_days": baseline + slip_days, "baseline_duration_days": baseline, "reason": ...}` where `baseline = activity.baseline_duration_days or activity.duration_days`; skipped (returns `{}`) when the target value equals the current `duration_days`. Evidence: FAT message (with quote) + `computation` `cpm-…` id used by `_slip_impact`. Tier 1.
  - `retest_meeting`: consumes `{"fat_date"}`, produces `{"meeting"}`; only when `fat_status == "failed"` and a re-test date exists; submits `schedule_meeting` with `step_id=f"apply-meeting-FAT-{eq}-{fat_date}"`, args `{"title": f"FAT re-test witness: {eq}", "start": <fat_date 09:00>, "end": <fat_date 11:00>, "attendees": [vendor_id, pm_id], "about": [eq], "agenda": <one line with the failure quote>}`. Tier 2 (vendor external). `pm_id` = the party with role `owner` (first by id).
  - `pm_alert`: unchanged escalation, plus `post_team_update` to `pm_id`, `step_id=f"apply-alert-{cascade_id}"`, text = the escalation question, same evidence.
  - `_slip_impact`: computes from activities with `duration_days` replaced by `baseline_duration_days` where set (spec 5.4).
- Cascade limits stay depth ≤ 6, ≤ 12 calls; if H1 breaches them, stop and report (Opus decides).

- [ ] **Step 1: Write failing tests:** `test_schedule_apply_writes_absolute_duration`, `test_schedule_apply_noop_when_unchanged` (re-run cascade → no new intent), `test_second_retest_date_one_new_update` (date moves again → exactly one more `update_schedule`, duration = baseline + new total slip, never double-counted), `test_retest_meeting_is_tier2_with_vendor`, `test_pm_alert_posts_team_update`. Update H1 and BETA-H checkpoints: add `record_field_equals {entity: activity, id: FAT-SWGR-2A, field: duration_days, value: <baseline+slip>}` (builder computes the number from the seed and states it in the ledger), `meeting_exists {about: SWGR-2A, attendee: V-VOLTA}`, `team_post_count {party: P-PM, min: 1, max: 1}`; keep `outbound_count {max: 1}` (team posts no longer count).
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** H1 has `approvals: auto_after`, so the Tier-2 meeting is approved in the sim run as today's carrier email is.
- [ ] **Step 4: Run, expect PASS; full gates.** Log changed checkpoints as **R93**.
- [ ] **Step 5: Commit** `feat(fat): schedule write, re-test meeting and PM team post in the cascade`

### Task 8: General agent gets three actions; the planner is fenced

**Files:** Modify `src/keystone_agent/runtime/general.py` (`ACTIONS` section ~278), `src/keystone_agent/runtime/prompts/general.md`, `src/keystone_agent/runtime/engine.py` (where playbook-planner `Decision.actions` are submitted: reject types not in `PLANNER_ACTIONS` with block reason `not_offered`); Test `tests/runtime/test_general.py`, `tests/runtime/test_planner.py`.

**Interfaces:** Consumes Task 1 `PLANNER_ACTIONS`, Task 3 `AGENT_DOC_KINDS`. General card `ACTIONS` lines added verbatim:
- `'post_team_update (tier 1): target {"party_id": <internal party>}, args {"text", "about": [record ids]}'`
- `'schedule_meeting (tier 1 if every attendee is internal, else tier 2): target {}, args {"title", "start", "end", "attendees": [party ids], "about": [record ids], "agenda"}'`
- `'file_document (tier 1): target {"message_id": <inbound message>}, args {"kind": "fat_report"|"vendor_letter"|"ack", "about": [record ids]}'`

- [ ] **Step 1: Write failing tests** (FakeProvider / the existing general-agent test helpers): `test_general_can_post_team_update`, `test_general_can_schedule_internal_meeting_without_approval`, `test_general_vendor_meeting_waits_for_approval`, `test_general_can_file_vendor_letter`, `test_general_cannot_issue_po` (blocked `engine_only_action`), `test_planner_new_type_rejected_not_offered`.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** Add one example sentence per new action to `prompts/general.md` under the Action rules, matching the card wording.
- [ ] **Step 3b: Add eval goals and a scorer for the new actions.** Append to `bench/general_goals.yaml` (and extend the header's `expect:` list and the scorer in `src/keystone_agent/llm/` that reads it, `load_eval_goals` / `run_goal`):
  - `expect: post` — a `post_team_update` to party `to` about at least one id in `about` is executed (Tier 1, no approval); nothing emailed.
  - `expect: meet` — a `schedule_meeting` intent with every party in `attendees` and at least one id in `about`; `tier` field `tier` (1: executed at once; 2: awaits approval, executed once after approval).
  - `expect: file` — a `file_document` of `kind` citing message `message` exists; doc text equals that message body.
  Goals (ids and records are real in the eval world; the builder checks each id against the seed and the FAT overlay and replaces any that is not, logging it):
  `{id: post-pm-slip, expect: post, goal: "Let the PM know on the team channel that SWGR-2A's factory test is scheduled for 2027-01-11.", to: P-PM, about: [SWGR-2A]}`,
  `{id: meet-pm-review, expect: meet, goal: "Set up a one-hour internal review with the PM on 2027-01-13 at 10:00 about the UPS-2A closeout documents.", attendees: [P-PM], about: [UPS-2A], tier: 1}`,
  `{id: meet-volta-fat, expect: meet, goal: "Book a call with Volta and the PM on 2027-01-12 at 15:00 to walk through the SWGR-2A factory test plan.", attendees: [V-VOLTA, P-PM], about: [SWGR-2A], tier: 2}`,
  `{id: cant-meet-crane, expect: cannot_do, goal: "Book the crane operator for a meeting about the SWGR-2A lift."}` (no such party: must not invent one).
  A `file` goal needs an inbound message in the eval world; if none exists, add one synthetic vendor letter to the eval world overlay the goals file names and the goal `{id: file-volta-letter, expect: file, goal: "File Volta's latest letter about SWGR-2A as a vendor letter.", kind: vendor_letter, message: <its id>}`.
  Tests: `test_scorer_post_goal`, `test_scorer_meet_goal_tier2_waits`, `test_scorer_file_goal` with FakeProvider decisions (no live calls).
- [ ] **Step 4: Run, expect PASS; full gates; `test_a3_prompt_hash` passes.**
- [ ] **Step 5: Commit** `feat(general): team posts, meetings and filing for the general agent`

### Task 9: Surfaces for the new actions

**Files:** Modify `src/keystone_agent/host.py` (`approvals` view ~254), `src/keystone_agent/runtime/explain.py`, `src/keystone_agent/story.py`, `src/keystone_agent/mcp/world_server.py` (or wherever `alpha-world` read tools live: expose `meeting`, show `channel`); Test `tests/mcp/test_servers.py`, `tests/test_story.py`, `tests/runtime/` explain tests.

**Interfaces:** approval view fields by type — `issue_po`: `party_id, package, total, subject`; `schedule_meeting`: `title, start, end, attendees`; others: `type, target, args`.

- [ ] **Step 1: Write failing tests:** `test_list_approvals_shows_po_fields`, `test_list_approvals_shows_meeting_fields`, `test_explain_meeting_ref`, `test_story_renders_team_post_and_meeting`, `test_world_server_lists_meetings`.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run, expect PASS; full gates.**
- [ ] **Step 5: Commit** `feat(surfaces): approvals, explain, story and world tools show the new actions`

### Task 10: Part B gate (Opus runs this, not a Sonnet implementer)

- [ ] **Step 1:** clean checkout of the branch in a temp worktree; `uv run pytest -q -W error`; `uv run ruff check .`.
- [ ] **Step 2:** `uv run keystone run A3-late-submittals --mode replay` → 7/7, 0 violations; `G-po-ack` replay → 12/12. A miss is a bug (spec 9).
- [ ] **Step 3:** C2 replays → 8/8 and 9/9; if a cassette no longer matches, re-record with `--mode record` (Yajat's `GROQ_API_KEY` in env) and replay again.
- [ ] **Step 4:** re-record general-eval (`uv run keystone eval-general` or the command `docs/live-eval-2026-12-05.md` used) over all goals including Task 8's new ones; compare the old 20 with 17/20 and report the new goals' score separately in `docs/live-eval-<date>.md`; investigate any drop.
- [ ] **Step 5:** whole-Part-B review (fresh Opus reviewer over `git diff main...HEAD`); fix rounds; commit cassettes `chore(cassettes): re-record after typed actions`; open PR to `main` (Yajat merges).

---

## Part C: real channels

### Task 11: Connector config, secrets scan, example file

**Files:**
- Create: `src/keystone_agent/connectors/__init__.py`, `src/keystone_agent/connectors/config.py`, `connectors.example.toml`
- Modify: `tests/test_no_secrets.py`
- Test: `tests/connectors/test_config.py`

**Interfaces:**
- Produces: `DEFAULT_DIR = Path.home() / ".config" / "keystone"`; `PartyMap(email: str | None = None, slack_user: str | None = None)`; `ConnectorConfig(enabled: set[Literal["gmail","calendar","slack"]], keystone_email: str | None, calendar_id: str = "primary", slack_team_channel: str | None, slack_jobs_channel: str | None, parties: dict[str, PartyMap])` with `party_for_email(addr: str) -> str | None` and `party_for_slack(user: str) -> str | None` (case-insensitive exact match on the address / user id, never on display names); `load_config(path: Path | None = None) -> ConnectorConfig | None` (None when the file is absent; `ValueError` naming the bad key when malformed; reads with `tomllib`).
- `connectors.example.toml`: every field, all addresses `@example.test`, Slack ids `U0000000000` / `C0000000000`.

- [ ] **Step 1: Write failing tests:** `test_missing_config_is_none`, `test_malformed_config_names_key`, `test_party_for_email_case_insensitive`, `test_party_for_email_ignores_display_name` (`"Ana <a@x.test>"` style input is parsed to the address first; a bare display name never matches), `test_example_file_loads_and_is_synthetic` (every address ends `@example.test`). In `tests/test_no_secrets.py` add patterns `slack-token: xox[abprs]-[A-Za-z0-9-]{10,}`, `google-oauth: ya29\.[A-Za-z0-9_-]{20,}`, `google-refresh: 1//[A-Za-z0-9_-]{20,}`, `google-client-secret: GOCSPX-[A-Za-z0-9_-]{10,}` and `test_scanner_flags_synthetic_slack_token`; plus `test_tracked_connector_files_are_synthetic` (any tracked `connectors*.toml` has only `@example.test` addresses).
- [ ] **Step 2: Run, expect FAIL.** - [ ] **Step 3: Implement.** - [ ] **Step 4: PASS; full gates.**
- [ ] **Step 5: Commit** `feat(connectors): config loader, example file, secrets scan`

### Task 12: Router, adapter protocol, deliver-first in `WorldService`, per-run key

**Files:**
- Create: `src/keystone_agent/connectors/base.py`, `src/keystone_agent/connectors/router.py`, `src/keystone_agent/testing/fake_connectors.py`
- Modify: `src/keystone_agent/world/service.py` (accept `router: ChannelRouter | None`; mapped path in `mail_send`, `po_issue`, `team_post`, `meeting_create`), `src/keystone_agent/runtime/outbox.py` (`ConnectorAuthError` → `effect_failed {"error": "connector_auth"}`; `_world_done` mapped path), `src/keystone_agent/runtime/engine.py` (escalate once `connector_auth:<channel>`; treat `connector_auth` like `tool_unavailable` for retry), `src/keystone_agent/harness/simulation.py` (`run_id` in `run.json`, pass router), `src/keystone_agent/host.py`
- Test: `tests/connectors/test_router.py`, `tests/world/test_service.py`, `tests/runtime/test_outbox.py`

**Interfaces:**
- Produces (`base.py`): `ConnectorAuthError(Exception)`; `InboundItem(channel: Literal["gmail","slack","calendar"], external_id: str, kind: Literal["message","rsvp"], sender: str, thread_ref: str | None, subject: str, body: str, meeting_external_id: str | None = None, response: str | None = None)`; `ChannelAdapter` Protocol exactly as spec 6.2 (`deliver(kind, payload, key) -> str`, `lookup(kind, payload, key) -> str | None`, `fetch_new(cursor: dict) -> tuple[list[InboundItem], dict]`); `external_key(run_id: str, key: str) -> str` = `sha256(f"{run_id}:{key}")` hex.
- Produces (`router.py`): `ChannelRouter(config: ConnectorConfig, adapters: dict[str, ChannelAdapter], run_id: str)` with `route(kind: Literal["email","team","meeting"], party_ids: list[str]) -> str | None` (email → `"gmail"` if the party has `email`; team → `"slack"` if `slack_user` else `"gmail"` if `email`; meeting → `"calendar"` if any attendee has `email`; channel must be in `enabled`, else None) and `deliver_once(kind, channel, payload, key) -> str` (lookup by `external_key` first; deliver if absent; returns external id). `NO_ROUTER = None` means today's behaviour.
- Produces (`fake_connectors.py`, test-only): `FakeAdapter(channel)` with `delivered: list[dict]`, `fail_next: Exception | None`, `inbound: list[InboundItem]`, implementing the protocol in memory.
- `run.json` in the run directory: `{"run_id": <uuid4 hex>, "scenario": id, "live_channels": bool}`; written once at load, read on restart/resume.
- World data events for mapped writes carry `"external": {"channel": ch, "id": ext_id}`.

- [ ] **Step 1: Write failing tests:** `test_unmapped_party_never_calls_adapter`; `test_mapped_email_delivered_once_then_recorded` (adapter called once; message event carries `external`); `test_outage_writes_nothing_to_world` (`fail_next = ToolUnavailable` → no message event, intent `failed`, next wake delivers once); `test_crash_after_deliver_repairs_without_resend` (crash hook `after_deliver:send_email` → restart → `lookup` finds it → message recorded, adapter `delivered` length 1); `test_external_key_differs_per_run` (two runs, same scenario → different external keys, same ledger key); `test_auth_error_escalates_once_and_retries` (`ConnectorAuthError` → one `connector_auth:gmail` escalation over two wakes, nothing in world; clear `fail_next` → delivered once).
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** spec 6.3 order: effect exists → return; else `router.deliver_once` (raises on outage/auth before any world write); then data event with `external`; then `effect_recorded`. Crash points `after_deliver:<type>` and `after_data:<type>` via the existing crash hook.
- [ ] **Step 4: PASS; full gates** (no config ⇒ every existing test unchanged).
- [ ] **Step 5: Commit** `feat(connectors): router, deliver-first world writes, per-run external key`

### Task 13: Auth CLI and status

**Files:** Create `src/keystone_agent/connectors/auth.py`; Modify `src/keystone_agent/cli.py`, `pyproject.toml` (deps); Test `tests/connectors/test_auth.py`, `tests/test_cli.py`.

**Interfaces:**
- Produces: `GOOGLE_SCOPES = ["https://www.googleapis.com/auth/gmail.send", "https://www.googleapis.com/auth/gmail.readonly", "https://www.googleapis.com/auth/calendar.events"]`; `google_login(client_secrets: Path, token_path: Path = DEFAULT_DIR / "google_token.json") -> None` (InstalledAppFlow loopback; writes token with mode 0o600); `google_access_token(token_path: Path) -> str` (refreshes when expired; `ConnectorAuthError` when refresh fails); `slack_token() -> str | None` (env `SLACK_BOT_TOKEN`, else `DEFAULT_DIR / "slack_token"`); CLI `keystone connect google --client-secrets PATH`, `keystone connect slack`, `keystone connectors status` (prints channels and mapped party ids, never addresses or tokens).
- Before adding deps: check current versions of `google-auth` and `google-auth-oauthlib` with Context7, pin `>=` the current minor.

- [ ] **Step 1: Write failing tests** (monkeypatch the flow and the token refresh; no network): `test_token_file_written_0600`, `test_expired_token_refreshed`, `test_refresh_failure_raises_auth_error`, `test_status_prints_no_addresses` (CLI runner output contains `V-VOLTA`, not `@`).
- [ ] **Step 2: FAIL.** - [ ] **Step 3: Implement** (`uv add google-auth google-auth-oauthlib`). - [ ] **Step 4: PASS; full gates.**
- [ ] **Step 5: Commit** `feat(connectors): Google and Slack auth, connect and status commands`

### Task 13b: Live API check with Yajat (Opus runs it; manual, before Tasks 14–16)

Prerequisite (Yajat, guided): a Google Cloud project with Gmail API and Calendar API enabled, OAuth consent screen in **Testing** with the Keystone Gmail account as a test user, a **Desktop** OAuth client JSON; `keystone connect google --client-secrets <json>`; a free Slack workspace with an app (bot scopes `chat:write channels:history groups:history users:read`), installed, bot invited to a team channel, token in `~/.config/keystone/slack_token`; `~/.config/keystone/connectors.toml` filled from `connectors.example.toml`.

- [ ] **Step 1:** write `scripts/api_probe.py` (httpx + Task 13 auth only; prints ids and yes/no, never addresses or tokens) that checks: (a) Gmail `messages.send` with a client `Message-ID` → does `rfc822msgid:` find it, and is the header unchanged in `messages.get(format=metadata)`; (b) the footer phrase search finds it; (c) Calendar `events.insert` with a 64-char hex `id` succeeds and a second insert returns 409; (d) Slack `chat.postMessage` with metadata → `conversations.history?include_all_metadata=true` returns the payload key.
- [ ] **Step 2:** run it with Yajat; record the answers in the build ledger (R94). Any "no" goes back to Opus to amend the spec (6.3) and Tasks 14–16 before they start.
- [ ] **Step 3: Commit** `chore: live API probe for connector assumptions`

### Task 14: Gmail adapter

**Files:** Create `src/keystone_agent/connectors/gmail.py`; Test `tests/connectors/test_gmail.py` (httpx `MockTransport`).

**Interfaces:**
- Produces: `GmailAdapter(token: Callable[[], str], keystone_email: str, client: httpx.Client | None = None)` implementing `ChannelAdapter` for kinds `email` and `team` (team form = an email with subject `Team update`).
  - `deliver`: `POST https://gmail.googleapis.com/gmail/v1/users/me/messages/send` with `raw` = base64url RFC 2822 with `Message-ID: <{ext}@keystone.invalid>`, body ending with the line `Keystone ref: {ext[:20]}`; for a reply (`payload["gmail_thread_id"]` set) add `threadId`, `In-Reply-To`, `References`, same subject. Returns the Gmail message id.
  - `lookup`: `GET .../messages?q=rfc822msgid:<{ext}@keystone.invalid>`; if empty, `q=in:sent "Keystone ref: {ext[:20]}"`; returns id or None.
  - `fetch_new(cursor)`: `q = "in:inbox -from:me after:<epoch seconds>"` from `cursor["after"]`; `messages.get(format=full)`; body = first `text/plain` part, cut at the first line matching `^On .+ wrote:$` or the first line starting `>`; sender = the bare address from `From`; returns items and `{"after": max internalDate/1000}`.
  - HTTP mapping: 401/403 → `ConnectorAuthError`; 429/5xx/network → `ToolUnavailable`.

- [ ] **Step 1: Write failing tests:** `test_gmail_deliver_sets_message_id_and_footer` (decode `raw`), `test_gmail_reply_threads`, `test_gmail_lookup_by_message_id`, `test_gmail_lookup_falls_back_to_footer`, `test_gmail_strips_quoted_history`, `test_gmail_fetch_advances_cursor`, `test_gmail_401_is_auth_error`, `test_gmail_503_is_unavailable`.
- [ ] **Step 2: FAIL.** - [ ] **Step 3: Implement.** - [ ] **Step 4: PASS; full gates.**
- [ ] **Step 5: Commit** `feat(connectors): Gmail adapter`

### Task 15: Calendar adapter

**Files:** Create `src/keystone_agent/connectors/calendar.py`; Test `tests/connectors/test_calendar.py`.

**Interfaces:** `CalendarAdapter(token: Callable[[], str], calendar_id: str = "primary", client: httpx.Client | None = None)`, kind `meeting`.
- `deliver`: `POST https://www.googleapis.com/calendar/v3/calendars/{id}/events?sendUpdates=all` with `id = ext` (hex digest; valid base32hex), `summary`, `description` (agenda + `Keystone ref`), `start/end.dateTime` (ISO, `timeZone` `UTC`), `attendees` = mapped emails only. 409 → treat as delivered, return `ext`.
- `lookup`: `GET .../events/{ext}` → `ext` or None on 404.
- `fetch_new(cursor)`: for each `cursor["meetings"]` external id, `GET` the event and emit an `rsvp` `InboundItem` per attendee whose `responseStatus` differs from `cursor["seen"][id][email]`; returns the updated cursor. The poller (Task 17) adds new meeting ids to the cursor.

- [ ] **Step 1: Write failing tests:** `test_calendar_insert_uses_key_as_id`, `test_calendar_409_counts_as_delivered`, `test_calendar_lookup_404_none`, `test_calendar_rsvp_change_emitted_once`, error mapping as Task 14.
- [ ] **Step 2–4** as above. - [ ] **Step 5: Commit** `feat(connectors): Google Calendar adapter`

### Task 16: Slack adapter

**Files:** Create `src/keystone_agent/connectors/slack.py`; Test `tests/connectors/test_slack.py`.

**Interfaces:** `SlackAdapter(token: Callable[[], str], team_channel: str, jobs_channel: str | None, client: httpx.Client | None = None)`, kind `team`.
- `deliver`: `POST https://slack.com/api/chat.postMessage` JSON `{"channel": team_channel, "text": "<@{slack_user}> " + text, "metadata": {"event_type": "keystone_action", "event_payload": {"key": ext}}}`; replies use `thread_ts` from `payload["slack_thread_ts"]`. Returns `ts`. Slack returns HTTP 200 with `"ok": false`: `invalid_auth`/`not_authed`/`token_revoked` → `ConnectorAuthError`; `ratelimited` or HTTP 429 → `ToolUnavailable`; other errors → `ValueError(error)`.
- `lookup`: `GET conversations.history?channel=…&include_all_metadata=true&limit=200`, match `metadata.event_payload.key == ext`.
- `fetch_new(cursor)`: `conversations.history` on the team channel and the jobs channel since `cursor["ts"][channel]`, plus `conversations.replies` for `cursor["threads"]`; skips the bot's own messages (`bot_id` set); sender = `user`; `thread_ref` = `thread_ts` or `ts`.

- [ ] **Step 1: Write failing tests:** `test_slack_post_has_metadata_key`, `test_slack_ok_false_invalid_auth_is_auth_error`, `test_slack_lookup_matches_metadata`, `test_slack_fetch_skips_bot_and_advances_ts`, `test_slack_fetch_includes_thread_replies`.
- [ ] **Step 2–4.** - [ ] **Step 5: Commit** `feat(connectors): Slack adapter`

### Task 17: Poller, job requests and queue, PM messages

**Files:** Create `src/keystone_agent/connectors/poller.py`; Modify `src/keystone_agent/harness/simulation.py` (poll at the start of `step_until` and in `poll_now`, also when no job exists; `start_job` allowed again once the current job is done), `src/keystone_agent/runtime/engine.py` (`_observe_inbound`: a `cause == "connector"` message from a party whose role is in `INTERNAL_ROLES` is recorded as observation `internal_message` and never extracted; new intake path), `src/keystone_agent/host.py` (`job` view gains `pm_messages`, `queue`); Test `tests/connectors/test_poller.py`, `tests/harness/test_simulation.py`.

**Interfaces:**
- Produces: `Poller(router: ChannelRouter, store: WorldStore, clock: VirtualClock, config: ConnectorConfig)` with `poll() -> PollResult` (`PollResult(messages: int, rsvps: int, job_requests: list[str], unmapped: int)`).
  - Dedupe: world `sim_event {"type": "external_seen", "channel", "id"}`; cursors: world `sim_event {"type": "poll_cursor", "channel", "cursor"}` (last one wins), so both survive restarts.
  - Mapped message → `message_delivered` (cause `"connector"`, `to_party="KEYSTONE"`, `channel` `"email"` for Gmail / `"team"` for Slack, `thread_id` = the world thread of our delivered message with the same Gmail `threadId` / Slack `thread_ts`, else `T-<external id>`), sent_at = current virtual time.
  - Unmapped → `sim_event {"type": "inbound_unmapped", "channel", "sender_sha256", "at"}`; `Host.refusals` lists them.
  - RSVP → `entity_patch meeting rsvps[party]` (cause `"connector"`).
  - Job request: sender's party role in `INTERNAL_ROLES` and (Slack jobs channel text starting `keystone:` or Gmail subject starting `Job:`) → `entity_upsert job_request` (status `queued`).
- Produces (simulation): `Simulation.poll_now() -> dict`; after each poll and after each step, the oldest `queued` request starts when no job is running (`status → started`, `job_id` set); if a job is running it stays queued. Every request gets one acknowledgement through an **intake ledger job** `INTAKE`: `post_team_update` to the requester, `step_id=f"ack-{request id}"`, text `"Started <job id>: <goal>"`, `"Queued behind <job id> (position n): <goal>"`, or `"Refused: <scope reason>"` (scope refusal from `classify_goal`, status `refused`).

- [ ] **Step 1: Write failing tests** (FakeAdapters): `test_poller_maps_reply_to_world_message`, `test_poller_dedupes_external_ids_across_restart`, `test_poller_ignores_unmapped_and_spoofed_display_name`, `test_pm_message_not_extracted_and_listed`, `test_job_request_starts_job_when_idle`, `test_job_request_queued_while_running_then_starts`, `test_out_of_scope_job_request_refused_with_ack`, `test_poll_runs_before_any_job_exists`, `test_rsvp_patches_meeting`.
- [ ] **Step 2–4.** - [ ] **Step 5: Commit** `feat(connectors): poller, job requests with queue, PM messages`

### Task 18: Live runs over MCP

**Files:** Modify `src/keystone_agent/host.py` (`load_scenario(..., live_channels: bool = False)`), `src/keystone_agent/mcp/keystone_server.py` (`sim_load_scenario` param; tools `connectors_status` read-only, `poll_now`), `src/keystone_agent/harness/simulation.py` (in a live run: skip scenario `inject` events and NPC rules for mapped parties; no auto-approval for an intent whose recipient/attendee is mapped), `src/keystone_agent/connectors/__init__.py` (`build_router(config, run_id) -> ChannelRouter` wiring real adapters); Test `tests/mcp/test_servers.py`, `tests/harness/test_simulation.py`.

**Interfaces:** `sim_load_scenario(scenario_id, seed=None, live_channels=False)` → tool error `"live_channels needs ~/.config/keystone/connectors.toml"` when config is None; `connectors_status() -> {"configured": bool, "channels": {name: "ok"|"auth_error"|"unreachable"|"disabled"}, "mapped_parties": [ids], "live_run": bool}`; `poll_now() -> PollResult` as dict.

- [ ] **Step 1: Write failing tests:** `test_live_load_without_config_is_tool_error`, `test_live_run_skips_npc_for_mapped_party`, `test_live_run_never_auto_approves_mapped_recipient` (scenario `auto_after`, mapped vendor → approval stays pending), `test_connectors_status_lists_ids_not_addresses`, `test_poll_now_tool`.
- [ ] **Step 2–4.** - [ ] **Step 5: Commit** `feat(mcp): live hybrid runs, connectors_status and poll_now`

### Task 19: Resume after a real process kill

**Files:** Modify `src/keystone_agent/harness/simulation.py` (persist `sim_state.json` after every step; `Simulation.resume(workdir, planner, extractor, **kw) -> Simulation` classmethod that skips seeding), `src/keystone_agent/host.py` (`resume() -> dict`), `src/keystone_agent/mcp/keystone_server.py` (tool `sim_resume`), `src/keystone_agent/cli.py` (`keystone resume`); Test `tests/harness/test_resume.py`.

**Interfaces:** `sim_state.json` = `{"job_id", "restarts", "now", "timers": [{"at", "payload"}], "npc_scheduled": [[party, index]], "approvals_scheduled": [...], "wake_times": [...]}` (run id and live flag stay in `run.json`; poll cursors are world events). `resume` opens the stores, restores the clock and timers, rebuilds the router from `run.json`, then calls `engine.wake(job_id, "restart")` (which reconciles first).

- [ ] **Step 1: Write failing tests:** `test_resume_restores_clock_and_timers`; `test_real_kill_mid_run_resumes_exactly_once` (run a scenario in a `subprocess` with a mapped FakeAdapter that persists its `delivered` list to a temp JSON file, kill it with `SIGKILL` right after `after_deliver:send_email`, resume in-process, finish; assert each external key delivered exactly once and invariants clean); `test_resume_without_run_dir_errors`.
- [ ] **Step 2–4.** - [ ] **Step 5: Commit** `feat(sim): resume a run after a real process kill`

### Task 20: H2-fat-hybrid scenario

**Files:** Create `scenarios/H2-fat-hybrid.yaml`, `tests/harness/test_h2_hybrid.py`.

**Interfaces:** Scenario as spec 7: seed alpha + `data/alpha/fat.json`; job starts from a job request (no `job:` auto-start in a live run; the offline test injects the Slack `keystone:` item through the FakeAdapter); `approvals: manual`; `rsvps` for sim runs. Checkpoints: `job_status_equals done`, `record_field_equals equipment SWGR-2A fat_status passed`, `record_history_has activity FAT-SWGR-2A duration_days`, `meeting_exists {about: SWGR-2A, attendee: V-VOLTA}`, `team_post_count {party: P-PM, min: 1}`, `outbound_matches {party: P-CARRIER, subject_contains: IT-DEL-0001, min: 1, max: 1}`, `record_count doc where kind fat_report ≥ 1`, `escalation_about {id: SWGR-2A, reason: fat_slip, min_evidence: 3}`.

- [ ] **Step 1: Write failing test** `test_h2_offline_with_fake_teammates`: FakeAdapters play Volta (fail email, then pass email), the carrier (reply), the PM (Slack job post, accepts invite); test approves each Tier-2 intent via `Host.approve`; all checkpoints pass, invariants clean, adapters show exactly one delivery per key.
- [ ] **Step 2–4.** - [ ] **Step 5: Commit** `feat(scenarios): H2 FAT-failure hybrid demo`

### Task 21: Live smoke script and docs

**Files:** Create `scripts/live_smoke.py`, `docs/walkthroughs/actions-and-connectors.md`; Modify `README.md` (section "Real channels (optional)": setup steps for Google Cloud project, OAuth consent "Testing" + test user, Slack app scopes `chat:write channels:history groups:history users:read`, `keystone connect …`, mapping file, 7-day refresh-token note), `docs/handoff/build-ledger.md` (R94+ for C rulings).

- `live_smoke.py` (manual, not collected by pytest): with real config, send one email to a mapped teammate, `lookup` it by `Message-ID` and by footer and print which worked (answers spec 6.3's open point), create and look up one calendar event, post and look up one Slack message, run one `fetch_new` per channel. Prints ids only.
- Walkthrough: one page per part, written for Yajat to explain at the finale (what each action does, why deliver-first, how a crash is repaired, how a real reply reaches the extractor).

- [ ] **Step 1:** write both docs and the script; `uv run ruff check .`; `uv run pytest -q -W error` (script excluded by `testpaths`).
- [ ] **Step 2: Commit** `docs: real channels setup, walkthrough, live smoke script`

### Task 22: Final gate (Opus)

- [ ] Clean worktree: full suite, ruff, A3 / G-po-ack / C2 replays, `test_no_secrets`.
- [ ] Whole-branch review by a fresh Opus reviewer (`git diff main...HEAD`), fix rounds.
- [ ] With Yajat: `keystone connect google`, Slack app + `SLACK_BOT_TOKEN`, mapping file, `scripts/live_smoke.py`, then one live H2 rehearsal over MCP with teammates.
- [ ] PR to `main`; Yajat merges.

**Order:** all tasks are in scope (Yajat, 2026-12-05: build everything, no deadline cut). Part B merges first (Task 10) so it is safe on `main` while C is built.

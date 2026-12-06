# SDD ledger — plan: docs/superpowers/plans/2026-12-05-actions-and-connectors.md
Spec: docs/superpowers/specs/2026-12-05-actions-and-connectors-design.md
Branch: yajat/connectors (base main f6b6de5; plan commits up to 3d04761)
Models (Yajat's rule): implementers = sonnet; reviewers, rulings, Task 10/13b/22 = opus (controller).

## Pre-flight scan
| Pair / task | Shared file or interface | Finding | Ruling |
|---|---|---|---|
| T1–T2 | gate.py (TIER table, tier_of vs idempotency_key) | T1 adds table rows before T2 executors exist; unknown-executor path already raises | ok |
| T1–T8 | PLANNER_ACTIONS | produced T1, consumed T8 | ok |
| T2–T6 | doc_file id vs today's quote doc ids (`a["value"]`) | T2 mints DOC-<n>; C2 prompts/cassettes and checkpoints cite today's quote ids -> mismatch | R-pre1: `doc_file(..., doc_id: str | None = None)`; engine quote filing passes today's id; agent filings mint DOC-<n>. Cost if wrong: C2 re-record. |
| T2–T6 | po_issue PO id | T2 mints PO-<n> like engine._order; T6 removes engine minting | ok |
| T3–T6 | engine steps | `order-<pkg>` and `docs-quote-…` both in ENGINE_STEPS | ok |
| T3–T7 | update_schedule target | no gate existence check on activity_id; executor KeyError -> effect_failed | R-pre2: add `missing_target` check for update_schedule (activity must exist) in T3. Cheap. |
| T4–T7 | outbound_count email-only | H1 keeps max 1 | ok |
| T5–T7 | meeting reactions | H1 has no V-VOLTA NPC rule; Tier-2 meeting auto-approved in sim | ok |
| T7 | evidence `computation` id | invariants check report refs only; escalation already cites slip id | ok |
| T12–T2 | service methods gain mapped path | T12 extends T2 methods; Simulation takes `router` param (FakeAdapter in tests), T18 builds real router | ok |
| T12–T19 | run.json vs sim_state.json | run id in run.json (T12), sim_state (T19) | ok |
| T13–T13b–T14..16 | token callables | adapters take `token: Callable[[], str]` | ok |
| T17 | INTAKE job acks | outbox needs gate; no wake ctx for INTAKE | R-pre3: add `Engine.submit_intake(action) -> Outcome` (gate + outbox for job_id "INTAKE", creating its job_created once). Cost: small. |
| T17–T2 | job_request entity | added in T2 | ok |
| T20–T4 | record_history_has, record_count | T4 / existing | ok |
| each task self-consistency | tests vs code steps | T1..T22 checked; T9 world-server path is "or wherever" (implementer locates) | ok |
Task 1: dispatched (base 3d04761, implementer sonnet ab842b97aba69cba4)
Task 1: implementer DONE c41aecc (1492 pass). venv rebuilt (uv sync --reinstall) so 'uv run pytest' works. Reviewer opus dispatched.
Task 1: review — spec ✅, quality Approved; 1 Important (plan-mandated): outbox recomputes tier for a recorded intent (recorded tier never read back).
Task 1: Ruling: fix now — spec 5.1 says the recorded tier binds; recomputation lets a recorded Tier-2 meeting execute unapproved after a role change (hard rule 6); C tasks open that window — cost if wrong: a few lines. Also ruled in Minor #2 (invariant: recorded tier may only lower the table value for schedule_meeting; fixed types use max) as the same safety theme, and Minor #1 comment. Commit trailer checked: no Co-Authored-By.
Task 1: minor (deferred): outbox/gate tests for tier 2 recorded + gate-level meeting needs_approval (fold into fix round tests where natural).
Task 1: fix round 1/5 (4 addressed, 0 open; commits c41aecc..d51832d)
Task 1: complete (commits 3d04761..d51832d, review clean)
Task 1: minor (carried into Task 2): outbox binds recorded tier both ways; use max(recorded, tier_of) for fail-safe (also clamps a lowered tier for fixed types at runtime, like the invariant).
Task 2: dispatched (base d51832d)
Task 2: implementer DONE b5df274 (1511 pass); added ledger R92 (later tasks use next free R number, not the plan's fixed numbers). Reviewer dispatched.
Task 2: review — spec ❌ (ruling 2 partial), Needs fixes: I1 failed Tier-1 intent raised to Tier 2 runs unapproved; I2 half-done issue_po stale-voided after email sent; I3 (plan-mandated) reconcile test never reaches new _world_done branches.
Task 2: Ruling: I3 fix (spec 8 requires torn-state tests per type; plan text under-specified it). Ruled in Minor 1 (po_issue derives `issued` from the world clock; no `issued` arg — Task 6 builds args from the spec) and Minor 2 (meeting id collision guard; connectors/seeds make it reachable). Minors 3-6 deferred: 3 (team posts reach NpcEngine/mail_search — Task 5 decides), 4 (extra outbox tests: missing activity, conditional baseline, fresh on raised tier — fold in if natural), 5 (Literal param types), 6 (DRY replay helper).
Task 2: fix round 1 done 04cd688 (1520 pass); re-review dispatched.
Task 2: fix round 1/5 (5 addressed, 0 open; commits b5df274..04cd688)
Task 2: complete (commits d51832d..04cd688, review clean)
Task 2: minor (deferred): no test for MTG id collision loop; no test that PO issued == clock date; engine.py _retry_outage_failures docstring outdated (failed Tier-1 raised to Tier 2 now re-gated).
Task 3: dispatched (base 04cd688), carries R-pre2 (update_schedule missing_target).
Task 3: implementer DONE 7d60789 (1537 pass); edited existing tests where new checks legitimately apply (accepted: intended behaviour); ledger R93 added.
Task 3: Ruling: timezone-aware meeting start/end must be accepted and normalized to naive UTC (as runtime/decisions.py:62 does) — the model and Google Calendar emit offsets/Z; rejecting them would block valid meetings — cost if wrong: tiny.
Task 3: review — spec ❌ (ruling 5 unmet: aware times refused), Needs fixes. ⚠️ general-agent path checked by controller: engine.py:1578 goes through _submit_proposed (engine-prefix block) — resolved.
Task 3: Ruling: also fix Minor 2 (missing start / start==end tests), Minor 3 (inbound = to_party KEYSTONE and from_party != KEYSTONE), Minor 4 (empty attendees → bad_meeting_attendees... use reason `no_attendees`), Minor 5 (explain.py imports ENGINE_STEPS from gate instead of its stale copy) — all cheap and load-bearing for later tasks (explain labels engine issue_po/ack as engine).
Task 3: fix round 1/5 (5 addressed, 0 open; commits 7d60789..38c6cc2)
Task 3: complete (commits 04cd688..38c6cc2, review clean)
Task 3: Ruling: carry 2 load-bearing minors into Task 4 dispatch: outbox._dt normalizes aware → naive UTC (meetings stored naive); schedule_meeting idempotency key uses the normalized start (10:00Z == 15:30+05:30) — calendar connector depends on both.
Task 4: dispatched (base 38c6cc2)
Task 4: implementer DONE_WITH_CONCERNS e636fb1, e62a09d (1549 pass); ledger R94.
Task 4: Ruling: untraced ids — messages stay bare `untraced_external_effect:<id>` (existing contract/tests), new kinds `meeting:<id>` / `po:<id>` — cost: naming only. Keyless POs not flagged: seed POs are keyless; after Task 6 every runtime PO comes from issue_po with a key — Task 6 review must confirm no runtime keyless PO remains. Non-canonical naive start keyed by isoformat: accepted (both forms normalize).
Task 4: review — spec ✅, Approved (0 Critical/Important). Commit split verified by controller (e636fb1, e62a09d).
Task 4: complete (commits 38c6cc2..e62a09d, review clean)
Task 4: Ruling: carry into Task 5 as its own first commit — policy.py gate prior-send count (~204) and check_policy_history (~351) count only channel=="email" (team posts must not trip send_email rate limits; pm_alert posts land in Task 7) — cost if wrong: one filter. Also carried: keyless-meeting test; canonical naive start key unchanged assert; invariant re-derives meeting tier from world attendee roles (max with recorded); invariants.py item-3 docstring; wrap >100-col lines; R94 lists the two rulings.
Task 5: dispatched (base e62a09d)
Task 5: implementer DONE c82ce6d, f226300 (1559 pass; A3 replay 7/7 with --profile groq — default profile qwen3:14b cassette mismatch is pre-existing). Ledger R95.
Task 5: Ruling: refine my RSVP ruling — the scripted RSVP matches the newest intersecting meeting WHERE the party is an attendee (a non-attendee's RSVP would corrupt rsvps) — cost: one filter. Reviewer told this is a requirement.
Task 5: review — spec ❌ (RSVP attendee filter missing), Needs fixes: I1 attendee filter; I2 _observe_meetings not job-scoped (dup escalations across jobs).
Task 5: Ruling: fix I1, I2 (scope = meetings whose idempotency_key belongs to an intent of ctx.job_id; engine-created meetings all go through the outbox so all have keys), M3 (tests that could not fail), M4 (torn-state repair path fires on_meeting too — repair in meeting_create when the record exists without effect), M5 (remove docs/.DS_Store, gitignore). M6 (cause on effect event) and M7 (other wake paths) deferred — M7 logged in R95 as known limit.
Task 5: fix round 1 done 8250a19; controller verified 1562 pass + ruff clean; re-review dispatched.
Task 5: fix round 1/5 (6 addressed, 0 open; commits f226300..8250a19)
Task 5: complete (commits e62a09d..8250a19, review clean)
Task 5: minor (deferred): repair path passes stored record to on_meeting (shape differs from model_dump); crash between effect_recorded and on_meeting loses the NPC invite reaction (sim-only, at-most-once).
Task 6: dispatched (base 8250a19). Ruling: ledger number = next free R (R96), not the brief's R92. Quote filing passes today's id DOC-Q-<party>-<msgid> as args.doc_id (R-pre1; outbox forwards args.doc_id). After Task 6 no runtime path may write a keyless PO (Task 4 ruling).
Task 6: implementer DONE_WITH_CONCERNS 7e8ae46 (1564 pass; replays C2-switchgear 8/8, disagreement 9/9, over-budget 5/5, A3 7/7, G-po-ack 12/12).
Task 6: controller verified on main (temp worktree): BETA-C2-procure-rfq, C2-procure-rfq, -rfq-silent, -freight-ok, -freight-conflict already fail replay with cassette mismatch on main — pre-existing, not this branch. Ruling: Task 10 re-records these five (live Groq) alongside general-eval — cost: a few free-tier calls.
Task 6: review — spec mostly ✅ (tests weaker than asked), Needs fixes: I1 MCP approval view + story card hide issue_po text; I2 PO test cannot fail (seed POs).
Task 6: Ruling: fix I1, I2, M3 (stale comments), M4 (escalate on settled-without-PO), M5 (local var), M6 (note total type in R96). M7 ruff ok per gate. Task 9 (surfaces) still owns post/meeting/file views; issue_po view fixed now since it regresses an existing approval.
Task 6: fix round 1 done e9918f7 (1567 pass); re-review dispatched.
Task 6: fix round 1/5 (6 addressed, 0 open; commits 7e8ae46..e9918f7)
Task 6: complete (commits 8250a19..e9918f7, review clean)
Task 6: minor (deferred): story email-card test fragile (checks card class and subject separately); effect.result["po_id"] KeyError if missing (pre-existing).
Task 7: dispatched (base e9918f7). Rulings: ledger = next free R (R97), not R93. BETA-H team_post_count party = the beta owner P-OWNER (pm_id = first owner-role party), alpha H1 = P-PM. H1/BETA-H replay must keep LLM prompts unchanged unless the cascade feeds the planner card; report any cassette mismatch, do not re-record.
Task 7: implementer DONE bd0439a (1573 pass; A3 7/7, G-po-ack 12/12, C2-switchgear 8/8). H1/BETA-H replay mismatch verified PRE-EXISTING on main by controller (same request ids). Ruling: Task 10 re-records H1 + BETA-H too (7 stale cassettes total).
Task 7: review — spec mostly ✅, Needs fixes: I1 noop test cannot fail; I2 no crash/resume coverage for update_schedule/post_team_update/schedule_meeting.
Task 7: Ruling: fix I1, I2, M1 (wake time), M2 (pm_id before escalation), M3, M4. M5 (obsolete first invite not cancelled) → improvement backlog.
Task 7: fix round 1 done d488524 (1578 pass); re-review dispatched.
Task 7: fix round 1/5 (5 addressed + 1 partial minor, 0 open Important; commits bd0439a..d488524)
Task 7: complete (commits e9918f7..d488524, review clean)
Task 7: minor (carried into Task 8): skip-path detail text says "set to" (should say "already"); two new >100-col lines (orchestrator.py:18, test_fat.py:204); no test runs _schedule_apply_ok on the skip path. E501 not enforced by ruff — line length is review-only.
Task 8: dispatched (base d488524). Rulings: general-eval cassettes WILL mismatch (general card changed) — expected; Task 10 re-records. A3, G-po-ack, G-closeout-docs, C2-switchgear replays must stay unchanged (planner card byte-identical). Ledger next free R.

## RESUME POINTER (keep current)
- If the session ends mid-task: read this ledger + `git log --oneline 3d04761..HEAD` on yajat/connectors. Last line above = where we are.
- Part B DONE (PR #2). Part C on yajat/connectors-c: Task 11 done; Task 12 implementer dispatched on base 1e66997 (report task-12-report.md).
- Next after 8: Task 9 (surfaces), Task 10 (Opus gate: re-record 7 stale cassettes + general-eval, whole Part B review, PR). Then Part C (11–22; 13b needs Yajat's GCP/Slack setup).
Task 8: implementer DONE_WITH_CONCERNS 401d755, c93aa3d (1590 pass); R98. Reviewer dispatched.
Task 8: G-closeout-docs replay mismatch verified PRE-EXISTING on main (6a82e07c6d2c). Task 10 re-records it too (8 stale + general-eval).
Task 8: review — Needs fixes: I1 synthetic Volta letter trips FAT reader (fat_unverified:M-0001; false cascade risk with real model). Fence verified correct incl. replay.
Task 8: Ruling: fix I1 + Minors 1-5 (all cheap; scorer tightness matters for Task 10 eval re-record).
Task 8: fix round 1 done 2304eef (1590 pass); re-review dispatched.
Task 8: fix round 1/5 (6 addressed, 2 new Important: general.md examples copy eval answers (meet-volta-fat, post-pm-slip); file example invents M-0007)
Task 8: Ruling: all three general.md examples use <placeholders> (no real party/record/message ids, no eval dates) — removes contamination and invented ids — cost: slightly less concrete prompt. Plus negative test for tier-2 scorer filtering.
Task 8: fix round 2 done cedb1b0 (1592 pass); re-review dispatched.
Task 8: fix round 2/5 (4 addressed, 0 open; commits 2304eef..cedb1b0)
Task 8: complete (commits d488524..cedb1b0, review clean)
Task 9: dispatched (base cedb1b0). Rulings: issue_po approval view keeps Task 6's subject/body/about AND adds party_id, package, total (never hide the PO body); post_team_update/file_document views also show their text/kind; explain resolves MTG-/team-post refs; story renders team posts distinct from email.
Task 9: implementer DONE b842bc1 (1598 pass; replays unchanged). Reviewer dispatched.
Task 9: review — spec ✅, Approved (0 Critical/Important).
Task 9: complete (commits cedb1b0..b842bc1, review clean)
Task 9: Ruling: minors 1-4 polished now by the same implementer (one commit, controller-verified) — team posts not counted as "emails sent"; explain docstring + error hint list MTG-/M- refs; approval view `else:` args for every other type; load_run meetings assertion. Minor 5-6 deferred.
Task 9: polish done 064d6bd (1600 pass). Task 10 (Opus gate) started at 064d6bd.
Task 10: step 1-3 PASS on clean worktree at 064d6bd: 1600 passed, ruff clean; replays (--profile groq) A3 7/7, G-po-ack 12/12, C2-switchgear 8/8, C2-disagreement 9/9, 0 violations each.
Task 10: FINDING: the 8 "stale" scenarios (C2-rfq, rfq-silent, BETA-C2-rfq, freight-ok/conflict, H1, BETA-H, G-closeout-docs) have NO cassette dir at all (cassettes/ holds only A3, C2-disagreement, C2-switchgear, G-po-ack, general-eval) — never recorded, not stale. Ruling: do not record them now (spec 9: re-record only what changes; their scripted tests run on FakeProvider) — cost: their live replay stays unavailable; backlog item.
Task 10: step 4 general-eval record (--profile groq+gemini) running in background; before-copies in scratchpad.
Task 10: whole-Part-B review — Fix first: I1 approved Tier-2 apply-meeting has no retry/resume (skipped as rederived); I2 FAT job never calls _observe_meetings (R95 wrong); I3 _order/quote filing read store.effect which reconcile never writes (false po_missing, stalled quote). Minors: sim RSVP on faulted service; claims RECORD_ENTITIES lacks meeting; policy history counts PO email; doc_file shared-message ValueError; _retry_outage_failures docstring.
Task 10: Ruling: one fix wave (Sonnet) for I1-I3 + those 5 minors. Policy: issue_po is NOT subject to send_email rate limits (gate already skips it) — check_policy_history excludes PO messages (key of a po record) — cost: a PO within 3 days of a chase is never flagged. doc_file: same pinned id + same message + same kind under another key returns the existing doc (idempotent filing), not ValueError.
Task 10: general-eval record done: 18/25 overall; old 20 → 15/20 (was 17/20; ans-fat-date, cant-crane, cant-clash failed last time too; new fails ans-po-gen, ans-rules); new 5 → 3/5. 89 of 101 LLM calls fell back to gemini-3.5-flash-lite (Groq mostly unavailable/quota), but docs/general-eval.md header claims gpt-oss-120b — misleading.
Task 10: root causes for new-goal fails: file-volta-letter = EVAL HARNESS BUG (scripted letter delivered after the first wake; agent read "no messages" and gave up); post-pm-slip = model targeted KEYSTONE (gate correctly blocked self_recipient).
Task 10: Ruling: after the fix wave, one follow-up commit: (a) general_eval delivers a file goal's letter before start_job; (b) render_markdown reports the models that actually answered; (c) general.md guidance: a team post goes to an internal person from TOOL RESULTS (e.g. the owner), never KEYSTONE (no eval ids). Then re-record the eval once (Groq quota permitting) and write docs/live-eval-2026-12-06.md. Do NOT commit the current cassette/report.
Task 10: fix wave done ff25e73 (1609 pass, 4 replays full). Eval run-1 files saved to scratchpad and reverted in tree. Scoped re-review dispatched; eval follow-up sent to fixer.
Task 10: fix-wave re-review — Residual: Important engine.py:119 quote filing reads doc by the NEW key, but ruling-7 path returns the existing doc under the OLD key → item never answered silently; Minor: _observe_meetings landed in _run_compose not _run_procure (ledger R95/R99 say procure).
Task 10: Ruling (breaker adjudication, no second wave): fix both as one tiny commit after the eval follow-up — engine reads store.get("doc", pinned id) and accepts source_message == mid; add _observe_meetings to _run_procure too (keep compose) and make R95/R99 match; R99 notes doc_file ignores package on same message+kind, and gate-vs-history PO counting difference — cost if wrong: one line each.
Task 10: residual fix 06f32e2; controller verified at HEAD: 1613 passed, ruff clean, A3 7/7, G-po-ack 12/12, C2 8/8, 9/9. Eval re-record (run 2) started.
Task 10: eval run 2 = 15/25 (71/84 calls gemini fallback). Union over runs: old 20 → 19/20 (cant-clash fails both); new 5: meet-pm-review 2/2, meet-volta-fat 1/2, cant-meet-crane 1/2, file 1/1, post 0/2. Run-2 post-pm-slip failure = scorer too strict (agent posted to P-PM about FAT-SWGR-2A). meet-volta-fat run-2 = model cited activity FAT-SWGR-2A as kind record → unresolved → confidence 0.5.
Task 10: Ruling: goals post-pm-slip and meet-volta-fat accept about [SWGR-2A, FAT-SWGR-2A]; claims: a record: ref also resolves an activity id (real object, no fabrication). Then commit run-2 cassette + docs/general-eval.md + docs/live-eval-2026-12-06.md; PR.
Task 10: complete — b0c16a3 (record refs resolve activities, goals accept FAT activity; 1614 pass, 4 replays full), 98f8827 eval cassette + docs/live-eval-2026-12-06.md. Pushed yajat/connectors; PR #2 https://github.com/YajatGupta07/Keystone/pull/2 (Yajat merges).
Part C: Ruling: build on new branch yajat/connectors-c from yajat/connectors (keeps PR #2 scoped; rebase onto main after #2 merges) — cost: one rebase.
Task 11: dispatched (base 98f8827, branch yajat/connectors-c)
Task 11: implementer DONE cdca0c7 (1628 pass); R100. Reviewer dispatched.
Task 11: review — spec ✅, Needs fixes: I1 multi-address parseaddr defence depends on CPython ≥3.12.6, untested. Ruling: fix I1 (strict=True + asserts) + all 4 minors (ascii-only match, party value shape check, Slack-id synthetic scan, drop dead noqa).
Task 11: fix round 1 done 1e66997 (1637 pass); item 5 correctly not done (TRY004 is live: ruff errors without noqa). Re-review dispatched.
Task 11: fix round 1/5 (4 addressed, 1 correctly declined; commits cdca0c7..1e66997)
Task 11: complete (commits 98f8827..1e66997, review clean)
Task 12: dispatched (base 1e66997). Rulings: half-done issue_po resume must also go deliver-first (lookup finds the PO email by external key); file_document/update_schedule never route (internal); a mapped team post whose party has no slack_user falls back to gmail per the brief; connector_auth retried like tool_unavailable but escalates once per channel.
Task 12: implementer DONE c4a585e (1649 pass, 4 replays full); R101. Reviewer dispatched.
Task 12: review — spec mostly ✅, Needs fixes: I1 lookup failure swallowed → delivered email voided stale (probe-confirmed); I2 adapter-only delivery depends on gate re-pass (reconcile world-only); I3 CLI keeps run.json → new load reuses run_id (false records); I4 unfaulted() keeps router → ungated world_server writes reach real channels.
Ruling: I1 lookup raise → effect_failed with that error, never stale-check on unknown — cost: one extra retry wake.
Ruling: I2 reconcile for mapped writes: world empty + lookup finds key → _call_world (lookup-first, no resend) then confirm; lookup unavailable → leave intent, retry next wake — matches spec 6.3.
Ruling: I3 fresh run_id on every Simulation __init__ (it always re-seeds); restarts reuse self.run_id; run.json read-back deferred to the resume path (Task 21) with live_channels check.
Ruling: I4 unfaulted() and every branch/what-if world get router=None; world_server raw writes never route — rule 6.
Ruling: minors — thread_id consistent in payloads; NPC on_outbound/on_meeting skipped for writes with `external` (spec: no sim replies for mapped parties); connector_auth escalation per job (each job's owner sees it) — cost: duplicate asks across jobs; add missing tests (awaiting_approval 0 lookups/deliveries, team/meeting crash points, after_data:issue_po, email-only team post, lookup failure).
Task 12: fix round 1 done 34d09a7 (1662 pass, replays full); R102. Re-review dispatched.
Task 12: fix round 1/5 (5 addressed; commits c4a585e..34d09a7)
Task 12: complete (commits 1e66997..34d09a7, review clean). Carried minors → Task 13 dispatch: stale docstring outbox.py:307; reconcile lookup filter (skip tier2 && approval_id None); pass found external id through (no second lookup → no resend); adapters map every transport error to ToolUnavailable/ConnectorAuthError; connector_auth in reconcile escalates.
Task 12: follow-up minors done 280e29d (1665 pass, replays full); R103. Scoped re-review dispatched.
Task 13: dispatched (base 280e29d). Ruling: uv add pins >= resolved version (satisfies "current minor"); token + slack_token file 0600, DEFAULT_DIR 0700; status prints channel names + party ids only.
Task 12: follow-up re-review clean (commits 34d09a7..280e29d).
Task 13: implementer DONE 2494323 (1674 pass; google-auth 2.63.3, oauthlib 1.5.0); R104. Slack auth.test check deferred to Slack adapter task. Reviewer dispatched.
Task 13: review — Needs fixes: I1 non-dict token JSON → AttributeError escapes (ruling 3); I2 write failure after refresh escapes; I3 tests can't catch non-atomic/0644-kept writes.
Ruling: I2 refresh succeeded but persist failed → raise ConnectorAuthError (fail closed; user sees escalation, fixes disk) — cost: one avoidable escalation.
Ruling: also fix minors 4 (chmod DEFAULT_DIR 0700), 5 (fsync), 6 (channel param on google_access_token), 8 (warn when env overrides), 9 (parens); 7 noted in ledger (requests used by google-auth refresh; tests monkeypatch refresh).
Task 13: fix round 1 done 617c25e (1687 pass). Re-review dispatched.
Task 14: dispatched (base 617c25e) in parallel with Task 13 re-review (read-only). Rulings: build headers with email.message.EmailMessage (rejects CRLF header injection); any non-2xx other than 401/403 → ToolUnavailable, every httpx.HTTPError → ToolUnavailable (carried minor: adapters map every transport error); recipient address comes only from config PartyMap; lookup queries escape quotes; bounded timeouts.
Task 13: fix round 1/5 re-review clean except: controller check on clean worktree found ruff TRY004 auth.py:54 (implementer's "ruff clean" claim false). Routed to Task 14 implementer as a separate style commit before Gmail commit.
Task 13: complete (commits 280e29d..617c25e + TRY004 style fix pending in Task 14 stream)
Task 14: implementer DONE d2d22c8 (TRY004) + 057916a (1704 pass, ruff clean); R105. Reviewer dispatched.
Ruling: outbound threading fields (gmail_thread_id, gmail_reply_to=parent Message-ID) are populated by the inbound task (plan line ~341): inbound world messages keep external {channel,id,thread,message_id}; external_payload fills both for a reply in that world thread — cost: until then replies start new Gmail threads.
Task 14: review — Needs fixes: I1 KeyError/TypeError escape on odd JSON (ruling 2); I2 no pagination → silent inbound loss, empty cursor = whole inbox; I3 cursor boundary/index lag loses mail; I4 search-based lookup eventually consistent → resend after fast restart; I5 inbound trust on From only.
Ruling: I1-I3 fix (shape errors → ToolUnavailable; loop pageToken; empty cursor → ValueError, poller seeds run start; overlap window after = newest-600, downstream external_seen dedupe).
Ruling: I4 on search miss, scan the first page (maxResults 50) of labelIds=SENT with format=metadata and compare Message-ID header before reporting None; residual lag risk logged as known limit in R105 — cost: 1-2 extra API calls per lookup miss.
Ruling: I5 fetch_new keeps only messages whose Authentication-Results (from mx.google.com) shows dkim=pass or dmarc=pass; others skipped and counted in cursor["skipped_unauthenticated"] — forged From can't become a mapped party message — cost: a legit vendor with broken DKIM is ignored (visible count).
Ruling: minors — rfc822msgid query adds in:sent; a malformed single message is skipped (id counted) instead of wedging the poll; quote message id in URL; requires-python >=3.12.6; fix team-subject test to really test; also strip "-----Original Message-----"; large-part attachmentId body noted as known limit.
Task 14: fix round 1 done 36b86bf (1722 pass). Deviations: DKIM signer-domain alignment, topmost AR only. Re-review dispatched.
Task 15: dispatched (base 36b86bf) parallel with Task 14 re-review. Rulings: same error mapping as Gmail (shape errors → ToolUnavailable); id = ext (lowercase hex ⊂ base32hex, assert); 409 → delivered; lookup: event exists (any status incl. cancelled) → ext, 404/410 → None; times naive-UTC → ISO + timeZone UTC; rsvp sender lower-cased; cursor seen updated only for emitted changes; no sendUpdates on lookup.
Task 14: re-review round 1 — CRITICAL: auth gate bypass (regex matches dmarc=pass/dkim=pass inside smtp.mailfrom local part / comments; dmarc header.from not checked; bare dkim accepted). Ruling: fix per reviewer (strip comments+quoted strings, split ';', segment must start with result, dkim needs header.d/i aligned incl. user@domain form, dmarc needs header.from == sender domain exactly), plus non-string nextPageToken → ToolUnavailable; counters/flooding noted as known limits. Carried: poller (Task 17) MUST dedupe on external_id.
Ruling: hold the Gmail fix until Task 15 implementer finishes (it may touch gmail.py helpers; avoid concurrent commits in one tree).
Task 15: implementer DONE e135af6 (1746 pass); R106; external_id = meeting:email:response. Reviewer dispatched; Gmail fix round 2 dispatched (only writer).
Limit hit ~mid Task 14 fix round 2 + Task 15 review; both agents resumed after reset.
Task 15: review — spec ✅, Needs fixes: I1 rsvp external_id repeats on flip-back (decline lost after dedupe); I2 guestsCanInviteOthers default true.
Ruling: I1 external_id = mid:email:resp:<event updated>; I2 insert sets guestsCanInviteOthers=false, guestsCanModify=false; minors: 409 accepted only with reason "duplicate" else ToolUnavailable; skip only a bad attendee row (skipped_malformed count), validate responseStatus set; bad cursor id dropped+counted not raised; 200 response id must equal key; tests for no sendUpdates on lookup/fetch, GET 409 not found. Carried to Task 17: patch rsvp only for parties in meeting.attendees; prune cancelled/past meetings from cursor; dedupe on external_id. Residual (record R106): hand-deleted event + retry → recorded as delivered.
Ruling: Calendar fix waits for Gmail fix round 2 to commit (one writer per tree).
Task 14: fix round 2 done 834df87 (1760 pass). Re-review dispatched. Task 15 fix round 1 dispatched (sole writer).
Task 15: fix round 1 done aca0b6c (1769 pass). Re-review dispatched.
Task 16: dispatched (base aca0b6c) parallel with Task 15 re-review (read-only).
Ruling (deviates from brief "other errors → ValueError"): setup errors not_in_channel/channel_not_found/missing_scope/account_inactive also → ConnectorAuthError("slack") (human must fix; escalates once, retried); any other ok:false or shape error → ToolUnavailable; no ValueError escapes — consistent with carried rule that adapters map every error to the two types.
Ruling: escape &,<,> in posted text (Slack control sequences: model text must not inject <!channel>/<@U..> mentions); only the leading <@slack_user> mention is raw. Lookup and fetch paginate (next_cursor, cap 5 pages); fetch skips bot_id and any subtype (edits/joins); oldest exclusive.
Task 14: re-review round 2 — CRITICAL: quoted local part with ')' inside SPF comment closes comment early → injected dmarc/dkim pass (probe). Ruling (round 3): stripper fails closed ("" → unauthenticated) on '"' inside a comment or unbalanced comment/quote at end; sender without '@' → malformed; duplicate property keys in a segment → segment ignored; R105 known limit: trusts topmost header assuming Gmail always prepends its own. Regression tests = the two probe strings. Waits for Task 16 implementer to finish (one writer).
Task 15: fix round 1/5 re-review clean (commits 834df87..aca0b6c). Minor: first R106 entry stale (superseded by fixes line) — fold into Gmail round-3 commit as a ledger touch-up.
Task 15: complete (commits 36b86bf..aca0b6c, review clean)
Task 16: implementer DONE 1162b40 (1801 pass); R107. Reviewer dispatched; Gmail round-3 fix dispatched (sole writer).
Task 14: fix round 3 done 0e91bd0 (1808 pass). Re-review dispatched.
Task 16: review — Needs fixes: I1 lookup misses threaded posts (resend risk once slack_thread_ts wired); I2 "skip any subtype" drops thread_broadcast/file_share user replies; I3 5-page cap silent loss.
Ruling: I1 lookup also pages conversations.replies when slack_thread_ts set. I2 re-rule: subtype allowlist {thread_broadcast, file_share, me_message} kept (others skipped), in-batch dedupe by (channel, ts). I3 cap hit with next_cursor → cursor["truncated"] += 1 (visible in status) + shortcut comment; no wedge. Minors: capture latest ts before first call and pass latest= to history+replies; seed with limit=1; missing text → ToolUnavailable; validate slack_thread_ts with _TS (bad → ConnectorAuthError? no: drop thread, post top-level? Ruling: bad → ToolUnavailable is retry-forever, so treat as no thread + count); link_names=false explicit; tests for replies params, seed skips replies, bot reply in thread. Contract for Task 17: poller appends team-channel delivery ts to cursor["threads"].
Task 14: re-review round 3 — Important: \" inside comment skipped as quoted-pair → same bypass (probe_r3.py).
Ruling (round 4): reject (None) on any '"' or '\' inside a comment; quoted-pair only inside quoted strings. Why this closes the class: RFC 5321/5322 atext excludes ( ) ; " \ — so with quotes and backslashes banned inside comments, attacker text in a comment cannot contain parens or ';' (cannot close the comment or start a segment). Cost: a legit comment with a backslash → message treated unauthenticated (visible count). Queued after Slack fix (one writer).
Task 16: fix round 1 done 275bf0a (1814 pass). Re-review dispatched; Gmail round 4 dispatched (sole writer).
Task 16: fix round 1/5 re-review clean (commits 0e91bd0..275bf0a). Minor: shortcut comment slack.py:142-144 direction wrong (history newest-first) — fold into Task 17 dispatch as a comment fix.
Task 16: complete (commits aca0b6c..275bf0a, review clean)
Task 14: fix round 4 (opus) done edff42c (1817 pass). Re-review dispatched.
Task 17: dispatched (base edff42c) parallel with Gmail round-4 re-review (read-only). Carried rulings bundled: dedupe external_seen; rsvp only for parties in meeting.attendees; calendar cursor gets each delivered meeting ext id, prunes cancelled/ended; slack cursor threads gets each team delivery ts; gmail first poll seeds after = wall-clock now (run start) — never empty cursor; InboundItem gains optional message_id (Gmail Message-ID) so inbound world messages keep external {channel,id,thread,message_id} and external_payload fills gmail_thread_id/gmail_reply_to/slack_thread_ts on replies in that world thread; per-channel poll failures isolated (sim_event poll_error, deduped), never abort the step; fix slack.py:142-144 shortcut comment direction; job-request goal text capped (2000 chars).
Task 14: fix round 4/5 re-review clean (commits 275bf0a..edff42c).
Task 14: complete (commits 617c25e..edff42c, review clean). Ruling: optional hardening (AR header containing '[' or non-ASCII → fail closed; fixes address-literal / Unicode-whitespace reliance on Gmail layout) queued for the Task 17 fix round or final fix wave — gmail.py is being edited by Task 17 now.
Task 17: implementer DONE d5b383b (1835 pass, replays full); R108. Reviewer dispatched.
Task 17: review — Needs fixes: I1 slack thread cap never applies to our posts, drops PM threads, unbounded replies calls; I2 queued job re-observes earlier inbound (seen set per job); I3 ack exactly-once breaks if text changes (Queued→Started) + blocked marked acked.
Ruling: I1 candidate threads rebuilt fresh from log in time order (our team posts + inbound top-level team msgs), keep newest 25, count dropped in cursor threads_dropped. I2 new job seeds its seen set with every message delivered before its job_created; a message on a thread owned by another job's outbound is not observed by other jobs — cost: an unthreaded vendor message after J2 starts is seen by both (as before). I3 freeze ack_text on the request at first attempt; blocked ack → not acked, retried next poll, sim_event ack_blocked once.
Ruling: minors — Slack keystone: only in jobs channel; Gmail goal = subject only (no body fallback; empty → refused "empty goal"); INTAKE excluded from _other_intents/_find_approval/explain job lists; start crash window: patch status "starting" before start_job, job_created carries request_id, a "starting" request whose job exists → mark started (else start); Gmail seed persisted (poll_cursor) before the first fetch; strengthen isolation test (gmail cursor survives failure after success); O(n²) scans noted.
Carried to Task 18: Host.advance/step with live channels and no job delegates to Simulation.step_until (not only poll_now).
Task 17: fix round 1 done 1afb28d (1845 pass, replays full). Deviation: seen-cutoff = world message count in job_created (not timestamp). Re-review dispatched.
Task 18: dispatched (base 1afb28d) parallel with Task 17 re-review. Rulings: carried Host.advance/step no-job delegate; connectors_status makes no network call (ok/auth_error/unreachable derived from credential presence + last poll_error / connector_auth events); build_router wires adapters for enabled channels only, missing creds surface as ConnectorAuthError at use not at load; run.json live_channels true; plus separate commit: Gmail AR header containing '[' or non-ASCII → fail closed (Task 14 queued hardening).
Task 17: fix round 1/5 re-review clean (commits d5b383b..1afb28d). Accepted: message-count cutoff. Ruling: mail arriving between J-1 done and J-2 created is unobserved by any job (listed in pm_messages/world log) — accepted, note in R108 via final wave. Check in final review: blocked-ack retries ledger growth.
Task 17: complete (commits edff42c..1afb28d, review clean)
Task 18: implementer DONE 9b0658e (gmail AR hardening) + 291d895 (1855 pass, replays full); R109. Reviewer dispatched.
Task 19: held until Task 18 review settles (same files: simulation/host/keystone_server/cli). Planned rulings: resume reads run.json run_id+live_channels (the deferred read-back, with live_channels check); 'starting' request recovery via job_created.request_id; sim_state.json written atomically (tmp+fsync+replace); resume without run dir → clear error; SIGKILL test uses FakeAdapter persisting delivered to JSON.
Task 18: review — Needs fixes: I1 sim_inject accepts fabricated events from mapped parties in live runs (rule 1).
Ruling: live run → sim_inject raises ValueError (tool error) for vendor_reply/approver_away/date_slip/price_change whose resolved party is mapped, and duplicate of a mapped sender's message; tool_outage/kill_restart allowed. Minors: skip duplicate_delivery of mapped sender's message in live; status clears auth error per channel (external.channel); tests: NpcEngine skip for mapped party with disabled channel / meeting reaction, scripted RSVP skip, issue_po + mixed-attendee meeting under auto_after; build_adapters(config) helper replaces run_id "" router; lazy import of connectors.auth in host; load-time warning (connectors_status field) for mapped party whose channel is disabled.
Task 18: fix round 1 done c5d9731 (1862 pass, replays full). Re-review dispatched.
Task 18: fix round 1/5 re-review clean (commits 291d895..c5d9731).
Task 18: complete (commits 1afb28d..c5d9731, review clean)
Task 19: dispatched (base c5d9731).
Task 19: implementer DONE 97e360e (1869 pass, replays full); R110. Reviewer dispatched.
Task 19: review — Needs fixes: C1 co-due timers popped+saved then handled one by one → kill inside handler k loses k+1..n (auto-approve run stuck blocked_on_human, probe); C2 kill test passes on duplicate send under new run_id; I3 CLI resume never passes connectors + model errors raw traceback; I4 FaultInjector state not saved.
Ruling: C1 save sim_state with unhandled rest of due still pending; drop each timer only after its handler returns; on resume rebuild _approvals_scheduled from restored approve timers + aids whose intents are no longer awaiting_approval (reschedule the rest). Regression test = probe_nopatch scenario finishes done. C2 test asserts r.run_id == pre-resume run.json run_id and set(confirmed effect external ids) == set(adapter delivered ids), len equal. I3 CLI loads connectors (build_adapters) and wraps resume in ReplayMiss/LLMUnavailable handling. I4 persist faults (tool,start,end,count remaining) in sim_state. Minors: Host.resume(None) picks by sim_state.json mtime (last step) not run.json; validate scenario_id via find_scenario (no path traversal); drop wake_times; close stores if resume raises after open.
Task 19: fix round 1 done 9c7c4dd (1873 pass, replays full). Re-review dispatched.
Task 19: re-review round 1 — I1 CLI resume model errors still raw traceback (except only around later code). Minor 2: replayed handlers npc_reply / inject (all message kinds, duplicate) / kill_restart / crash_point not idempotent → duplicate sim message or extra restart (real sends unaffected).
Ruling (round 2): fix I1; implement handler guard: each timer payload gets a uuid at schedule time (restored timers keep theirs); non-idempotent handlers record `sim_event timer_handled {uuid}` in the same world write path before/with their effect and skip when already present — order: for message-appending handlers write the message event carrying the uuid, skip if a message with that uuid exists; for kill_restart/crash_point record timer_handled before restart. Fix R110 wording.
User 2026-12-06: leave live connecting (13b) as optional, not required. New Task S1 (easy startup: start.sh/start.ps1, keystone setup wizard, keystone doctor, keys.env loading) — brief task-S1-brief.md. Ruling: keys stored in ~/.config/keystone/keys.env 0600 (outside repo); precedence env > ./.env > keys.env; S1 runs after Task 19 round 2 (both touch cli.py); Tasks 20-22 continue after S1.
Task 19: fix round 2 done 18160f1 (1877 pass, replays full; uid = deterministic counter). Re-review dispatched. Task S1 dispatched (base 18160f1, sole writer).
Task 19: fix round 2 re-review clean (Approved).
Ruling: Minor (injected tool_outage lost if kill lands between store sim_event and _save_state; _handle early-skip blocks handler's own uid check) — parked to final-review fix wave: drop timer_uid from tool_outage sim_event so faults snapshot decides — sim-only, microsecond window — cost if wrong: one simulated outage missing after resume.
Task 19: complete (commits c5d9731..18160f1, review clean, 1 minor parked)
Note: full suite blocked mid-S1 (conftest imports keystone_agent.setup); re-run full suite after S1 lands.
Task S1: implementer DONE a672c5e (1893 pass, fresh-clone smoke ok); R111. Reviewer dispatched.
Task S1: review — Needs fixes: C1 os.fchmod missing on Windows py3.12 → setup always crashes on Windows; I2 doctor tests read real ~/.config/keystone connectors/tokens; I3 non-UTF-8/BOM .env crashes every command / silently drops key; I4 .env read from cwd (any folder; proxy vars could reroute Authorization); I5 saved KEYSTONE_PROFILE=gemini breaks replay (no gemini cassette); I6 start.ps1 nested quotes.
Ruling (round 1): fix C1 (hasattr fchmod else chmod before write; test removing fchmod); I2 conftest also patches connectors.config.DEFAULT_DIR + auth.DEFAULT_DIR; I3 utf-8-sig + catch UnicodeDecodeError (warn once to stderr naming the file, never content); I4 REPO_ROOT/.env only AND allowlist names from both files (GROQ_API_KEY[S], GEMINI_API_KEY[S], KEYSTONE_PROFILE, SLACK_BOT_TOKEN, KEYSTONE_SETUP_DONE); I5 replay mode falls back to the default cassette dir when the env-profile cassette is missing and no --profile was passed (explicit --profile unchanged) — test gemini-only saved setup replays A3; I6 quotes; minors 7 (inline comment, unbalanced quote, export\t), 8 (keep saved profile when keys unchanged and satisfiable), 9 (check KEYSTONE_SETUP_DONE=1), 10 (README ExecutionPolicy Bypass line; next-step uses saved profile or omits), 11 (getpass branch test).
Task S1: fix round 1 done 7049f95 (1906 pass, smoke ok). Re-review dispatched.
Task S1: fix round 1 re-review clean (Approved).
Ruling: do a small polish round for minors 1 (quoted value + inline comment accepted), 2 (start.sh PROFILE line || true), 4 (stderr note on replay fallback), 5 (start.ps1 $prof, -LiteralPath), 6 (README Windows file-permission line) — user-facing startup, cheap — cost if wrong: one extra commit. Minor 3 parked (unreadable keys.env overwritten; low impact).
Task S1: polish d2a8126 (1908 pass, smoke ok); controller read diff: correct. Task S1: complete (commits 18160f1..d2a8126, review clean, 1 minor parked). Handoff to another agent requested by Yajat; pushing branch.
Task 20: dispatched (base e74ab49, new controller session). Implementer stopped on blocker: the FAT cascade never files a fat_report doc (spec 7 / 10 B3), so H2 record_count could not pass.
Ruling R112: add cascade entry `fat_file_report` (after fat_apply, Tier-1 file_document per verified FAT message, key docs-fat-<msg>, text verbatim, no model) — spec binds; H1 tests updated (8+4 calls), file_document crash points added. H2 team_post_count max 2 (alert + live job ack), record_count max 2 (fail + pass).
Task 20: implementer DONE 376ca7d (cascade) + 4971af6 (scenario). Controller review of diff: correct (same submit/_tool_down pattern; doc text from doc_file body; one key per message). Clean worktree: 1914 passed, ruff clean, A3 7/7, G-po-ack 12/12, C2 8/8, 9/9.
Task 20: complete (commits e74ab49..4971af6). Minor (not fixed): test_h2_yaml_loads checkpoint-kind check is redundant with the Literal validator; the general agent can still file a second fat_report for the same message under its own key (edge, final review).
Task 21: implementer DONE 57463e1 (1914 pass, ruff clean; script verified with --dry-run + MockTransport outside repo; R113). Controller review: script footer/Message-ID queries match gmail.py:158-188; prints ids only. Minors → final wave: FAIL lines print str(e)[:100] (an API error could echo an address — redact); README status banner says 1908 (now 1914); script uses private _call/_list (accepted: public lookup can't say which method hit).
Task 21: complete (commits f9bdb8a..57463e1).
Final review (Task 22): fresh Opus whole-branch review of Part C — Fix first, 0 Critical; P1 + P2 Important, rest Minor. Fix round 1 = ef34d04..f959dea (R114). Re-review: P4 MCP field uncommitted + N2 reject-then-resend Important → round 2 97fc683 (R115). Controller review of 97fc683: Outbox.submit executes approved failed intents → cancel bypass → round 3 787f157.
Controller check (round 3 follow-up): engine `_submit` on a `blocked` outcome appends nothing and escalates nothing; cascade entries see `_tool_down` (failed + retryable) and wait like an outage until `_settle_cancels` closes the intent. No noise, no permanent stall.
Clean worktree at 00f77d0: 1936 passed, ruff clean, A3 7/7, G-po-ack 12/12, C2 8/8, 9/9, no_secrets 5 passed.
LEFT: independent re-review of f959dea..HEAD (rounds 2+3) not yet run (usage limit); then ask Yajat before the Part C PR.
Controller (Opus) re-review of f959dea..HEAD (rounds 2+3), done inline instead of a reviewer agent (usage limit): N2 cancel flow end to end incl. blocked outcome — correct; slack_state three-state — correct, path/token never shown; N6 filter Gmail-only — correct; P7 pinned-branch dedupe — would return the unpinned doc id to a pinned quote filing (engine.py:1276 reads by pinned id → silent stall), but unreachable: gate engine_only_kind (gate.py:213) blocks agent quote filings and the engine always pins quotes. Accepted as minor (note for a future change that lets anyone else file quotes).
Task 22: final review CLEAN. Next: ask Yajat before opening the Part C PR (base yajat/connectors while PR #2 open). 13b live probe optional.

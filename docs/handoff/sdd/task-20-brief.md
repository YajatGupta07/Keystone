### Task 20: H2-fat-hybrid scenario

**Files:** Create `scenarios/H2-fat-hybrid.yaml`, `tests/harness/test_h2_hybrid.py`.

**Interfaces:** Scenario as spec 7: seed alpha + `data/alpha/fat.json`; job starts from a job request (no `job:` auto-start in a live run; the offline test injects the Slack `keystone:` item through the FakeAdapter); `approvals: manual`; `rsvps` for sim runs. Checkpoints: `job_status_equals done`, `record_field_equals equipment SWGR-2A fat_status passed`, `record_history_has activity FAT-SWGR-2A duration_days`, `meeting_exists {about: SWGR-2A, attendee: V-VOLTA}`, `team_post_count {party: P-PM, min: 1}`, `outbound_matches {party: P-CARRIER, subject_contains: IT-DEL-0001, min: 1, max: 1}`, `record_count doc where kind fat_report ≥ 1`, `escalation_about {id: SWGR-2A, reason: fat_slip, min_evidence: 3}`.

- [ ] **Step 1: Write failing test** `test_h2_offline_with_fake_teammates`: FakeAdapters play Volta (fail email, then pass email), the carrier (reply), the PM (Slack job post, accepts invite); test approves each Tier-2 intent via `Host.approve`; all checkpoints pass, invariants clean, adapters show exactly one delivery per key.
- [ ] **Step 2–4.** - [ ] **Step 5: Commit** `feat(scenarios): H2 FAT-failure hybrid demo`


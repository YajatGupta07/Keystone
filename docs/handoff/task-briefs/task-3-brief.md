### Task 3: Event-sourced world store

**Files:** Create `src/buzzers_blaster/world/models.py`, `src/buzzers_blaster/world/store.py`. Test `tests/world/test_store.py`.

**Interfaces:**
- Produces:
  - Models (pydantic, `id: str` on each):
    - `Party(id, org, name, role, email, timezone, language, trusted_contact_on_file: bool = True)`
    - `Equipment(id, kind, rating, location)`
    - `Submittal(id, spec_section, equipment_id, vendor_id, status: Literal["pending","submitted","approved","approved_as_noted","revise_resubmit","resubmit_promised"], due: date, review_days: int, fab_lead_days: int, needed_for: str, promised_date: date | None = None, history: list[dict] = [])`
    - `Activity(id, name, duration_days: int, predecessors: list[str])`
    - `Message(id, channel: Literal["email"], thread_id, from_party: str, to_party: str, sent_at: datetime, subject, body, language: str = "en", idempotency_key: str | None = None)`
    - `EffectRecord(key, kind, result: dict, at: datetime)`
  - `WorldEvent(seq, branch_id, sim_time, kind, payload: dict, cause: str | None)`
  - `WorldStore(db_path: Path, branch_id: str = "main")` with:
    - `append(kind: str, payload: dict, sim_time: datetime, cause: str | None = None) -> int`
    - `events(upto_seq: int | None = None) -> list[WorldEvent]`
    - `rebuild(upto_seq: int | None = None) -> None`
    - `get(entity: str, id: str) -> dict | None`
    - `query(entity: str, **eq_filters) -> list[dict]`
    - `effect(key: str) -> EffectRecord | None`
    - `fork(new_branch_id: str, upto_seq: int) -> "WorldStore"`
  - Event kinds:
    - `entity_upsert{entity,id,data}`
    - `entity_patch{entity,id,patch}`
    - `message_delivered{message}`, which also upserts entity `message`
    - `effect_recorded{key,kind,result}`
- **Projection:** SQLite tables `world_events`, `entities(branch_id, entity, id, data JSON, PRIMARY KEY(branch_id,entity,id))` and `effects(branch_id, key PRIMARY KEY..., ...)`. They are updated synchronously inside `append`, in the same transaction.

- [ ] **Step 1: Failing tests.**
  - `test_append_then_get`
  - `test_patch_merges_fields`
  - `test_rebuild_equals_live_projection`: after 20 random events, rebuild the projection and compare. The query results must be identical.
  - `test_rebuild_upto_seq_time_travel`
  - `test_fork_copies_prefix_and_diverges`: the fork sees events ≤ seq. New appends on the fork don't appear in main.
  - `test_effect_recorded_lookup`
- [ ] **Step 2:** Run. FAIL.
- [ ] **Step 3:** Implement. Writes go through `append` only. `rebuild` deletes this branch's projection rows and re-applies events.
- [ ] **Step 4:** Pass. Commit `feat(world): event-sourced world store`.


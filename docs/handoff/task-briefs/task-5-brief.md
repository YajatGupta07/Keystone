### Task 5: Faults and the WorldService tool surface

**Files:** Create `src/buzzers_blaster/harness/faults.py`, `src/buzzers_blaster/world/service.py`. Test `tests/world/test_service.py`, `tests/harness/test_faults.py`.

**Interfaces:**
- Consumes: `WorldStore`, `VirtualClock`.
- Produces:
  - `ToolUnavailable(Exception)`, `SimulatedCrash(Exception)` (carries `point: str`)
  - `FaultInjector(rules: list[FaultRule])` with `.before_tool(tool: str, now: datetime) -> None`, which raises `ToolUnavailable` while a rule's window and count allow it
  - `FaultRule(tool: str, start: datetime, end: datetime | None, count: int)`
  - `WorldService(store, clock, faults: FaultInjector | None = None, on_outbound: Callable[[Message], None] | None = None)`:
    - `mail_send(to_party: str, subject: str, body: str, thread_id: str | None, idempotency_key: str) -> SendResult(message_id: str, duplicate: bool)`. It raises `UnknownParty` if `to_party` isn't a party. A repeated key returns the original `message_id` with `duplicate=True` and does not append a second message. It calls `on_outbound` on first send only.
    - `mail_search(party_id: str | None = None, thread_id: str | None = None, since: datetime | None = None, inbound_only: bool = False) -> list[Message]`
    - `mail_read(message_id: str) -> Message`
    - `records_get(entity: str, id: str) -> dict`
    - `records_query(entity: str, **filters) -> list[dict]`
    - `records_update(entity: str, id: str, patch: dict, idempotency_key: str, evidence: list[dict]) -> UpdateResult(applied: bool, duplicate: bool)`. It appends `entity_patch` and adds `{at, patch, evidence}` to the entity's `history` field.
    - `schedule_get() -> list[Activity]`
    - `contacts_get(party_id: str) -> Party`
    - `effects_lookup(key: str) -> EffectRecord | None`
    - `clock_now() -> datetime`
  - Every public method calls `faults.before_tool(<method name>)` first.

- [ ] **Step 1: Failing tests.**
  - `test_mail_send_idempotent_same_key`: two calls, one message, the second `duplicate=True`.
  - `test_mail_send_unknown_party_raises`
  - `test_records_update_appends_history_with_evidence`
  - `test_effects_lookup_after_send`
  - `test_fault_raises_then_recovers`: count=2 means two raises, then success.
- [ ] **Step 2:** Run. FAIL.
- [ ] **Step 3:** Implement. Outbound messages use `from_party="BUZZERS_BLASTER"` (seed a `BUZZERS_BLASTER` party: role `agent`, email `buzzers-blaster@example.test`). The `effect_recorded` event is appended in the same `append` sequence as `message_delivered`.
- [ ] **Step 4:** Pass. Commit `feat(world): world service tools with idempotency and faults`.


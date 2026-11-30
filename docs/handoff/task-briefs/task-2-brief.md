### Task 2: Virtual clock and business days

**Files:** Create `src/buzzers_blaster/harness/clock.py`. Test `tests/harness/test_clock.py`.

**Interfaces:**
- Produces:
  - `VirtualClock(start: datetime)` with `.now() -> datetime`, `.advance_to(t: datetime) -> None` (raises `ValueError` if `t < now`), `.schedule(at: datetime, payload: dict) -> int`, `.pop_due(upto: datetime) -> list[Timer]` (ordered by `(at, timer_id)`), `.next_at() -> datetime | None`
  - `Timer(timer_id: int, at: datetime, payload: dict)`
  - `add_business_days(start: datetime, n: int, holidays: set[date] = frozenset()) -> datetime`

- [ ] **Step 1: Failing tests.**
  - `test_add_business_days_skips_weekend`: from Fri 2027-01-15 09:00, +1 = Mon 2027-01-18 09:00.
  - `test_pop_due_orders_ties_by_id`
  - `test_advance_backwards_raises`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement with `heapq`.
- [ ] **Step 4:** Tests pass. Commit `feat(harness): virtual clock`.


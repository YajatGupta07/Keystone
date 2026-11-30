### Task 10: CPM and submittal schedule risk

**Files:** Create `src/buzzers_blaster/specialists/cpm.py`. Test `tests/specialists/test_cpm.py`.

**Interfaces:**
- Produces:
  - `CpmResult(es: dict[str,int], ef, ls, lf, total_float: dict[str,int], critical: set[str], finish: int)`
  - `compute(activities: list[Activity]) -> CpmResult` (raises `ValueError` on cycles or unknown predecessors)
  - `slip_impact(activities, activity_id: str, slip_days: int) -> SlipImpact(new_finish: int, delay_days: int, float_consumed: int)`
  - `submittal_schedule_risk(submittals: list[Submittal], cpm: CpmResult, day0: date, promised: dict[str, date]) -> list[RiskItem]`
  - `RiskItem(submittal_id, at_risk: bool | None, basis: Literal["vendor_date","no_vendor_date"], arrival_day: int | None, late_start_day: int, margin_days: int | None, evidence: list[EvidenceRef])`. Evidence is a `computation` ref plus activity ids.
- **Rule** (from the spec seed section): `arrival_day = (promised - day0).days + review_days + fab_lead_days`. With no promise, `at_risk=None, basis="no_vendor_date"`.

- [ ] **Step 1: Failing tests.**
  - `test_cpm_seed_network`: finish 68, `total_float["A130"] == 7`, critical set exactly as in the seed section.
  - `test_cycle_raises`
  - `test_slip_impact_a110_3_days_delays_finish_3`
  - `test_risk_matches_expected`: at risk {S-262300-01, S-263213-01}, S-262413-01 not at risk, S-263353-01 `no_vendor_date`.
- [ ] **Step 2:** Run. FAIL.
- [ ] **Step 3:** Implement forward and backward passes over a topological order.
- [ ] **Step 4:** Pass. Commit `feat(specialists): CPM and submittal schedule risk`.


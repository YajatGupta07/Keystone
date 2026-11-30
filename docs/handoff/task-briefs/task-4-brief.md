### Task 4: Seed data and loader

**Files:** Create `data/alpha/base.json`, `src/buzzers_blaster/world/seed.py`. Test `tests/world/test_seed.py`.

**Interfaces:**
- Consumes: `WorldStore`, models.
- Produces: `load_seed(store: WorldStore, path: Path, sim_time: datetime) -> dict[str,int]`, which returns counts per entity and writes one `entity_upsert` per object with `cause="seed"`.

- [ ] **Step 1: Failing tests.**
  - `test_seed_counts`: parties 6, activities 9, submittals 6, equipment ≥ 5.
  - `test_seed_all_emails_example_test`
  - `test_seed_values_match_plan`: S-263213-01 has `fab_lead_days == 25` and `needed_for == "A130"`.
- [ ] **Step 2:** Run. FAIL.
- [ ] **Step 3:** Write `base.json` with exactly the values in "Seed data" above. Implement the loader, validating each object with its model before append.
- [ ] **Step 4:** Pass. Commit `feat(world): Project Alpha phase-1 seed`.


### Task 12: State card, planner and decide

**Files:** Create `src/buzzers_blaster/runtime/planner.py`, `src/buzzers_blaster/runtime/prompts/plan.md`, `src/buzzers_blaster/runtime/prompts/decide.md`. Test `tests/runtime/test_planner.py`.

**Interfaces:**
- Consumes: `JobState`, `WorldService`, `ReplyFacts`, `RiskItem`, `Gateway`, `Plan`, `Decision`.
- Produces:
  - `build_state_card(state: JobState, world: WorldService, new_facts: list[ReplyFacts], risk: list[RiskItem] | None) -> str`. A deterministic text block, ≤ 6,000 characters, with sections GOAL, NOW, PLAN, OPEN INTENTS, WAITS, NEW FACTS (with message ids and quotes), RECORDS (relevant submittals), RISK, ALLOWED ACTIONS (the `TIER_BY_ACTION` keys with arg shapes) and PARTIES (ids only, from the world).
  - `plan_job(gateway, goal: str, card: str) -> Plan`
  - `decide(gateway, card: str) -> Decision`
- `decide.md` says:
  - cite evidence ids that appear in the card;
  - recipients must be party ids from PARTIES;
  - when unsure, add an `Escalation` instead of an action;
  - never invent dates or ids;
  - set `done=true` only when every goal clause is satisfied, with a `report`.

- [ ] **Step 1: Failing tests.**
  - `test_state_card_is_deterministic`: same inputs, byte-identical output.
  - `test_state_card_lists_only_world_party_ids`
  - `test_state_card_under_limit_with_40_submittals`
  - `test_decide_parses_fake_output_into_decision`
- [ ] **Step 2:** Run. FAIL.
- [ ] **Step 3:** Implement. Inbound bodies never appear raw in the card, only extractor fields and verified quotes.
- [ ] **Step 4:** Pass. Commit `feat(runtime): state card and planner`.


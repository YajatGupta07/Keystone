### Task 7: Agent ledger and job-state fold

**Files:** Create `src/buzzers_blaster/runtime/ledger.py`, `src/buzzers_blaster/runtime/state.py`, `src/buzzers_blaster/runtime/decisions.py`. Test `tests/runtime/test_ledger.py`, `tests/runtime/test_state.py`.

**Interfaces:**
- Produces:
  - `EventKind` (StrEnum, exactly the design §7.1 list plus `restart`)
  - `LedgerEvent(seq, branch_id, job_id, sim_time, wall_time, kind, payload, parent_seq)`
  - `Ledger(db_path: Path, branch_id: str = "main")` with:
    - `.append(job_id: str, kind: EventKind, payload: dict, sim_time: datetime, parent_seq: int | None = None) -> int`
    - `.events(job_id: str | None = None, upto_seq: int | None = None) -> list[LedgerEvent]`
    - `.fork(new_branch_id: str, upto_seq: int) -> "Ledger"`
  - `decisions.py`:
    - `EvidenceRef(kind: Literal["message","record","activity","document","human","computation"], id: str, quote: str | None = None)`
    - `Action(type: str, step_id: str, target: dict, args: dict, evidence: list[EvidenceRef], confidence: float, rationale: str)`
    - `WaitSpec(what: str, until: datetime, on_party: str | None)`
    - `Escalation(about: str, question: str, options: list[str], evidence: list[EvidenceRef], confidence: float, reason: str)`
    - `ReportLine(text: str, evidence: list[EvidenceRef], confidence: float)`
    - `Report(lines: list[ReportLine], at_risk: list[str])`
    - `PlanStep(id: str, description: str, status: Literal["todo","doing","done","blocked"])`
    - `Plan(steps: list[PlanStep])`
    - `Decision(actions: list[Action], waits: list[WaitSpec], escalations: list[Escalation], plan_diff: str | None, done: bool, report: Report | None)`. `confidence` is constrained to 0..1.
  - `state.py`:
    - `IntentRecord(key, action: Action, status: Literal["recorded","awaiting_approval","approved","executed","confirmed","failed","rejected"], approval_id: str | None)`
    - `JobState(job_id, goal, status: Literal["planning","active","waiting","blocked_on_human","done","failed"], plan: Plan | None, waits: list[WaitSpec], intents: dict[str, IntentRecord], seen_message_ids: set[str], escalations: list[Escalation], report: Report | None, wakes: int)`
    - `fold(events: list[LedgerEvent]) -> JobState`

- [ ] **Step 1: Failing tests.**
  - `test_ledger_append_monotonic_seq`
  - `test_fold_intent_lifecycle`: recorded → awaiting_approval → approved → executed → confirmed.
  - `test_fold_upto_seq_is_time_travel`
  - `test_ledger_fork`
  - `test_decision_rejects_confidence_above_1`
- [ ] **Step 2:** Run. FAIL.
- [ ] **Step 3:** Implement. `fold` is a pure function over events. There is no other mutable job state anywhere.
- [ ] **Step 4:** Pass. Commit `feat(runtime): ledger, decisions schema, job-state fold`.


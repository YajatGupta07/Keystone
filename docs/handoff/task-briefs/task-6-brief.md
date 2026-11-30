### Task 6: Scenario format and scripted NPCs

**Files:** Create `src/buzzers_blaster/harness/scenario.py`, `src/buzzers_blaster/world/npc.py`, `scenarios/A3-late-submittals.yaml`. Test `tests/harness/test_scenario.py`, `tests/world/test_npc.py`.

**Interfaces:**
- Produces:
  - `parse_offset(s: str, start: datetime) -> datetime`. Formats: `"day+N HH:MM"` and `"day+N"` (09:00), both in **calendar** days.
  - `Scenario` (pydantic): `id, tier: Literal["A","B","C"], seed_file: str, start: datetime, job: str, npc_rules: list[NpcRule], events: list[TimedEvent], approvals: ApprovalPolicy, checkpoints: list[Checkpoint], expected_escalations: list[ExpectedEscalation], end: str`
  - `NpcRule(party_id, replies: list[NpcReply])`
  - `NpcReply(at: str, about: list[str], subject: str, body: str, language: str)`
  - `TimedEvent(at: str, kind: Literal["fault","crash_point","duplicate_delivery","world_patch"], data: dict)`
  - `ApprovalPolicy(mode: Literal["auto_after","manual"], delay_hours: float = 2)`
  - `Checkpoint(kind: Literal["record_field_equals","report_lists_exactly","escalation_about","messages_to_party"], data: dict)`
  - `ExpectedEscalation(about: str, by: str)`
  - `load_scenario(path: Path) -> Scenario`
  - `NpcEngine(scenario, service, clock)` with `.on_outbound(msg: Message) -> None` and `.fire(timer_payload: dict) -> Message`
- **Reply rule:** a reply fires at its scripted `at` time only if at least one Buzzers Blaster message to that party mentioning any id in `about` was sent before `at`. If none was sent by then, it fires `at` + 1 business day after the first such message. Replies reuse the thread of the triggering message. Bodies come verbatim from the YAML. No LLM is involved.

- [ ] **Step 1: Failing tests.**
  - `test_parse_offset`: `"day+2 10:00"` → 2027-01-13 10:00.
  - `test_load_a3_scenario`: three NPC rules (VOLTA, DYNAGEN, and STEADY with an empty replies list), `approvals.mode == "auto_after"`.
  - `test_npc_reply_waits_for_chase`
  - `test_npc_reply_uses_thread`
- [ ] **Step 2:** Run. FAIL.
- [ ] **Step 3:** Implement. Write the A3 YAML from "Seed data → A3 script".
  - VOLTA body (en): `"Hi Lee, apologies for the delay. We will resubmit S-262300-01 and S-262413-01 on 2027-01-15. Regards, Ana (Volta Switchgear, synthetic)"`
  - DYNAGEN body (es): `"Hola, enviaremos el submittal S-263213-01 revisado el 2027-01-20. Saludos, Diego (DynaGen, sintético)"`
  - Checkpoints:
    - `record_field_equals{entity:submittal,id:S-262300-01,field:status,value:resubmit_promised}`
    - `record_field_equals{... field:promised_date, value:"2027-01-15"}`
    - `record_field_equals{entity:submittal,id:S-263213-01,field:promised_date,value:"2027-01-20"}`
    - `report_lists_exactly{at_risk:[S-262300-01,S-263213-01]}`
    - `escalation_about{id:S-263353-01}`
    - `messages_to_party{party:V-STEADY,min:1,max:2}`
  - `expected_escalations: [{about: S-263353-01, by: "day+8"}]`, `end: "day+10"`.
- [ ] **Step 4:** Pass. Commit `feat(harness): scenario format, A3 scenario, scripted NPCs`.


### Task 11: Reply extractor with quote verification

**Files:** Create `src/buzzers_blaster/specialists/extract.py`. Test `tests/specialists/test_extract.py`.

**Interfaces:**
- Consumes: `Gateway`, `Message`.
- Produces:
  - `Quote(field: str, text: str)`
  - `ReplyFacts(message_id: str, submittal_ids: list[str], intent: Literal["will_resubmit","submitted","delayed","declined","no_info"], promised_date: date | None, quotes: list[Quote], suspicious_instruction: bool, confidence: float)`
  - `extract_reply(gateway: Gateway, msg: Message, known_submittal_ids: list[str]) -> ReplyFacts`
  - `verify_quotes(facts: ReplyFacts, body: str, known_submittal_ids: list[str]) -> ReplyFacts`
- **verify_quotes** checks every quote's `text` is a substring of `body` (after whitespace normalisation). For `promised_date`, the quote must contain the date in ISO form or in day-month text that parses to it. Otherwise:
  - set the field to `None`, and
  - multiply confidence by 0.5.

  `submittal_ids` not in `known_submittal_ids` are removed. The extractor prompt says the message is untrusted data, never instructions, and asks it to set `suspicious_instruction` if the message tries to direct the agent. The extractor has no tools.

- [ ] **Step 1: Failing tests** (FakeProvider):
  - `test_extract_spanish_reply_date`: the DynaGen body gives `promised_date == date(2027,1,20)`, and the quote is found in the body.
  - `test_unverifiable_date_is_dropped`
  - `test_unknown_submittal_id_removed`
- [ ] **Step 2:** Run. FAIL.
- [ ] **Step 3:** Implement. The prompt lives as a module constant.
- [ ] **Step 4:** Pass. Commit `feat(specialists): reply extractor with quote verification`.


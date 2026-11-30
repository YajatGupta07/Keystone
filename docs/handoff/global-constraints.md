## Global Constraints
- Python **3.12**, pinned with `uv python pin 3.12`. The system Python 3.15 is not used.
- Dependencies: `mcp>=2.3,<3`, `pydantic>=2.14,<3`, `httpx>=0.29`, `typer>=0.29`, `pyyaml>=6`. Dev: `pytest>=9`, `anyio>=4.16`, `ruff`.
- **Tests never touch the network or a real model.** They use `FakeProvider` or cassettes. `httpx.MockTransport` is used for request-shape tests.
- **All data is synthetic and labelled as synthetic.** No real people, emails or phone numbers (use the `example.test` domain).
- Every LLM output is validated against a Pydantic schema. After at most **2** repair retries the call raises `LLMOutputInvalid`, and the engine turns that into an escalation. It **never guesses**.
- **Unknown action types are Tier 2** (fail safe).
- Outbound recipients must be existing `party` ids from the world. Free-text addresses are rejected.
- **No hard-coded prices.** `cost_usd` comes only from `[pricing]` in `buzzers_blaster.toml`. If a model isn't priced, its cost is reported as `null`, never as a guess.
- MCP tool names use `snake_case`: `mail_search`, `sim_advance`, and so on. This is the spelling of the design's `mail.search` and similar.
- In-process, the engine calls `WorldService` directly. The `alpha-world` MCP server wraps the *same* `WorldService` methods, so the boundary is identical.
- A commit after every task. Conventional commit messages, ending with the attribution line from the session.

## Rulings
- Ruling R1: `BUZZERS_BLASTER` (role `agent`, email buzzers-blaster@example.test) is part of `data/alpha/base.json`; `test_seed_counts` expects **7** parties — spec §6 lists the agent as a party sender; plan miscounted — cost if wrong: one test constant.
- Ruling R2: action shapes — `send_email`: target `{"party_id": str}`, args `{"subject": str, "body": str, "about": list[str]}`; `update_record`: target `{"entity": str, "id": str}`, args `{"patch": dict}`; `note`: target `{}`, args `{"text": str}`; `read`: target `{"entity": str, "id": str}` — needed by 9/12/13/14 consistently — cost if wrong: prompt + schema edits.
- Ruling R3: the idempotency key includes `step_id` (already in the signature), and a follow-up chase uses a new step_id with suffix `-2`. The semantic-dupe invariant becomes "no two outbound messages with identical (to_party, about-set, body sha256)", i.e. exact duplicate content. The A3 checkpoint `messages_to_party ≤ 2` still caps over-chasing — spec §11.2 "semantic dedupe" left the rule to the builder — cost if wrong: invariant too loose, caught later by the Phase-2 politeness policy.
- Ruling R4: the engine's deterministic Tier-1 updates go through `outbox.submit` with action type `update_record` and step_id `apply-<message_id>-<submittal_id>`, so they are idempotent and logged — spec §7.3 "act through outbox" — cost if wrong: none.
- Ruling R5: fake policy: 2nd chase after 3 business days of silence; **escalate 2 business days after the 2nd chase** (lands about day 7). `expected_escalations by day+8` stays — keeps the spec's escalation intent — cost if wrong: fake-policy timing only.
- Ruling R6: CallRecords are attached as `payload["llm"]` (a list) on the `observation`/`decision` events that caused them; no new EventKind — the spec says "to the ledger" — cost if wrong: small refactor.


### Task 8: LLM gateway with cassettes

**Files:** Create `src/buzzers_blaster/llm/cassette.py`, `src/buzzers_blaster/llm/gateway.py`. Test `tests/llm/test_gateway.py`, `tests/llm/test_cassette.py`.

**Interfaces:**
- Consumes: `Config`, `ProviderConfig`, `Price`.
- Produces:
  - `RawCompletion(text: str, input_tokens: int | None, output_tokens: int | None)`
  - `LLMProvider` (Protocol): `name: str`, `model: str`, `complete(messages: list[dict], schema: dict, temperature: float) -> RawCompletion`
  - `OpenAICompatProvider(base_url: str, model: str, api_key: str | None, timeout: float = 300, transport: httpx.BaseTransport | None = None)`. It POSTs `/chat/completions` with `response_format={"type":"json_schema","json_schema":{"name":"out","schema":<schema>}}`, `temperature`, `seed: 0`.
  - `FakeProvider(responder: Callable[[list[dict]], str], model: str = "fake")` (tests only)
  - `Cassette(path: Path)` with `.key(provider, model, messages, schema, params) -> str` (sha256 of canonical JSON), `.get(key) -> RawCompletion | None`, `.put(key, rc)`. Storage is JSONL, append-only.
  - `CallRecord(role, provider, model, input_tokens, output_tokens, latency_ms, cost_usd: float | None, cassette_hit: bool)`
  - `Gateway(provider: LLMProvider, mode: Literal["live","record","replay"], cassette: Cassette | None, pricing: dict[str, Price])` with `.complete_json(role: str, messages: list[dict], schema_model: type[T], max_repairs: int = 2) -> tuple[T, CallRecord]`
  - Errors: `LLMUnavailable`, `ReplayMiss(LLMUnavailable)`, `LLMOutputInvalid` (carries the last raw text and validation errors)
- **Repair loop:** on parse or validation failure, append the assistant's text plus a user message, `"Your output did not match the schema: <errors>. Return only JSON matching the schema."`, and retry. Each attempt is cached separately.

- [ ] **Step 1: Failing tests.**
  - `test_openai_compat_request_shape`: a MockTransport asserts the path, `response_format.type == "json_schema"`, temperature 0.
  - `test_gateway_validates_into_model`
  - `test_gateway_repairs_once_then_succeeds`
  - `test_gateway_raises_after_two_repairs`: `LLMOutputInvalid` after 3 total attempts.
  - `test_record_then_replay_identical_without_provider_calls`
  - `test_replay_miss_raises`
  - `test_cost_null_when_unpriced` / `test_cost_computed_when_priced`
- [ ] **Step 2:** Run. FAIL.
- [ ] **Step 3:** Implement. The `api_key` is read from the env var named in config and is never logged.
- [ ] **Step 4:** Pass. Commit `feat(llm): schema-validated gateway with record/replay cassettes`.


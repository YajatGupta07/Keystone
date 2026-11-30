### Task 15: Host and MCP servers

**Files:** Create `src/buzzers_blaster/host.py`, `src/buzzers_blaster/mcp/world_server.py`, `src/buzzers_blaster/mcp/buzzers_blaster_server.py`. Test `tests/mcp/test_servers.py`.

**Interfaces:**
- Consumes: runner internals (refactor the shared stepping into `Host` so `run_scenario` and MCP use one loop), Engine, WorldService.
- Produces:
  - `Host(config: Config, workdir: Path, mode: Literal["live","record","replay"])` with:
    - `.load_scenario(scenario_id: str) -> dict`
    - `.start_job(goal: str) -> str`
    - `.advance(hours: float | None = None, until_quiet: bool = False) -> dict`
    - `.status() -> dict`
    - `.approvals(job_id: str | None) -> list[dict]`
    - `.approve(approval_id) -> dict`
    - `.reject(approval_id, note) -> dict`
    - `.trail(job_id, from_seq: int | None, to_seq: int | None) -> list[dict]`
    - `.kill_and_restart() -> dict`
  - `build_world_server(service: WorldService) -> MCPServer` with tools `mail_search, mail_read, mail_send, records_get, records_query, records_update, schedule_get, contacts_get, effects_lookup, clock_now`
  - `build_buzzers_blaster_server(host: Host) -> MCPServer` with tools `start_job, job_status, list_approvals, approve, reject, get_trail, get_report, sim_list_scenarios, sim_load_scenario, sim_advance, sim_status, sim_kill_and_restart`
  - Tools return pydantic models, so the output schema is structured.

- [ ] **Step 1: Failing tests** (`@pytest.mark.anyio`, `async with Client(server) as c`):
  - `test_buzzers_blaster_server_lists_tools`
  - `test_mcp_flow_load_start_advance_approve`: load A3, start the job, advance until quiet, approve all, advance until quiet, then `job_status` is `done` and `get_report` `at_risk == ["S-262300-01","S-263213-01"]` (FakeProvider via config kind `fake`).
  - `test_kill_and_restart_preserves_state`
- [ ] **Step 2:** Run. FAIL.
- [ ] **Step 3:** Implement. The config kind `fake` maps to `buzzers_blaster.testing.fake_policy.a3_fake_responder` from Task 14. Document it as test-only, never shipped as a model choice.
- [ ] **Step 4:** Pass. Commit `feat(mcp): world and buzzers-blaster MCP servers over a shared host`.


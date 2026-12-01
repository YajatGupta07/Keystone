# Conductor over MCP + vendor/freight cross-check (R77), spec, 2026-12-02 — APPROVED 2026-12-02 (user: "Both, 1.1 first")

Designed by Opus. Closes the two honest 1.2 gaps. Already true (keep): the FAT cascade picks
specialists by declared `consumes`/`produces` (`orchestrator.cascade`), every call is a
`specialist_call` with `parent_seq`, procurement disagreements escalate with both sides cited.
Gaps: (1) specialists are in-process functions, not agents behind a protocol boundary; (2) the
brief's own 1.2 disagreement ("vendor says ships the 10th, the freight forwarder says the 20th")
is not checked. Hard rules unchanged (CLAUDE.md). A3 prompts byte-identical; existing cassettes
replay 1.00; all scenarios 1.00 with the fake.

## Part S: specialists as an MCP server (R77a)
S1 `keystone serve-specialists` (stdio): an MCP server exposing the deterministic, read-only
specialists as tools with input/output schemas: `find_vendors`, `compare_bids`, `spec_check`,
`reconcile`, `cpm_risk` (schedule risk), `cross_check_dates` (Part F). Each tool takes plain JSON
(records passed in, not a db handle) and returns JSON + evidence. Tool annotations
`readOnlyHint: true`. No world writes, no emails: specialists advise, the engine acts.
S2 **Conductor client.** A `Specialists` interface with two implementations: `InProcess` (default,
today's direct calls) and `McpSpecialists` (an MCP client session). The procurement conductor
(`_conduct`/`_run_procure`) calls specialists only through this interface. Selection: at job
start the conductor lists the tools (`tools/list`) and, for each playbook step, picks the tool
whose declared name/output matches the step; a missing or schema-mismatched tool → escalate
`specialist_unavailable:<step>` (no silent fallback). Log on each `specialist_call`:
`transport: inproc|mcp`, tool name, input sha256, output sha256 (so replay and explain show it).
S3 **Verification stays in the engine.** The engine re-checks every specialist output it relies
on (e.g. compare_bids totals vs verified quote lines; reconcile choice is in the bid table) and
rejects a mismatching output as `disagreement:specialist_output` — the conductor never trusts a
specialist blindly. Test it with a deliberately wrong fake specialist.
S4 **Config/CLI.** `keystone run|ui ... --specialists mcp` starts `serve-specialists` as a child
over stdio (or connect in-memory in tests via the mcp library's in-memory session helper if it
has one; check the installed `mcp` package, don't guess). Default stays in-process so nothing
else changes. Tests: same results in-process vs MCP for C2-procure-switchgear,
C2-procure-disagreement, C2-procure-rfq (events equal apart from `transport`).

## Part F: vendor ship date vs freight date (R77b)
F1 After the PO is acknowledged (vendor ship date verified), if a party with role `carrier`
serves the package's project, the conductor opens a `delivery_confirm` item for the carrier (ref
the PO) and the chase runner asks the carrier for the pickup/delivery date (Tier-2 email, same
cadence rules). Reuse the existing `delivery_confirm` item kind and the carrier's reply path
(H1 uses it).
F2 `cross_check_dates` specialist (deterministic): inputs vendor ship date (quote-verified),
carrier pickup date (quote-verified), spec need-by / on-site date if present. Disagreement when:
carrier pickup is before the vendor ship date, or after it by more than 2 business days, or the
resulting delivery misses the need date. → escalate `disagreement:ship_vs_freight`, both replies
cited, options "ask the vendor", "ask the carrier", "accept the later date". No auto-pick; the
report states both dates and that they disagree.
F3 Seed + scenarios: overlay adds a synthetic carrier for the switchgear package
(`@example.test`). `C2-procure-freight-ok` (dates agree: report lists both, no escalation) and
`C2-procure-freight-conflict` (vendor "ships 2027-04-19", carrier "pickup 2027-04-29" →
disagreement). Both green under `--crash-at after_execute:send_email#2`. Existing
C2-procure-switchgear unchanged (no carrier in its seed → no F1).

## Order / done
TDD, Sonnet. S then F, one commit each, ledger R77a/R77b, README + walkthrough
`conductor-and-playbooks.md` updated, plain-English phrases for the new cards
(`plain.py`). Full suite `-W error`, all scenarios 1.00 (fake), 4 groq cassettes replay 1.00.

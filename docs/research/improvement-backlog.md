# Keystone: improvement backlog (living document)

Claude updates this after each research pass. Every entry lists:
- what we learned (from outside research or from our own reviews)
- the improvement it suggests
- which build phase it belongs to
- its priority:
  - **P1:** do it in this phase or the next
  - **P2:** before submission
  - **P3:** Round 2 or later

---

## Research pass 1 (2026-11-27, after Tasks 1–13)

### Outside the project
| Finding | Source | What it means for Keystone | Phase | Priority |
|---|---|---|---|---|
| No new Kaya announcements this month, and no Devpost updates yet. | Devpost updates page; web search | Nothing changes. Yajat should still join the Discord and ask the mentors our 4 open questions (design §17). | — | P1 (Yajat) |
| **MCP 2026-07-28 spec is stateless.** Sessions and the initialize handshake are gone. Elicitation moved to multi-round-trip requests, and Tasks became an extension. The SDK's `Client` negotiates 2026-07-28 by default. | [MCP changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog), [WorkOS on the stateless spec](https://workos.com/blog/mcp-stateless-spec-2026-07-28) | Our choice to use plain tools plus `job_id` polling, with no elicitation-based approvals, is the right one and needs no change. Task 15 must keep Host state server-side and not rely on MCP sessions. Add a test that connects with the default (2026-07-28) client. | 1 (Task 15) | P1 |
| **gpt-oss-20b has documented structured-output problems in Ollama** (Harmony reasoning traces, invalid JSON). Qwen3 is reported as reliable with `format`. gpt-oss is about 2× faster. | [Glukhov on gpt-oss structured output](https://www.glukhov.org/llm-performance/ollama/ollama-gpt-oss-structured-output-issues/), [Artificial Analysis comparison](https://artificialanalysis.ai/models/comparisons/gpt-oss-20b-vs-qwen3-14b-instruct-reasoning) | Expect `qwen3:14b` to win the Task 16 benchmark. Keep gpt-oss as a measured comparison row. Our parse-and-repair loop and `<think>` stripping already cover its failure modes. | 1 (Task 16) | P1 |
| **Multilingual long-horizon workflows degrade sharply**, even for strong agents. | [PolyWorkBench, arXiv 2607.06008](https://arxiv.org/abs/2607.06008) | Kaya's vendors speak Spanish, Japanese and Hindi. Add replies in ja and hi to the scenarios and the benchmark, and report accuracy per language in the scorecard. A measured multilingual result is a differentiator. | 4 | P2 |
| **Enterprise agent evaluation checks "policy compliance and unintended side effects" with scripts.** | [EnterpriseOps-Gym, arXiv 2603.13594](https://arxiv.org/abs/2603.13594) | Add an invariant that checks for no side effects outside scope: the world diff after a job may touch only entities the job's evidence or targets name. It strengthens the trust story and costs little. | 4 | P2 |
| **Reliability decays with task duration.** pass@1 overstates reliability. | ["Beyond pass@1", arXiv 2603.29231](https://arxiv.org/abs/2603.29231) | The scorecard should plot success against simulated days, and report pass^k. Already planned for Phase 4; keep it. | 4 | P2 |
| **Hackathon judges increasingly reward "trajectory over snapshot"**: behaviour shown over time, a working demo, and something explainable in one minute. | [TechTimes on spring 2026 hackathon judging](https://www.techtimes.com/articles/319046/20260625/spring-2026-hackathon-tested-ai-projects-through-product-review.htm), [dev.to on hackathon winners](https://dev.to/jsb-securedme/what-ai-hackathon-winners-actually-have-in-common-1kla) | Confirms the demo should lead with the timeline scrubber and the cascade, plus a one-line pitch: "Keystone owns a construction job for weeks and never does anything twice." | 5, 8 | P2 |

### Inside the project (from the per-task reviews)
| Finding | Improvement | Phase | Priority |
|---|---|---|---|
| Small models may over-chase, because the card shows only per-party totals and not per-item chase counts. | (a) Add per-(party, item) chase counts to COMMS. (b) Better: enforce cadence **in code** with the Phase 2 policy DSL (`rate_limit`), not just the prompt. | 1 (Task 16) / 2 | P1 |
| `engine.py` is about 700 lines, and engine bookkeeping rides on `policy_eval`. | Split the vendor-reply apply logic into `runtime/apply.py` and add a dedicated `engine_note` EventKind. That makes it easier for Yajat to explain. | 2 (start) | P1 |
| One promised date is not tied to a specific submittal. Day-month dates ignore the year. | Give the extractor schema a per-submittal date list (`commitments: [{submittal_id, date, quote}]`) and check the year when one is present. | 2 | P2 |
| `ruff format` drift across 14 files. | Run a one-time `ruff format` and add a format check to the test script. | final | P2 |
| World store and ledger fork edge cases (non-atomic fork+rebuild, empty fork, rewound flag). | Fix them before building H3 time-travel and forks. | 4 | P1 (Phase 4) |
| NPC scheduling state is in memory only. | Rebuild it from world events so that a real process restart (not only a simulated one) keeps vendor timers. | 4/5 | P2 |
| A failed apply is retried without limit, and so is extraction of a message that keeps failing. | Cap retries (for example 3) and then escalate. | 2 | P2 |

### Ideas worth considering (not yet scheduled)
- **"What Keystone refused" panel:** in the demo, list everything it escalated or refused (fraud email, engine-owned field, conflicting record) with the reason. Judges score trust at 20%, and this makes it visible.
- **Explain-this-decision MCP tool** (`explain(decision_id)`, already in design §12.1): pull it into Phase 2 so Amber or judges can ask "why did you do that?" over MCP.
- **Seeded "messy" vendor replies:** typos, a forwarded thread, an out-of-office auto-reply, a reply-all from the wrong person. These cheaply raise realism and test the extractor plus the sender check.

## Tooling for the build and for Claude (research pass 1, 2026-11-27)
| Tool | What it adds | When | Status |
|---|---|---|---|
| **mcp-server-dev** (Anthropic official plugin) | Guidance for designing MCP tools, transports (stdio and HTTP) and packaging (`.mcpb`) | Task 15 (MCP servers) and submission packaging | Suggested to Yajat |
| **Agent Evaluation** (community plugin) | Acceptance reports over agent traces, escalations and action receipts | Phase 4 judge scorecard and README evidence | Suggested. It's community-made, so review it before relying on it |
| **GitHub MCP** (already configured) | Repo, PR and issue work from Claude | Pushing the Devpost repo | **Broken: "Authorization header is badly formatted".** Yajat must fix `GITHUB_PERSONAL_ACCESS_TOKEN`, and needs repo scope for private repos |
| Context7 (already connected, twice) | Current library docs, such as MCP SDK 2.x and Ollama | Every task | Working. Used this session to confirm the MCP 2.3 `MCPServer`/`Client` API |
| invideo / Canva (already connected) | Demo video and deck | Phase 8 | Available |
| Built-in browser + Claude in Chrome | UI checks for the mission-control dashboard | Phase 5 | Available, so a Playwright MCP isn't needed |
| Serena MCP (symbol-level code navigation) | Cheaper navigation once the codebase is large | Later, if `src/` grows past ~10k lines | Not needed yet |

## Research pass 2 (2026-11-28): see `research-pass-2.md`
Top items merged into the plan:
- **P1 (Yajat):** confirm the build-window rule by emailing hackathon@usekaya.ai. The official Rules page (read 2026-11-26) says Round 1 started Nov 9, but the Devpost header shows Nov 30–Dec 6, and another team has asked the same question. The team rule (2–4, no solo) is confirmed; the team includes harry.
- **P1 (Phase 2):** harden the decision schema for small models. No empty-argument actions (wait/done/no_op carry a reason); prefer reject-and-retry over silent repair; report harness reliability as evidence (valid-JSON rate, repairs, escalations).
- **P2 (demo):** a failure-first demo, a "known limits / what breaks first" panel, and a backup recording. Publish honesty metrics: false approvals = 0, fabricated citations = 0, escalation share, held-out lock. A competitor Track 03 repo already does this.
- **P2 (Phase 3):** practitioner scenarios: receiving/damage claim (escalate, never decide), release-readiness gate with hold cost ("early is not ahead"), stale-status aging, approval-to-required-on-job gap, and a resubmittal-cycle term in CPM and Monte Carlo.
- **P2:** Groq free-tier budget awareness: tokens/day tracking in the scorecard; tools always dispatched in code.
- **P2 (FAT cascade):** a second re-test date books a second witness meeting, and the obsolete first invite is not cancelled. Needs a `cancel_meeting` action (Tier 2 for external attendees) that the cascade submits when the date moves again.

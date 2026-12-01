# Story viewer (`keystone story`), spec, 2026-12-01 — APPROVED 2026-12-01

Designed by Opus. Purpose: a visual demo for the pitch and video. It turns a finished run's real
ledger and world into one self-contained HTML page that plays as a story. Nothing is mocked: every
card is built from a ledger event or a world record, and shows its `seq` / id.

## Command
`keystone story <scenario> [--run-dir PATH] [--out PATH] [--open]`
- Reads `<run-dir or runs/<scenario.id>>/ledger.db` and `world.db` read-only (`sqlite3` with
  `mode=ro` URI). It does not run anything. Missing files → clear error: "run it first:
  keystone run <scenario> --mode replay --profile groq".
- Writes `<run dir>/story.html` by default (`runs/` is git-ignored; check). `--open` opens it with
  `webbrowser`.
- New module `src/keystone_agent/story.py` (pure: data in → HTML string out, plus a small loader).
  CLI wrapper in `cli.py`. No new dependencies: stdlib `html.escape`, `json`, `sqlite3`.

## Data
- Ledger: table `ledger_events(branch_id, seq, job_id, sim_time, wall_time, kind, payload JSON,
  parent_seq)`, branch `main`. Kinds in `runtime/ledger.py::EventKind`.
- World: `world_events(branch_id, seq, sim_time, kind, payload, cause)`; kind `message_delivered`
  holds `{"message": {id, from_party, to_party, subject, body, about, sent_at, ...}}`.
  `entities(entity, id, data)` holds parties (`name`, `org`), submittals, items, docs, etc.
- Join an outbound effect to its email: `effect_executed.result.message_id` → message.

## Page
One HTML file, inline CSS + small inline JS, no network (works offline, projector-safe). Dark,
clean, large type (readable on a projector). Header: scenario id, the job goal (from
`job_created`), simulated span (first → last sim_time), and a stats strip: emails sent, replies
read, escalations, approvals, restarts, LLM calls (count `llm` entries in payloads).

Body: a vertical timeline grouped by simulated day ("Mon 11 Jan 2027"). Cards, in seq order,
collapsing noise:
- **Goal / plan**: `job_created`, `plan_proposed` (list plan step descriptions).
- **Specialist**: `specialist_call` → name + one-line summary (e.g. cpm_risk: "no vendor date:
  5 submittals"; compare_bids: a small bid table party / total / rank / flags; spec_check:
  pass/fail ticks per requirement with the quote; reconcile: chosen or findings; find_vendors:
  vendor list with org names). Show `parent_seq` as "← step #n" when set.
- **Outgoing email** (intent+approval_requested+approval_granted+effect_executed+effect_confirmed
  for one key collapse into ONE card): to (name, org), subject, body, a tier badge, status line
  "approval requested → approved by <by> → sent M-000x → confirmed". If `result.duplicate` is
  true, show a green "duplicate suppressed (exactly-once)" badge. Denied/failed shown in red.
- **Record update** (intent with `args.patch`, collapsed with its effects): "S-… updated:
  promised_date → 2027-01-15", with the evidence quote.
- **Incoming reply** (`observation`): the message from the world (from, body) with the verified
  quote highlighted inside the body (`<mark>`), extracted fields, confidence.
- **Decision**: only when it has waits ("waiting until <date>") or is done; skip empty ones.
- **Escalation**: amber card: about, question, options, evidence. Disagreement escalations
  (procure) in red with both outputs.
- **Policy**: fold `policy_eval` verdicts as a small line on the email card ("rate limit ok: 0/2").
- **Restart / reconcile**: a full-width red band "process crashed → restarted → reconciled N
  outbox entries"; following sends that were suppressed show the duplicate badge.
- **Report**: final card with each line + its evidence citation chips; `claims_dropped` listed.
- `engine_note` and `wake` are hidden (wake reason shown as a small divider: "woke: inbound").
- Unknown kinds: a generic small card (kind + compact JSON), never crash.

Presenter mode: buttons Prev / Next / Play and arrow keys reveal cards one at a time (all
visible when JS is off or "Show all" pressed). `Play` reveals one card per ~1.5 s.

Every card shows a faint `#seq` in the corner (traceability). All text from data goes through
`html.escape`.

## Tests (no network)
`tests/test_story.py`: run the fake A3 scenario (existing fixture/helpers used by other CLI or
runner tests) into `tmp_path`, render, assert: page contains the goal, at least one email card
with an `M-` id, an escalation card, the report, no `<script src=`/external URL, and escaping
(a payload containing `<script>` renders as text). One test for the crash run
(`--crash-at after_execute:send_email#2` equivalent via the runner) asserting the restart band.
CLI test: missing run dir → exit code != 0 with the hint.

## Demo set
After code: generate pages for A3 (replay, crash at after_execute:send_email#2),
C2-procure-switchgear, C2-procure-disagreement (all `--mode replay --profile groq`).
Add a README line under the demo section and `docs/walkthroughs/` note (short).

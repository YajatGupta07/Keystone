# General agent (R78): short design

Approved by Yajat on 2026-12-02 ("start with the current fixes you've told me").

## Why
The Track 01 brief asks for "one general agent that can take any job", and says "the same agent
should take on jobs it was never built for". Keystone only had a free LLM planner for submittal
jobs. Every other goal went to a hard-coded pipeline or a fixed compile menu, and anything outside
that menu was refused as `unsupported_job`. Judges will type their own jobs, so most of them
would have been refused.

## Approaches considered
1. **Replace every path with one general loop.** This is the most general option. But it throws
   away pipelines that are exact and already recorded (A3, G-po-ack, C2), and it breaks their
   cassettes and prompt-hash tests.
2. **Add a general agent as the fallback (chosen).** Seen jobs keep their exact playbooks and
   pipelines. A goal the compiler cannot fit goes to a general tool-using loop instead of being
   refused. All the existing guarantees still hold: the gate, the outbox, the ledger and the
   claim check.
3. **Grow the compile menu.** This does not fix the problem: each new job type still needs new
   code.

## Design
- `runtime/general.py`. Each wake the model reads a card with the goal, plan, open intents,
  comms, verified new facts, a world summary, policies, parties and a tool catalogue.
- In each round the model either calls **read tools** or makes its **final decision**:
  - Read tools are Tier 0 and run at once. The model may run up to 4 read rounds per wake.
  - The read tools are `search`, `list_records`, `get_record`, `read_mail`, `schedule`,
    `submittal_risk`, `find_vendors`, `compare_bids` and `spec_check`.
  - The final decision holds actions (`send_email` Tier 2, `note` Tier 1, submittal `notes`
    Tier 1), waits, escalations, `done` with a report, or `give_up`.
- **Logging.** Every read round is logged as `specialist_call general_tools`, holding the calls,
  results and hashes. The final decision is a normal `decision` event, so fold, waits, crash
  replay and `explain` work unchanged.
- **Safety, all in code:**
  - Every action goes through `_submit_proposed`, the gate and the outbox.
  - A second email to the same party with the same subject is blocked as `duplicate_send`, even
    under a new step id.
  - Mail bodies from outside parties are shown wrapped as untrusted, with injection signals
    flagged. Withheld (fraud) mail is never shown.
  - Report lines are claim-checked against every record id.
- **Giving up.** `give_up` escalates `cannot_do`, which counts as a refusal (blocked on a human)
  and names what is missing. This replaces the blind `unsupported_job` refusal.
- **Gate change.** `no_items` now accepts any known record id (PO, item, equipment, package) in
  `about`, not only submittal ids.
- **Also fixed:**
  - FAT routing now needs a watch verb (watch, track, monitor, follow), so "confirm FAT dates
    and line up witnesses" is no longer sent to the failure watcher.
  - `keystone job "<goal>"` runs any goal against the Alpha seed or your own seed file.
  - Model latency no longer counts rate-limit sleeps, and replayed runs say their latency was
    recorded.
  - The README and other docs were refreshed.

## Not in scope
- Benchmarks with a real model: these need a key that Yajat sets.
- Booking, SMS and calls: there are no such world entities yet.

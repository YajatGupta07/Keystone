# Walkthrough: `keystone story`

A visual demo of a finished run. It reads `ledger.db` and `world.db` read-only and writes one
self-contained HTML page (`<run dir>/story.html`). It runs nothing and calls no model.

```
uv run keystone run A3 --mode replay --profile groq
uv run keystone story A3 --open          # --run-dir PATH, --out PATH
```

Code: `src/keystone_agent/story.py` (`load_run` reads, `render_story` returns the HTML).
Tests: `tests/test_story.py`.

- Every card is one ledger event, or several folded together, and shows its `#seq`.
  An outgoing email is one card: `intent` + `policy_eval` + `approval_requested/granted` +
  `effect_executed` + `effect_confirmed`, joined by the intent `key` (the approval is linked
  by `approval_id`). The sent `message_id` is joined to the world message for to / subject / body.
- A reply card shows the world message with the verified quotes highlighted.
- `restart` + `reconcile` become a red band. A repeated send shows "duplicate suppressed".
- `engine_note` is hidden; unknown event kinds render as a small generic card.
- All data goes through `html.escape`; the page has no external requests.
- Presenter: Next / Prev / Play (1.5 s per card) or arrow keys / space; "Show all" or no JS shows everything.

Limit: the A3 crash run cannot be replayed from the committed cassette (the planner prompt after
the restart differs), so a crash page needs a live/record run, or the test-only fake model.

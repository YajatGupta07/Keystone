# Walkthrough: `keystone ui`

The live demo. The presenter picks a job; the agent runs for real, step by step, in plain
English, and every external action waits for a human click.

```
uv run keystone ui                 # --port 8765 --mode replay|live|record --profile groq --no-open
```

Code: `src/keystone_agent/ui.py` (server, JSON API, one inline page). Tests: `tests/test_ui.py`.
Thin over `Host` (all state) and `story.build_story` (the one plain-English card renderer, shared
with `keystone story`).

## What happens on a click
- **Start**: `Host.start_job(goal)`, the first wake.
- **Next step**: `Host.step()` = `step_until(clock.next_at())`, one instant of events.
- **Run until I'm needed**: `Host.advance(until_quiet=True)`, stops when an approval is waiting.
- **Approve / Reject**: a real human approval (`by="presenter"`). Next step is disabled until it is decided.
- **Simulate a crash**: `Host.kill_and_restart()`; a red band shows the restart. Nothing already sent is resent.
- **Start again**: back to the job list; the run folder `runs/ui/<job>` is replaced.

## Why replay works with human approvals
The recorded runs were auto-approved `delay_hours` (2) after the request, and the planner's
state card contains the simulated time. So Approve and Reject first move the clock to
`requested_at + delay_hours`, then decide. The page says so ("the clock moves to ... when you
decide"). Result: the four main jobs reach "finished" with zero cassette misses.

Rejecting is a path that was never recorded; it may stop with "This step was not recorded".
An edited goal does the same in replay mode. Live mode (`--mode live --profile groq`) has no such limit.

## Safety
127.0.0.1 only, request bodies capped at 64 KB and JSON only, Host header must be local, all
data goes through `html.escape`, no external URLs or scripts, errors are plain text (HTTP 400),
never a traceback. One worker thread touches the Host (SQLite is single-thread), so requests are serialised.

## Plain English
Cards say what happened ("Emailed Volta Switchgear Co.", "Compared the bids"); the small grey
text is the proof: evidence ids (DOC-Q-VOLTA) and the event number (#14).

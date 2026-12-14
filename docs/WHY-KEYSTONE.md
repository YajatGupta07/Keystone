# Why Keystone: what is new, how fast it plugs in, what it is worth

One page. Every number here comes from a run in this repo or a linked source.

## What is new

The parts are not new, and we say so. Durable execution, approval steps, and signed or hash-bound
receipts for agent actions all exist ([one IETF draft](https://datatracker.ietf.org/doc/html/draft-chueayen-attestation-receipts-05)
even lists the prior work). What we did not find in our search is one construction agent that does all of this together:

1. **Holds a job for weeks, not one chat.** It waits, follows up, notices silence, and carries on after being killed.
2. **Waits for a yes before it sends, and the record can be checked.** In the web app a person gives that yes. Over MCP
   the connected agent passes it on, and Keystone cannot tell whether a person really gave it, so that agent must ask one.
   The yes is tied to a hash of the exact email. `keystone receipt`
   then re-checks a finished job from its raw records without using the agent's word: each message is word
   for word what was approved, nothing went out twice, and each report line has a real source.
3. **Says "I don't know".** No vendor date, no schedule link or an unreadable quote gives "unknown" and a
   question to a person, not a guess.

Try to break it: run a job, change one word of a sent email in the database, and run `keystone receipt` again. It fails.
The seal (one hash of the whole history) shows later edits only if you keep a copy somewhere else. It is not a
signature: it does not prove who a person is.

## How fast it plugs in

```bash
uv run python examples/amber_client.py --fake
```

[`examples/amber_client.py`](../examples/amber_client.py) is a complete client in one short file. It sends an ordinary
submittal log (CSV) and one sentence, shows a person each email, and prints the report and the receipt.

| An agent like Amber needs to | It calls |
|---|---|
| Hand over a project | `load_project`: a plain submittal log, or full JSON tables |
| Start the job and get a handle | `start_job`, returned as an MCP Task |
| Follow it, and collect approvals | `tasks/get`, `tasks/update` |
| Get the result and the proof | the finished task, `get_receipt` |

Keystone matches the log's headings itself and returns which heading it used for what. It asks when it cannot tell.
MCP is an open standard, so Kaya needs no Keystone library. Real links to Kaya, Procore or Autodesk are not built.

## What it is worth

Long-lead equipment is where data center schedules slip: a director at one data center
developer put medium-voltage switchgear at
[40 to 60 weeks](https://www.energycentral.com/energy-biz/post/supply-chain-delays-force-utilities-to-rethink-power-distribution-8lauMt91FNix0km).
A vendor who goes quiet for a week is a small thing nobody owns. Keystone owns it.

On the recorded A3 job (8 simulated days, synthetic data) the receipt counts: 7 emails to 4 contacts, 2 replies read, 7 approvals, 2 questions for a person, and two submittals found 4 and 7 days late against the schedule.

We do not claim hours or money saved: nobody has measured that on a real project. The fair next step is a trial
on one real log, comparing follow-ups missed with and without Keystone.

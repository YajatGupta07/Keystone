"""Approve or deny a waiting Tier-2 action by reacting to a Slack message.

No public URL needed (real Block Kit buttons would need one): Keystone posts one message per
approval to the jobs channel, then reads the reactions with the bot token it already has.
Trust boundary, all enforced here: only the jobs channel, only messages our bot posted (their
ts is in our own state file, or found by a metadata key on a bot-authored message), only users
in ``slack_approvers``, never the bot itself. Nothing is ever executed from message text.

State is ``slack_approvals.json`` in the run dir, one entry per approval: the message ts, whether
it was decided, and whether we already asked about a conflict. A file (not a ledger note) because
it is bookkeeping about Slack, not a fact about the job, and the ledger stays what the engine wrote.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from keystone_agent.connectors.base import external_key
from keystone_agent.connectors.slack import SlackAdapter, _escape
from keystone_agent.logs import log

STATE = "slack_approvals.json"
APPROVE = ("white_check_mark", "heavy_check_mark")
DENY = ("x",)
_MAX_BODY = 2500


def _key(run_id: str, approval_id: str) -> str:
    return external_key(run_id, f"slack-approval:{approval_id}")


def _load(run_dir: Path) -> dict:
    try:
        s = json.loads((run_dir / STATE).read_text(encoding="utf-8"))
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(run_dir: Path, state: dict) -> None:
    tmp = run_dir / (STATE + ".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, run_dir / STATE)


def _text(rec) -> str:
    a = rec.action
    body = str(a.args.get("body") or a.args.get("text") or "")
    cut = len(body) > _MAX_BODY
    lines = [f"*Approval needed* `{rec.approval_id}`",
             f"Action: {_escape(a.type)} to {_escape(str(a.target.get('party_id') or a.target.get('id') or '-'))}"]
    if a.args.get("subject"):
        lines.append(f"Subject: {_escape(str(a.args['subject']))}")
    lines.append("Text:\n" + "\n".join("> " + _escape(x) for x in body[:_MAX_BODY].splitlines()))
    if cut:
        lines.append("_Text cut here: run `keystone approvals` to read all of it before you approve._")
    for e in a.evidence:
        lines.append(f"Evidence: {_escape(e.kind)}:{_escape(e.id)}" + (f' "{_escape(e.quote)}"' if e.quote else ""))
    lines.append("React :white_check_mark: to approve, :x: to deny.")
    return "\n".join(lines)


def _reply(slack: SlackAdapter, channel: str, ts: str, aid: str, text: str, tag: str, run_id: str) -> None:
    try:
        slack.post(channel, text, external_key(run_id, f"slack-approval-reply:{aid}:{tag}"), ts)
    except Exception as e:  # noqa: BLE001 - the ledger is the record; a lost reply is only cosmetic
        log.warning("slack approval %s: reply failed (%s)", aid, type(e).__name__)


def run_pass(sim, run_dir: Path, slack: SlackAdapter, approvers: tuple[str, ...]) -> int:
    """One pass: post what is new, read reactions, decide. Returns how many decisions were made."""
    channel = slack.jobs_channel
    if not channel or not approvers:
        return 0
    run_dir = Path(run_dir)
    state = _load(run_dir)
    if state.get("run_id") != sim.run_id:  # left by an earlier run in this dir: never reuse its messages
        state = {"run_id": sim.run_id}
    waiting = set(sim.awaiting_approvals())
    recs = {r.approval_id: r for r in sim.engine.state(sim.job_id).intents.values() if r.approval_id}
    for aid in sorted(waiting):  # post: once per approval, found again after a crash
        if aid not in state:
            key = _key(sim.run_id, aid)
            ts = slack.find(channel, key) or slack.post(channel, _text(recs[aid]), key)
            state[aid] = {"ts": ts}
            _save(run_dir, state)
    bot = None
    decided = 0
    for aid, st in state.items():
        if aid == "run_id" or st.get("done"):
            continue
        if aid not in waiting:  # decided elsewhere (CLI, UI): stop watching
            st["done"] = True
            _save(run_dir, state)
            continue
        bot = bot or slack.bot_user()
        seen = slack.reactions(channel, st["ts"])
        ok, no = [], []
        for names, bucket in ((APPROVE, ok), (DENY, no)):
            for name in names:
                for u in seen.get(name, []):
                    if u == bot:
                        continue
                    if u in approvers:
                        bucket.append(u)
                    else:
                        log.info("slack approval %s: ignored :%s: from %s (not an approver)", aid, name, u)
        if ok and no:
            if not st.get("conflict"):
                st["conflict"] = True
                _save(run_dir, state)
                _reply(slack, channel, st["ts"], aid, "Both :white_check_mark: and :x: are on this message. "
                       "Remove one so there is one decision.", "conflict", sim.run_id)
            continue
        st.pop("conflict", None)
        if not (ok or no):
            continue
        who = f"slack:{(ok or no)[0]}"
        try:
            if ok:
                out = sim.approve(aid, by=who)
                status = getattr(out, "status", None)
                msg = ("Not sent: the world changed after this was asked, so Keystone will re-plan. "
                       "Nothing was executed." if status == "stale"
                       else f"Approved by <@{ok[0]}>. Outcome: {_escape(str(status or 'restarted'))}.")
            else:
                sim.reject(aid, "denied from Slack", by=who)
                msg = f"Denied by <@{no[0]}>. Nothing was sent."
        except Exception as e:  # noqa: BLE001 - a refused decision stays pending; say why in the thread
            log.warning("slack approval %s: decision failed (%s)", aid, e)
            continue
        st["done"] = True
        _save(run_dir, state)
        decided += 1
        _reply(slack, channel, st["ts"], aid, msg, "decision", sim.run_id)
    return decided

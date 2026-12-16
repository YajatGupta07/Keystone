"""``keystone story``: turn a finished run's ledger + world into one self-contained HTML page.

Pure: ``load_run`` reads the two SQLite files read-only, ``render_story`` maps data to a string.
Every card comes from a ledger event or a world record and shows its ``#seq``. All data text goes
through ``html.escape``. The page has inline CSS/JS only (offline, projector-safe).
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from html import escape
from pathlib import Path

from keystone_agent.plain import (
    date_s,
    humanize,
    money,
    ordinal,
    prose,
    requirement_line,
    step_phrase,
)

# plain-English card titles for the deterministic helpers ("specialists"); unknown names pass through
SPECIALIST_TITLES = {
    "scope_check": "Checked the job is something I may do",
    "cpm_risk": "Checked which submittals threaten the schedule",
    "find_vendors": "Looked up vendors",
    "compare_bids": "Compared the bids",
    "spec_check": "Checked the quotes against the spec",
    "reconcile": "Cross-checked the numbers",
    "request_quotes": "Asked vendors for quotes",
    "place_order": "Drafted the purchase order",
    "watch_delivery": "Started watching the delivery",
    "cross_check_dates": "Compared the vendor's ship date with the carrier's pickup date",
}
WAKE_REASONS = {
    "start": "starting the job", "inbound": "a reply arrived", "timer": "a timer went off",
    "approval": "an approval was decided", "restart": "restarting after a crash",
    "world_change": "the project record changed", "scope_override": "a person lifted the refusal",
    "human_answer": "a person answered its question",
}
KIND_TITLES = {"plan_approved": "Plan approved", "memory_write": "Noted for next time"}
YOU = "presenter"  # the live UI's human approver; shown as "you"

HINT = "run it first: keystone run {scenario} --mode replay --profile {profile}"


class RunMissing(FileNotFoundError):
    pass


def _ro(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise RunMissing(f"{path} not found")
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def load_run(run_dir: Path) -> dict:
    """Read ledger.db and world.db (read-only) into plain dicts."""
    run_dir = Path(run_dir)
    led = _ro(run_dir / "ledger.db")
    try:
        wld = _ro(run_dir / "world.db")
    except RunMissing:
        led.close()
        raise
    try:
        events = [
            {"seq": s, "kind": k, "sim_time": t, "parent_seq": p, "payload": json.loads(pl)}
            for s, k, t, p, pl in led.execute(
                "select seq, kind, sim_time, parent_seq, payload from ledger_events "
                "where branch_id='main' order by seq"
            )
        ]
        messages = {}
        for (pl,) in wld.execute("select payload from world_events where kind='message_delivered'"):
            m = json.loads(pl).get("message", {})
            if "id" in m:
                messages[m["id"]] = m
        parties = {
            i: json.loads(d) for i, d in wld.execute("select id, data from entities where entity='party'")
        }
        meetings = {
            i: json.loads(d) for i, d in wld.execute("select id, data from entities where entity='meeting'")
        }
        policies = {
            i: json.loads(d).get("text", "")
            for i, d in wld.execute("select id, data from entities where entity='policy'")
        }
    except (sqlite3.Error, ValueError) as err:
        raise RunMissing(f"{run_dir} does not hold a readable ledger.db/world.db ({err})") from err
    finally:
        led.close()
        wld.close()
    try:
        shadow = bool(json.loads((run_dir / "run.json").read_text()).get("shadow"))
    except (OSError, ValueError):
        shadow = False
    return {"events": events, "messages": messages, "parties": parties, "policies": policies,
            "meetings": meetings, "shadow": shadow}


# ---------------------------------------------------------------- small html helpers

def e(x: object) -> str:
    return escape("" if x is None else str(x))


def _compact(x: object) -> str:
    return e(json.dumps(x, sort_keys=True, default=str)[:600])


def _who(parties: dict, pid: str | None) -> str:
    p = parties.get(pid or "")
    if not p:
        return e(pid or "?")
    return f"<b>{e(p.get('name'))}</b> <span class=dim>{e(p.get('org'))} · {e(pid)}</span>"


def _chips(evidence: list, parties: dict | None = None) -> str:
    out = []
    for ev in evidence or []:
        q = f" <q>{e(ev.get('quote'))}</q>" if ev.get("quote") else ""
        who = (parties or {}).get(ev.get("id") or "")
        name = f"{e(who.get('org') or who.get('name'))} <span class=dim>{e(ev.get('id'))}</span>" if who             else f"<b>{e(ev.get('id'))}</b>"
        out.append(f"<span class=chip>{name}{q}</span>")
    return f"<div class=chips>{''.join(out)}</div>" if out else ""


def _mark(body: str, quotes: list[str]) -> str:
    """Escape ``body`` and wrap the first occurrence of each quote in <mark>."""
    spans = sorted((i, i + len(q)) for q in set(quotes) if q and (i := body.find(q)) >= 0)
    merged: list[list[int]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    out, pos = [], 0
    for a, b in merged:
        out += [e(body[pos:a]), "<mark>", e(body[a:b]), "</mark>"]
        pos = b
    out.append(e(body[pos:]))
    return "".join(out)


def _card(cls: str, seq: int, title: str, inner: str, tag: str = "") -> str:
    tag = f"<span class=tag>{e(tag)}</span>" if tag else ""
    return (
        f'<section class="card {cls} step"><span class=seq>#{seq}</span>'
        f"<h3>{e(title)}{tag}</h3>{inner}</section>"
    )


# ---------------------------------------------------------------- specialists

def _money(x: object) -> str:
    return money(x)


def _specialist(p: dict, parties: dict, docs: dict) -> tuple[str, str, str]:
    """(title, detail html, extra card class) for one helper's result; ``docs``: quote id -> vendor id."""
    def org(pid: object) -> str:
        pp = parties.get(str(pid or "")) or {}
        return str(pp.get("org") or pp.get("name") or pid or "the vendor")

    name, out = p.get("name", "?"), p.get("output") or {}
    if name == "general_tools":  # R78: the general agent's read round
        items = "".join(
            f"<li>{e(c.get('tool'))} <span class=dim>{e(json.dumps(c.get('args') or {}))}</span></li>"
            for c in p.get("calls") or [])
        thought = f"<p>{e(p.get('thought'))}</p>" if p.get("thought") else ""
        return f"Looked things up (round {e(p.get('round'))})", thought + f"<ul>{items}</ul>", ""
    if name == "scope_check":
        v = p.get("verdict") or {}
        return ("Checked the job is something I may do: yes" if v.get("in_scope")
                else "Checked the job: it is OUT OF SCOPE"), "", "" if v.get("in_scope") else " bad"
    if name == "jobspec_validate":
        spec = p.get("jobspec") or {}
        title = {"ok": f"Worked out what kind of job this is: {humanize(spec.get('primitive'))}",
                 "unsupported": "No ready-made way to do this job: planning it step by step",
                 }.get(p.get("verdict"), "Could not work out what kind of job this is")
        why = spec.get("reason") or p.get("error")
        return title, f"<p class=dim>{e(why)}</p>" if why else "", "" if p.get("verdict") != "invalid" else " bad"
    if name == "cpm_risk":
        nv, ar = p.get("no_vendor_date") or [], p.get("at_risk") or []
        title = f"Checked the schedule: {len(nv)} submittals have no vendor date yet, {len(ar)} threaten it"
        rows = (f"<p class=dim>no vendor date: {e(', '.join(nv))}</p>" if nv else "") + (
            f"<p class=no>threatened: {e(', '.join(ar))}</p>" if ar else "")
        return title, rows, ""
    if name == "find_vendors":
        vs = out.get("vendors") or []
        return f"Found {len(vs)} vendors who can supply it", "<ul>" + "".join(
            f"<li>{_who(parties, v)}</li>" for v in vs) + "</ul>", ""
    if name == "request_quotes":
        vs = out.get("vendors") or []
        return f"Asked {len(vs)} vendors who had not quoted to send a quote", "<ul>" + "".join(
            f"<li>{_who(parties, v)}</li>" for v in vs) + "</ul><p class=dim>each request is an email you approve</p>", ""
    if name == "compare_bids":
        rows = ""
        for b in out.get("bids") or []:
            docs[str(b.get("doc_id"))] = str(b.get("party_id"))
            rows += (f"<tr><td>{e(b.get('rank'))}</td><td>{e(org(b.get('party_id')))} "
                     f"<span class=dim>{e(b.get('party_id'))}</span></td>"
                     f"<td class=num>{_money(b.get('computed_total'))}</td>"
                     f"<td><span class=dim>{e(b.get('doc_id'))}</span> "
                     f"{e(', '.join(map(str, b.get('flags') or [])))}</td></tr>")
        return ("Compared the bids, cheapest first",
                f"<table><tr><th>rank<th>vendor<th>total<th>quote / flags</tr>{rows}</table>", "")
    if name == "spec_check":
        checks = out.get("checks") or []
        groups = list(checks.items()) if isinstance(checks, dict) else [(out.get("doc_id") or p.get("key"), checks)]
        html, total, failed = "", 0, 0
        for doc, cs in groups:
            lines = ""
            for c in cs or []:
                ok = c.get("verdict") == "pass"
                total += 1
                failed += not ok
                lines += (f"<li class={'ok' if ok else 'no'}>{'&#10003;' if ok else '&#10007;'} "
                          f"<b>{e(requirement_line(c))}</b> "
                          f"<span class=dim>{e(c.get('requirement'))} &middot; {e(c.get('verdict'))}</span> "
                          f"<q>{e(c.get('quote'))}</q></li>")
            html += f"<p class=dim>{e(doc)}</p><ul class=ticks>{lines}</ul>"
        who = org(docs.get(str(groups[0][0]), groups[0][0])) if groups else "the"
        title = (f"Checked {who}'s quote against the spec: all {total} pass" if not failed
                 else f"Checked {who}'s quote against the spec: fails {failed} of {total}")
        if not total:
            title = p.get("detail") or "Checked the quote against the spec"
        return title, html, " bad" if failed else ""
    if name == "reconcile":
        fs = out.get("findings") or []
        chosen = out.get("chosen")
        who = org(docs.get(str(chosen), chosen))
        title = f"Picked {who}: the cheapest bid that meets the spec, the budget and the date"
        notes = "".join(f"<p class=no>{e(prose(f.get('question'), parties))}</p>" for f in fs)
        return title, notes, " bad" if fs else ""
    if name == "place_order":
        return (f"Drafted a purchase order to {org(out.get('vendor'))} for {_money(out.get('total'))}",
                f"<p class=dim>from quote {e(out.get('doc_id'))}</p>", "")
    if name == "cross_check_dates":
        ok = out.get("ok")
        title = ("The vendor's ship date and the carrier's pickup date agree" if ok else
                 "The vendor's ship date and the carrier's pickup date DISAGREE")
        rows = (f"<p>vendor ships {e(date_s(out.get('vendor_ship')))}, carrier picks up "
                f"{e(date_s(out.get('carrier_pickup')))}</p>"
                + ("" if ok else f"<p class=no>{e(', '.join(map(str, out.get('reasons') or [])).replace('_', ' '))}</p>"))
        return title, rows, "" if ok else " bad"
    if name == "watch_delivery":
        return (f"Watching purchase order {out.get('po')} until the vendor confirms the ship date",
                f"<p class=dim>tracking item {e(out.get('item'))}</p>", "")
    return p.get("detail") or SPECIALIST_TITLES.get(name, humanize(name)), f"<pre>{_compact(out or p)}</pre>", ""


# ---------------------------------------------------------------- build cards

def _status(s: dict) -> str:
    """One line for an outbox entry, from its structured log."""
    parts = []
    for kind, text in s["log"]:
        if kind == "fail":
            n, reasons = text
            parts.append(f"FAILED ×{n} ({', '.join(reasons)})")
        else:
            parts.append(text)
    return f"<p class=status>{' &rarr; '.join(e(x) for x in parts)}</p>" if parts else ""


def render_story(scenario: str, data: dict) -> str:
    """The whole run as one self-contained step-through page."""
    page = _page(scenario, **build_story(data))
    if data.get("shadow"):  # a pilot: say so before anything else
        page = page.replace("<header>", "<header><p class='band'>SHADOW: nothing was sent. Every card "
                            "below that looks like a send is a draft that stayed inside.</p>", 1)
    return page


_REASONS = {"approval_stale": "the records changed after it was drafted",
            "tool_unavailable": "the mail tool was down",
            "connector_auth": "the real channel needed re-authorising"}


def _policy_line(v: dict, policies: dict) -> str:
    """One plain sentence for a site-rule verdict; the raw rule id and detail stay small and grey."""
    rid, block = str(v.get("rule_id", "")), v.get("verdict") == "block"
    text = str(policies.get(rid) or rid).rstrip(".")
    counts = [int(n) for n in re.findall(r"=(\d+)", str(v.get("detail")))]
    nth = f", this is the {ordinal(max(counts) + 1)}" if counts and not block else ""
    return (f"<p class='policy {'no' if block else ''}'>Site rule: {e(text)} &mdash; "
            f"{'BLOCKED' if block else 'OK'}{e(nth)} "
            f"<span class=dim>{e(rid)} &middot; {e(v.get('detail'))}</span></p>")


def _email_title(s: dict, a: dict, org: str, subject: object, blocked: bool) -> tuple[str, str]:
    """(card title, badge) for an outgoing email or purchase order, by what really happened."""
    order = str(a.get("step_id", "")).startswith("order") or "purchase order" in str(subject).lower()
    noun, cap = ("purchase order", "Purchase order") if order else ("email", "Email")
    by = s.get("by")
    who = "you" if by == YOU else by
    if s.get("msg"):
        title = f"Sent the purchase order to {org}" if order else f"Emailed {org}"
    elif s.get("denied"):
        db = s.get("denied_by")
        title = (f"{cap} to {org} rejected" + (f" by {'you' if db == YOU else db}" if db else "")
                 + (f": {s['note']}" if s.get("note") else ""))
    elif s.get("bad"):
        fails = [t for k, t in s["log"] if k == "fail"]
        why = _REASONS.get(fails[-1][1][-1], str(fails[-1][1][-1]).replace("_", " ")) if fails else "it failed"
        title = f"{cap} to {org} not sent: {why}"
    elif blocked:
        title = f"{cap} to {org} blocked by a site rule"
    elif by:
        title = f"{cap} to {org} approved, sending"
    elif s.get("tier2"):
        title = ((f"Wants to place a purchase order with {org}" if order else f"Wants to email {org}")
                 + " — waiting for your approval")
    else:
        title = f"Preparing an {noun} to {org}"
    if s.get("denied"):
        db = s.get("denied_by")
        tier = "Rejected" + (f" by {'you' if db == YOU else db}" if db else "")
    elif s.get("tier2"):
        tier = ("Needed approval — auto-approved (simulation)" if by == "auto"
                else f"Needed approval — approved by {who}" if by else "Needs approval")
    else:
        tier = "No approval needed"
    return title, tier


def _when(iso: object) -> str:
    try:
        return f"{datetime.fromisoformat(str(iso)):%a} {date_s(str(iso))}, {datetime.fromisoformat(str(iso)):%H:%M}"
    except ValueError:
        return str(iso)


def _org(parties: dict, pid: str | None) -> str:
    p = parties.get(pid or "") or {}
    return str(p.get("org") or p.get("name") or pid or "someone")


def build_story(data: dict, include_report: bool = True) -> dict:
    """Plain-English cards for a run, for ``keystone story``.

    Returns ``goal, first, last, stats, steps`` (``steps`` = ``[(day, card html)]``, in order;
    an outbox card keeps its slot while it grows) and ``models``."""
    events, msgs, parties = data["events"], data["messages"], data["parties"]
    policies = data.get("policies") or {}
    meetings = data.get("meetings") or {}
    docs: dict[str, str] = {}  # quote id -> vendor id, learned from the bid comparison
    steps: list[tuple[str, str]] = []  # (day, html)
    outbox: dict[str, dict] = {}  # intent key -> mutable card state
    approvals: dict[str, str] = {}  # approval_id -> key
    asked_at: dict[str, str] = {}  # approval_id -> sim_time it was requested
    stats = {"sent": 0, "team": 0, "replies": 0, "esc": 0, "auto": 0, "human": 0, "restarts": 0, "llm": 0}
    models: dict[str, None] = {}
    goal, first, last = "", None, None

    def day_of(ev: dict) -> str:
        return datetime.fromisoformat(ev["sim_time"]).strftime("%a %d %b %Y")

    def slot(key: str, ev: dict) -> dict:
        if key not in outbox:  # an effect/approval/policy before (or without) its intent
            outbox[key] = {"ev": ev, "action": {}, "log": [], "policy": [], "bad": False, "idx": len(steps)}
            steps.append((day_of(ev), ""))
        return outbox[key]

    def band(seq: int) -> str:
        return (f'<div class="band restart step"><span class=seq>#{seq}</span>'
                "<span class=n>process restarted</span></div>")

    for ev in events:
        k, p, seq = ev["kind"], ev["payload"], ev["seq"]
        first = first or ev["sim_time"]
        last = ev["sim_time"]
        day = day_of(ev)
        try:
            if isinstance(p, dict):
                for c in p.get("llm") or []:
                    stats["llm"] += 1
                    if c.get("model"):
                        models[str(c["model"])] = None
            if k == "engine_note":
                if p.get("general"):  # R78
                    steps.append((day, _card("plan", seq, "No playbook fits: the general agent takes the job",
                                             f"<p class=dim>{e(p['general'].get('why', ''))}</p>")))
                elif p.get("general_gave_up"):
                    steps.append((day, _card("bad", seq, "The agent says it cannot do this job",
                                             f"<p class=big>{e(p['general_gave_up'].get('why', ''))}</p>")))
                if p.get("human_answer"):
                    a = p["human_answer"]
                    steps.append((day, _card("plan", seq, f"{a.get('by', 'A person')} answered {a.get('ref', '')}",
                                             f"<p class=big>{e(a.get('answer', ''))}</p>")))
                if p.get("job_cancelled"):
                    steps.append((day, _card("bad", seq, "The job was cancelled",
                                             f"<p class=dim>by {e(p['job_cancelled'].get('by', ''))}</p>")))
                if p.get("wake_error"):
                    steps.append((day, _card("bad", seq, "The agent stopped here",
                                             f"<p class=big>The agent could not carry on.</p>"
                                             f"<p class=dim>run stopped: {e(p['wake_error'])}</p>")))
            elif k == "job_created":
                goal = p.get("goal", "")
                steps.append((day, _card("plan", seq, "Goal", f"<p class=big>{e(goal)}</p>")))
            elif k == "plan_proposed":
                li = "".join(f"<li>{e(step_phrase(s, parties))}</li>" for s in (p.get("plan") or {}).get("steps", []))
                reuse = ""
                if p.get("routed_by") == "learned":  # R75a
                    now = ", ".join(f"{v}" for v in (p.get("params") or {}).values())
                    reuse = (f"<p class=dim>Reusing a plan Keystone learned earlier for {e(now)}; "
                             "no new plan approval for the read-only steps.</p>")
                steps.append((day, _card("plan", seq, "Plan", reuse + f"<ol>{li}</ol>")))
            elif k == "wake":
                steps.append((day, (f'<div class="wake step"><span class=seq>#{seq}</span>'
                                    f"Agent woke up: {e(WAKE_REASONS.get(p.get('reason'), p.get('reason')))} · "
                                    f"{datetime.fromisoformat(ev['sim_time']):%H:%M}</div>")))
            elif k == "specialist_call":
                title, inner, extra = _specialist(p, parties, docs)
                tag = f"← step #{ev['parent_seq']}" if ev["parent_seq"] else ""
                steps.append((day, _card("specialist" + extra, seq, title, inner, tag)))
            elif k == "policy_eval":
                s = slot(p.get("key", ""), ev)
                s["policy"] += [v for v in p.get("verdicts") or []]
                s["seq"] = s.get("seq", seq)
            elif k == "intent":
                s = slot(p.get("key", f"seq{seq}"), ev)
                s["ev"], s["seq"], s["action"] = ev, seq, p.get("action", {})
            elif k == "approval_requested":
                s = slot(p.get("key", ""), ev)
                approvals[p.get("approval_id", "")] = p.get("key", "")
                asked_at[p.get("approval_id", "")] = ev["sim_time"]
                s["log"].append(("t", "waiting for approval"))
                s["tier2"] = True
            elif k in ("approval_granted", "approval_denied"):
                s = slot(approvals.get(p.get("approval_id", ""), ""), ev)
                if k == "approval_granted":
                    by = p.get("by")
                    auto = by == "auto" or str(by).startswith("shadow-auto")
                    stats["auto" if auto else "human"] += 1
                    s["by"] = by
                    who = "you" if by == YOU else by
                    hours = 0.0
                    if p.get("approval_id") in asked_at:
                        hours = (datetime.fromisoformat(ev["sim_time"])
                                 - datetime.fromisoformat(asked_at[p["approval_id"]])).total_seconds() / 3600
                    after = f" ({hours:g} simulated hours after it was asked)" if hours and by != "auto" else ""
                    s["log"].append(("t", "auto-approved (shadow: nothing is sent)" if str(by).startswith("shadow-auto")
                                     else "auto-approved (simulation)" if by == "auto"
                                     else f"approved by {who}{after}"))
                else:
                    s["log"].append(("t", "DENIED" + (f": {p['note']}" if p.get("note") else "")))
                    s["bad"] = s["denied"] = True
                    s["note"], s["denied_by"] = p.get("note"), p.get("by")
            elif k == "effect_executed":
                s = slot(p.get("key", ""), ev)
                r = p.get("result") or {}
                mid = r.get("message_id")
                s["bad"] = False
                if r.get("shadow"):
                    s["log"].append(("t", f"SHADOW: drafted, nothing was sent (would have gone {r.get('would_send_at')})"))
                elif r.get("duplicate"):
                    s["dup"] = True
                    s["msg"] = s.get("msg") or mid
                    s["log"].append(("t", f"already sent {mid or s.get('msg')}, not resent"))
                elif mid:
                    if s["log"] and s["log"][-1][0] == "fail":
                        s["log"].append(("t", "retried"))
                    s["log"].append(("t", f"sent {mid}"))
                    s["msg"] = mid
                    stats["team" if s["action"].get("type") == "post_team_update" else "sent"] += 1
                elif r.get("meeting_id"):
                    s["meeting"] = r["meeting_id"]
                    s["log"].append(("t", f"scheduled {r['meeting_id']}"))
                elif r.get("applied"):
                    s["log"].append(("t", "applied"))
            elif k == "effect_confirmed":
                s = slot(p.get("key", ""), ev)
                s["bad"] = False
                s["log"].append(("t", "confirmed"))
            elif k == "effect_failed":
                s = slot(p.get("key", ""), ev)
                why = str(p.get("error") or p.get("reason") or "error")
                s["bad"] = True
                if s["log"] and s["log"][-1][0] == "fail":
                    n, reasons = s["log"][-1][1]
                    s["log"][-1] = ("fail", (n + 1, reasons if why in reasons else [*reasons, why]))
                else:
                    s["log"].append(("fail", (1, [why])))
            elif k == "restart":
                stats["restarts"] += 1
                steps.append((day, band(seq)))
            elif k == "reconcile":
                done = [outbox[key] for key in p.get("confirmed") or [] if key in outbox]
                for s in done:
                    s["recovered"] = True
                names = [f"reconciled {s['msg']}: already delivered, not resent" for s in done if s.get("msg")]
                other = len(p.get("confirmed") or []) - len(names)
                if other:
                    names.append(f"reconciled {other} other outbox entr{'y' if other == 1 else 'ies'}: "
                                 "already applied, not repeated")
                for i in range(len(steps) - 1, -1, -1):
                    if "band restart" in steps[i][1]:
                        steps[i] = (steps[i][0], steps[i][1].replace(
                            "process restarted", "process crashed &rarr; restarted &rarr; " + e("; ".join(names)), 1))
                        break
            elif k == "observation":
                stats["replies"] += 1
                facts = p.get("facts") or {}
                mid = facts.get("message_id") or p.get("message_id")
                m = msgs.get(mid, {})
                quotes = [q.get("text", "") for q in facts.get("quotes", [])]
                quotes += [a.get("quote") or "" for a in p.get("item_answers") or []]
                names = {"intent": "reply type", "commitment": "commits to", "promised_date": "promised date"}
                rows = [(names[f], facts[f]) for f in names if facts.get(f)]
                if facts.get("promised_date"):
                    rows = [(a, date_s(b) if a == "promised date" else str(b).replace("_", " ")) for a, b in rows]
                answers = [
                    (f"Quote received and read by code (line items, total and ratings matched to its own text; no unexplained amounts): stored as {a.get('value')}"
                     if a.get("ok") and p.get("quote_doc") else
                     f"Could not read this as a quote: {a.get('reason')}" if a.get("quote_unreadable") else
                     f"Answer found: {'carrier pickup' if str(a.get('item_id')).startswith('IT-FRT-') else 'ships'} "
                     f"on {date_s(a.get('value'))} (quote checked word for word)"
                     if a.get("ok") else f"No usable answer for {a.get('item_id')}: {a.get('reason')}")
                    for a in p.get("item_answers") or []
                ]
                said = f": ships {date_s(a0['value'])}" if (a0 := next(
                    (a for a in p.get("item_answers") or [] if a.get("ok")), None)) else ""
                if p.get("quote_doc"):
                    said = ": sent a quote"
                conf = (p.get("confidence") or {}).get("value")
                fields = "".join(f"<span class=chip><b>{e(a)}</b> {e(b)}</span>" for a, b in rows)
                conf_s = f"<span class=chip>confidence {e(conf)}</span>" if conf is not None else ""
                body = _mark(m.get("body", ""), quotes) if m else "<i>(message not in world)</i>"
                frm = m.get("from_party") or p.get("from_party")
                if facts.get("promised_date"):
                    said = f": promised {date_s(facts['promised_date'])}"
                steps.append((day, _card(
                    "reply", seq, f"{_org(parties, frm)} replied{said}",
                    f"<p class=from>from {_who(parties, frm)} <span class=dim>{e(mid)}</span></p>"
                    f"<p class=subj>{e(m.get('subject'))}</p><blockquote>{body}</blockquote>"
                    + "".join(f"<p class=big>{e(a)}</p>" for a in answers)
                    + f"<div class=chips>{fields}{conf_s}</div>")))
            elif k == "decision":
                d = p.get("decision") or {}
                waits = [f"Waiting until {_when(w.get('until'))}: {prose(w.get('what', ''), parties)}"
                         for w in d.get("waits") or []]
                if d.get("done"):
                    waits.append("The job is done")
                if waits:
                    steps.append((day, _card("decision", seq, "What happens next",
                                             "".join(f"<p>{e(w)}</p>" for w in waits))))
            elif k == "escalation":
                stats["esc"] += 1
                x = p.get("escalation") or {}
                dis = str(x.get("reason", "")).startswith("disagreement")
                opts = "".join(f"<span class=chip>{e(o)}</span>" for o in x.get("options") or [])
                steps.append((day, _card(
                    "escalation" + (" disagree" if dis else ""), seq,
                    "Two checks disagree: needs a person" if dis else "Needs a decision from a person",
                    f"<p class=big>{e(prose(x.get('question'), parties))}</p><p class=dim>about "
                    f"{e(x.get('about'))} · confidence {e(x.get('confidence'))}</p>"
                    f"{_chips(x.get('evidence'), parties)}"
                    f"<div class=chips>{opts}</div>")))
            elif k == "report":
                r = p.get("report") or {}
                lines = "".join(
                    f"<li>{e(prose(ln.get('text')))}{_chips(ln.get('evidence'), parties)}</li>"
                    for ln in r.get("lines", []))
                risk = (f"<p class=no>at risk: {e(', '.join(r.get('at_risk') or []))}</p>"
                        if r.get("at_risk") else "")
                dropped = p.get("claims_dropped") or []
                drop = f"<p class=dim>claims dropped (no evidence): {_compact(dropped)}</p>" if dropped else ""
                if include_report:
                    steps.append((day, _card("report", seq, "Final report",
                                             f"<ul class=lines>{lines}</ul>{risk}{drop}")))
            else:  # plan_approved, memory_write, anything new: never crash
                steps.append((day, _card("generic", seq, KIND_TITLES.get(k, k), f"<pre>{_compact(p)}</pre>")))
        except (TypeError, AttributeError, ValueError, KeyError):
            steps.append((day, _card("generic", seq, f"{k} (unrendered)", f"<pre>{_compact(p)}</pre>")))

    for s in outbox.values():
        ev, a = s["ev"], s["action"]
        args = a.get("args") or {}
        seq = s.get("seq", ev["seq"])
        pol = "".join(_policy_line(v, policies) for v in s["policy"])
        blocked = any(v.get("verdict") == "block" for v in s["policy"])
        bad = " bad" if s["bad"] or blocked else ""
        status = _status(s)
        dup = "<span class='badge dup'>duplicate suppressed (exactly-once)</span>" if s.get("dup") else ""
        rec = ("<span class='badge dup'>recovered after restart: already sent, NOT resent</span>"
               if s.get("recovered") else "")
        try:
            if "patch" in args:
                tgt = a.get("target") or {}
                patch = args["patch"]
                ch = "".join(f"<li><b>{e(humanize(f))}</b> &rarr; {e(prose(v, parties))}</li>"
                             for f, v in patch.items())
                rid = str(tgt.get("id", "record"))
                src = msgs.get(next((x.get("id") for x in a.get("evidence") or [] if x.get("kind") == "message"), ""), {})
                org = _org(parties, src.get("from_party")) if src.get("from_party") else "the vendor"
                if "answer" in patch and patch["answer"] is None:  # a cascade reopened the item
                    title = f"Reopened {rid}: asking again"
                    ch = f"<p>{e(a.get('rationale'))}</p>"
                elif "answer" in patch:
                    po = rid.replace("IT-", "", 1) if rid.startswith("IT-PO-") else rid
                    title = f"Recorded {org}'s ship date: {date_s(patch['answer'])}"
                    ch = (f"<p>Purchase order {e(po)} confirmed</p>" if rid.startswith("IT-PO-")
                          else f"<p>{e(rid)} confirmed</p>")
                elif "promised_date" in patch:
                    title = f"Recorded the promised date for {rid}: {date_s(patch['promised_date'])}"
                    ch = f"<ul>{ch}</ul>"
                elif list(patch) == ["notes"]:
                    title, ch = f"Added a note to {rid}", f"<p>{e(patch['notes'])}</p>"
                else:
                    title, ch = f"Updated {rid}", f"<ul>{ch}</ul>"
                html = _card("record" + bad, seq, title,
                             f"{ch}{_chips(a.get('evidence'), parties)}{pol}{status}{dup}"
                             + rec.replace("already sent", "already applied").replace("NOT resent", "NOT repeated"))
            elif a and a.get("type") in (None, "send_email", "issue_po") and ("body" in args or s.get("msg")):
                m = msgs.get(s.get("msg"), {})
                to = (a.get("target") or {}).get("party_id") or m.get("to_party")
                subject = args.get("subject") or m.get("subject")
                title, tier = _email_title(s, a, _org(parties, to), subject, blocked)
                if s.get("denied"):
                    bad = " bad"
                html = _card(
                    "email" + bad, seq, title,
                    f"<p class=from>to {_who(parties, to)}</p>"
                    f"<p class=subj>{e(subject)}</p>"
                    f"<blockquote>{e(args.get('body') or m.get('body'))}</blockquote>"
                    f"<span class='badge tier'>{e(tier)}</span>{dup}{rec}"
                    f"{_chips(a.get('evidence'), parties)}{pol}{status}")
            elif a.get("type") == "post_team_update":
                m = msgs.get(s.get("msg"), {})
                to = (a.get("target") or {}).get("party_id") or m.get("to_party")
                text = args.get("text") or m.get("body")
                name = (parties.get(to or "") or {}).get("name") or to or "?"  # titles are escaped: plain text only
                title = (f"Posted to the team ({name})" if s.get("msg") else
                         f"Wants to post to the team ({name})")
                html = _card("team" + bad, seq, title,
                             f"<blockquote>{e(text)}</blockquote>{dup}{rec}"
                             f"{_chips(a.get('evidence'), parties)}{pol}{status}")
            elif a.get("type") == "schedule_meeting":
                m = meetings.get(s.get("meeting"), {})
                who = args.get("attendees") or m.get("attendees") or []
                rsvps = m.get("rsvps") or {}
                times = f"{_when(args.get('start') or m.get('start'))} to {_when(args.get('end') or m.get('end'))}"
                chips = "".join(f"<span class=chip>{_who(parties, p)}: {e(rsvps.get(p, 'no reply'))}</span>"
                                for p in who)
                title = (f"Scheduled a meeting: {args.get('title') or m.get('title')}" if s.get("meeting")
                         else f"Wants to schedule a meeting: {args.get('title')}")
                html = _card("meeting" + bad, seq, title,
                             f"<p class=big>{e(times)}</p><div class=chips>{chips}</div>"
                             f"<p class=dim>{e(args.get('agenda') or m.get('agenda'))}</p>"
                             f"{_chips(a.get('evidence'), parties)}{pol}{status}")
            elif a:
                html = _card("generic" + bad, seq, a.get("type") or "action", f"<pre>{_compact(a)}</pre>{pol}{status}")
            else:  # no intent seen: a policy verdict or an effect on its own
                html = _card("policy" + bad, seq, "Outbox entry", f"{pol}{status}")
        except (TypeError, AttributeError, ValueError):
            html = _card("generic", seq, "outbox entry (unrendered)", f"<pre>{_compact(a)}</pre>")
        steps[s["idx"]] = (steps[s["idx"]][0], html)

    return {"goal": goal, "first": first, "last": last, "stats": stats, "steps": steps,
            "models": list(models)}


def _page(scenario: str, goal: str, first: str | None, last: str | None, stats: dict,
          steps: list[tuple[str, str]], models: list[str]) -> str:
    body, cur = [], None
    for day, html in steps:
        if not html:
            continue
        if day != cur:
            cur = day
            body.append(f'<h2 class="day step">{e(day)}</h2>')
        body.append(html)
    span = ""
    if first and last:
        a, b = datetime.fromisoformat(first), datetime.fromisoformat(last)
        span = f"{a:%d %b %Y} &rarr; {b:%d %b %Y} ({(b - a).days} simulated days)"
    mod = ""
    if models:
        fake = any("fake" in m.lower() for m in models)
        mod = f"<p class=dim>model: {e(', '.join(models))}</p>" + (
            "<p><span class='badge fake'>test-only scripted model, not a real LLM</span></p>" if fake else "")
    cells = [("emails sent", stats["sent"]), ("team posts", stats["team"]), ("replies read", stats["replies"]),
             ("escalations", stats["esc"]), ("approvals (auto)", stats["auto"]),
             ("approvals (human)", stats["human"]),
             ("restarts", stats["restarts"]), ("LLM calls", stats["llm"])]
    strip = "".join(f"<div><b>{n}</b>{e(t)}</div>" for t, n in cells)
    return (
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>Keystone story: {e(scenario)}</title><style>{_CSS}</style></head><body>"
        f"<header><p class=dim>KEYSTONE &middot; {e(scenario)}</p><h1>{e(goal)}</h1>"
        f"<p class=dim>{span}</p>{mod}<div class=stats>{strip}</div></header>"
        "<nav><button id=prev>&larr; Prev</button><button id=next>Next &rarr;</button>"
        "<button id=play>Play</button><button id=all>Show all</button><span id=pos></span></nav>"
        f"<main>{''.join(body)}</main><script>{_JS}</script></body></html>"
    )


_CSS = """
:root{--bg:#0d1117;--panel:#161b22;--line:#30363d;--fg:#e6edf3;--dim:#8b949e;--blue:#58a6ff;
--teal:#2dd4bf;--violet:#a78bfa;--amber:#f5a623;--red:#ff6b6b;--green:#3fb950;--slate:#6e7f95}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:20px/1.5
system-ui,Segoe UI,Roboto,sans-serif}header,main,nav{max-width:1100px;margin:0 auto;padding:0 24px}
header{padding-top:32px}h1{font-size:30px;line-height:1.25;margin:.2em 0}.dim{color:var(--dim)}
.stats{display:flex;gap:12px;flex-wrap:wrap;margin:18px 0}.stats div{background:var(--panel);
border:1px solid var(--line);border-radius:10px;padding:10px 18px;color:var(--dim);font-size:15px}
.stats b{display:block;font-size:32px;color:var(--fg)}
nav{position:sticky;top:0;z-index:5;background:var(--bg);padding-top:10px;padding-bottom:10px;
display:none}.js nav{display:block}button{background:var(--panel);color:var(--fg);border:1px solid
var(--line);border-radius:8px;padding:8px 18px;font-size:17px;margin-right:8px;cursor:pointer}
button:hover{border-color:var(--blue)}#pos{color:var(--dim);margin-left:10px}
.day{font-size:22px;color:var(--dim);border-bottom:1px solid var(--line);margin:34px 0 12px;
padding-bottom:6px}
.card{position:relative;background:var(--panel);border:1px solid var(--line);border-left:6px solid
var(--slate);border-radius:10px;padding:14px 20px;margin:14px 0}
.card h3{margin:0 0 6px;font-size:22px}.tag{font-size:14px;color:var(--dim);margin-left:12px;
font-weight:400}
.seq{position:absolute;top:8px;right:14px;font-size:13px;color:var(--dim);opacity:.6}
.email{border-left-color:var(--blue)}.team{border-left-color:var(--green)}.meeting{border-left-color:var(--violet)}.record{border-left-color:var(--teal)}
.reply{border-left-color:var(--violet)}.escalation{border-left-color:var(--amber)}
.disagree,.bad{border-left-color:var(--red)}.report{border-left-color:var(--green)}
.plan{border-left-color:var(--dim)}.decision{border-left-color:var(--dim);padding:8px 20px}
.big{font-size:22px;margin:.3em 0}.from{margin:.2em 0}.subj{font-weight:600;margin:.2em 0}
blockquote{margin:8px 0;padding:8px 14px;background:#0d1117;border-radius:8px;white-space:pre-wrap;
font-size:18px}mark{background:#6b5200;color:#ffe08a;border-radius:3px;padding:0 3px}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}.chip{background:#21262d;border:1px solid
var(--line);border-radius:14px;padding:2px 10px;font-size:15px}.chip q{color:var(--dim)}
.badge{display:inline-block;border-radius:6px;padding:2px 10px;font-size:15px;margin:4px 6px 4px 0;
border:1px solid var(--line)}.tier{color:var(--amber)}.dup{color:var(--green);border-color:var(--green)}.fake{color:#ffb4b4;border-color:var(--red);font-weight:700}
.status{color:var(--blue);font-size:16px;margin:4px 0}.policy{color:var(--dim);font-size:15px;margin:2px 0}.policy.no{color:var(--red)}
table{border-collapse:collapse;font-size:18px}td,th{padding:4px 14px;text-align:left;
border-bottom:1px solid var(--line)}.num{text-align:right}
ul.ticks{list-style:none;padding:0}.ok{color:var(--green)}.no{color:var(--red)}
.ok q,.no q{color:var(--dim)}pre{white-space:pre-wrap;font-size:14px;color:var(--dim)}
.wake{color:var(--dim);font-size:14px;text-align:center;margin:10px 0;position:relative}
.band{background:var(--red);color:#fff;font-weight:700;text-align:center;border-radius:10px;
padding:14px;margin:20px 0;font-size:22px;position:relative}.band .seq{color:#fff}
.lines>li{margin:8px 0}
.js .step{display:none}.js .step.on{display:block}.js .band.on{display:block}
.js .step.on.new{animation:in .45s ease}@keyframes in{from{opacity:0;transform:translateY(10px)}}
"""

_JS = """
(function(){var d=document,s=[].slice.call(d.querySelectorAll('.step')),i=0,t=null,
pos=d.getElementById('pos');d.documentElement.className='js';
function show(n){i=Math.max(0,Math.min(s.length,n));s.forEach(function(x,j){x.classList.toggle('on',j<i);
x.classList.remove('new')});if(i>0){var c=s[i-1];c.classList.add('new');
c.scrollIntoView({behavior:'smooth',block:'center'})}pos.textContent=i+' / '+s.length}
function stop(){if(t){clearInterval(t);t=null;d.getElementById('play').textContent='Play'}}
function next(){if(i>=s.length)stop();else show(i+1)}
d.getElementById('next').onclick=function(){stop();next()};
d.getElementById('prev').onclick=function(){stop();show(i-1)};
d.getElementById('all').onclick=function(){stop();show(s.length)};
d.getElementById('play').onclick=function(){if(t)return stop();
this.textContent='Pause';t=setInterval(next,1500);next()};
d.addEventListener('keydown',function(k){if(k.key==='ArrowRight'||k.key===' '){k.preventDefault();stop();next()}
else if(k.key==='ArrowLeft'){stop();show(i-1)}});show(0)})();
"""

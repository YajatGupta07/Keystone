"""``keystone story``: turn a finished run's ledger + world into one self-contained HTML page.

Pure: ``load_run`` reads the two SQLite files read-only, ``render_story`` maps data to a string.
Every card comes from a ledger event or a world record and shows its ``#seq``. All data text goes
through ``html.escape``. The page has inline CSS/JS only (offline, projector-safe).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from html import escape
from pathlib import Path

# plain-English card titles for the deterministic helpers ("specialists"); unknown names pass through
SPECIALIST_TITLES = {
    "scope_check": "Checked the job is something I may do",
    "cpm_risk": "Checked which submittals threaten the schedule",
    "find_vendors": "Looked up vendors",
    "compare_bids": "Compared the bids",
    "spec_check": "Checked the quotes against the spec",
    "reconcile": "Cross-checked the numbers",
    "place_order": "Drafted the purchase order",
    "watch_delivery": "Started watching the delivery",
}
WAKE_REASONS = {
    "start": "started the job", "inbound": "a reply arrived", "timer": "a wait ended",
    "approval": "an approval was decided", "restart": "restarted after a crash",
    "world_change": "the project record changed", "scope_override": "a person lifted the refusal",
}
KIND_TITLES = {"plan_approved": "Plan approved", "memory_write": "Noted for next time"}
YOU = "presenter"  # the live UI's human approver; shown as "you"

HINT = "run it first: keystone run {scenario} --mode replay --profile groq"
HIDDEN = {"engine_note"}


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
        policies = {
            i: json.loads(d).get("text", "")
            for i, d in wld.execute("select id, data from entities where entity='policy'")
        }
    except (sqlite3.Error, ValueError) as err:
        raise RunMissing(f"{run_dir} does not hold a readable ledger.db/world.db ({err})") from err
    finally:
        led.close()
        wld.close()
    return {"events": events, "messages": messages, "parties": parties, "policies": policies}


def live_data(sim) -> dict:
    """The same dict ``load_run`` returns, read from a running ``Simulation`` (no files)."""
    events = [
        {"seq": ev.seq, "kind": str(ev.kind), "sim_time": ev.sim_time.isoformat(),
         "parent_seq": ev.parent_seq, "payload": ev.payload}
        for ev in sim.ledger.events(sim.job_id or None)
    ]
    return {
        "events": events,
        "messages": {m["id"]: m for m in sim.store.query("message")},
        "parties": {p["id"]: p for p in sim.store.query("party")},
        "policies": {p["id"]: p.get("text", "") for p in sim.store.query("policy")},
    }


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


def _chips(evidence: list) -> str:
    out = []
    for ev in evidence or []:
        q = f" <q>{e(ev.get('quote'))}</q>" if ev.get("quote") else ""
        out.append(f"<span class=chip><b>{e(ev.get('id'))}</b>{q}</span>")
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
    try:
        return f"${float(x):,.2f}"  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return e(x)


def _specialist(p: dict, parties: dict) -> tuple[str, str]:
    name, out = p.get("name", "?"), p.get("output") or {}
    if name == "scope_check":
        v = p.get("verdict") or {}
        return "in scope" if v.get("in_scope") else "OUT OF SCOPE", ""
    if name == "cpm_risk":
        nv, ar = p.get("no_vendor_date") or [], p.get("at_risk") or []
        return f"no vendor date: {len(nv)} submittals; at risk: {len(ar)}", (
            f"<p class=dim>{e(', '.join(nv))}</p>" if nv else ""
        )
    if name == "find_vendors":
        vs = out.get("vendors") or []
        return f"{len(vs)} vendors", "<ul>" + "".join(f"<li>{_who(parties, v)}</li>" for v in vs) + "</ul>"
    if name == "compare_bids":
        rows = "".join(
            f"<tr><td>{e(b.get('rank'))}</td><td>{e(b.get('party_id'))}</td><td>{e(b.get('doc_id'))}</td>"
            f"<td class=num>{_money(b.get('computed_total'))}</td>"
            f"<td>{e(', '.join(map(str, b.get('flags') or [])))}</td></tr>"
            for b in out.get("bids") or []
        )
        return "bids ranked", f"<table><tr><th>rank<th>party<th>quote<th>total<th>flags</tr>{rows}</table>"
    if name == "spec_check":
        checks = out.get("checks") or []
        groups = checks.items() if isinstance(checks, dict) else [(out.get("doc_id") or p.get("key"), checks)]
        html = ""
        for doc, cs in groups:
            rows = "".join(
                f"<li class={'ok' if c.get('verdict') == 'pass' else 'no'}>"
                f"{'&#10003;' if c.get('verdict') == 'pass' else '&#10007;'} <b>{e(c.get('requirement'))}</b> "
                f"<span class=dim>spec {e(c.get('spec_value'))}</span> <q>{e(c.get('quote'))}</q></li>"
                for c in cs or []
            )
            html += f"<p class=dim>{e(doc)}</p><ul class=ticks>{rows}</ul>"
        return p.get("detail") or "checked", html
    if name == "reconcile":
        fs = out.get("findings") or []
        return f"chosen {out.get('chosen')}" + (f", {len(fs)} finding(s)" if fs else ""), ""
    if name == "place_order":
        return f"order drafted: {out.get('doc_id')} from {out.get('vendor')}, {_money(out.get('total'))}", ""
    if name == "watch_delivery":
        return f"watching item {out.get('item')} for PO {out.get('po')}", ""
    return p.get("detail") or "", f"<pre>{_compact(out or p)}</pre>"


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
    return _page(scenario, **build_story(data))


def _org(parties: dict, pid: str | None) -> str:
    p = parties.get(pid or "") or {}
    return str(p.get("org") or p.get("name") or pid or "someone")


def build_story(data: dict) -> dict:
    """Plain-English cards for a run, shared by ``keystone story`` and ``keystone ui``.

    Returns ``goal, first, last, stats, steps`` (``steps`` = ``[(day, card html)]``, in order;
    an outbox card keeps its slot while it grows) and ``models``."""
    events, msgs, parties = data["events"], data["messages"], data["parties"]
    policies = data.get("policies") or {}
    steps: list[tuple[str, str]] = []  # (day, html)
    outbox: dict[str, dict] = {}  # intent key -> mutable card state
    approvals: dict[str, str] = {}  # approval_id -> key
    asked_at: dict[str, str] = {}  # approval_id -> sim_time it was requested
    stats = {"sent": 0, "replies": 0, "esc": 0, "auto": 0, "human": 0, "restarts": 0, "llm": 0}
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
                if p.get("wake_error"):
                    steps.append((day, _card("bad", seq, "Run stopped",
                                             f"<p class=big>run stopped: {e(p['wake_error'])}</p>")))
            elif k == "job_created":
                goal = p.get("goal", "")
                steps.append((day, _card("plan", seq, "Goal", f"<p class=big>{e(goal)}</p>")))
            elif k == "plan_proposed":
                li = "".join(f"<li>{e(s.get('description'))}</li>" for s in (p.get("plan") or {}).get("steps", []))
                steps.append((day, _card("plan", seq, "Plan", f"<ol>{li}</ol>")))
            elif k == "wake":
                steps.append((day, (f'<div class="wake step"><span class=seq>#{seq}</span>'
                                    f"checked in: {e(WAKE_REASONS.get(p.get('reason'), p.get('reason')))} · "
                                    f"{datetime.fromisoformat(ev['sim_time']):%H:%M}</div>")))
            elif k == "specialist_call":
                title, inner = _specialist(p, parties)
                tag = f"← step #{ev['parent_seq']}" if ev["parent_seq"] else ""
                steps.append((day, _card("specialist", seq,
                                         SPECIALIST_TITLES.get(p.get("name"), p.get("name", "check")),
                                         f"<p>{e(title)}</p>{inner}", tag)))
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
                    stats["auto" if by == "auto" else "human"] += 1
                    s["by"] = by
                    who = "you" if by == YOU else by
                    hours = 0.0
                    if p.get("approval_id") in asked_at:
                        hours = (datetime.fromisoformat(ev["sim_time"])
                                 - datetime.fromisoformat(asked_at[p["approval_id"]])).total_seconds() / 3600
                    after = f" ({hours:g} simulated hours after it was asked)" if hours and by != "auto" else ""
                    s["log"].append(("t", "auto-approved (simulation)" if by == "auto"
                                     else f"approved by {who}{after}"))
                else:
                    s["log"].append(("t", "DENIED" + (f": {p['note']}" if p.get("note") else "")))
                    s["bad"] = True
            elif k == "effect_executed":
                s = slot(p.get("key", ""), ev)
                r = p.get("result") or {}
                mid = r.get("message_id")
                s["bad"] = False
                if r.get("duplicate"):
                    s["dup"] = True
                    s["msg"] = s.get("msg") or mid
                    s["log"].append(("t", f"already sent {mid or s.get('msg')}, not resent"))
                elif mid:
                    if s["log"] and s["log"][-1][0] == "fail":
                        s["log"].append(("t", "retried"))
                    s["log"].append(("t", f"sent {mid}"))
                    s["msg"] = mid
                    stats["sent"] += 1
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
                rows += [(f"item {a.get('item_id')}", f"{a.get('value')} ({a.get('reason')})")
                         for a in p.get("item_answers") or []]
                conf = (p.get("confidence") or {}).get("value")
                fields = "".join(f"<span class=chip><b>{e(a)}</b> {e(b)}</span>" for a, b in rows)
                conf_s = f"<span class=chip>confidence {e(conf)}</span>" if conf is not None else ""
                body = _mark(m.get("body", ""), quotes) if m else "<i>(message not in world)</i>"
                frm = m.get("from_party") or p.get("from_party")
                said = f": ships {facts['promised_date']}" if facts.get("promised_date") else ""
                steps.append((day, _card(
                    "reply", seq, f"{_org(parties, frm)} replied{said}",
                    f"<p class=from>from {_who(parties, frm)} <span class=dim>{e(mid)}</span></p>"
                    f"<p class=subj>{e(m.get('subject'))}</p><blockquote>{body}</blockquote>"
                    f"<div class=chips>{fields}{conf_s}</div>")))
            elif k == "decision":
                d = p.get("decision") or {}
                waits = [f"waiting until {str(w.get('until', ''))[:16].replace('T', ' ')}: {w.get('what', '')}"
                         for w in d.get("waits") or []]
                if d.get("done"):
                    waits.append("job done")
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
                    f"<p class=big>{e(x.get('question'))}</p><p class=dim>about {e(x.get('about'))} · "
                    f"confidence {e(x.get('confidence'))}</p>{_chips(x.get('evidence'))}"
                    f"<div class=chips>{opts}</div>")))
            elif k == "report":
                r = p.get("report") or {}
                lines = "".join(
                    f"<li>{e(ln.get('text'))}{_chips(ln.get('evidence'))}</li>" for ln in r.get("lines", []))
                risk = (f"<p class=no>at risk: {e(', '.join(r.get('at_risk') or []))}</p>"
                        if r.get("at_risk") else "")
                dropped = p.get("claims_dropped") or []
                drop = f"<p class=dim>claims dropped (no evidence): {_compact(dropped)}</p>" if dropped else ""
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
        pol = "".join(
            f"<p class='policy {'no' if v.get('verdict') == 'block' else ''}'>Checked the site rule "
            f"{e(v.get('rule_id'))}"
            f"{': ' + e(policies[v['rule_id']]) if policies.get(v.get('rule_id')) else ''}"
            f" &mdash; {'BLOCKED' if v.get('verdict') == 'block' else 'OK'} "
            f"<span class=dim>{e(v.get('detail'))}</span></p>" for v in s["policy"])
        blocked = any(v.get("verdict") == "block" for v in s["policy"])
        bad = " bad" if s["bad"] or blocked else ""
        status = _status(s)
        dup = "<span class='badge dup'>duplicate suppressed (exactly-once)</span>" if s.get("dup") else ""
        rec = ("<span class='badge dup'>recovered after restart: already sent, NOT resent</span>"
               if s.get("recovered") else "")
        try:
            if "patch" in args:
                tgt = a.get("target") or {}
                ch = "".join(f"<li><b>{e(f)}</b> &rarr; {e(v)}</li>" for f, v in args["patch"].items())
                html = _card("record" + bad, seq, f"{tgt.get('id', 'record')} updated",
                             f"<ul>{ch}</ul>{_chips(a.get('evidence'))}{pol}{status}{dup}"
                             + rec.replace("already sent", "already applied").replace("NOT resent", "NOT repeated"))
            elif a and a.get("type") in (None, "send_email") and ("body" in args or s.get("msg")):
                m = msgs.get(s.get("msg"), {})
                to = (a.get("target") or {}).get("party_id") or m.get("to_party")
                if s.get("tier2"):
                    tier = ("Needed approval — auto-approved (simulation)" if s.get("by") == "auto"
                            else f"Needed approval — approved by {'you' if s['by'] == YOU else s['by']}"
                            if s.get("by") else "Needs approval")
                else:
                    tier = "No approval needed"
                html = _card(
                    "email" + bad, seq, f"Emailed {_org(parties, to)}",
                    f"<p class=from>to {_who(parties, to)}</p>"
                    f"<p class=subj>{e(args.get('subject') or m.get('subject'))}</p>"
                    f"<blockquote>{e(args.get('body') or m.get('body'))}</blockquote>"
                    f"<span class='badge tier'>{e(tier)}</span>{dup}{rec}{_chips(a.get('evidence'))}{pol}{status}")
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
    cells = [("emails sent", stats["sent"]), ("replies read", stats["replies"]),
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
.email{border-left-color:var(--blue)}.record{border-left-color:var(--teal)}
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

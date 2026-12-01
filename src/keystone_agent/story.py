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

HINT = "run it first: keystone run {scenario} --mode replay --profile groq"
HIDDEN = {"engine_note"}


class RunMissing(FileNotFoundError):
    pass


def _ro(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise RunMissing(f"{path} not found")
    return sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)


def load_run(run_dir: Path) -> dict:
    """Read ledger.db and world.db (read-only) into plain dicts."""
    run_dir = Path(run_dir)
    led = _ro(run_dir / "ledger.db")
    wld = _ro(run_dir / "world.db")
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
    finally:
        led.close()
        wld.close()
    return {"events": events, "messages": messages, "parties": parties}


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
            f"<td class=num>${b.get('computed_total', 0):,.2f}</td><td>{e(', '.join(b.get('flags') or []))}</td></tr>"
            for b in out.get("bids") or []
        )
        return "bids ranked", f"<table><tr><th>rank<th>party<th>quote<th>total<th>flags</tr>{rows}</table>"
    if name == "spec_check":
        rows = "".join(
            f"<li class={'ok' if c.get('verdict') == 'pass' else 'no'}>"
            f"{'&#10003;' if c.get('verdict') == 'pass' else '&#10007;'} <b>{e(c.get('requirement'))}</b> "
            f"<span class=dim>spec {e(c.get('spec_value'))}</span> <q>{e(c.get('quote'))}</q></li>"
            for c in out.get("checks") or []
        )
        return p.get("detail") or "checked", f"<ul class=ticks>{rows}</ul>"
    if name == "reconcile":
        fs = out.get("findings") or []
        return f"chosen {out.get('chosen')}" + (f", {len(fs)} finding(s)" if fs else ""), ""
    if name == "place_order":
        return (
            f"order drafted: {out.get('doc_id')} from {out.get('vendor')}, ${out.get('total', 0):,.2f}",
            "",
        )
    if name == "watch_delivery":
        return f"watching item {out.get('item')} for PO {out.get('po')}", ""
    return p.get("detail") or "", f"<pre>{_compact(out or p)}</pre>"


# ---------------------------------------------------------------- build cards

def render_story(scenario: str, data: dict) -> str:
    events, msgs, parties = data["events"], data["messages"], data["parties"]
    steps: list[tuple[str, str]] = []  # (day, html)
    outbox: dict[str, dict] = {}  # intent key -> mutable card state
    approvals: dict[str, str] = {}  # approval_id -> key
    pending_policy: dict[str, list] = {}
    stats = {"sent": 0, "replies": 0, "esc": 0, "appr": 0, "restarts": 0, "llm": 0}
    goal, first, last = "", None, None

    def day_of(ev: dict) -> str:
        return datetime.fromisoformat(ev["sim_time"]).strftime("%a %d %b %Y")

    def hm(ev: dict) -> str:
        return datetime.fromisoformat(ev["sim_time"]).strftime("%H:%M")

    def slot(key: str, ev: dict) -> dict:
        if key not in outbox:  # an effect/approval before (or without) its intent: still shown
            outbox[key] = {"ev": ev, "action": {}, "log": [], "policy": pending_policy.pop(key, []),
                           "state": "", "idx": len(steps)}
            steps.append((day_of(ev), ""))
        return outbox[key]

    for ev in events:
        k, p, seq = ev["kind"], ev["payload"], ev["seq"]
        first = first or ev["sim_time"]
        last = ev["sim_time"]
        stats["llm"] += len(p.get("llm") or []) if isinstance(p, dict) else 0
        day = day_of(ev)
        if k in HIDDEN:
            continue
        if k == "job_created":
            goal = p.get("goal", "")
            steps.append((day, _card("plan", seq, "Goal", f"<p class=big>{e(goal)}</p>")))
        elif k == "plan_proposed":
            li = "".join(f"<li>{e(s.get('description'))}</li>" for s in (p.get("plan") or {}).get("steps", []))
            steps.append((day, _card("plan", seq, "Plan", f"<ol>{li}</ol>")))
        elif k == "wake":
            steps.append((day, (f'<div class="wake step"><span class=seq>#{seq}</span>'
                                f"woke: {e(p.get('reason'))} · {hm(ev)}</div>")))
        elif k == "specialist_call":
            title, inner = _specialist(p, parties)
            tag = f"← step #{ev['parent_seq']}" if ev["parent_seq"] else ""
            steps.append((day, _card("specialist", seq, p.get("name", "specialist"), f"<p>{e(title)}</p>{inner}", tag)))
        elif k == "policy_eval":
            key = p.get("key", "")
            line = " · ".join(f"{v.get('rule_id')} {v.get('verdict')}" for v in p.get("verdicts", []))
            if key in outbox:
                outbox[key]["policy"].append(line)
            else:
                pending_policy.setdefault(key, []).append(line)
        elif k == "intent":
            key = p.get("key", f"seq{seq}")
            s = slot(key, ev)
            s["ev"], s["seq"], s["action"] = ev, seq, p.get("action", {})
        elif k == "approval_requested":
            s = slot(p.get("key", ""), ev)
            approvals[p.get("approval_id", "")] = p.get("key", "")
            s["log"].append("approval requested")
            s["tier2"] = True
        elif k in ("approval_granted", "approval_denied"):
            s = slot(approvals.get(p.get("approval_id", ""), ""), ev)
            if k == "approval_granted":
                stats["appr"] += 1
                s["log"].append(f"approved by {p.get('by')}")
            else:
                s["log"].append("DENIED")
                s["state"] = "bad"
        elif k == "effect_executed":
            s = slot(p.get("key", ""), ev)
            r = p.get("result") or {}
            if r.get("duplicate"):
                s["dup"] = True
            if r.get("message_id"):
                s["log"].append(f"sent {r['message_id']}")
                s["msg"] = r["message_id"]
                stats["sent"] += 1
            elif r.get("applied"):
                s["log"].append("applied")
        elif k == "effect_confirmed":
            slot(p.get("key", ""), ev)["log"].append("confirmed")
        elif k == "effect_failed":
            s = slot(p.get("key", ""), ev)
            s["log"].append("FAILED: " + e(p.get("error") or p.get("reason") or ""))
            s["state"] = "bad"
        elif k == "restart":
            stats["restarts"] += 1
            steps.append((day, (f'<div class="band restart step"><span class=seq>#{seq}</span>'
                                "process crashed &rarr; restarted <span class=n></span></div>")))
        elif k == "reconcile":
            n = len(p.get("confirmed") or [])
            for i in range(len(steps) - 1, -1, -1):
                if "band restart" in steps[i][1]:
                    steps[i] = (steps[i][0], steps[i][1].replace(
                        "<span class=n></span>", f"&rarr; reconciled {n} outbox entries"))
                    break
        elif k == "observation":
            stats["replies"] += 1
            facts = p.get("facts") or {}
            mid = facts.get("message_id") or p.get("message_id")
            m = msgs.get(mid, {})
            quotes = [q.get("text", "") for q in facts.get("quotes", [])]
            quotes += [a.get("quote") or "" for a in p.get("item_answers") or []]
            rows = [(f, facts[f]) for f in ("intent", "commitment", "promised_date") if facts.get(f)]
            rows += [(f"item {a.get('item_id')}", f"{a.get('value')} ({a.get('reason')})")
                     for a in p.get("item_answers") or []]
            conf = (p.get("confidence") or {}).get("value")
            fields = "".join(f"<span class=chip><b>{e(a)}</b> {e(b)}</span>" for a, b in rows)
            conf_s = f"<span class=chip>confidence {conf:.2f}</span>" if conf is not None else ""
            body = _mark(m.get("body", ""), quotes) if m else "<i>(message not in world)</i>"
            frm = m.get("from_party") or p.get("from_party")
            steps.append((day, _card(
                "reply", seq, "Incoming reply",
                f"<p class=from>from {_who(parties, frm)} <span class=dim>{e(mid)}</span></p>"
                f"<p class=subj>{e(m.get('subject'))}</p><blockquote>{body}</blockquote>"
                f"<div class=chips>{fields}{conf_s}</div>")))
        elif k == "decision":
            d = p.get("decision") or {}
            waits = [f"waiting until {w.get('until', '')[:16].replace('T', ' ')}: {w.get('what', '')}"
                     for w in d.get("waits") or []]
            if d.get("done"):
                waits.append("job done")
            if waits:
                steps.append((day, _card("decision", seq, "Decision", "".join(f"<p>{e(w)}</p>" for w in waits))))
        elif k == "escalation":
            stats["esc"] += 1
            x = p.get("escalation") or {}
            dis = str(x.get("reason", "")).startswith("disagreement")
            opts = "".join(f"<span class=chip>{e(o)}</span>" for o in x.get("options") or [])
            steps.append((day, _card(
                "escalation" + (" disagree" if dis else ""), seq,
                "Disagreement: needs a human" if dis else "Escalation: needs a human",
                f"<p class=big>{e(x.get('question'))}</p><p class=dim>about {e(x.get('about'))} · "
                f"confidence {e(x.get('confidence'))}</p>{_chips(x.get('evidence'))}"
                f"<div class=chips>{opts}</div>")))
        elif k == "report":
            r = p.get("report") or {}
            lines = "".join(
                f"<li>{e(ln.get('text'))}{_chips(ln.get('evidence'))}</li>" for ln in r.get("lines", []))
            risk = f"<p class=no>at risk: {e(', '.join(r.get('at_risk') or []))}</p>" if r.get("at_risk") else ""
            dropped = p.get("claims_dropped") or []
            drop = f"<p class=dim>claims dropped (no evidence): {_compact(dropped)}</p>" if dropped else ""
            steps.append((day, _card("report", seq, "Final report", f"<ul class=lines>{lines}</ul>{risk}{drop}")))
        else:  # plan_approved, memory_write, anything new: never crash
            steps.append((day, _card("generic", seq, k, f"<pre>{_compact(p)}</pre>")))

    for key, s in outbox.items():
        ev, a = s["ev"], s["action"]
        args = a.get("args") or {}
        pol = "".join(f"<p class=policy>policy: {e(x)}</p>" for x in s["policy"])
        log = " &rarr; ".join(e(x) for x in s["log"])
        status = f"<p class=status>{log}</p>"
        dup = "<span class='badge dup'>duplicate suppressed (exactly-once)</span>" if s.get("dup") else ""
        seq = s.get("seq", ev["seq"])
        if "patch" in args:
            tgt = a.get("target") or {}
            ch = "".join(f"<li><b>{e(f)}</b> &rarr; {e(v)}</li>" for f, v in args["patch"].items())
            html = _card("record" + (" bad" if s["state"] else ""), seq,
                         f"{tgt.get('id', 'record')} updated",
                         f"<ul>{ch}</ul>{_chips(a.get('evidence'))}{pol}{status}{dup}")
        elif a.get("type") in (None, "send_email") and ("body" in args or s.get("msg")):
            m = msgs.get(s.get("msg"), {})
            to = (a.get("target") or {}).get("party_id") or m.get("to_party")
            tier = "Tier 2 · human approval" if s.get("tier2") else "Tier 1"
            html = _card(
                "email" + (" bad" if s["state"] else ""), seq, "Outgoing email",
                f"<p class=from>to {_who(parties, to)}</p>"
                f"<p class=subj>{e(args.get('subject') or m.get('subject'))}</p>"
                f"<blockquote>{e(args.get('body') or m.get('body'))}</blockquote>"
                f"<span class='badge tier'>{e(tier)}</span>{dup}{_chips(a.get('evidence'))}{pol}{status}")
        else:
            html = _card("generic", seq, a.get("type") or "action", f"<pre>{_compact(a)}</pre>{status}")
        steps[s["idx"]] = (steps[s["idx"]][0], html)

    return _page(scenario, goal, first, last, stats, steps)


def _page(scenario: str, goal: str, first: str | None, last: str | None, stats: dict,
          steps: list[tuple[str, str]]) -> str:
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
    cells = [("emails sent", stats["sent"]), ("replies read", stats["replies"]),
             ("escalations", stats["esc"]), ("approvals", stats["appr"]),
             ("restarts", stats["restarts"]), ("LLM calls", stats["llm"])]
    strip = "".join(f"<div><b>{n}</b>{e(t)}</div>" for t, n in cells)
    return (
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>Keystone story: {e(scenario)}</title><style>{_CSS}</style></head><body>"
        f"<header><p class=dim>KEYSTONE &middot; {e(scenario)}</p><h1>{e(goal)}</h1>"
        f"<p class=dim>{span}</p><div class=stats>{strip}</div></header>"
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
border:1px solid var(--line)}.tier{color:var(--amber)}.dup{color:var(--green);border-color:var(--green)}
.status{color:var(--blue);font-size:16px;margin:4px 0}.policy{color:var(--dim);font-size:15px;margin:2px 0}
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

"""``keystone ui``: the live demo page. The presenter picks a job, steps the agent through it
in plain English and clicks Approve or Reject on every external action.

Thin over ``Host`` (all state lives there) and ``story.build_story`` (the one plain-English
card renderer). Stdlib ``http.server`` only, one inline page, no external URLs or scripts.
Security: binds 127.0.0.1, POST bodies are capped at 64 KB and must be JSON, the Host header
must be local, every piece of data goes through ``html.escape``. SQLite objects belong to one
thread, so every Host call runs on ONE worker thread (``UiApp.call``): requests are serialised.

Replay determinism: the recorded runs were auto-approved ``delay_hours`` after each request,
and the planner's state card holds the simulated time. So an approve or reject first moves the
clock to ``requested_at + delay_hours`` (if that is still ahead), then decides. That is the
presenter's "review time", shown honestly on the card.
"""

from __future__ import annotations

import json
import re
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar
from urllib.parse import urlsplit

from keystone_agent.config import active_profile
from keystone_agent.harness.scenario import load_scenario
from keystone_agent.host import Host
from keystone_agent.llm.gateway import LLMUnavailable, ReplayMiss
from keystone_agent.plain import prose
from keystone_agent.runtime.ledger import EventKind
from keystone_agent.story import _CSS, YOU, _chips, build_story, e, live_data

__all__ = ["UiApp", "make_server"]

MAX_BODY = 64 * 1024
MAIN_JOBS = {  # id -> (title, one line)
    "A3": ("Chase late submittals",
           "Find the submittals that threaten the schedule and chase the vendors."),
    "G-po-ack": ("Get purchase orders acknowledged",
                 "Make sure every vendor confirms their purchase order and ship date."),
    "C2-procure-switchgear": ("Buy the 480 V switchgear",
                              "Collect bids, check them against the spec and place the order."),
    "C2-procure-disagreement": ("Buy switchgear when the cheapest bid fails the spec",
                                "The cheapest bid does not meet the spec: watch it say so."),
}
_REJECTED = "You rejected it. The agent stopped here and recorded your reason."
_NOT_RECORDED = "This step was not recorded. Restart the app with --mode live --profile {profile}."
_MONEY = re.compile(r"\$[\d,]+(?:\.\d{2})?")


class UiError(Exception):
    """A problem the presenter can read: shown as plain text, HTTP 400."""


def _clock(dt: datetime) -> str:
    return f"{dt:%a %d %b %Y, %H:%M}"


class UiApp:
    def __init__(self, host: Host) -> None:
        self.host = host
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="keystone-ui")
        self.scenario_id = ""
        self.started = False
        self.goal = ""
        self.timeout = 600.0  # seconds one click may take (a live model call can hang)
        self.rejected = self.halted = False
        self.notice = ""
        self._busy = 0
        self._snap: dict = {"loaded": False, "started": False, "cards": [], "approvals": [],
                            "finished": False, "can_step": False}
        self._cache: dict[str, dict] = {}

    def call(self, fn):
        """Run ``fn`` on the worker thread (the only one that touches the Host) and wait."""
        def job():
            self._busy += 1
            try:
                return fn()
            finally:
                self._busy -= 1

        try:
            return self._worker.submit(job).result(self.timeout)
        except FutureTimeout:
            raise UiError("That is taking too long. The model may be stuck; wait a little, "
                          "then press Start again if nothing changes.") from None

    def peek(self) -> dict:
        """The state; while a click is still running, the last finished snapshot (never blocks)."""
        if self._busy:
            return {**self._snap, "busy": True}
        return self.call(self.state)

    def close(self) -> None:
        self.call(self.host.close)
        self._worker.shutdown()

    # ---- scenarios ------------------------------------------------------------------

    def _catalog(self) -> dict[str, dict]:
        if not self._cache:
            for sid, path in self.host._scenarios().items():
                sc = load_scenario(path)
                title, blurb = MAIN_JOBS.get(sid, (sid, "Not part of the main demo."))
                cassette = self.host.repo_root / self.host.config.cassette_path(sid)
                self._cache[sid] = {
                    "id": sid, "title": title, "blurb": blurb, "goal": " ".join(sc.job.split()),
                    "main": sid in MAIN_JOBS,
                    "available": self.host.mode != "replay" or cassette.is_file(),
                    "delay_hours": sc.approvals.delay_hours,
                }
        return self._cache

    def scenarios(self) -> dict:
        jobs = list(self._catalog().values())
        jobs.sort(key=lambda j: (not j["main"], list(MAIN_JOBS).index(j["id"]) if j["main"] else 0, j["id"]))
        return {"mode": self.host.mode, "scenarios": jobs}

    # ---- actions ---------------------------------------------------------------------

    def load(self, body: dict) -> dict:
        sid = str(body.get("scenario", ""))
        if sid not in self._catalog():
            raise UiError("I do not know that job.")
        if not self._catalog()[sid]["available"]:
            raise UiError(f"This job was never recorded. Restart the app with --mode live --profile {active_profile()}.")
        self.scenario_id, self.started = "", False  # half a load must not leave a half state
        self.host.load_scenario(sid, auto_approve=False)
        self.scenario_id, self.started = sid, False
        self.rejected = self.halted = False
        self.notice = ""
        self.goal = self._catalog()[sid]["goal"]
        return self.state()

    def start(self, body: dict) -> dict:
        self._need_loaded()
        if self.started:
            raise UiError("The job already started. Use Start again for a fresh run.")
        goal = " ".join(str(body.get("goal") or self.goal).split())
        if not goal:
            raise UiError("Please type what the agent should do.")
        if len(goal) > 2000:
            raise UiError("That goal is too long.")
        self.started = True  # even when the first wake fails the job exists
        self._run(lambda: self.host.start_job(goal))
        return self.state()

    def step(self, _body: dict) -> dict:
        self._need_running()
        self._need_no_approvals("Decide the open approval first.")
        self._run(self.host.step)
        return self.state()

    def run_until_needed(self, _body: dict) -> dict:
        self._need_running()
        self._need_no_approvals("Decide the open approval first.")
        self._run(lambda: self.host.advance(until_quiet=True))
        return self.state()

    def _decide(self, body: dict, approve: bool) -> dict:
        self._need_running()
        aid = str(body.get("approval_id", ""))
        view = next((a for a in self.host.approvals() if a["approval_id"] == aid), None)
        if view is None:
            raise UiError("That approval is not waiting any more.")
        note = str(body.get("note", "")).strip()[:500]
        if not approve and not note:
            raise UiError("Please say why you are rejecting it.")
        review_at = self._review_time(aid)

        def go() -> None:
            sim = self.host.sim
            if review_at > sim.clock.now():  # replay determinism: see the module docstring
                sim.step_until(review_at)
            if approve:
                self.host.approve(aid, by=YOU)
            else:
                self.host.reject(aid, note, by=YOU)
                self.rejected = True
                self.host.step()  # let the agent react now; a replay may have nothing recorded for it

        self._run(go)
        return self.state()

    def approve(self, body: dict) -> dict:
        return self._decide(body, True)

    def reject(self, body: dict) -> dict:
        return self._decide(body, False)

    def crash(self, _body: dict) -> dict:
        self._need_running()
        self._need_no_approvals("Decide the open approval first, then simulate the crash.")
        self._run(self.host.kill_and_restart)
        return self.state()

    # ---- helpers ---------------------------------------------------------------------

    def _need_loaded(self) -> None:
        if not self.scenario_id:
            raise UiError("Pick a job first.")

    def _need_running(self) -> None:
        self._need_loaded()
        if not self.started:
            raise UiError("Press Start first.")

    def _need_no_approvals(self, msg: str) -> None:
        if self.host.approvals():
            raise UiError(msg)

    def _run(self, fn) -> None:
        try:
            fn()
        except ReplayMiss:
            if self.rejected:  # a rejection is a path no recording holds: end it kindly
                self.halted, self.notice = True, _REJECTED
                return
            raise UiError(_NOT_RECORDED.format(profile=active_profile())) from None
        except LLMUnavailable:
            raise UiError("The model could not be reached. Check the key and the network, "
                          "then press the button again.") from None

    def _review_time(self, approval_id: str) -> datetime:
        sim = self.host.sim
        asked = next(
            ev.sim_time for ev in sim.ledger.events(sim.job_id)
            if ev.kind is EventKind.approval_requested and ev.payload.get("approval_id") == approval_id
        )
        return asked + timedelta(hours=sim.scenario.approvals.delay_hours)

    def _party(self, pid: str | None) -> tuple[str, str]:
        p = self.host.sim.store.get("party", pid or "") or {}
        return str(p.get("name") or pid or "someone"), str(p.get("org") or "")

    def _approval_html(self, a: dict) -> str:
        name, org = self._party(a["target"].get("party_id"))
        subject, body = a.get("subject") or "", a.get("body") or ""
        order = a["step_id"].startswith("order") or "purchase order" in subject.lower()
        if order:
            money = _MONEY.search(body)
            head = f"Place a purchase order with {org or name}" + (f": {money.group(0)}" if money else "")
        else:
            head = f"Send this email to {name}" + (f" at {org}" if org else "")
        ids = ", ".join(a.get("about") or [])
        if a["type"] == "approve_plan":
            head, subject, body = "Approve this plan", "", str(a.get("plan") or "")
        return (
            f"<h3>{e(head)}</h3><p class=subj>{e(subject)}</p><blockquote>{e(body)}</blockquote>"
            f"<p class=why>Why: {e(a.get('rationale'))}</p>"
            f"<p class=dim>about {e(ids)} &middot; request {e(a['approval_id'])}</p>"
            f"<p class=dim>Reviewing takes {self.host.sim.scenario.approvals.delay_hours:g} simulated "
            f"hours: the clock moves to {e(_clock(self._review_time(a['approval_id'])))} when you decide.</p>"
        )

    def _report_html(self) -> str:
        r = self.host.report()
        if not r:
            return ""
        parties = {p["id"]: p for p in self.host.sim.store.query("party")}
        lines = "".join(f"<li>{e(prose(ln.get('text')))}{_chips(ln.get('evidence'), parties)}</li>"
                        for ln in r.get("lines", []))
        risk = f"<p class=no>At risk: {e(', '.join(r['at_risk']))}</p>" if r.get("at_risk") else ""
        return f"<ul class=lines>{lines}</ul>{risk}"

    def state(self) -> dict:
        if not self.scenario_id:
            return self._snap_set({"loaded": False, "started": False, "cards": [], "approvals": [],
                                   "finished": False, "can_step": False})
        sim = self.host.sim
        out = {"loaded": True, "started": self.started, "scenario": self.scenario_id,
               "title": self._catalog()[self.scenario_id]["title"], "goal": self.goal,
               "sim_time": _clock(sim.clock.now()), "cards": [], "last_seq": 0,
               "approvals": [], "finished": False, "report_html": "", "can_step": False}
        if not self.started:
            return self._snap_set(out)
        cards: list[str] = []
        day = None
        for d, html in build_story(live_data(sim), include_report=False)["steps"]:
            if d != day:
                day = d
                cards.append(f'<h2 class="day">{e(d)}</h2>')
            cards.append(html)
        events = sim.ledger.events(sim.job_id)
        approvals = self.host.approvals()
        nxt = sim.clock.next_at()
        finished = sim.finished()
        out.update(
            cards=cards, last_seq=events[-1].seq if events else 0,
            approvals=[{"id": a["approval_id"], "html": self._approval_html(a)} for a in approvals],
            finished=finished, report_html=self._report_html() if finished else "",
            can_step=(not approvals and not finished and not self.halted
                      and nxt is not None and nxt <= sim.end),
            stopped=sim.last_stop, restarts=sim.restarts, notice=self.notice,
        )
        if self.rejected and not out["can_step"] and not approvals and not finished:
            out["notice"] = _REJECTED  # nothing left for the agent to do after a "no"
        return self._snap_set(out)

    def _snap_set(self, out: dict) -> dict:
        self._snap = out
        return out

    ROUTES_POST: ClassVar[dict[str, str]] = {
        "/api/load": "load", "/api/start": "start", "/api/step": "step",
        "/api/run": "run_until_needed", "/api/approve": "approve", "/api/reject": "reject",
        "/api/crash": "crash",
    }


def make_server(app: UiApp, port: int = 8765) -> ThreadingHTTPServer:
    """An HTTP server on 127.0.0.1 (port 0 picks a free one); call ``serve_forever``."""

    class Handler(BaseHTTPRequestHandler):
        server_version = "keystone-ui"

        def log_message(self, *_args) -> None:  # quiet
            pass

        def _send(self, code: int, payload: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                "connect-src 'self'; base-uri 'none'; form-action 'none'",
            )
            self.end_headers()
            self.wfile.write(payload)

        def _linger(self) -> None:
            """Half-close, then drain a bounded amount: closing with unread request bytes
            makes Windows send RST, which can destroy the response already written."""
            try:
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(1)
                end, left = time.monotonic() + 1, MAX_BODY
                while left > 0 and time.monotonic() < end:
                    chunk = self.connection.recv(min(left, 8192))
                    if not chunk:
                        break
                    left -= len(chunk)
            except OSError:
                pass

        def _json(self, code: int, data: dict) -> None:
            self._send(code, json.dumps(data).encode(), "application/json; charset=utf-8")

        def _local(self) -> bool:  # blocks DNS-rebinding: the Host header must be this server
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            return host in ("127.0.0.1", "localhost")

        def _guard(self, fn) -> None:
            try:
                self._json(200, fn())
            except (UiError, ValueError) as err:
                self._json(400, {"error": str(err)})
            except Exception as err:  # noqa: BLE001  never a traceback to the page
                print(f"keystone ui: {type(err).__name__}: {err}", file=sys.stderr)
                self._json(400, {"error": "Something went wrong. Press Start again."})

        def do_GET(self) -> None:
            if not self._local():
                return self._json(400, {"error": "Bad host."})
            path = urlsplit(self.path).path
            if path == "/":
                return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            if path == "/api/scenarios":
                return self._guard(lambda: app.call(app.scenarios))
            if path == "/api/state":
                return self._guard(app.peek)
            self._json(404, {"error": "Not found."})

        def do_POST(self) -> None:
            try:
                size = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                size = -1
            raw = self.rfile.read(size) if 0 < size <= MAX_BODY else b""  # read it all, so a
            # refusal below never resets the connection under a client that is still sending
            oversize = size < 0 or size > MAX_BODY  # the unread body can RST the reply: linger on any refusal

            def refuse(code: int, message: str) -> None:
                self._json(code, {"error": message})
                if oversize:
                    self._linger()

            if not self._local():
                return refuse(400, "Bad host.")
            method = app.ROUTES_POST.get(urlsplit(self.path).path)
            if method is None:
                return refuse(404, "Not found.")
            if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
                return refuse(400, "JSON only.")
            if oversize:
                return refuse(400, "That request is too large.")
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self._json(400, {"error": "That request is not valid JSON."})
            if not isinstance(body, dict):
                return self._json(400, {"error": "That request is not a JSON object."})
            self._guard(lambda: app.call(lambda: getattr(app, method)(body)))

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server


_UI_CSS = """
body{font-size:20px;overflow-wrap:anywhere}header,main{max-width:1100px;margin:0 auto;padding:0 24px}
header{display:flex;align-items:center;gap:18px;flex-wrap:wrap;padding-top:20px}
header h1{font-size:28px;margin:0;flex:1}.clock{font-size:26px;font-weight:700;color:var(--teal)}
.mode{border:1px solid var(--line);border-radius:14px;padding:2px 12px;font-size:14px;color:var(--dim)}
.btn{font-size:21px;font-weight:600;padding:14px 26px;border-radius:12px;border:1px solid var(--line);
background:var(--panel);color:var(--fg);cursor:pointer;margin:6px 10px 6px 0}
.btn:hover:not(:disabled){border-color:var(--blue)}.btn:disabled{opacity:.35;cursor:not-allowed}
.btn.go{background:#1f6feb;border-color:#1f6feb}.btn.ok{background:#238636;border-color:#238636}
.btn.stop{background:#8e1519;border-color:#8e1519}.btn.small{font-size:16px;padding:8px 16px}
.picks{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:16px;margin:20px 0}
.pick{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:18px 22px;
cursor:pointer;text-align:left;color:var(--fg);font:inherit}.pick:hover:not(:disabled){border-color:var(--blue)}
.pick b{display:block;font-size:24px;margin-bottom:4px}.pick:disabled{opacity:.4;cursor:not-allowed}
textarea,input{width:100%;background:#0d1117;color:var(--fg);border:1px solid var(--line);
border-radius:10px;padding:12px;font:inherit;font-size:19px}
.bar{position:sticky;top:0;z-index:5;background:var(--bg);padding:10px 0;border-bottom:1px solid var(--line)}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:16px 22px;margin:16px 0}
.ask{border:2px solid var(--amber)}.ask h2{color:var(--amber);margin:0 0 6px}
.done{border:2px solid var(--green)}.done h2{color:var(--green);margin:0 0 6px}
.err{border:2px solid var(--red);color:#ffb4b4}#notice{border-color:var(--amber);color:var(--amber)}.why{color:var(--dim);font-size:17px}
.note{color:var(--amber);font-size:16px}.hide{display:none!important}
.card.new{animation:in .5s ease}@keyframes in{from{opacity:0;transform:translateY(14px)}}
h2.day{font-size:20px;color:var(--dim);border-bottom:1px solid var(--line);margin:30px 0 10px}
.rej{display:flex;gap:10px;align-items:center;margin-top:8px}.rej input{flex:1}
.step-wait{color:var(--dim)}footer{height:80px}
"""

_UI_JS = """
(function(){
var $=function(i){return document.getElementById(i)},busy=false,S={},mode='replay',shown=[],
  queue=[],timer=null;
function revealing(){return queue.length>0}
function api(path,body){
  if(busy||revealing())return;busy=true;paint();$('err').classList.add('hide');
  var o=body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(body)};
  return fetch(path,o).then(function(r){return r.json().then(function(j){return[r.ok,j]})})
   .then(function(x){busy=false;if(!x[0]){err(x[1].error||'Something went wrong.');paint();
     return fetch('/api/state').then(function(r){return r.json()}).then(show)}show(x[1])})
   .catch(function(){busy=false;err('Lost contact with the app. Is it still running?');paint()});
}
function err(m){var b=$('err');b.textContent=m;b.classList.remove('hide')}
function add(html){var d=document.createElement('div');d.innerHTML=html;var n=d.firstChild;
  if(n.classList)n.classList.add('new');$('feed').appendChild(n);shown.push(html);
  window.scrollTo({top:document.body.scrollHeight,behavior:'smooth'})}
function tick(){if(queue.length)add(queue.shift());if(!queue.length){clearInterval(timer);timer=null;settle()}}
function skip(){while(queue.length)add(queue.shift());if(timer){clearInterval(timer);timer=null}settle()}
function show(s){
  if(s.error){err(s.error);return}
  S=s;var f=$('feed');
  if(timer){clearInterval(timer);timer=null}queue=[];
  if(!s.loaded||!s.started||s.cards.length<shown.length){f.innerHTML='';shown=[]}
  for(var i=0;i<shown.length;i++)if(shown[i]!==s.cards[i]){
    var d=document.createElement('div');d.innerHTML=s.cards[i];f.replaceChild(d.firstChild,f.children[i]);
    shown[i]=s.cards[i]}
  queue=s.cards.slice(shown.length);
  if(queue.length){tick();if(queue.length)timer=setInterval(tick,700)}else settle();
  paint()}
function settle(){
  var ap=$('asks');ap.innerHTML='';
  (S.approvals||[]).forEach(function(a){var d=document.createElement('div');d.className='panel ask';
    d.innerHTML='<h2>Waiting for you</h2>'+a.html+
     '<button class="btn ok" data-ok="'+a.id+'">Approve</button>'+
     '<button class="btn stop" data-no="'+a.id+'">Reject</button>'+
     '<div class="rej hide"><input maxlength=300 placeholder="Why are you rejecting it?">'+
     '<button class="btn stop small" data-send="'+a.id+'">Send rejection</button></div>';
    ap.appendChild(d)});
  $('report').classList.toggle('hide',!S.finished);$('reportbody').innerHTML=S.report_html||'';
  $('notice').textContent=S.notice||'';$('notice').classList.toggle('hide',!S.notice);
  paint();
  if((S.approvals||[]).length||S.finished||S.notice)
    window.scrollTo({top:document.body.scrollHeight,behavior:'smooth'})}
function paint(){
  var L=S.loaded,St=S.started,ap=(S.approvals||[]).length>0,rv=revealing(),off=busy||rv;
  $('clock').textContent=L&&S.sim_time?S.sim_time:'';
  $('pick').classList.toggle('hide',!!L);$('setup').classList.toggle('hide',!L||St);
  $('bar').classList.toggle('hide',!St);$('title').textContent=L?S.title:'Keystone, live';
  $('start').disabled=off;
  $('next').disabled=off||!S.can_step;$('runq').disabled=off||!S.can_step;
  $('crash').disabled=off||!St||ap;$('again').disabled=busy;
  $('skip').classList.toggle('hide',!rv);
  $('wait').textContent=busy?'Working...':(rv?'':(ap?'Decide the approval below to carry on.':
    (S.finished?'The job is finished.':(St&&!S.can_step&&!S.notice?'Nothing more will happen by itself.':''))));
  var b=document.querySelectorAll('#asks .btn');for(var i=0;i<b.length;i++)b[i].disabled=off;
  $('edited').classList.toggle('hide',!(mode==='replay'&&L&&!St&&$('goal').value.trim()!==S.goal))}
document.addEventListener('click',function(ev){var t=ev.target.closest('button');if(!t)return;
  if(t.dataset.ok)api('/api/approve',{approval_id:t.dataset.ok});
  else if(t.dataset.no)t.parentNode.querySelector('.rej').classList.remove('hide');
  else if(t.dataset.send){var v=t.parentNode.querySelector('input').value;
    api('/api/reject',{approval_id:t.dataset.send,note:v})}
  else if(t.dataset.job){var r=api('/api/load',{scenario:t.dataset.job});
    if(r)r.then(function(){$('goal').value=S.goal||'';paint()})}});
$('start').onclick=function(){api('/api/start',{goal:$('goal').value})};
$('next').onclick=function(){api('/api/step',{})};
$('runq').onclick=function(){api('/api/run',{})};
$('crash').onclick=function(){api('/api/crash',{})};
$('skip').onclick=skip;
$('again').onclick=function(){skip();S={};shown=[];$('feed').innerHTML='';$('asks').innerHTML='';
  $('report').classList.add('hide');$('notice').classList.add('hide');paint();list()};
$('goal').oninput=paint;
function list(){fetch('/api/scenarios').then(function(r){return r.json()}).then(function(j){
  mode=j.mode;$('mode').textContent=j.mode==='replay'?'replay: recorded model answers':'mode: '+j.mode;
  var h=$('jobs'),m=$('more');h.innerHTML='';m.innerHTML='';
  j.scenarios.forEach(function(x){var b=document.createElement('button');b.className='pick';
    b.dataset.job=x.id;b.disabled=!x.available;var t=document.createElement('b');t.textContent=x.title;
    var p=document.createElement('span');p.className='dim';p.textContent=x.available?x.blurb:
      'Needs live mode: no recording.';b.appendChild(t);b.appendChild(p);(x.main?h:m).appendChild(b)});
  $('moreBox').classList.toggle('hide',!m.children.length)})}
list();paint();
fetch('/api/state').then(function(r){return r.json()}).then(function(s){
  if(s.loaded){show(s);$('goal').value=s.goal}});
})();
"""

PAGE = (
    "<!doctype html><html lang=en><head><meta charset=utf-8>"
    "<meta name=viewport content='width=device-width,initial-scale=1'>"
    f"<title>Keystone, live</title><style>{_CSS}{_UI_CSS}</style></head><body>"
    "<header><h1 id=title>Keystone, live</h1><span id=mode class=mode></span>"
    "<span id=clock class=clock></span></header><main>"
    "<div id=err class='panel err hide'></div>"
    "<section id=pick><h2>Pick a job for the agent</h2><div id=jobs class=picks></div>"
    "<div id=moreBox class=hide><details><summary class=dim>More jobs</summary>"
    "<div id=more class=picks></div></details></div></section>"
    "<section id=setup class='panel hide'><h2>What should the agent do?</h2>"
    "<textarea id=goal rows=4></textarea>"
    "<p id=edited class='note hide'>Replay only knows the recorded goal; an edited goal may need "
    "live mode.</p><button id=start class='btn go'>Start</button></section>"
    "<div id=bar class='bar hide'><button id=next class='btn go'>Next step</button>"
    "<button id=runq class=btn>Run until I'm needed</button>"
    "<button id=crash class='btn small'>Simulate a crash</button>"
    "<button id=again class='btn small'>Start again</button>"
    "<button id=skip class='btn small hide'>Skip: show everything now</button>"
    "<span id=wait class=step-wait></span></div>"
    "<div id=feed></div><div id=notice class='panel err hide'></div><div id=asks></div>"
    "<section id=report class='panel done hide'><h2>Final report</h2><div id=reportbody></div>"
    "<p class=dim>Every line points to the records it came from.</p></section>"
    "<footer></footer></main>"
    f"<script>{_UI_JS}</script></body></html>"
)

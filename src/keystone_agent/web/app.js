// Draws what the API says. No job, vendor, step or result is written here.
const $ = (id) => document.getElementById(id);

/** An element with text children: data is never parsed as HTML. */
function el(tag, props = {}, ...kids) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...kids.filter((k) => k !== null && k !== undefined));
  return node;
}

async function api(path, body) {
  let res;
  try {
    res = await fetch(`/api/${path}`, body === undefined ? {} : {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
  } catch {
    throw new Error("Keystone is not running. Start it again with “keystone ui”, then reload this page.");
  }
  let data;
  try { data = await res.json(); } catch { throw new Error("Keystone hit an error it did not expect. The terminal window shows it."); }
  if (!res.ok) throw Object.assign(new Error(data.error.message), { code: data.error.code });
  return data;
}

function problem(message) {
  $("problem").hidden = !message;
  $("problem").firstElementChild.textContent = message || "";
}
$("problem").lastElementChild.onclick = () => problem("");

const words = (s) => String(s).replaceAll("_", " ");
const plural = (n, one) => `${n} ${one}${n === 1 ? "" : "s"}`;
const noon = (iso) => new Date(`${iso.slice(0, 10)}T12:00:00`);
const WEEK = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTH = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const dayKey = (d) => // the same wording the story cards are grouped by
  `${WEEK[d.getDay()]} ${String(d.getDate()).padStart(2, "0")} ${MONTH[d.getMonth()]} ${d.getFullYear()}`;

/* ---------------- home ---------------- */
let setup = null;
let example = null;

const mode = () => document.querySelector("input[name=mode]:checked")?.value || "live";

function drawEngine() {
  const { planner, extractor } = setup.models;
  $("engine").textContent = setup.fake
    ? "Test mode: a scripted stand-in, not a real model"
    : planner === extractor ? `Model: ${planner}` : `Plans with ${planner}, reads mail with ${extractor}`;
}

function drawHome() {
  drawEngine();
  const r = setup.resumable;
  $("resume").hidden = !r;
  if (r) {
    $("resume").replaceChildren(
      el("p", {}, `A job is still open: ${r.goal}`),
      el("button", { className: "go", onclick: () => act("resume", {}) }, "Carry on with it"));
  }
  const chosen = $("project").value;
  $("project").replaceChildren(...setup.projects.map((p) => el("option", { value: p.id }, p.name)));
  if (chosen) $("project").value = chosen;
  if (!$("start").value) $("start").value = setup.examples[0]?.start ?? new Date().toISOString().slice(0, 10);
  drawExamples();
  drawChoice();
}

function drawExamples() {
  const find = $("find").value.trim().toLowerCase();
  const list = setup.examples
    .filter((x) => `${x.goal} ${x.id}`.toLowerCase().includes(find))
    .sort((a, b) => b.recorded - a.recorded);
  $("examples").replaceChildren(...list.map((x) => {
    const b = el("button", { type: "button", onclick: () => pick(x) }, x.goal,
      el("small", { className: x.recorded ? "rec" : "" }, x.recorded ? `${x.id}, recorded: needs no key` : x.id));
    b.setAttribute("aria-pressed", String(example?.id === x.id));
    return el("li", {}, b);
  }));
  if (!list.length) $("examples").append(el("li", { className: "note" }, "No example matches that."));
}
$("find").oninput = drawExamples;

function pick(x) {
  example = example?.id === x.id ? null : x;
  $("goal").value = example ? x.goal : "";
  document.querySelector(`input[value=${example?.recorded ? "replay" : "live"}]`).checked = true;
  drawExamples();
  drawChoice();
}

function drawChoice() {
  const changed = example && $("goal").value.trim() !== example.goal;
  const replayable = Boolean(example?.recorded && !changed);
  const [live, replay] = document.querySelectorAll("input[name=mode]");
  replay.disabled = !replayable;
  live.disabled = !setup.live_ready;
  if (!replay.checked || !replayable) live.checked = true;
  $("mode-live").textContent = setup.fake ? "The scripted stand-in, for testing"
    : setup.live_ready ? `The live model. Job text and the records it needs are sent to ${setup.sends_to.join(" and ")}.`
      : `The live model. It needs a key first: set ${setup.missing_keys.join(", ")} and start the app again.`;
  $("mode-replay").textContent = replayable
    ? "The recording. The engine runs for real and the model's answers come from an earlier run."
    : "The recording. Only for a recorded example, word for word.";
  $("own-fields").hidden = Boolean(example);
  $("example-note").hidden = !example;
  $("example-note").replaceChildren(`Runs in the world of example ${example?.id ?? ""}. `,
    el("a", { href: "#", onclick: (e) => { e.preventDefault(); pick(example); } }, "Write my own instead"));
  const p = setup.projects.find((x) => x.id === $("project").value);
  $("project-counts").hidden = Boolean(example);
  $("project-counts").textContent = p ? `Records in it: ${Object.entries(p.counts).map(([k, n]) => `${words(k)} ${n}`).join(", ")}.` : "";
  document.querySelector("#job-form .go").disabled = mode() === "live" && !setup.live_ready;
}
$("goal").oninput = drawChoice;
$("project").onchange = drawChoice;
for (const r of document.querySelectorAll("input[name=mode]")) r.onchange = drawChoice;

$("file").onchange = async () => {
  const file = $("file").files[0];
  if (!file) return;
  problem("");
  try {
    const out = await api("project", { filename: file.name, text: await file.text(), date_format: $("date-format").value });
    setup.projects = out.projects;
    if (example) pick(example);
    drawHome();
    $("project").value = out.id;
    drawChoice();
    $("goal").focus();
  } catch (e) { problem(e.message); }
  $("file").value = "";
};

$("job-form").onsubmit = (e) => {
  e.preventDefault();
  start(false);
};

async function start(force) {
  const body = { goal: $("goal").value, mode: mode(), force, example: example?.id,
    project: $("project").value, start: $("start").value, days: Number($("days").value) };
  try {
    problem("");
    show(await api("start", body));
  } catch (e) {
    if (e.code !== "unfinished") return problem(e.message);
    $("confirm").firstElementChild.textContent = e.message;
    $("confirm").onclose = () => { if ($("confirm").returnValue === "yes") start(true); };
    $("confirm").returnValue = "";
    $("confirm").showModal();
  }
}

/* ---------------- run ---------------- */
let state = null;
let timer = 0;
let drawn = []; // the card html on the page, to redraw only what changed

async function act(path, body) {
  problem("");
  try { show(await api(path, body)); return true; } catch (e) { problem(e.message); return false; }
}

function clearStory() {
  drawn = [];
  $("tab-story").replaceChildren();
}

function show(next) {
  state = next;
  clearTimeout(timer);
  const home = !state.run && !state.busy;
  if ($("run").hidden !== home) { clearStory(); scrollTo(0, 0); }
  $("home").hidden = !home;
  $("run").hidden = home;
  $("new-job").hidden = home;
  $("new-job").disabled = state.busy;
  if (state.error) problem(state.error.message);
  if (home) return refreshHome();
  drawRun(state.run ?? {});
  if (state.busy) timer = setTimeout(poll, 700);
}

async function poll() {
  try { show(await api("state")); } catch (e) { problem(e.message); timer = setTimeout(poll, 3000); }
}

async function refreshHome() {
  try {
    setup = await api("setup");
    drawHome();
  } catch (e) { problem(e.message); }
}

$("new-job").onclick = () => {
  clearTimeout(timer);
  $("run").hidden = $("new-job").hidden = true;
  $("home").hidden = false;
  clearStory();
  problem("");
  refreshHome();
};
$("continue").onclick = () => act("advance", {});
$("one-step").onclick = () => act("advance", { one_step: true });
$("crash").onclick = () => act("crash", {});
$("go-live").onclick = () => act("go-live", {});

function headline(r) {
  if (state.busy) return `${state.doing}… ${state.seconds} s`;
  if (state.error) return "Stopped. See the message above.";
  if (r.off_recording) return "The recording ran out. The live model can take it from here";
  const n = r.approvals?.length ?? 0;
  if (n) return `${plural(n, "thing")} ${n === 1 ? "waits" : "wait"} for your yes`;
  if (r.status === "failed") return "It could not finish this job";
  if (r.status === "done") return "The job is done";
  if (r.can_continue) return r.status === "blocked_on_human" ? "It asked you a question, and goes on meanwhile" : "Ready to carry on";
  if (r.finished) return "The days for this job have run out";
  return r.questions?.length ? "It needs a person to take it from here" : "Nothing more will happen by itself";
}

function drawRun(r) {
  document.body.classList.toggle("busy", state.busy);
  $("run-goal").textContent = r.goal ?? "";
  $("clock").textContent = r.sim_time ? `${dayKey(noon(r.sim_time))}, ${r.sim_time.slice(11, 16)}` : "";
  $("arch-text").textContent = headline(r);
  $("continue").disabled = $("one-step").disabled = state.busy || !r.can_continue;
  $("crash").disabled = state.busy || !r.status || r.finished;
  $("go-live").hidden = !(r.off_recording && r.mode === "replay");
  $("go-live").disabled = state.busy || !setup?.live_ready;
  drawArch(r);
  $("plan").replaceChildren(...(r.plan ?? []).map((s, i) => {
    const li = el("li", { className: s.state }, s.state === "asked" ? `${s.description} (asked, not confirmed)` : s.description);
    li.onmouseenter = () => hot(i, true);
    li.onmouseleave = () => hot(i, false);
    return li;
  }));
  drawUsage(r);
  drawDays(r);
  drawCards(r.cards ?? []);
  drawApprovals(r.approvals ?? []);
  drawQuestions(r.questions ?? []);
  drawReport(r.report);
  drawRefused(r.refusals ?? []);
  drawTrouble(r);
  if (!state.busy) drawTab();
}

/* The arch: one stone per plan step, left to right. The top stone is the person. */
function drawArch(r) {
  const plan = r.plan ?? [];
  const svg = (tag, attrs, text) => {
    const n = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (text !== undefined) n.textContent = text;
    return n;
  };
  const at = (deg, rad) => [320 - rad * Math.cos(deg * Math.PI / 180), 340 - rad * Math.sin(deg * Math.PI / 180)].map((x) => x.toFixed(1));
  const stone = (a, b, inner, outer) => `M${at(a, inner)}L${at(a, outer)}A${outer} ${outer} 0 0 1 ${at(b, outer)}L${at(b, inner)}A${inner} ${inner} 0 0 0 ${at(a, inner)}Z`;
  const left = Math.ceil(plan.length / 2);
  const parts = [];
  for (const [count, from, offset] of [[left, 0, 0], [plan.length - left, 102, left]]) {
    const n = count || 3;
    for (let i = 0; i < n; i++) {
      const step = count ? plan[offset + i] : null;
      const path = svg("path", { d: stone(from + (78 / n) * i + 0.8, from + (78 / n) * (i + 1) - 0.8, 208, 300), class: `s ${step ? step.state : "ghost"}` });
      if (step) { path.dataset.i = offset + i; path.append(svg("title", {}, step.description)); }
      parts.push(path);
    }
  }
  const waiting = r.approvals?.length ?? 0;
  const key = svg("path", { d: stone(79.5, 100.5, 196, 322), class: `key ${waiting ? "you" : r.status === "done" ? "set" : ""}` });
  key.append(svg("title", {}, waiting ? "Your decision" : "The keystone: nothing leaves without a person"));
  parts.push(key);
  if (waiting) parts.push(svg("text", { x: 320, y: 92 }, waiting));
  $("arch").replaceChildren(...parts);
}
const hot = (i, on) => $("arch").querySelector(`[data-i="${i}"]`)?.classList.toggle("hot", on);

function drawUsage(r) {
  const u = r.usage, c = r.counts;
  const rows = !u ? [] : [
    [c.sent, "sent"], [c.replies, "replies read"], [c.human, "approved by a person"], [c.restarts, "restarts"],
    [u.calls, "model calls"], [`${u.seconds} s`, "model time"], [u.tokens.toLocaleString("en-US"), "tokens"],
    [u.cost_usd === null ? null : `$${u.cost_usd}`, "cost"],
  ];
  $("usage").replaceChildren(...rows.filter(([n]) => n !== null).map(([n, t]) => el("div", {}, el("dt", {}, t), el("dd", {}, String(n)))));
}

function drawDays(r) {
  if (!r.start) return $("days-strip").replaceChildren();
  const busyDays = new Set((r.cards ?? []).map((c) => c.day));
  const now = noon(r.sim_time), end = noon(r.end), d = noon(r.start);
  const fortnight = noon(r.start);
  fortnight.setDate(fortnight.getDate() + 13);
  const last = new Date(Math.max(now, Math.min(end, fortnight)));
  const out = [];
  for (; d <= last; d.setDate(d.getDate() + 1)) {
    const key = dayKey(d);
    const b = el("button", { disabled: !busyDays.has(key), onclick: () => showDay(key) }, el("small", {}, WEEK[d.getDay()]), el("b", {}, String(d.getDate())));
    b.setAttribute("aria-label", key);
    if (key === dayKey(now)) { b.className = "today"; b.setAttribute("aria-current", "date"); } else if (busyDays.has(key)) b.className = "work-done";
    out.push(b);
  }
  $("days-strip").replaceChildren(...out);
}

function showDay(key) {
  selectTab("story");
  document.querySelector(`.day[data-day="${key}"]`)?.scrollIntoView({ behavior: "smooth" });
}

/** Cards are HTML from the server's story renderer, which escapes every piece of data. */
function drawCards(cards) {
  const box = $("tab-story");
  const flat = [];
  let current = null;
  for (const c of cards) {
    if (c.day !== current) flat.push({ heading: current = c.day });
    flat.push(c);
  }
  const first = drawn.length === 0;
  flat.forEach((c, i) => {
    const sig = c.heading ?? c.html;
    if (drawn[i] === sig) return;
    let node;
    if (c.heading) {
      node = el("h2", { className: "day" }, c.heading);
      node.dataset.day = c.heading;
    } else {
      node = el("template", { innerHTML: c.html }).content.firstElementChild;
      if (c.ref) node.append(el("button", { className: "why", onclick: () => why(c.ref) }, "Why?"));
      if (!first) node.classList.add("fresh");
    }
    if (box.children[i]) box.children[i].replaceWith(node); else box.append(node);
    drawn[i] = sig;
  });
  while (box.children.length > flat.length) box.lastElementChild.remove();
  drawn.length = flat.length;
}

/* what waits for a person */
const ASKS = {
  send_email: ["Send this email?", "Approve and send"], issue_po: ["Issue this purchase order?", "Approve and issue"],
  approve_plan: ["Follow this plan?", "Approve the plan"], schedule_meeting: ["Book this meeting?", "Approve and book"],
};

function drawApprovals(list) {
  const box = $("approvals");
  const sig = JSON.stringify([list, state.busy]);
  if (box.dataset.sig === sig) return; // keep a half-written reason on the page
  box.dataset.sig = sig;
  box.replaceChildren(...(list.length ? [el("h2", {}, "Waiting for your yes")] : []), ...list.map(letter));
}

/** The last day each item can still move without making the project late. */
const lastSafe = (x) => x.last_safe.map((s) => el("p", { className: s.days_left < 1 ? "when now" : "when" }, s.text));

function letter(a) {
  const [title, yes] = ASKS[a.type] ?? [`Allow this: ${words(a.type)}?`, "Approve"];
  const decide = (approve, note) => act("decide", { approval_id: a.approval_id, digest: a.digest, approve, note });
  const acts = el("div", { className: "acts" },
    el("button", { className: "go", disabled: state.busy, onclick: () => decide(true) }, yes),
    el("button", { className: "quiet", disabled: state.busy, onclick: () => {
      const note = el("input", { required: true, maxLength: 500, placeholder: "Why not?" });
      note.setAttribute("aria-label", "Why are you rejecting it?");
      acts.replaceChildren(el("form", { onsubmit: (e) => { e.preventDefault(); decide(false, note.value); } }, note, el("button", { className: "quiet" }, "Reject")));
      note.focus();
    } }, "Reject"),
    el("button", { className: "link", disabled: state.busy, onclick: () => why(a.approval_id) }, "Why?"));
  // every field the engine sent that has no place of its own above: the yes must cover all of it
  const shown = ["approval_id", "key", "type", "target", "step_id", "status", "rationale", "digest", "subject", "body", "about", "to", "last_safe"];
  const rest = Object.fromEntries(Object.entries(a).filter(([k, v]) => !shown.includes(k) && v !== null && v !== undefined));
  return el("article", { className: "letter" }, el("h3", {}, title),
    a.to ? el("p", { className: "to" }, `To ${a.to.name}, ${a.to.org} (${a.to.email})`) : null,
    ...lastSafe(a),
    a.subject ? el("p", { className: "subject" }, a.subject) : null,
    a.body ? el("div", { className: "body" }, a.body) : null,
    Object.keys(rest).length ? facts(rest) : null,
    a.rationale ? el("p", { className: "reason" }, a.rationale) : null, acts);
}

function drawQuestions(list) {
  const box = $("questions");
  const sig = JSON.stringify([list, state.busy]);
  if (box.dataset.sig === sig) return; // keep a half-written answer on the page
  box.dataset.sig = sig;
  box.replaceChildren(...(list.length ? [el("h2", {}, "It asked a person")] : []), ...list.map((q) =>
    el("article", { className: "question" }, el("p", {}, q.question), ...lastSafe(q),
      ...(q.answer ? [el("p", { className: "sources" }, `${q.answer.by} answered: ${q.answer.answer}`)] : answerForm(q)))));
}

function answerForm(q) {
  const send = (answer) => act("answer", { ref: q.ref, answer });
  const text = el("input", { required: true, maxLength: 1000, placeholder: "Or write your answer" });
  text.setAttribute("aria-label", "Your answer");
  return [
    el("div", { className: "acts" }, ...(q.options ?? []).map((o) =>
      el("button", { className: "quiet", disabled: state.busy, onclick: () => send(words(o)) }, words(o)))),
    el("form", { className: "acts", onsubmit: (e) => { e.preventDefault(); send(text.value); } }, text,
      el("button", { className: "quiet", disabled: state.busy }, "Answer")),
    el("p", { className: "note" }, q.acts ? "Keystone reads your answer when you press Continue."
      : "Your answer goes in the record. Keystone does not act on it."),
  ];
}

function drawReport(rep) {
  $("report").className = "report";
  if (!rep) return $("report").replaceChildren();
  $("report").replaceChildren(el("h2", {}, "Its report"),
    ...(rep.at_risk?.length ? [el("p", { className: "risk" }, `Schedule at risk: ${rep.at_risk.join(", ")}`)] : []),
    ...(rep.lines?.length ? [] : [el("p", { className: "note" }, "It finished with nothing to report. The steps it took are under What happened.")]),
    el("ul", {}, ...(rep.lines ?? []).map((l) => el("li", {}, l.text,
      l.evidence?.length ? el("p", { className: "sources" }, `Source: ${l.evidence.map((x) => x.id).join(", ")}`) : null))));
}

function drawRefused(list) {
  $("refused-n").textContent = list.length ? `(${list.length})` : "";
  $("tab-refused").replaceChildren(...(list.length ? list.map((x) => el("article", { className: "card bad" },
    el("h3", {}, words(x.reason)), el("p", {}, x.summary)))
    : [el("p", { className: "note" }, "Nothing refused so far. Anything Keystone blocks or will not act on is listed here.")]));
}

/* tabs that read the databases */
let tab = "story";
for (const b of document.querySelectorAll("[data-tab]")) b.onclick = () => selectTab(b.dataset.tab);
function selectTab(name) {
  tab = name;
  for (const b of document.querySelectorAll("[data-tab]")) b.setAttribute("aria-selected", String(b.dataset.tab === name));
  for (const t of ["story", "records", "refused", "proof", "ledger"]) $(`tab-${t}`).hidden = t !== name;
  drawTab();
}

async function drawTab() {
  if (!state?.run?.status) return;
  try {
    if (tab === "records") drawRecords(await api("records"));
    if (tab === "proof") drawProof(await api("receipt"));
    if (tab === "ledger") {
      $("tab-ledger").replaceChildren(...(await api("ledger")).map((e) => el("details", {},
        el("summary", {}, el("span", {}, `#${e.seq}`), words(e.kind)), el("pre", {}, JSON.stringify(e.payload, null, 2)))));
    }
  } catch (e) { problem(e.message); }
}

function drawProof(r) {
  $("tab-proof").replaceChildren(
    el("p", { className: "note" }, "Checked again from the raw records just now. The agent's own word is not used."),
    ...r.checks.map((c) => el("article", { className: c.problems.length ? "card bad" : "card" },
      el("h3", {}, c.check), el("p", {}, c.problems.length ? c.problems.join("; ") : "Yes"))),
    el("h2", {}, "What this job did"),
    el("div", { className: "sheet" }, el("table", {}, el("tbody", {}, ...Object.entries(r.did).map(([k, v]) =>
      el("tr", {}, el("th", {}, words(k)), el("td", {}, v && typeof v === "object" && !Array.isArray(v)
        ? Object.entries(v).map(([id, n]) => `${id}: ${n}`).join(", ") || "none" : cell(v))))))),
    el("h2", {}, "Seal"),
    el("p", { className: "note" }, "One number made from the whole history up to now. Keep a copy somewhere else. If anyone edits that history later, it no longer matches."),
    el("pre", {}, r.seal.sha256));
}

function cell(v) {
  if (v === null || v === undefined) return "";
  if (Array.isArray(v) && v.every((x) => typeof x !== "object")) return v.join(", ");
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}

function drawRecords(tables) {
  $("tab-records").replaceChildren(...Object.entries(tables).flatMap(([name, rows]) => {
    const cols = [...new Set(rows.flatMap((r) => Object.keys(r)))].filter((c) => rows.some((r) => cell(r[c]) !== ""));
    return [el("h2", {}, `${words(name)} (${rows.length})`), el("div", { className: "sheet" }, el("table", {},
      el("thead", {}, el("tr", {}, ...cols.map((c) => el("th", {}, words(c))))),
      el("tbody", {}, ...rows.map((r) => el("tr", {}, ...cols.map((c) => el("td", {}, cell(r[c]))))))))];
  }));
}

/* why */
function facts(value) {
  if (Array.isArray(value)) {
    return value.every((v) => v === null || typeof v !== "object") ? value.join(", ") : el("div", {}, ...value.map(facts));
  }
  if (value === null || typeof value !== "object") return String(value);
  const rows = Object.entries(value).filter(([k, v]) => v !== null && v !== "" && !(Array.isArray(v) && !v.length) && !/sha256|digest/.test(k));
  return el("dl", { className: "facts" }, ...rows.flatMap(([k, v]) => [el("dt", {}, words(k)), el("dd", {}, facts(v))]));
}

async function why(ref) {
  try {
    $("why-body").replaceChildren(facts(await api(`explain?ref=${encodeURIComponent(ref)}`)));
    $("why").showModal();
  } catch (e) { problem(e.message); }
}

/* trouble */
let tables = {};
let tablesOf = "";
async function drawTrouble(r) {
  const live = r.mode !== "replay";
  $("inject-form").hidden = !live;
  $("inject-off").hidden = live;
  $("inject-form").lastElementChild.disabled = state.busy || !r.status || r.finished;
  const run = JSON.stringify([r.id, r.project, r.start, r.goal]);
  if (!live || state.busy || !r.status || tablesOf === run) return;
  tablesOf = run;
  try {
    tables = await api("records");
    drawInject();
  } catch (e) { tablesOf = ""; problem(e.message); }
}

function drawInject() {
  const choose = (name, label, rows, text) => el("label", {}, label, el("select", { name, required: true }, ...rows.map((x) => el("option", { value: x.id ?? x }, text(x)))));
  const input = (name, label, props) => el("label", {}, label, el("input", { name, required: true, ...props }));
  const fields = {
    vendor_reply: () => [choose("party_id", "From", (tables.party ?? []).filter((p) => p.role === "vendor"), (p) => `${p.name}, ${p.org}`),
      el("label", {}, "Their message", el("textarea", { name: "body", rows: 4, required: true, maxLength: 4000 }))],
    date_slip: () => [choose("submittal_id", "Submittal", tables.submittal ?? [], (s) => s.id), input("new_date", "New date", { type: "date" })],
    tool_outage: () => [choose("tool", "Tool", setup.tools, words), input("hours", "For how many hours", { type: "number", min: 1, max: 720, value: 6 })],
  };
  $("inject-fields").replaceChildren(...fields[$("inject-kind").value]());
}
$("inject-kind").onchange = drawInject;
$("inject-form").onsubmit = async (e) => {
  e.preventDefault();
  const body = { kind: $("inject-kind").value, ...Object.fromEntries(new FormData(e.target)) };
  if (body.hours) body.hours = Number(body.hours);
  if (await act("inject", body)) for (const t of e.target.querySelectorAll("textarea")) t.value = "";
};

/* go */
(async () => {
  try {
    setup = await api("setup");
    drawEngine();
    show(await api("state"));
  } catch (e) { problem(e.message); }
})();

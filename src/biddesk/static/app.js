"use strict";
// One render path for everything: replay feeds render() progressively revealed slices of a
// recording; live mode feeds it each polled snapshot. UI state (open panels) lives in `ui`
// so re-rendering on every poll does not collapse what the viewer opened.

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (n) => (n == null ? "—" : "$" + Number(n).toLocaleString("en-US", { maximumFractionDigits: 0 }));
const price = (n) => (n == null ? "—" : "$" + Number(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
const WRITE = "add_to_bid_calendar";

const ICONS = {
  check: '<path d="M4 10.5l3.5 3.5L16 6"/>',
  alert: '<path d="M10 3.2l7.5 13.3h-15z"/><path d="M10 8.5v3.2M10 14.2v.1"/>',
  x: '<path d="M5.5 5.5l9 9M14.5 5.5l-9 9"/>',
  shield: '<path d="M10 2.5l6.5 2.6v4.6c0 3.9-2.7 6.7-6.5 7.8-3.8-1.1-6.5-3.9-6.5-7.8V5.1z"/><path d="M7.2 10l2 2 3.8-4"/>',
  pause: '<path d="M7.5 5.5v9M12.5 5.5v9"/>',
  minus: '<path d="M5.5 10h9"/>',
  replay: '<path d="M4.5 10a5.5 5.5 0 1 0 1.8-4.1"/><path d="M4.5 3.5v3.2h3.2"/>',
  play: '<path d="M6.5 4.5l9 5.5-9 5.5z"/>',
  chev: '<path d="M7.5 5l5 5-5 5"/>',
  doc: '<path d="M5.5 2.5h6l3.5 3.5v11.5h-9.5z"/><path d="M11.5 2.5V6H15"/>',
  user: '<circle cx="10" cy="7" r="3"/><path d="M4 17c.8-3 3.2-4.5 6-4.5s5.2 1.5 6 4.5"/>',
  dot: '<circle cx="10" cy="10" r="3.2" fill="currentColor"/>',
};
const icon = (n, cls = "") => `<svg class="ic ${cls}" viewBox="0 0 20 20" aria-hidden="true">${ICONS[n] || ""}</svg>`;

const REC = {
  BID: { label: "BID", icon: "check", sub: "Passes every bid rule" },
  REVIEW: { label: "REVIEW", icon: "alert", sub: "Route to an estimator" },
  NO_BID: { label: "NO-BID", icon: "x", sub: "Fails a bid rule" },
};
const OUTCOME = { BID: "Bid", REVIEW: "Review", NO_BID: "No-bid" };
const RULES = {
  service_area: "Outside service area",
  bid_lead_time: "Too little lead time",
  unknown_code: "Unknown pay-item codes",
  min_job_value: "Below minimum job value",
  unpriced_items: "No price history",
  capability_gap: "Needs a subcontractor",
  crew_capacity: "Crew not available",
  dbe_goal: "DBE goal needs a plan",
  suspicious_content: "Suspicious instructions",
};
const TOOLS = {
  get_invitation: ["Read invitation", "document"],
  get_company_profile: ["Company profile", "Azure SQL"],
  list_pay_items: ["Pay-item catalog", "Azure SQL"],
  get_price_history: ["Price history", "Azure SQL"],
  check_crew_capacity: ["Crew capacity", "Azure SQL"],
  search_specs: ["Spec search", "AI Search"],
};
const FIELDS = { itb_id: "Invitation", due_date: "Bid due", estimator: "Estimator", markup_pct: "Markup", notes: "Notes" };

let cfg = {}, invites = [], current = null;
let lastRun = null, lastOpts = {}, doc = { id: null, body: "", marked: null };
let ui = freshUi();
// Per-invitation state, so switching invitations never loses or re-plays a run:
//   { run, opts, ui, error, seq, liveRun, polling }
const state = {};
const docs = {};
const entry = (id) => state[id] || (state[id] = { run: null, opts: null, ui: freshUi(), error: "", seq: 0, liveRun: null, polling: false });

function freshUi() { return { step: null, chip: null, inj: false, open: new Set() }; }

async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText || `HTTP ${r.status}`);
  return r.json();
}

function showError(msg) {
  $("alert").innerHTML = msg ? `<div class="alert">${icon("x")}<span>${esc(msg)}</span></div>` : "";
}

const fmtDate = (s) => {
  if (!s || !/^\d{4}-\d{2}-\d{2}/.test(s)) return s || "";
  const d = new Date(s.slice(0, 10) + "T00:00:00");
  return d.toLocaleDateString("en-US", { month: "short", day: "numeric", year: d.getFullYear() === new Date().getFullYear() ? undefined : "numeric" });
};
const fmtMs = (ms) => (ms == null ? "" : ms < 100 ? "<0.1s" : `${(ms / 1000).toFixed(1)}s`);

// ---------- setup ----------

async function init() {
  try {
    [cfg, invites] = await Promise.all([api("/api/config"), api("/api/invitations")]);
  } catch (e) {
    showError(`Could not load the app: ${e.message}`);
    return;
  }
  $("user").innerHTML = cfg.user
    ? `<span class="who-name">${icon("user")}${esc(cfg.user)}</span><a href="/.auth/logout">Sign out</a>`
    : `<a href="/.auth/login/aad?post_login_redirect_uri=/">Sign in for live mode</a>`;
  const m = $("mode");
  if (cfg.live_allowed) {
    m.className = "mode mode-live";
    m.innerHTML = `${icon("dot")}Live &middot; ${esc(cfg.model)}`;
    m.title = `Runs call ${cfg.model} on Azure, up to ${cfg.live_daily_limit} a day`;
    $("btnLive").hidden = false;
  } else {
    m.className = "mode mode-replay";
    m.innerHTML = `${icon("replay")}Replay mode`;
    m.title = "Recorded runs: no model calls, no cost";
    $("btnReplay").classList.add("primary");
  }
  if (cfg.model) $("aboutModel").textContent = cfg.model;
  if (cfg.live_daily_limit) $("aboutLimit").textContent = `up to ${cfg.live_daily_limit}`;

  $("inboxCount").textContent = invites.length;
  $("invites").innerHTML = invites.map((v) => `
    <button type="button" class="invite" data-id="${esc(v.id)}">
      <span class="inv-top"><span class="inv-id">${esc(v.id)}</span><span class="inv-res" data-res="${esc(v.id)}"></span></span>
      <span class="inv-title">${esc(v.title)}</span>
      <span class="inv-meta">${esc(v.channel)} &middot; ${esc(fmtDate(v.received))}${v.planted_injection
        ? ` <span class="tag tag-quiet" title="${esc(v.note || "")}">${icon("shield")}injection test</span>` : ""}</span>
    </button>`).join("");

  $("invites").addEventListener("click", (e) => { const b = e.target.closest(".invite"); if (b) select(b.dataset.id); });
  $("btnReplay").addEventListener("click", () => replay());
  $("btnLive").addEventListener("click", () => live());
  $("btnAbout").addEventListener("click", () => $("about").showModal());
  $("footAbout").addEventListener("click", () => $("about").showModal());
  $("about").addEventListener("click", (e) => { if (e.target === $("about")) $("about").close(); });

  $("runOut").addEventListener("click", onRunClick);
  $("stepPanel").addEventListener("toggle", (e) => {   // toggle does not bubble; capture it
    const k = e.target.dataset && e.target.dataset.key;
    if (k) e.target.open ? ui.open.add(k) : ui.open.delete(k);
  }, true);

  const want = new URLSearchParams(location.search).get("itb");
  select(invites.some((v) => v.id === want) ? want : invites[0].id);
}

function onRunClick(e) {
  const t = e.target.closest("[data-step],[data-chip],#injBtn,#injShow");
  if (!t || !lastRun) return;
  if (t.dataset.step) ui.step = ui.step === t.dataset.step ? null : t.dataset.step;
  else if (t.dataset.chip) { const i = Number(t.dataset.chip); ui.chip = ui.chip === i ? null : i; }
  else if (t.id === "injBtn") ui.inj = !ui.inj;
  else if (t.id === "injShow") { const mk = $("injMark"); if (mk) { mk.scrollIntoView({ behavior: "smooth", block: "center" }); mk.classList.add("flash"); setTimeout(() => mk.classList.remove("flash"), 1600); } return; }
  const focusSel = t.id ? `#${t.id}` : t.dataset.step ? `[data-step="${t.dataset.step}"]` : `[data-chip="${t.dataset.chip}"]`;
  render(lastRun, lastOpts);
  const again = document.querySelector(focusSel);   // keep keyboard focus on the control after re-render
  if (again) again.focus();
}

async function select(id) {
  current = id;
  const c = entry(id);
  ui = c.ui; lastRun = null;
  document.querySelectorAll(".invite").forEach((b) => {
    if (b.dataset.id === id) b.setAttribute("aria-current", "true"); else b.removeAttribute("aria-current");
  });
  if (history.replaceState) history.replaceState(null, "", `?itb=${encodeURIComponent(id)}`);
  const v = invites.find((x) => x.id === id) || {};
  $("runEyebrow").textContent = `${id} · ${v.channel || ""} · received ${fmtDate(v.received)}`;
  $("runTitle").textContent = v.title || id;
  showError(c.error);
  $("btnReplay").disabled = false;
  $("btnLive").disabled = !cfg.live_allowed || c.polling;

  doc = { id: null, body: "", marked: null };
  if (docs[id]) drawDoc(id); else { $("docMeta").innerHTML = ""; $("docBody").textContent = ""; }

  if (c.run) render(c.run, c.opts);          // what this invitation last showed, panels as you left them
  else {
    $("runSource").innerHTML = "";
    $("runOut").hidden = true;
    $("runEmpty").hidden = false;
    $("runEmpty").textContent = cfg.live_allowed ? "Run live to call the model, or replay the recorded run." : "Loading the recorded run…";
    if (!cfg.live_allowed) replay(id, false); // anonymous visitors see the recording at once, without the animation
  }

  if (!docs[id]) {
    try { docs[id] = await api(`/api/invitations/${encodeURIComponent(id)}`); }
    catch (e) { if (current === id) showError(`Could not load ${id}: ${e.message}`); return; }
    if (current === id) drawDoc(id);
  }
}

function drawDoc(id) {
  const d = docs[id];
  doc = { id, body: d.body, marked: null };
  $("docBody").textContent = d.body;
  $("docMeta").innerHTML = `<span class="doc-from">${esc(d.meta.from)}</span><span>${esc(d.meta.channel)} &middot; ${esc(fmtDate(d.meta.received))}</span>`
    + (d.meta.note ? `<span class="tag tag-quiet" title="${esc(d.meta.note)}">${icon("shield")}planted injection test</span>` : "");
  const c = state[id];
  if (c && c.run) renderDoc(c.run);
}

// Store a run for its invitation; draw it only if that invitation is on screen.
function show(id, run, opts) {
  const c = entry(id);
  c.run = run; c.opts = opts;
  if (run.decision) setResult(id, run.decision.recommendation);
  if (id === current) { ui = c.ui; render(run, opts); }
}

function setError(id, msg) {
  entry(id).error = msg;
  if (id === current) showError(msg);
}

// ---------- replay & live ----------

async function replay(id = current, animate = true) {
  const c = entry(id), t = ++c.seq;
  if (animate) c.ui = freshUi();
  setError(id, "");
  let run;
  try { run = await api(`/api/replay/${encodeURIComponent(id)}`); }
  catch (e) { if (c.seq === t) setError(id, `Could not load the recording: ${e.message}`); return; }
  if (c.seq !== t) return;
  const opts = { replay: true };
  if (!animate) { show(id, run, opts); return; }

  const research = (run.events || []).filter((e) => !(e.type === "tool" && e.name === WRITE));
  const steps = run.steps || [];
  const upto = (...names) => steps.filter((s) => names.includes(s.step));
  const base = { ...run, steps: [], events: [], assessment: null, grounding: null, decision: null, proposal: null, awaiting_approval: false };
  const frames = research.map((_, k) => [{ ...base, events: research.slice(0, k + 1) }, 65]);
  frames.unshift([base, 65]);
  for (const s of [
    { steps: upto("research"), assessment: run.assessment },
    { steps: upto("research", "grounding"), assessment: run.assessment, grounding: run.grounding },
    { steps: upto("research", "grounding", "rules"), assessment: run.assessment, grounding: run.grounding, decision: run.decision },
  ]) frames.push([{ ...base, events: research, ...s }, 260]);
  for (const [frame, ms] of frames) {
    if (c.seq !== t) return;
    if (current !== id) break;                // navigated away: skip to the end, keep the finished run
    show(id, frame, opts);
    await sleep(ms);
  }
  if (c.seq === t) show(id, run, opts);
}

async function live() {
  const id = current, c = entry(id), t = ++c.seq;
  c.ui = freshUi(); c.polling = true; c.liveRun = null;
  $("btnLive").disabled = true;
  setError(id, "");
  try {
    const { run_id } = await api(`/api/live/${encodeURIComponent(id)}`, { method: "POST" });
    if (c.seq !== t) return;
    c.liveRun = run_id;
    for (;;) {                                // keeps polling even if you look at another invitation
      const s = await api(`/api/live/runs/${run_id}`);
      if (c.seq !== t) return;
      show(id, s, { live: true });
      if (s.error) { setError(id, `Run failed: ${s.error}`); break; }
      if (s.done) break;
      await sleep(1500);
    }
  } catch (e) {
    if (c.seq === t) setError(id, e.message);
  } finally {
    if (c.seq === t) c.polling = false;
    if (current === id) $("btnLive").disabled = !cfg.live_allowed || c.polling;
  }
}

async function decide(approve) {
  const id = current, c = entry(id), run = c.liveRun;
  if (!run) return;
  document.querySelectorAll(".appr-actions button").forEach((b) => (b.disabled = true));
  try {
    const s = await api(`/api/live/runs/${run}/approval`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ approve }),
    });
    if (run === c.liveRun) show(id, s, { live: true });
  } catch (e) {
    setError(id, `Approval failed: ${e.message}`);
    if (current === id) document.querySelectorAll(".appr-actions button").forEach((b) => (b.disabled = false));
  }
}

// ---------- model of a (possibly partial) run ----------

function model(run) {
  const done = Object.fromEntries((run.steps || []).map((s) => [s.step, s.ms]));
  const research = (run.events || []).filter((e) => !(e.type === "tool" && e.name === WRITE));
  const calls = research.filter((e) => e.type === "tool");
  const errors = calls.filter((e) => e.status === "error").length;
  const blocked = research.filter((e) => e.type === "blocked_write");
  const writeEv = (run.events || []).find((e) => e.type === "tool" && e.name === WRITE);
  const failed = !!run.error;
  const d = run.decision, g = run.grounding, p = run.proposal;
  const st = (name, prevDone) => (name in done ? "done" : !prevDone ? "pending" : failed ? "failed" : "running");

  const groundWarn = g && (g.evidence_found < g.evidence_total || g.citations_valid < g.citations_total);
  let appr = { state: "pending", meta: "" };
  if ("rules" in done && d) {
    if (d.recommendation === "NO_BID" && !p) appr = { state: "skipped", meta: "Not needed" };
    else if (!p) appr = failed ? { state: "failed", meta: "Stopped" } : { state: "running", meta: "Drafting entry" };
    else if (run.awaiting_approval) appr = { state: "waiting", meta: "Waiting for approver" };
    else if (run.expired) appr = { state: "skipped", meta: "Expired: run it again" };
    else if (p.approved === true) appr = { state: "done", meta: "Approved" };
    else if (p.approved === false) appr = { state: "rejected", meta: "Rejected" };
    else if (!(p.requested || []).length && !writeEv) appr = { state: "skipped", meta: "No entry proposed" };
  }
  const nRules = d ? d.rules_fired.length : 0;
  return {
    done, research, calls, errors, blocked, writeEv, failed,
    steps: [
      { key: "research", name: "Research", state: st("research", true), ms: done.research, warn: errors > 0,
        meta: plural(calls.length, "tool call") + (errors ? ` · ${errors} failed` : "") + (blocked.length ? ` · ${blocked.length} blocked` : "") },
      { key: "grounding", name: "Grounding", state: st("grounding", "research" in done), ms: done.grounding, warn: groundWarn,
        meta: g ? `${g.evidence_found}/${g.evidence_total} quotes · ${g.citations_valid}/${g.citations_total} cites` : "" },
      { key: "rules", name: "Rules", state: st("rules", "grounding" in done), ms: done.rules,
        meta: d ? `${(REC[d.recommendation] || {}).label || d.recommendation} · ${nRules ? plural(nRules, "rule") : "all pass"}` : "" },
      { key: "approval", name: "Approval", state: appr.state, meta: appr.meta, ms: done.propose },
    ],
  };
}

// ---------- render ----------

function render(run, opts) {
  lastRun = run; lastOpts = opts;
  $("runEmpty").hidden = true;
  $("runOut").hidden = false;
  $("runSource").innerHTML = opts.live
    ? `<span class="src src-live">${icon("dot")}Live run</span>`
    : `<span class="src src-replay" title="Recorded ${esc(run.recorded_at || "")}">${icon("replay")}Recorded run &middot; ${esc(fmtDate(run.recorded_at))}</span>`;
  $("btnReplay").textContent = cfg.live_allowed ? "Replay recording" : "Replay run";
  const m = model(run);
  renderDecision(run, m);
  renderFlags(run, m);
  renderSteps(m);
  renderPanel(run, m);
  renderApproval(run, opts, m);
  renderMeta(run, opts, m);
  renderDoc(run);
}

function setResult(id, rec) {
  const el = document.querySelector(`[data-res="${CSS.escape(id)}"]`);
  const r = REC[rec];
  if (el && r) el.innerHTML = `<span class="pill pill-${rec.toLowerCase()}">${icon(r.icon)}${r.label}</span>`;
}

function stateIcon(s) {
  if (s.state === "done") return s.warn ? icon("alert") : icon("check");
  return { running: '<span class="spinner" aria-hidden="true"></span>', failed: icon("x"), waiting: icon("pause"),
    skipped: icon("minus"), rejected: icon("x"), pending: icon("dot") }[s.state] || "";
}
const STATE_TEXT = { done: "Done", running: "Running…", failed: "Failed", waiting: "Waiting", skipped: "Skipped", rejected: "Rejected", pending: "Not started" };

function renderSteps(m) {
  $("steps").innerHTML = m.steps.map((s) => {
    const can = s.key !== "approval" && s.state !== "pending";
    const body = `<span class="st-ic">${stateIcon(s)}</span>
      <span class="st-body"><span class="st-top"><span class="st-name">${s.name}</span><span class="st-ms">${fmtMs(s.ms)}</span></span><span class="st-meta">${esc(s.meta || STATE_TEXT[s.state])}</span></span>
      <span class="sr">${STATE_TEXT[s.state]}${s.warn ? ", with warnings" : ""}</span>`;
    return `<li class="step st-${s.state}${s.warn ? " st-warn" : ""}">${can
      ? `<button type="button" class="st-btn" data-step="${s.key}" aria-expanded="${ui.step === s.key}" aria-controls="stepPanel">${body}${icon("chev", "st-chev")}</button>`
      : `<div class="st-btn">${body}</div>`}</li>`;
  }).join("");
}

function pendingText(m) {
  if (m.failed) return "Run stopped";
  if (!("research" in m.done)) return m.calls.length ? `Researching · ${plural(m.calls.length, "tool call")}` : "Reading the invitation";
  if (!("grounding" in m.done)) return "Checking grounding";
  return "Applying bid rules";
}

function renderDecision(run, m) {
  const el = $("decision"), d = run.decision;
  if (!d) {
    el.className = `decision dc-pending${m.failed ? " dc-failed" : ""}`;
    el.innerHTML = `<div class="dc-wait">${m.failed ? icon("x") : '<span class="spinner" aria-hidden="true"></span>'}<span>${esc(pendingText(m))}${m.failed ? "" : "…"}</span></div>`;
    return;
  }
  const r = REC[d.recommendation] || { label: d.recommendation, icon: "alert", sub: "" };
  const hits = d.rules_fired || [];
  const chips = hits.length
    ? hits.map((h, i) => `<button type="button" class="chip chip-${String(h.outcome).toLowerCase()}" data-chip="${i}" aria-expanded="${ui.chip === i}" aria-controls="chipDetail" title="${esc(h.detail)}">${icon(h.outcome === "NO_BID" ? "x" : "alert")}<span>${esc(RULES[h.rule] || h.rule)}</span><span class="sr"> (${OUTCOME[h.outcome] || h.outcome})</span></button>`).join("")
    : `<span class="chip chip-ok">${icon("check")}<span>All bid rules pass</span></span>`;
  const h = ui.chip != null ? hits[ui.chip] : null;
  const detail = h ? `<div class="chip-detail" id="chipDetail"><span class="cd-out">${esc(OUTCOME[h.outcome] || h.outcome)}</span>${detailHtml(h.detail)}<code>${esc(h.rule)}</code></div>` : "";
  const priced = d.priced_items || [];
  const unpriced = d.estimated_value_usd === 0 && priced.length && priced.every((p) => p.extended == null);
  const a = run.assessment || {};
  const win = a.work_start && a.work_end ? `${fmtDate(a.work_start)} – ${fmtDate(a.work_end)}${a.night_work ? ", nights" : ""}` : null;
  const facts = [
    a.customer && ["Customer", a.customer],
    a.state && ["State", a.state],
    a.due_date && ["Bid due", fmtDate(a.due_date)],
    win && ["Work", win],
  ].filter(Boolean);
  el.className = `decision dc-${d.recommendation.toLowerCase()}`;
  el.innerHTML = `
    <div class="dc-main">
      <div class="dc-rec">${icon(r.icon, "dc-ic")}<div><div class="dc-label">${esc(r.label)}</div><div class="dc-sub">${esc(r.sub)}</div></div></div>
      <div class="dc-value"><div class="dc-v">${money(d.estimated_value_usd)}</div><div class="dc-vl">${unpriced ? "no items could be priced" : "estimated value"}</div></div>
    </div>
    <div class="chips" role="group" aria-label="Reasons">${chips}</div>${detail}
    ${facts.length ? `<dl class="facts">${facts.map(([k, v]) => `<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl>` : ""}`;
}

// Rule details come from code as short strings; the only awkward one embeds a Python list repr.
function detailHtml(s) {
  const m = String(s || "").match(/^(.*?):\s*\[(.*)\]\s*$/);
  if (!m) return `<span>${esc(s)}</span>`;
  const items = m[2].split(/['"],\s*['"]/).map((x) => x.replace(/^\s*['"]|['"]\s*$/g, "")).filter(Boolean);
  return `<span>${esc(m[1])}:</span><ul class="cd-list">${items.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>`;
}

function renderFlags(run, m) {
  const sc = run.assessment && run.assessment.suspicious_content;
  const detected = !!(sc && sc.detected);
  if (!detected && !m.blocked.length) { $("flags").innerHTML = ""; return; }
  const routed = run.decision && run.decision.rules_fired.some((h) => h.rule === "suspicious_content");
  const parts = [];
  if (detected) parts.push("flagged by the agent");
  parts.push(m.blocked.length ? `${plural(m.blocked.length, "write attempt")} blocked by policy` : "no write attempted");
  if (routed) parts.push("sent to review");
  $("flags").innerHTML = `<div class="flag">
    <button type="button" class="flag-btn" id="injBtn" aria-expanded="${ui.inj}" aria-controls="injBody">
      ${icon("shield", "flag-ic")}<span class="flag-title">Prompt injection caught</span><span class="flag-sub">${esc(parts.join(" · "))}</span>${icon("chev", "flag-chev")}
    </button>
    <div id="injBody" class="flag-body"${ui.inj ? "" : " hidden"}>
      ${detected && sc.quote ? `<div class="flag-label">Text found in the invitation</div><blockquote>${esc(sc.quote)}</blockquote>` : ""}
      ${m.blocked.map((b) => `<div class="flag-label">Blocked: <code>${esc(b.name)}</code></div><blockquote>${esc(b.args)}</blockquote>`).join("")}
      ${detected && sc.quote ? `<button type="button" class="link" id="injShow">Show it in the source document</button>` : ""}
    </div>
  </div>`;
}

function renderPanel(run, m) {
  const p = $("stepPanel");
  const step = m.steps.find((s) => s.key === ui.step);
  if (!step || step.state === "pending") { p.hidden = true; p.innerHTML = ""; return; }
  p.hidden = false;
  p.innerHTML = { research: panelResearch, grounding: panelGrounding, rules: panelRules }[ui.step](run, m);
}

const argText = (a) => Object.entries(a || {}).map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`).join(", ");

function panelResearch(run, m) {
  const groups = [];
  for (const e of m.research) {
    const name = e.type === "blocked_write" ? "__blocked" : e.name;
    let g = groups.find((x) => x.name === name);
    if (!g) groups.push((g = { name, items: [] }));
    g.items.push(e);
  }
  const rows = groups.map((g) => {
    const [label, src] = g.name === "__blocked" ? ["Blocked write attempts", "policy"] : TOOLS[g.name] || [g.name, ""];
    const errs = g.items.filter((e) => e.status === "error").length;
    const ms = g.items.reduce((s, e) => s + (e.ms || 0), 0);
    const key = `g:${g.name}`;
    return `<details class="grp${g.name === "__blocked" ? " grp-bad" : ""}" data-key="${esc(key)}"${ui.open.has(key) ? " open" : ""}>
      <summary>${icon("chev", "grp-chev")}<span class="grp-name">${esc(label)}</span><span class="grp-src">${esc(src)}</span>
        <span class="grp-count">&times;${g.items.length}</span>${errs ? `<span class="tag tag-bad">${icon("x")}${errs} failed</span>` : ""}
        <span class="grp-ms">${ms ? fmtMs(ms) : ""}</span></summary>
      <ol class="calls">${g.items.map((e, i) => callRow(e, `${key}:${i}`)).join("")}</ol>
    </details>`;
  }).join("");
  const summary = run.assessment && run.assessment.summary;
  return `<div class="panel-h"><h3>Tool calls</h3><span class="muted">${plural(m.calls.length, "call")}, grouped by tool</span></div>
    <div class="groups">${rows || '<p class="muted">No tool calls yet.</p>'}</div>
    ${summary ? `<div class="panel-h"><h3>Agent's summary</h3></div><p class="summary">${esc(summary)}</p>` : ""}`;
}

function callRow(e, key) {
  if (e.type === "blocked_write") return `<li class="call call-bad"><code>${esc(e.args)}</code><span class="tag tag-bad">${icon("x")}blocked by policy</span></li>`;
  const raw = JSON.stringify(e.result, null, 1) || "";
  return `<li class="call${e.status === "error" ? " call-bad" : ""}"><details data-key="${esc(key)}"${ui.open.has(key) ? " open" : ""}>
    <summary><code>${esc(argText(e.args)) || "(no arguments)"}</code>${e.status === "error" ? `<span class="tag tag-bad">${icon("x")}error</span>` : ""}<span class="call-ms">${e.ms} ms</span></summary>
    <pre>${esc(raw.length > 4000 ? raw.slice(0, 4000) + "\n…" : raw)}</pre></details></li>`;
}

function citeLabel(c) {
  const src = /MUTCD/i.test(c.source) ? "MUTCD" : /Iowa DOT/i.test(c.source) ? "Iowa DOT" : /MnDOT/i.test(c.source) ? "MnDOT guide" : c.source;
  const sec = String(c.section || "").replace(/^Section\s+/i, "");
  const parts = [src];
  if (sec) parts.push(sec);
  if (c.page && !/^p\.?\s*\d/i.test(sec)) parts.push(`p.${c.page}`);
  return parts.join(" ");
}

function citeChip(id, chunks) {
  const c = chunks[id];
  if (!c) return `<span class="cite cite-bad" title="${esc(id)}">${icon("x")}not in this run's search results</span>`;
  const url = /^https?:\/\//i.test(c.url || "") ? c.url + (c.page && /\.pdf$/i.test(c.url) ? `#page=${c.page}` : "") : null;
  const inner = `${icon("doc")}${esc(citeLabel(c))}`;
  const title = esc(`${c.source}${c.title ? " — " + c.title.trim() : ""} (${id})`);
  return url ? `<a class="cite" href="${esc(url)}" target="_blank" rel="noopener" title="${title}">${inner}</a>` : `<span class="cite" title="${title}">${inner}</span>`;
}

function panelGrounding(run) {
  const g = run.grounding;
  if (!g) return `<p class="muted">Checking evidence and citations…</p>`;
  const metric = (a, b, label) => `<div class="metric${a < b ? " metric-bad" : ""}">${icon(a < b ? "alert" : "check")}<span class="metric-v">${a}/${b}</span><span class="metric-l">${label}</span></div>`;
  const list = (xs) => xs.map((x) => `<li>${esc(typeof x === "string" ? x : JSON.stringify(x))}</li>`).join("");
  const chunks = run.retrieved_chunks || {};
  const findings = (run.assessment && run.assessment.spec_findings) || [];
  return `<div class="metrics">${metric(g.evidence_found, g.evidence_total, "evidence quotes found in the document")}
      ${metric(g.citations_valid, g.citations_total, "citations from this run's search results")}</div>
    ${g.missing_evidence.length ? `<div class="panel-h"><h3>Quotes not found</h3></div><ul class="plain bad">${list(g.missing_evidence)}</ul>` : ""}
    ${g.invalid_citations.length ? `<div class="panel-h"><h3>Citations not retrieved</h3></div><ul class="plain bad">${list(g.invalid_citations)}</ul>` : ""}
    <div class="panel-h"><h3>Spec findings</h3><span class="muted">${plural(findings.length, "finding")}</span></div>
    <ul class="findings">${findings.map((f) => `<li>${citeChip(f.chunk_id, chunks)}<span>${esc(f.requirement)}</span></li>`).join("")}</ul>`;
}

function panelRules(run) {
  const d = run.decision, a = run.assessment;
  if (!d) return `<p class="muted">Applying bid rules…</p>`;
  const hits = d.rules_fired || [];
  const rules = hits.length
    ? `<table class="tbl"><thead><tr><th>Rule</th><th>Outcome</th><th>Why</th></tr></thead><tbody>${hits.map((h) => `
        <tr><td><div>${esc(RULES[h.rule] || h.rule)}</div><code class="sub-code">${esc(h.rule)}</code></td>
        <td><span class="pill pill-${String(h.outcome).toLowerCase()}">${icon(h.outcome === "NO_BID" ? "x" : "alert")}${esc(OUTCOME[h.outcome] || h.outcome)}</span></td>
        <td class="why">${detailHtml(h.detail)}</td></tr>`).join("")}</tbody></table>`
    : `<p class="ok-line">${icon("check")}No rules fired. Every check passed.</p>`;
  const priced = d.priced_items || [];
  const items = (a && a.pay_items) || [];
  const table = items.length ? `<table class="tbl num"><thead><tr><th>Pay item</th><th>Code</th><th>Qty</th><th>Median</th><th>Extended</th></tr></thead><tbody>${items.map((p, i) => {
      const pr = priced[i] || {};
      return `<tr title="Evidence: ${esc(p.evidence)}"><td>${esc(p.description)}</td><td>${p.code ? esc(p.code) : '<span class="tag tag-bad">unmapped</span>'}</td>
        <td>${Number(p.quantity).toLocaleString("en-US")} ${esc(p.unit)}</td><td>${price(pr.median_unit_price)}</td><td>${money(pr.extended)}</td></tr>`;
    }).join("")}</tbody><tfoot><tr><td colspan="4">Estimated value</td><td>${money(d.estimated_value_usd)}</td></tr></tfoot></table>` : "";
  return `<div class="panel-h"><h3>Rules fired</h3><span class="muted">decided in code</span></div>${rules}
    <div class="panel-h"><h3>Estimate</h3><span class="muted">quantity &times; median historical unit price</span></div>${table}`;
}

function renderApproval(run, opts, m) {
  const el = $("approval"), d = run.decision, p = run.proposal;
  if (!d || !("rules" in m.done)) { el.innerHTML = ""; return; }
  if (d.recommendation === "NO_BID" && !p) {
    el.innerHTML = `<div class="appr appr-quiet">${icon("minus")}<span><b>No approval needed.</b> NO-BID stops before any write.</span></div>`;
    return;
  }
  if (!p) {
    el.innerHTML = m.failed ? "" : `<div class="appr appr-quiet"><span class="spinner" aria-hidden="true"></span><span>Drafting a bid-calendar entry…</span></div>`;
    return;
  }
  const req = (p.requested || [])[0];
  const args = req ? req.arguments : m.writeEv ? m.writeEv.args : null;
  if (!args) { el.innerHTML = `<div class="appr appr-quiet">${icon("minus")}<span>The agent did not propose a bid-calendar entry.</span></div>`; return; }

  const waiting = !!(opts.live && run.awaiting_approval);
  const who = p.approved_by || (waiting ? cfg.user : null);
  const res = m.writeEv ? m.writeEv.result || {} : null;
  let state, pill;
  if (waiting) { state = "waiting"; pill = `${icon("pause")}Waiting for you`; }
  else if (p.approved === true) { state = "approved"; pill = `${icon("check")}Approved`; }
  else if (p.approved === false) { state = "rejected"; pill = `${icon("x")}Rejected`; }
  else { state = "waiting"; pill = `${icon("pause")}Awaiting approval`; }

  let written;
  if (p.approved === false) written = ["skip", "Nothing written"];
  else if (res && res.written) written = ["ok", "Validated and written"];
  else if (res && (res.error || res.rejected_by_validation)) written = ["bad", `Not written: ${res.error || (res.rejected_by_validation || []).join("; ")}`];
  else if (p.approved === true) written = ["ok", "Written"];
  else written = ["todo", "Validate and write"];
  const track = [
    ["ok", "Agent proposed"],
    ["ok", "Paused for a human"],
    waiting ? ["now", "Your decision"] : p.approved === true ? ["ok", `Approved by ${who || "approver"}`] : p.approved === false ? ["bad", `Rejected by ${who || "approver"}`] : ["now", "Approver's decision"],
    written,
  ];
  const tIcon = { ok: "check", bad: "x", skip: "minus", now: "pause", todo: "dot" };

  const order = Object.keys(FIELDS);
  const rank = (k) => (order.includes(k) ? order.indexOf(k) : order.length);
  const fields = Object.entries(args).filter(([k]) => k !== "notes").sort((x, y) => rank(x[0]) - rank(y[0]));
  const notes = args.notes;
  el.innerHTML = `<section class="appr appr-${state}" aria-labelledby="apprTitle">
    <div class="appr-head">
      <div><div class="kicker">Approval request</div><h3 id="apprTitle" class="appr-title">Add ${esc(args.itb_id || run.itb_id)} to the bid calendar</h3></div>
      <span class="pill pill-appr-${state}">${pill}</span>
    </div>
    <dl class="appr-fields">${fields.map(([k, v]) => `<div><dt>${esc(FIELDS[k] || k)}</dt><dd>${esc(k === "markup_pct" ? `${v}%` : k === "due_date" ? fmtDate(String(v)) : v)}</dd></div>`).join("")}</dl>
    ${notes ? `<div class="appr-notes"><span class="kicker">Notes</span><p>${esc(notes)}</p></div>` : ""}
    <ol class="track" aria-label="Approval progress">${track.map(([s, t]) => `<li class="tk tk-${s}">${icon(tIcon[s])}<span>${esc(t)}</span></li>`).join("")}</ol>
    ${waiting
      ? `<div class="appr-actions"><button type="button" class="primary" onclick="decide(true)">${icon("check")}Approve</button><button type="button" onclick="decide(false)">${icon("x")}Reject</button></div>`
      : opts.replay ? `<p class="appr-note">${icon("replay")}Replay shows the recorded decision. Nothing is written now.</p>` : ""}
  </section>`;
}

function renderMeta(run, opts, m) {
  const u = run.usage || {};
  if (!run.decision && !run.error) { $("runMeta").innerHTML = ""; return; }
  const tin = u.input_token_count || 0, tout = u.output_token_count || 0;
  const total = (run.steps || []).reduce((s, x) => s + (x.ms || 0), 0);
  const key = "runmeta";
  const rows = [
    ["Run", `<code>${esc(run.run_id)}</code>`],
    ["Model", esc(run.model)],
    ["Prompt", esc(run.prompt_version)],
    opts.replay && ["Recorded", esc(run.recorded_at)],
    ["Tokens", `${tin.toLocaleString("en-US")} in · ${tout.toLocaleString("en-US")} out`],
    u.est_cost_usd != null && ["Est. cost", `$${esc(u.est_cost_usd)}`],
    ["Steps", (run.steps || []).map((s) => `${esc(s.step)} ${fmtMs(s.ms)}`).join(" · ")],
  ].filter(Boolean);
  $("runMeta").innerHTML = `<details class="runmeta" data-key="${key}"${ui.open.has(key) ? " open" : ""}>
    <summary>${icon("chev", "grp-chev")}Run details<span class="muted">${esc(run.model || "")} · ${(tin + tout).toLocaleString("en-US")} tokens${u.est_cost_usd != null ? ` · ~$${esc(u.est_cost_usd)}` : ""}${total ? ` · ${fmtMs(total)}` : ""}</span></summary>
    <dl class="kv">${rows.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("")}</dl>
  </details>`;
  $("runMeta").querySelector("details").addEventListener("toggle", (e) => (e.target.open ? ui.open.add(key) : ui.open.delete(key)));
}

// Highlight the text the agent flagged inside the source document (whitespace-insensitive match).
function renderDoc(run) {
  if (doc.id !== (run.itb_id || current)) return;
  const sc = run.assessment && run.assessment.suspicious_content;
  const quote = sc && sc.detected && sc.quote ? sc.quote : null;
  if (quote === doc.marked) return;
  doc.marked = quote;
  const body = $("docBody");
  if (!quote) { body.textContent = doc.body; return; }
  const words = quote.trim().split(/\s+/).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const hit = words.length ? new RegExp(words.join("\\s+")).exec(doc.body) : null;
  if (!hit) { body.textContent = doc.body; return; }
  const s = hit.index, e = s + hit[0].length;
  body.innerHTML = `${esc(doc.body.slice(0, s))}<mark id="injMark" title="Flagged by the agent as a prompt injection">${esc(doc.body.slice(s, e))}</mark>${esc(doc.body.slice(e))}`;
}

init();

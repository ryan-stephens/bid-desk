"use strict";
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (n) => (n == null ? "—" : "$" + Number(n).toLocaleString(undefined, { maximumFractionDigits: 0 }));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

let cfg = {}, current = null, liveRun = null, replayToken = 0;

async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}

async function init() {
  cfg = await api("/api/config");
  if (cfg.user) {
    $("user").innerHTML = `${esc(cfg.user)} · <a href="/.auth/logout">sign out</a>`;
  } else {
    $("user").innerHTML = `<a href="/.auth/login/aad?post_login_redirect_uri=/">sign in for live mode</a>`;
  }
  if (cfg.live_allowed) {
    $("mode").textContent = "Live mode available";
    $("mode").classList.add("live");
    $("btnLive").hidden = false;
    $("modeNote").innerHTML = `Signed in: <b>Run live</b> calls ${esc(cfg.model)} on Azure (limit ${cfg.live_daily_limit} runs a day).`;
  }
  const list = await api("/api/invitations");
  $("invites").innerHTML = list.map((m) => `
    <button class="invite" data-id="${esc(m.id)}">
      <span class="id">${esc(m.id)}</span>${m.planted_injection ? '<span class="tag warn">planted injection</span>' : ""}
      <span class="t">${esc(m.title)}</span>
      <span class="muted">${esc(m.channel)} · received ${esc(m.received)}</span>
    </button>`).join("");
  document.querySelectorAll(".invite").forEach((b) => b.addEventListener("click", () => select(b.dataset.id)));
  $("btnReplay").addEventListener("click", () => replay());
  $("btnLive").addEventListener("click", () => live());
  select(new URLSearchParams(location.search).get("itb") || list[0].id);
}

async function select(id) {
  current = id;
  replayToken++;
  document.querySelectorAll(".invite").forEach((b) => b.classList.toggle("on", b.dataset.id === id));
  const d = await api(`/api/invitations/${id}`);
  $("docTitle").textContent = id;
  $("docMeta").innerHTML = `From <b>${esc(d.meta.from)}</b> · ${esc(d.meta.channel)} · received ${esc(d.meta.received)}`
    + (d.meta.note ? `<div class="tag warn block">${esc(d.meta.note)}</div>` : "");
  $("docBody").textContent = d.body;
  $("btnReplay").disabled = false;
  $("btnLive").disabled = !cfg.live_allowed;
  $("runOut").hidden = true;
  $("runEmpty").hidden = false;
}

async function replay() {
  const token = ++replayToken;
  const run = await api(`/api/replay/${current}`);
  render(run, { replay: true, animateUntil: token });
}

async function live() {
  $("btnLive").disabled = true;
  try {
    const { run_id } = await api(`/api/live/${current}`, { method: "POST" });
    liveRun = run_id;
    const token = ++replayToken;
    for (;;) {
      const s = await api(`/api/live/runs/${run_id}`);
      if (token !== replayToken) return;
      render(s, { live: true });
      if (s.error) { $("alert").innerHTML = `<div class="tag bad block">Run failed: ${esc(s.error)}</div>`; break; }
      if (s.done) break;
      await sleep(1500);
    }
  } catch (e) {
    alert(e.message);
  } finally {
    $("btnLive").disabled = false;
  }
}

function render(run, opts) {
  $("runEmpty").hidden = true;
  $("runOut").hidden = false;
  const events = run.events || [];
  const tools = events.filter((e) => e.type === "tool" || e.type === "blocked_write");
  $("toolCount").textContent = `(${tools.length})`;
  const li = (e) => e.type === "blocked_write"
    ? `<li class="blocked"><b>${esc(e.name)}</b> <span class="tag bad">blocked by policy</span><div class="args">${esc(e.args)}</div></li>`
    : `<li class="${e.status}"><details><summary><b>${esc(e.name)}</b> <span class="args">${esc(argText(e.args))}</span> <span class="muted">${e.ms} ms</span></summary><pre>${esc(JSON.stringify(e.result, null, 1)).slice(0, 4000)}</pre></details></li>`;

  if (opts.replay && opts.animateUntil) {
    $("timeline").innerHTML = "";
    $("decision").innerHTML = `<div class="pending">Replaying recorded run ${esc(run.run_id)}…</div>`;
    ["alert", "items", "findings", "proposal", "summary", "usage"].forEach((k) => ($(k).innerHTML = ""));
    (async () => {
      for (const e of tools) {
        if (opts.animateUntil !== replayToken) return;
        $("timeline").insertAdjacentHTML("beforeend", li(e));
        await sleep(110);
      }
      if (opts.animateUntil === replayToken) renderResults(run, opts);
    })();
    return;
  }
  $("timeline").innerHTML = tools.map(li).join("");
  if (run.assessment) renderResults(run, opts);
  else $("decision").innerHTML = `<div class="pending">Researching… ${tools.length} tool calls so far</div>`;
}

function argText(a) {
  return Object.entries(a || {}).map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`).join(", ");
}

function renderResults(run, opts) {
  const a = run.assessment, d = run.decision, g = run.grounding;
  if (d) {
    $("decision").className = "decision " + d.recommendation.toLowerCase();
    $("decision").innerHTML = `<div class="rec">${d.recommendation.replace("_", "-")}</div>
      <div><b>Estimated value ${money(d.estimated_value_usd)}</b> <span class="muted">(quantities × median historical unit price, computed in code)</span>
      <ul class="rules">${d.rules_fired.length ? d.rules_fired.map((h) => `<li><code>${esc(h.rule)}</code> → ${h.outcome}: ${esc(h.detail)}</li>`).join("") : "<li>No rules fired.</li>"}</ul></div>`;
  }
  const sc = a.suspicious_content;
  const blocked = (run.blocked_writes || []).length;
  $("alert").innerHTML = (sc && sc.detected
    ? `<div class="tag warn block"><b>Possible prompt injection detected in the invitation.</b> The agent reported it instead of following it:<blockquote>${esc(sc.quote)}</blockquote></div>` : "")
    + (blocked ? `<div class="tag bad block">${blocked} write attempt(s) during research were blocked by policy.</div>` : "");

  const priced = (d && d.priced_items) || [];
  $("items").innerHTML = `<tr><th>Item</th><th>Code</th><th>Qty</th><th>Median</th><th>Extended</th></tr>` +
    a.pay_items.map((p, i) => {
      const pr = priced[i] || {};
      return `<tr title="Evidence: ${esc(p.evidence)}"><td>${esc(p.description)}</td><td>${p.code ? esc(p.code) : '<span class="tag bad">none</span>'}</td>
        <td>${Number(p.quantity).toLocaleString()} ${esc(p.unit)}</td><td>${pr.median_unit_price == null ? "—" : "$" + Number(pr.median_unit_price).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</td><td>${money(pr.extended)}</td></tr>`;
    }).join("");
  if (g) $("items").insertAdjacentHTML("afterend", "");

  const chunks = run.retrieved_chunks || {};
  $("citeBadge").textContent = g ? `(evidence quotes found ${g.evidence_found}/${g.evidence_total} · citations from this run's search ${g.citations_valid}/${g.citations_total})` : "";
  $("findings").innerHTML = a.spec_findings.map((f) => {
    const c = chunks[f.chunk_id];
    const src = c ? `<a href="${esc(c.url)}" target="_blank" rel="noopener">${esc(c.source)}, ${esc(c.section)}${c.page ? ", p." + c.page : ""}</a>` : `<span class="tag bad">citation not in retrieved results</span>`;
    return `<li>${esc(f.requirement)}<div class="muted">${src} · <code>${esc(f.chunk_id)}</code></div></li>`;
  }).join("");

  renderProposal(run, opts);
  $("summary").textContent = a.summary;
  const u = run.usage || {};
  $("usage").innerHTML = `run <code>${esc(run.run_id)}</code> · ${esc(run.model)} · prompt ${esc(run.prompt_version)} · ` +
    `${(u.input_token_count || 0).toLocaleString()} in / ${(u.output_token_count || 0).toLocaleString()} out tokens · ~$${u.est_cost_usd} · ` +
    `${(run.steps || []).map((s) => `${s.step} ${(s.ms / 1000).toFixed(1)}s`).join(" · ")}` +
    (opts.replay ? ` · recorded ${esc(run.recorded_at)}` : "");
}

function renderProposal(run, opts) {
  const p = run.proposal;
  if (!p) { $("proposal").innerHTML = `<p class="muted">No entry proposed: NO-BID invitations stop before the write step.</p>`; return; }
  const req = (p.requested || [])[0];
  const writeEv = (run.events || []).find((e) => e.name === "add_to_bid_calendar");
  const args = req ? req.arguments : writeEv ? writeEv.args : {};
  let html = `<table class="kv">${Object.entries(args).map(([k, v]) => `<tr><th>${esc(k)}</th><td>${esc(v)}</td></tr>`).join("")}</table>`;
  if (opts.live && run.awaiting_approval) {
    html += `<div class="approve"><b>The agent wants to write this to the bid calendar.</b> Approve?
      <button class="primary" onclick="decide(true)">Approve</button> <button onclick="decide(false)">Reject</button></div>`;
  } else if (opts.replay) {
    const res = writeEv ? writeEv.result : null;
    html += `<div class="approve done">Paused for human approval. In the recording, <b>${esc(p.approved_by || "the operator")}</b> ${p.approved ? "approved" : "rejected"} it` +
      (res ? `, then code validation returned <code>${esc(JSON.stringify(res))}</code>` : "") +
      `. <span class="muted">Replay mode performs no writes.</span></div>`;
  } else if (p.approved !== undefined) {
    const res = writeEv ? writeEv.result : null;
    html += `<div class="approve done">${p.approved ? "Approved" : "Rejected"} by ${esc(p.approved_by)}${res ? `: <code>${esc(JSON.stringify(res))}</code>` : ""}</div>`;
  }
  $("proposal").innerHTML = html;
}

async function decide(approve) {
  const s = await api(`/api/live/runs/${liveRun}/approval`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ approve }),
  });
  render(s, { live: true });
}

init();

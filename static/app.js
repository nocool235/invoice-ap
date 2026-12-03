"use strict";
/* Invoice Desk — single-page UI. Routes: #/  #/run/:id  #/dashboard  #/pos */

const $ = (sel, el = document) => el.querySelector(sel);
const view = $("#view");
let currentSource = null;
let cfg = null;

// ---------- helpers ----------
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function inr(n) {
  if (n === null || n === undefined || n === "") return "—";
  const neg = n < 0; n = Math.abs(Number(n));
  let [whole, frac] = n.toFixed(2).split(".");
  if (whole.length > 3) {
    let head = whole.slice(0, -3); const tail = whole.slice(-3); const g = [];
    while (head.length > 2) { g.unshift(head.slice(-2)); head = head.slice(0, -2); }
    if (head) g.unshift(head);
    whole = g.concat(tail).join(",");
  }
  return (neg ? "-" : "") + "₹" + whole + (frac === "00" ? "" : "." + frac);
}
const ms = (v) => (v === null || v === undefined ? "" : v < 1000 ? `${v} ms` : `${(v / 1000).toFixed(1)} s`);
const when = (iso) => {
  if (!iso) return "";
  const d = new Date(iso);
  return d.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
};
const DEC_WORD = { APPROVE: "Approved", HOLD: "On hold", REJECT: "Rejected" };
const STAMP = { APPROVE: "Approved", HOLD: "On hold", REJECT: "Rejected" };
const DOC_TYPE = { credit_note: "Credit note", debit_note: "Debit note", proforma: "Proforma / quotation" };

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch (_) {}
    throw new Error(msg);
  }
  return r.json();
}
function toast(msg) {
  const t = $("#toast"); t.textContent = msg; t.classList.add("show");
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.remove("show"), 2600);
}

// ---------- router ----------
function route() {
  if (currentSource) { currentSource.close(); currentSource = null; }
  const h = location.hash || "#/";
  const m = h.match(/^#\/run\/(\w+)/);
  document.querySelectorAll("[data-nav]").forEach((a) => a.classList.remove("active"));
  const nav = m ? "new" : h.startsWith("#/dashboard") ? "dashboard" : h.startsWith("#/pos") ? "pos" : "new";
  document.querySelector(`[data-nav="${nav}"]`)?.classList.add("active");
  window.scrollTo(0, 0);
  if (m) return renderRun(m[1]);
  if (h.startsWith("#/dashboard")) return renderDashboard();
  if (h.startsWith("#/pos")) return renderPOs();
  return renderNew();
}
window.addEventListener("hashchange", route);

// ---------- page: new run ----------
async function renderNew() {
  view.innerHTML = `
    <section class="hero">
      <h1>Check every invoice before it’s paid</h1>
      <p>Drop in a vendor invoice. AI reads it, then fixed rules check it against your purchase orders and payment history and decide whether to approve it, hold it for review, or reject it. Every step is shown.</p>
    </section>
    <ol class="pipeline" aria-label="How an invoice is processed">
      <li><span class="n">1</span><span class="t">Read</span><span class="d">AI extracts the fields, checked against the page text</span></li>
      <li><span class="n">2</span><span class="t">Validate</span><span class="d">Required fields, arithmetic, dates, document type</span></li>
      <li><span class="n">3</span><span class="t">Match PO</span><span class="d">Exact PO, or a suggestion that rules must verify</span></li>
      <li><span class="n">4</span><span class="t">Apply rules</span><span class="d">Approved vendor, PO balance, duplicates</span></li>
      <li><span class="n">5</span><span class="t">Decide</span><span class="d">Approve, hold or reject, with the reasons</span></li>
    </ol>
    <div class="intake">
      <div id="samples"><p class="muted">Loading samples…</p></div>
      <aside class="side">
        <label class="drop" id="drop" tabindex="0">
          <svg width="34" height="34" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M12 18v-6M9 15l3-3 3 3"/></svg>
          <strong>Process your own invoice</strong>
          <span class="muted small">Drop a PDF here or click to choose one. Scans work too.</span>
          <input type="file" id="file" accept="application/pdf,.pdf" hidden>
        </label>
        <div class="rules-card" id="rules"></div>
      </aside>
    </div>`;
  const samples = await api("/api/samples");
  const card = (s) => `
    <button class="sample" data-file="${esc(s.file)}" type="button" aria-label="Process ${esc(s.title)} (expected: ${DEC_WORD[s.expect]})">
      <span class="mini-stamp ${s.expect}" aria-hidden="true">${DEC_WORD[s.expect]}</span>
      <span class="title">${esc(s.title)}</span>
      <span class="desc">${esc(s.desc)}</span>
      <span class="file">${esc(s.file)}</span>
    </button>`;
  const group = (title, note, list) => list.length ? `
    <section class="sample-group">
      <div class="group-head"><h2>${title}</h2><p>${note}</p></div>
      <div class="samples">${list.map(card).join("")}</div>
    </section>` : "";
  $("#samples").innerHTML =
    group("Everyday invoices", "One for each kind of decision.", samples.filter((s) => !s.edge)) +
    group("Edge cases", "Documents that trip up simpler AP tools.", samples.filter((s) => s.edge));
  $("#samples").addEventListener("click", async (e) => {
    const b = e.target.closest(".sample"); if (!b) return;
    b.disabled = true;
    try {
      const { run_id } = await api("/api/runs/sample", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ file: b.dataset.file }) });
      location.hash = `#/run/${run_id}`;
    } catch (err) { toast(err.message); b.disabled = false; }
  });

  const drop = $("#drop"), input = $("#file");
  const upload = async (file) => {
    if (!file) return;
    const fd = new FormData(); fd.append("file", file);
    try { const { run_id } = await api("/api/runs", { method: "POST", body: fd }); location.hash = `#/run/${run_id}`; }
    catch (err) { toast(err.message); }
  };
  input.addEventListener("change", () => upload(input.files[0]));
  drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } });
  ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => upload(e.dataTransfer.files[0]));

  cfg = cfg || await api("/api/config");
  $("#rules").innerHTML = `
    <h3>How decisions are made</h3>
    <div class="rule-row REJECT"><b>Reject</b><span>An exact duplicate, an unapproved vendor, totals that don’t add up, or no vendor, invoice number or total.</span></div>
    <div class="rule-row HOLD"><b>Hold</b><span>An inferred PO, more than ${cfg.po_tolerance_pct}% over the PO balance, a possible duplicate, a changed GSTIN, a credit note, or anything the AI read that isn’t on the page.</span></div>
    <div class="rule-row APPROVE"><b>Approve</b><span>Only when every check passes against an exact PO match.</span></div>
    <p class="rules-foot">Amounts may differ by up to ₹${cfg.rounding_tolerance} for rounding. Invoices older than ${cfg.max_invoice_age_days} days are held.</p>`;
}

// ---------- page: run (live) ----------
function renderRun(id) {
  view.innerHTML = `
    <div class="run-head">
      <h1 id="run-title">Processing…</h1>
      <span class="meta" id="run-meta"></span>
      <div class="actions">
        <a class="btn btn-quiet" href="#/dashboard">All runs</a>
        <a class="btn" href="#/">Process another</a>
      </div>
    </div>
    <div class="run-layout">
      <div>
        <ol class="stepper" id="stepper"></ol>
        <div id="decision"></div>
      </div>
      <aside class="pdf-pane">
        <header><span>Source document</span><a href="/api/runs/${id}/pdf" target="_blank" rel="noopener">Open PDF</a></header>
        <iframe src="/api/runs/${id}/pdf#view=FitH&toolbar=0" title="Invoice PDF"></iframe>
      </aside>
    </div>`;

  const stepper = $("#stepper");
  const state = {};
  let ended = false, retries = 0;
  connect();

  // The live stream can drop (slow free-tier servers, proxies cutting idle connections).
  // Reconnecting is safe: the server replays the run's events from the start.
  function connect() {
  const es = new EventSource(`/api/runs/${id}/events`);
  currentSource = es;

  es.onmessage = (msg) => {
    retries = 0;
    const ev = JSON.parse(msg.data);
    if (ev.type === "run") {
      $("#run-title").textContent = ev.filename;
      $("#run-meta").innerHTML = ev.mode === "ai" ? `<span class="tag blue">AI extraction</span>` : `<span class="tag amber">Offline extraction</span>`;
      stepper.innerHTML = ev.stages.map((s, i) => stepHTML(i, s)).join("");
      stepper.querySelectorAll(".step-head").forEach((b) => b.addEventListener("click", () => b.closest(".step").classList.toggle("open")));
    } else if (ev.type === "stage") {
      state[ev.idx] = ev;
      updateStep(ev);
    } else if (ev.type === "decision") {
      renderDecision(ev);
    } else if (ev.type === "error") {
      $("#decision").innerHTML = `<div class="callout warn">Processing error: ${esc(ev.message)}. The invoice was routed to manual review.</div>`;
    } else if (ev.type === "end") {
      ended = true;
      es.close();
    }
  };
  es.onerror = () => {
    es.close();
    if (ended || currentSource !== es || retries >= 30) return;
    retries += 1;
    setTimeout(() => { if (currentSource === es) connect(); }, Math.min(1000 * retries, 5000));
  };
  }
}

function stepHTML(i, s) {
  return `<li class="step s-pending" id="step-${i}" data-key="${s.key}">
    <span class="step-dot">${i + 1}</span>
    <div class="step-card">
      <button class="step-head" type="button" disabled aria-expanded="false">
        <div>
          <div class="step-name">${esc(s.name)}</div>
          <div class="step-desc">${esc(s.desc)}</div>
          <div class="step-summary"></div>
        </div>
        <span class="step-status">Waiting</span>
        <span class="step-time"></span>
      </button>
      <div class="step-body"></div>
    </div>
  </li>`;
}

const STATUS_WORD = { running: "Running", done: "Done", warning: "Flagged", failed: "Failed", skipped: "Skipped", pending: "Waiting" };
const STATUS_ICON = { done: "✓", warning: "!", failed: "✕", skipped: "–" };

function updateStep(ev) {
  const li = $(`#step-${ev.idx}`); if (!li) return;
  li.className = `step s-${ev.status}`;
  $(".step-status", li).textContent = STATUS_WORD[ev.status] || ev.status;
  if (STATUS_ICON[ev.status]) $(".step-dot", li).textContent = STATUS_ICON[ev.status];
  if (ev.duration_ms !== undefined && ev.status !== "running") $(".step-time", li).textContent = ms(ev.duration_ms);
  if (ev.summary) $(".step-summary", li).textContent = ev.summary;
  const head = $(".step-head", li);
  if (ev.output) {
    $(".step-body", li).innerHTML = stageBody(ev.key, ev.output);
    head.disabled = false;
    head.title = "Show details";
    // Auto-open stages that flagged something, so the reason is visible without clicking
    if (ev.status === "warning" || ev.status === "failed") li.classList.add("open");
  }
}

// ---------- stage detail renderers ----------
function stageBody(key, out) {
  if (out.error) return `<div class="callout warn">${esc(out.error)}</div>`;
  if (key === "extract") return extractBody(out);
  if (key === "validate" || key === "rules") return checksHTML(out.checks);
  if (key === "match") return matchBody(out);
  if (key === "decide") return `<p class="small muted">Decision = the most severe effect across ${out.checks.length} rule results:
      any reject → Reject; otherwise any hold → Hold; otherwise Approve.</p>
      <p class="small" style="margin-top:6px">${out.counts.pass} passed, ${out.counts.warn + out.counts.fail} flagged, ${out.counts.skip} not applicable.</p>`;
  return `<pre>${esc(JSON.stringify(out, null, 2))}</pre>`;
}

function confHTML(v) {
  if (v === null || v === undefined) return "";
  const low = v < (cfg?.confidence_threshold ?? 0.85);
  return `<span class="conf"><span class="conf-bar"><i class="${low ? "low" : ""}" style="width:${Math.round(v * 100)}%"></i></span>${v.toFixed(2)}</span>`;
}

function extractBody(r) {
  const warn = (r.warnings || []).map((w) => `<div class="callout warn">${esc(w)}</div>`).join("");
  if (!r.data) return warn;
  const d = r.data, c = d.confidence || {};
  const src = ["ai", "claude"].includes(r.method) ? `AI${r.llm ? ` (${esc(r.llm.model)}, ${ms(r.llm.latency_ms)}, ${r.llm.input_tokens}+${r.llm.output_tokens} tokens)` : ""}` : r.method === "ocr-regex" ? `Local OCR + regex (offline${r.ocr ? `, ${r.ocr.boxes} text boxes, mean score ${r.ocr.mean_score}` : ""})` : "pypdf text layer + regex (offline)";
  const row = (label, val, conf) => `<tr><td>${label}</td><td>${val ?? '<span class="tag amber">not found</span>'}</td><td class="num">${confHTML(conf)}</td></tr>`;
  const lines = (d.line_items || []).map((li) => `<tr><td>${esc(li.description)}</td><td class="num">${li.quantity ?? "—"}</td><td class="num">${inr(li.unit_price)}</td><td class="num">${inr(li.line_total)}</td></tr>`).join("");
  return `${warn}
    <div class="callout info">${r.scanned ? "Scanned image, no text layer. " : "Digital PDF. "}Read by ${src}.</div>
    <table class="kv">
      ${d.document_type && d.document_type !== "invoice" ? `<tr><td>Document type</td><td><span class="tag amber">${esc(DOC_TYPE[d.document_type] || d.document_type)}</span></td><td></td></tr>` : ""}
      ${row("Vendor", d.vendor_name && esc(d.vendor_name), c.vendor_name)}
      ${row("Vendor GSTIN", d.vendor_tax_id && esc(d.vendor_tax_id))}
      ${row("Invoice number", d.invoice_number && esc(d.invoice_number), c.invoice_number)}
      ${row("Invoice date", d.invoice_date && esc(d.invoice_date), c.invoice_date)}
      ${row("PO number", d.po_number && esc(d.po_number), c.po_number)}
      ${row("Currency", d.currency && esc(d.currency), c.currency)}
      ${row("Subtotal", d.subtotal != null ? inr(d.subtotal) : null, c.totals)}
      ${d.discount ? row("Discount", "−" + inr(Math.abs(d.discount))) : ""}
      ${row("Tax", d.tax != null ? inr(d.tax) : null)}
      ${d.round_off ? row("Round-off", (d.round_off > 0 ? "+" : "") + inr(d.round_off)) : ""}
      ${row("Total", d.total != null ? `<b>${inr(d.total)}</b>` : null, c.totals)}
    </table>
    <div class="sub">Line items</div>
    ${lines ? `<table><thead><tr><th>Description</th><th class="num">Qty</th><th class="num">Unit price</th><th class="num">Amount</th></tr></thead><tbody>${lines}</tbody></table>` : `<p class="muted small">None itemised.</p>`}
    ${d.notes ? `<p class="small muted" style="margin-top:10px">Note: ${esc(d.notes)}</p>` : ""}`;
}

function checkIcon(c) {
  if (c.status === "skip" || c.status === "info") return `<span class="ic skip">–</span>`;
  if (c.effect === "reject") return `<span class="ic reject">✕</span>`;
  if (c.effect === "hold") return `<span class="ic hold">!</span>`;
  return `<span class="ic pass">✓</span>`;
}
function effectTag(c) {
  if (c.effect === "reject") return `<span class="tag red">Rejects</span>`;
  if (c.effect === "hold") return `<span class="tag amber">Holds</span>`;
  if (c.status === "skip") return `<span class="tag">N/A</span>`;
  return `<span class="tag green">Pass</span>`;
}
function checksHTML(checks) {
  return `<ul class="checks">${(checks || []).map((c) => `
    <li class="check">${checkIcon(c)}<div><div class="label">${esc(c.label)}</div><div class="detail">${esc(c.detail)}</div></div>${effectTag(c)}</li>`).join("")}</ul>`;
}

function matchBody(m) {
  const vm = m.vendor_match || {};
  const vendorLine = vm.matched
    ? `<span class="tag green">Approved vendor</span> “${esc(vm.input)}” → ${esc(vm.vendor.vendor_id)} ${esc(vm.vendor.vendor_name)} (similarity ${vm.score.toFixed(2)})`
    : `<span class="tag red">Not in vendor master</span> “${esc(vm.input)}”${vm.closest ? `, closest is ${esc(vm.closest)} (${vm.score.toFixed(2)})` : ""}`;
  let html = `<p class="small">${vendorLine}</p>`;
  const typeTag = { exact: `<span class="tag green">Exact match</span>`, inferred: `<span class="tag amber">Inferred match</span>`, none: `<span class="tag red">No match</span>` }[m.match_type];
  html += `<div class="sub">Purchase order ${typeTag}</div>`;
  if (m.po) {
    html += `<table class="kv">
      <tr><td>PO</td><td><b>${esc(m.po.po_number)}</b> (${esc(m.po.status)})</td></tr>
      <tr><td>Vendor</td><td>${esc(m.po.vendor)}</td></tr>
      <tr><td>Description</td><td>${esc(m.po.description)}</td></tr>
      <tr><td>PO value</td><td class="num" style="text-align:left">${inr(m.po.amount)}</td></tr>
      <tr><td>Remaining balance</td><td class="num" style="text-align:left">${inr(m.po.remaining_balance)}</td></tr>
      <tr><td>How it was found</td><td>${esc(m.method)}</td></tr></table>`;
  }
  if (m.reason) html += `<div class="callout warn" style="margin-top:10px">${esc(m.reason)}</div>`;
  if (m.candidates?.length) {
    html += `<div class="sub">Open POs for this vendor</div><table><thead><tr><th>PO</th><th>Description</th><th class="num">Remaining</th></tr></thead><tbody>${m.candidates.map((c) => `<tr><td>${esc(c.po_number)}</td><td>${esc(c.description)}</td><td class="num">${inr(c.remaining_balance)}</td></tr>`).join("")}</tbody></table>`;
  }
  if (m.suggestion) {
    const s = m.suggestion;
    html += `<div class="sub">Suggestion (${esc(s.source)})</div>
      <p class="small"><b>${esc(s.po_number || "No PO suggested")}</b>, confidence ${Number(s.confidence).toFixed(2)}. ${esc(s.reasoning)}</p>`;
    if (m.verification?.length) {
      html += `<div class="sub">Rule verification of the suggestion</div><ul class="checks">${m.verification.map((v) => `<li class="check"><span class="ic ${v.ok ? "pass" : "reject"}">${v.ok ? "✓" : "✕"}</span><div class="detail">${esc(v.rule)}</div><span></span></li>`).join("")}</ul>`;
    }
  }
  return html;
}

function renderDecision(ev) {
  const d = ev.decision;
  const reasons = (ev.reasons || []).map((r) => `<li><b>${esc(r.label)}:</b> ${esc(r.detail)}</li>`).join("");
  const steps = (ev.next_steps || []).map((s) => `<li>${esc(s)}</li>`).join("");
  const mv = ev.po_movement ? `<p class="movement">${esc(ev.po_movement.po_number)} remaining balance: ${inr(ev.po_movement.before)} → <b>${inr(ev.po_movement.after)}</b></p>` : "";
  $("#decision").innerHTML = `
    <section class="decision ${d}" aria-live="polite">
      <div class="decision-top">
        <div class="stamp">${STAMP[d]}<small>${ms(ev.duration_ms)} processing</small></div>
        <div>
          <p class="explanation">${esc(ev.explanation)}</p>
          <p class="expl-src">${["ai", "claude"].includes(ev.explanation_source) ? "Explanation written by AI from the rule results. The decision itself comes from the rules." : "Explanation generated from the rule results."}</p>
          ${mv}
        </div>
      </div>
      <div class="decision-grid">
        <div><h3>${d === "APPROVE" ? "Checks" : "Why"}</h3>${reasons ? `<ol>${reasons}</ol>` : `<p class="small muted" style="margin-top:6px">All ${ev.counts.pass} applicable checks passed.</p>`}</div>
        <div><h3>Next step</h3><ul>${steps}</ul></div>
      </div>
    </section>`;
  $("#decision").scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "nearest" });
}

// ---------- page: dashboard ----------
async function renderDashboard() {
  const filter = new URLSearchParams(location.hash.split("?")[1] || "").get("decision") || "";
  view.innerHTML = `<div class="page-head"><div><h1>Dashboard</h1><p class="muted">Every invoice processed, newest first. Select a row to reopen its full run.</p></div></div><div id="dash"><p class="muted">Loading…</p></div>`;
  const { runs, stats: s } = await api(`/api/runs${filter ? `?decision=${filter}` : ""}`);
  const all = filter ? (await api("/api/runs")).stats : s;
  const chips = [["", "All"], ["APPROVE", "Approved"], ["HOLD", "On hold"], ["REJECT", "Rejected"]]
    .map(([v, l]) => `<button class="chip ${v === filter ? "on" : ""}" data-f="${v}" type="button">${l}</button>`).join("");
  const rows = runs.map((r) => `
    <tr data-id="${r.id}" tabindex="0">
      <td>${when(r.created_at)}</td>
      <td>${esc(r.filename)}</td>
      <td>${esc(r.vendor || "—")}</td>
      <td>${esc(r.invoice_number || "—")}</td>
      <td class="num">${inr(r.total)}</td>
      <td>${esc(r.po_number || "—")}${r.match_type === "inferred" ? ' <span class="tag amber">inferred</span>' : ""}</td>
      <td>${r.status === "running" ? '<span class="dec running">Running</span>' : `<span class="dec ${r.decision}">${DEC_WORD[r.decision] || "—"}</span>`}</td>
      <td class="num">${ms(r.duration_ms)}</td>
    </tr>`).join("");
  $("#dash").innerHTML = `
    <div class="stats">
      <div class="stat"><div class="v">${all.total}</div><div class="l">Invoices processed</div><div class="bar"><i style="width:${all.pct_approved}%"></i><i style="width:${all.pct_held}%"></i><i style="width:${all.pct_rejected}%"></i></div></div>
      <div class="stat g"><div class="v">${all.pct_approved}%</div><div class="l">Auto-approved</div><div class="x">${all.approved} invoice${all.approved === 1 ? "" : "s"}, ${inr(all.value.APPROVE)}</div></div>
      <div class="stat a"><div class="v">${all.held}</div><div class="l">On hold for review</div><div class="x">${inr(all.value.HOLD)}</div></div>
      <div class="stat r"><div class="v">${all.rejected}</div><div class="l">Rejected</div><div class="x">${inr(all.value.REJECT)}</div></div>
      <div class="stat"><div class="v">${all.avg_duration_ms != null ? ms(all.avg_duration_ms) : "—"}</div><div class="l">Average processing time</div></div>
    </div>
    <div class="filters">${chips}</div>
    <div class="panel">${runs.length ? `
      <table class="runs"><thead><tr><th>Time</th><th>File</th><th>Vendor</th><th>Invoice #</th><th class="num">Amount</th><th>PO</th><th>Decision</th><th class="num">Duration</th></tr></thead>
      <tbody>${rows}</tbody></table>` : `<div class="empty">${filter ? "No invoices with this decision yet." : "No invoices processed yet."}<br><a class="btn" href="#/">Process an invoice</a></div>`}
    </div>`;
  $("#dash").addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (chip) { location.hash = chip.dataset.f ? `#/dashboard?decision=${chip.dataset.f}` : "#/dashboard"; return; }
    const tr = e.target.closest("tr[data-id]"); if (tr) location.hash = `#/run/${tr.dataset.id}`;
  });
  $("#dash").addEventListener("keydown", (e) => { const tr = e.target.closest("tr[data-id]"); if (tr && e.key === "Enter") location.hash = `#/run/${tr.dataset.id}`; });
  if (runs.some((r) => r.status === "running")) setTimeout(() => { if (location.hash.startsWith("#/dashboard")) renderDashboard(); }, 1500);
}

// ---------- page: purchase orders ----------
async function renderPOs() {
  view.innerHTML = `<div class="page-head"><div><h1>Purchase orders</h1><p class="muted">Remaining balances update as invoices are approved. Held and rejected invoices don't draw down a PO.</p></div></div><div id="pos"><p class="muted">Loading…</p></div>`;
  const { pos } = await api("/api/pos");
  const STATUS_TAG = { approved: "green", held: "amber", rejected: "red" };
  $("#pos").innerHTML = `<div class="panel"><table>
    <thead><tr><th>PO</th><th>Vendor</th><th>Description</th><th class="num">PO value</th><th class="num">Remaining</th><th style="width:200px">Billed</th><th>Status</th></tr></thead>
    <tbody>${pos.map((p) => {
      const used = p.amount ? Math.min(100, Math.round(100 * (p.amount - p.remaining_balance) / p.amount)) : 0;
      const inv = p.invoices.map((i) => `${esc(i.invoice_number)} ${inr(i.amount)} <span class="tag ${STATUS_TAG[i.status] || ""}">${esc(i.status)}</span>`).join("<br>");
      return `<tr>
        <td><b>${esc(p.po_number)}</b></td>
        <td>${esc(p.vendor)}</td>
        <td>${esc(p.description)}${inv ? `<div class="po-inv" style="margin-top:4px">${inv}</div>` : ""}</td>
        <td class="num">${inr(p.amount)}</td>
        <td class="num"><b>${inr(p.remaining_balance)}</b></td>
        <td><div class="consume"><div class="track"><i class="${used >= 100 ? "full" : ""}" style="width:${used}%"></i></div><span class="small num">${used}%</span></div></td>
        <td><span class="tag ${p.status === "open" ? "blue" : ""}">${esc(p.status)}</span></td>
      </tr>`;
    }).join("")}</tbody></table></div>`;
}

// ---------- boot ----------
$("#reset").addEventListener("click", async () => {
  if (!confirm("Reset POs, history and all runs to the demo seed state?")) return;
  await api("/api/reset", { method: "POST" });
  toast("Demo data reset");
  route();
});
api("/api/health").then((h) => {
  const m = $("#mode");
  m.className = `mode ${h.mode}`;
  m.textContent = h.mode === "ai" ? `AI on: ${h.model}` : "Offline: no API key";
  m.title = h.mode === "ai" ? "Invoices are read by AI, then checked against the page text."
    : "No API key is set, so invoices are read with offline text parsing and OCR.";
});
api("/api/config").then((c) => { cfg = c; });
route();

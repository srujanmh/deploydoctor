"use strict";

const $ = (s, el = document) => el.querySelector(s);
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ESC[c]);
const rich = (s) => esc(s).replace(/`([^`]+)`/g, '<code class="inline">$1</code>');
const ECG = '<svg viewBox="0 0 120 30" aria-hidden="true"><path d="M0 18h30l5-6 5 6h8l4 6 6-22 6 28 4-12h52"/></svg>';

const state = { signatures: 36, ai: false, lastRepo: null };

// ---------------------------------------------------------------- api
async function api(path, body) {
  const res = await fetch(path, body ? {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  } : undefined);
  let data = null;
  try { data = await res.json(); } catch { /* non-JSON error page */ }
  if (!res.ok) {
    const detail = data && (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail));
    throw new Error(detail || `Request failed (${res.status})`);
  }
  return data;
}

// ---------------------------------------------------------------- tabs
const tabs = [$("#tab-log"), $("#tab-repo")];
function selectTab(tab, focus = false) {
  tabs.forEach((t) => {
    const on = t === tab;
    t.setAttribute("aria-selected", on);
    t.tabIndex = on ? 0 : -1;
    $("#" + t.getAttribute("aria-controls")).hidden = !on;
  });
  if (focus) tab.focus();
  history.replaceState(null, "", tab.id === "tab-repo" ? "#repo" : location.pathname + location.search.replace(/[?&]repo=[^&]*/, ""));
}
tabs.forEach((t, i) => {
  t.addEventListener("click", () => selectTab(t));
  t.addEventListener("keydown", (e) => {
    if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
      e.preventDefault();
      selectTab(tabs[(i + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length], true);
    }
  });
});

// ---------------------------------------------------------------- patches / downloads
const ACTION = {
  append: "Append to", create: "Create", command: "Run in your terminal", snippet: "Add to",
  env: "Set on your host", "replace-line": "Edit", ai: "AI-suggested change to",
};

function fileNameFor(path) {
  const base = String(path || "patch.txt").replace(/\s*\(.*\)\s*$/, "").split("/").pop();
  if (!base || base === "terminal") return "commands.sh";
  if (base === "Environment variable") return "env.txt";
  return base;
}

function download(name, content) {
  const url = URL.createObjectURL(new Blob([content], { type: "text/plain" }));
  const a = Object.assign(document.createElement("a"), { href: url, download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function patchEl(p) {
  const node = $("#patch-tpl").content.firstElementChild.cloneNode(true);
  const mode = p.mode || "create";
  $(".patch-action", node).textContent = ACTION[mode] || "Create";
  $(".patch-path", node).textContent = mode === "command" || mode === "env" ? "" : p.path;
  $("code", node).textContent = p.content;
  $(".patch-note", node).textContent = p.note || "";
  const copy = $(".copy", node);
  copy.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(p.content); copy.textContent = "Copied"; }
    catch { copy.textContent = "Select and copy"; }
    setTimeout(() => (copy.textContent = "Copy"), 1600);
  });
  const dl = $(".dl", node);
  if (mode === "command" || mode === "env") dl.remove();
  else dl.addEventListener("click", () => download(fileNameFor(p.path), p.content));
  return node;
}

// ---------------------------------------------------------------- log diagnosis
function showError(el, msg) { el.textContent = msg; el.hidden = !msg; }

function renderLogView(log, findings) {
  const view = $("#log-view");
  const hits = new Map();
  findings.forEach((f) => f.evidence.forEach((e) => {
    if (!hits.has(e.line) || !f.symptom) hits.set(e.line, f.symptom ? "hit-symptom" : "hit");
  }));
  const lines = log.split("\n");
  const frag = document.createDocumentFragment();
  lines.forEach((ln, i) => {
    const span = document.createElement("span");
    span.className = "ln" + (hits.has(i + 1) ? " " + hits.get(i + 1) : "");
    span.dataset.n = i + 1;
    span.id = "L" + (i + 1);
    span.textContent = ln || " ";
    frag.append(span);
  });
  view.replaceChildren(frag);
  const firstHit = Math.min(...hits.keys());
  if (Number.isFinite(firstHit)) jumpTo(firstHit, false);
}

function jumpTo(n, flash = true) {
  const el = document.getElementById("L" + n);
  const view = $("#log-view");
  if (!el) return;
  view.scrollTop = el.offsetTop - view.clientHeight / 3;
  if (flash) { el.classList.remove("flash"); void el.offsetWidth; el.classList.add("flash"); }
  if (window.matchMedia("(max-width: 980px)").matches && flash) el.scrollIntoView({ block: "center", behavior: "smooth" });
}

function evidenceList(evidence) {
  const ul = document.createElement("ul");
  ul.className = "evidence";
  evidence.forEach((e) => {
    const li = document.createElement("li");
    const text = e.text || "";
    const idx = e.match ? text.indexOf(e.match) : -1;
    const body = idx >= 0
      ? esc(text.slice(0, idx)) + "<mark>" + esc(e.match) + "</mark>" + esc(text.slice(idx + e.match.length))
      : esc(text);
    li.innerHTML = `<button type="button" aria-label="Show line ${e.line} in the log"><span class="n">L${e.line}</span><span class="t">${body}</span></button>`;
    li.firstChild.addEventListener("click", () => jumpTo(e.line));
    ul.append(li);
  });
  return ul;
}

function block(title, child) {
  const d = document.createElement("div");
  d.className = "dx-block";
  d.innerHTML = `<h3>${esc(title)}</h3>`;
  if (child) d.append(child);
  return d;
}

function stepsList(steps) {
  const ol = document.createElement("ol");
  ol.className = "steps";
  ol.innerHTML = steps.map((s) => `<li>${rich(s)}</li>`).join("");
  return ol;
}

function renderDiagnosis(r) {
  const head = $("#dx-head"), aiBox = $("#dx-ai"), others = $("#dx-findings");
  head.replaceChildren(); aiBox.replaceChildren(); others.replaceChildren();
  const root = r.findings[0];
  const ai = r.ai && !r.ai.error ? r.ai : null;

  const card = document.createElement("section");
  card.className = "dx-root" + (root ? "" : " none");
  const where = [...r.platforms, ...r.stacks].join(", ");
  const title = root ? root.title : ai ? ai.summary : "No known failure pattern matched";
  const cause = root ? root.cause : ai ? ai.root_cause
    : "None of the known patterns fit this log. The lines that look like errors are listed below. Turn on the AI second opinion for a free-form diagnosis.";
  const conf = root ? r.confidence : ai ? ai.confidence : 0;
  card.innerHTML = `
    <p class="dx-kicker">${root ? "Root cause" : ai ? "Root cause (AI diagnosis)" : "Diagnosis"}${where ? " on " + esc(where) : ""}</p>
    <h2>${esc(title)}</h2>
    <p class="dx-cause">${rich(cause)}</p>
    <dl class="vitals">
      <div><dt>Confidence</dt><dd><span class="meter"><i style="width:${Math.round(conf * 100)}%"></i></span>${Math.round(conf * 100)}%</dd></div>
      <div><dt>Patterns matched</dt><dd>${r.stats.signatures_matched} of ${r.stats.signatures_checked}</dd></div>
      <div><dt>Lines read</dt><dd>${r.stats.lines.toLocaleString()}</dd></div>
      <div><dt>Secrets redacted</dt><dd>${r.stats.redactions.length ? r.stats.redactions.length + " kind" + (r.stats.redactions.length > 1 ? "s" : "") : "None found"}</dd></div>
      <div><dt>Time</dt><dd>${r.timing_ms.rules} ms${r.timing_ms.ai ? " + " + (r.timing_ms.ai / 1000).toFixed(1) + " s AI" : ""}</dd></div>
    </dl>`;
  head.append(card);

  if (root) {
    head.append(block("Fix it", stepsList(root.fixes)));
    head.append(block("Evidence in your log", evidenceList(root.evidence)));
    if (root.patches.length) {
      const wrap = document.createElement("div");
      root.patches.forEach((p) => wrap.append(patchEl(p)));
      head.append(block("The patch", wrap));
    }
  } else if (ai) {
    head.append(block("Fix it", stepsList(ai.fix_steps)));
    if (ai.patch) head.append(block("The patch", patchEl(ai.patch)));
  } else if (r.error_excerpt.length) {
    head.append(block("Lines that look like errors", evidenceList(r.error_excerpt)));
  }

  // AI second opinion (only when rules found something; otherwise AI is already the main diagnosis)
  if (ai && root) {
    const panel = document.createElement("section");
    panel.className = "ai-panel" + (ai.agrees_with_rules ? "" : " disagrees");
    panel.innerHTML = `
      <h3>${ai.agrees_with_rules ? "Second opinion: agrees" : "Second opinion: suggests a different cause"}</h3>
      <p><strong>${esc(ai.summary)}</strong></p>
      <p>${rich(ai.root_cause)}</p>`;
    if (ai.fix_steps.length) panel.append(stepsList(ai.fix_steps));
    if (ai.patch) panel.append(patchEl(ai.patch));
    const src = document.createElement("p");
    src.className = "src";
    src.textContent = `From ${ai.model}, given the redacted log and the rule findings.`;
    panel.append(src);
    aiBox.append(panel);
  } else if (r.ai && r.ai.error) {
    const p = document.createElement("p");
    p.className = "muted";
    p.textContent = `AI second opinion unavailable (${r.ai.error}). The rule-based diagnosis above doesn't need it.`;
    aiBox.append(p);
  }

  const rest = r.findings.slice(1);
  if (rest.length) {
    const sec = document.createElement("section");
    sec.className = "others";
    sec.innerHTML = `<h3>Also in this log</h3><p>Knock-on effects usually clear once the root cause is fixed.</p>`;
    rest.forEach((f) => {
      const d = document.createElement("details");
      d.className = "finding" + (f.symptom ? " symptom" : "");
      d.innerHTML = `<summary>${esc(f.title)} ${f.symptom ? '<span class="tag">Knock-on effect</span>' : `<span class="tag ${f.severity === "critical" ? "crit" : ""}">${esc(f.severity)}</span>`}<small>line ${f.first_line}</small></summary><div class="body"><p>${rich(f.cause)}</p></div>`;
      const body = $(".body", d);
      body.append(stepsList(f.fixes), evidenceList(f.evidence));
      f.patches.forEach((p) => body.append(patchEl(p)));
      sec.append(d);
    });
    others.append(sec);
  }

  $("#viewer-meta").textContent = `${r.stats.lines.toLocaleString()} lines${r.stats.redactions.length ? ", secrets redacted" : ""}`;
  renderLogView(r.redacted_log || "", r.findings);
}

$("#log-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const log = $("#log-input").value.trim();
  if (!log) return;
  const btn = $("#diagnose-btn"), out = $("#diagnosis"), err = $("#log-error");
  showError(err, "");
  btn.disabled = true; btn.textContent = "Diagnosing…";
  out.hidden = false;
  $("#dx-head").innerHTML = `<div class="loading">${ECG}<span>Reading the log${$("#use-ai").checked && state.ai ? " and asking for a second opinion" : ""}…</span></div>`;
  $("#dx-ai").replaceChildren(); $("#dx-findings").replaceChildren(); $("#log-view").replaceChildren();
  try {
    const r = await api("/api/diagnose", { log, use_ai: $("#use-ai").checked });
    renderDiagnosis(r);
    out.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
  } catch (ex) {
    out.hidden = true;
    showError(err, `Couldn't diagnose the log: ${ex.message}`);
  } finally {
    btn.disabled = false; btn.textContent = "Diagnose";
  }
});

// ---------------------------------------------------------------- repo checkup
const GRADE_COLOR = { A: "#0F5A5D", B: "#3E7D5A", C: "#A86B12", D: "#C2571C", F: "#C42A3F" };

function renderCheckup(r) {
  state.lastRepo = r;
  const verdict = r.counts.fail
    ? `${r.counts.fail} problem${r.counts.fail > 1 ? "s" : ""} will likely break the deploy. Fix the red items first.`
    : r.counts.warn ? "Nothing should break the deploy, but there are risks worth fixing." : "This repo looks ready to deploy.";
  $("#ck-head").innerHTML = `
    <div class="grade" style="--s:${r.score};--g:${GRADE_COLOR[r.grade]}" role="img" aria-label="Score ${r.score} out of 100, grade ${r.grade}">
      <span><b>${r.grade}</b><small>${r.score}/100</small></span>
    </div>
    <div class="ck-title">
      <h2><a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.repo)}</a></h2>
      <p>${esc(verdict)}</p>
      <div class="tally"><span class="f"><b>${r.counts.fail}</b> failing</span><span class="w"><b>${r.counts.warn}</b> warnings</span><span class="p"><b>${r.counts.pass}</b> passing</span>
        <span class="muted">${r.files_scanned} key files read from ${r.tree_size} in ${(r.timing_ms.fetch / 1000).toFixed(1)} s</span></div>
    </div>`;

  $("#ck-checks").innerHTML = r.checks.map((c) => `
    <li class="${c.status}">
      <div class="ch-title">${esc(c.title)} <small>${esc(c.component === "repo" ? "whole repo" : c.component)}</small></div>
      ${c.detail ? `<p>${rich(c.detail)}</p>` : ""}
      ${c.fix && c.status !== "pass" ? `<p class="fix">${rich(c.fix)}</p>` : ""}
    </li>`).join("");

  $("#ck-components").innerHTML = r.components.length ? r.components.map((c) => `
    <li><div class="c-top">${esc(c.framework)} <span>${esc(c.root)}</span></div>
      <dl><dt>Deploy to</dt><dd>${esc(c.target)}</dd>
        ${c.build ? `<dt>Build</dt><dd><code class="inline">${esc(c.build)}</code></dd>` : ""}
        ${c.start ? `<dt>Start</dt><dd><code class="inline">${esc(c.start)}</code></dd>` : ""}
        <dt>Dependencies</dt><dd>${c.deps}</dd></dl></li>`).join("")
    : `<li class="muted">No package.json, requirements.txt or pyproject.toml found.</li>`;

  $("#ck-env").innerHTML = r.env_vars.length ? `
    <table class="env-table"><thead><tr><th>Variable</th><th>Read in</th><th>In .env.example</th></tr></thead><tbody>
      ${r.env_vars.map((v) => `<tr><td>${esc(v.name)}</td><td>${v.files.map(esc).join("<br>")}</td>
        <td class="${v.documented ? "ok" : "missing"}">${v.documented ? "Yes" : "Missing"}</td></tr>`).join("")}
    </tbody></table>` : `<p class="muted">The code doesn't read any environment variables.</p>`;

  const files = $("#ck-files");
  files.replaceChildren();
  if (r.generated.length) r.generated.forEach((g) => files.append(patchEl({ ...g, mode: g.path.endsWith("requirements.txt") ? "replace-line" : "create" })));
  else files.innerHTML = `<p class="muted">Nothing to add. Your deploy config already covers this repo.</p>`;
  $("#zip-btn").hidden = !(r.generated.length && window.JSZip);
}

$("#zip-btn").addEventListener("click", async () => {
  const r = state.lastRepo;
  if (!r || !window.JSZip) return;
  const zip = new JSZip();
  r.generated.forEach((g) => zip.file(g.path, g.content));
  const blob = await zip.generateAsync({ type: "blob" });
  const url = URL.createObjectURL(blob);
  const a = Object.assign(document.createElement("a"), { href: url, download: `${r.repo.split("/").pop()}-deploy-fixes.zip` });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

async function runScan(url) {
  const btn = $("#scan-btn"), out = $("#checkup"), err = $("#repo-error");
  showError(err, "");
  btn.disabled = true; btn.textContent = "Checking…";
  out.hidden = false;
  $("#ck-head").innerHTML = `<div class="loading">${ECG}<span>Reading the repo…</span></div>`;
  $("#ck-checks").replaceChildren(); $("#ck-components").replaceChildren(); $("#ck-env").replaceChildren(); $("#ck-files").replaceChildren();
  try {
    const r = await api("/api/scan", { repo_url: url });
    renderCheckup(r);
    const u = new URL(location.href); u.searchParams.set("repo", url); u.hash = "repo";
    history.replaceState(null, "", u);
  } catch (ex) {
    out.hidden = true;
    showError(err, `Couldn't check that repo: ${ex.message}`);
  } finally {
    btn.disabled = false; btn.textContent = "Check repo";
  }
}

$("#repo-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const url = $("#repo-input").value.trim();
  if (url) runScan(url);
});

// ---------------------------------------------------------------- boot
(async function boot() {
  try {
    const h = await api("/api/health");
    state.ai = h.ai; state.signatures = h.signatures;
    $("#sig-count").textContent = h.signatures;
    if (h.source) $("#repo-link").href = h.source;
    const st = $("#ai-status");
    st.hidden = false;
    st.className = "status" + (h.ai ? " on" : "");
    st.textContent = h.ai ? `AI on: ${h.model}` : "Rules only";
    if (!h.ai) {
      const t = $("#use-ai");
      t.checked = false; t.disabled = true;
      t.nextElementSibling.textContent = "AI second opinion (not configured on this server)";
    }
  } catch { /* health is optional */ }

  try {
    const samples = await api("/api/samples");
    const list = $("#sample-list");
    samples.forEach((s) => {
      const b = Object.assign(document.createElement("button"), { type: "button", className: "chip", textContent: s.label });
      b.addEventListener("click", () => { $("#log-input").value = s.log; $("#log-form").requestSubmit(); });
      list.append(b);
    });
  } catch { /* samples are a nicety */ }

  const params = new URLSearchParams(location.search);
  if (location.hash === "#repo" || params.get("repo")) selectTab($("#tab-repo"));
  if (params.get("repo")) { $("#repo-input").value = params.get("repo"); runScan(params.get("repo")); }
})();

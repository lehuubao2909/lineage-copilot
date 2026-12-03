// PR check screen: diff card (left), risk banner + one card per column change (right), impact graph below.

import { api } from "./api.js";
import { $, copyText, errorBanner, esc, icon, render } from "./dom.js";
import { impactModel } from "./lineage-graph-models.js";
import { drawGraph } from "./lineage-graph-svg-renderer.js";

const RISK_ICON = { high: "octagon-alert", medium: "triangle-alert", low: "info", info: "info" };
const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
let examples = [];
let runSeq = 0;
let state = { diff: "", editing: true, result: null, graphFor: 0, busy: false, error: null };

function diffView(diff) {
  return diff.split("\n").map((line) => {
    const cls = /^(\+\+\+|---)/.test(line) || line.startsWith("@@") ? "meta" : line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "";
    return cls ? `<span class="${cls}">${esc(line) || " "}</span>` : `${esc(line)}\n`;
  }).join("");
}

function diffCard() {
  const opts = examples.map((e) => `<option value="${esc(e.name)}">${esc(e.name)}</option>`).join("");
  const body = state.editing
    ? `<label class="sr-only" for="diff-input">Unified diff</label><textarea id="diff-input" class="diff-edit" spellcheck="false"
        placeholder="Paste the output of git diff on your dbt models…">${esc(state.diff)}</textarea>`
    : `<pre class="diff-view">${diffView(state.diff)}</pre>`;
  return `<div class="card"><div class="card-head"><span>Diff</span>
      <label class="sr-only" for="example-pick">Load an example</label>
      <select id="example-pick" class="select" ${state.busy ? "disabled" : ""}><option value="">${examples.length ? "Load an example…" : "No examples"}</option>${opts}</select></div>
    ${body}
    <div class="card-foot">${state.editing ? "<span></span>" : `<button type="button" class="btn btn-ghost" data-pr-edit>${icon("pencil")}Edit diff</button>`}
      <button type="button" class="btn btn-primary" data-pr-run ${state.busy ? "disabled" : ""}>${icon(state.busy ? "loader" : "scan-search")}${state.busy ? "Analyzing…" : "Analyze impact"}</button></div></div>`;
}

function emptyRight() {
  return `<div class="card"><div class="empty"><span class="tile" style="--tone:var(--muted)">${icon("file-diff")}</span>
    <h2>Paste a dbt model diff</h2><p>Output of <code>git diff</code> on your models folder. Nothing leaves this machine.</p>
    ${examples.some((e) => e.name === "rename-amount.patch") ? `<div class="chips"><button type="button" class="btn btn-outline" data-pr-example="rename-amount.patch">Load the rename-amount example</button></div>` : ""}</div></div>`;
}

const unique = (xs) => [...new Set(xs)];

function banner(r) {
  const breaking = r.changes.filter((c) => c.kind !== "added");
  const dashes = unique(breaking.flatMap((c) => (c.impact?.exposures || []).map((x) => x.label || x.id)));
  const owners = unique(breaking.flatMap((c) => c.notify.map((n) => n.owner)));
  const title = r.breaking ? `${cap(r.risk)} risk · ${r.breaking} breaking change${r.breaking > 1 ? "s" : ""}` : "No breaking changes";
  const sub = r.breaking ? `${dashes.length} dashboard${dashes.length === 1 ? "" : "s"} break, ${owners.length} owner${owners.length === 1 ? "" : "s"} to tell`
    : "Only added columns — nothing downstream reads them yet.";
  const tone = r.breaking ? r.risk : "low";
  return `<div class="risk-banner risk-${esc(tone)}"><div class="lead">${icon(RISK_ICON[tone] || "info")}<div style="min-width:0">
      <p style="font-weight:600">${esc(title)}</p><p style="color:var(--foreground);font-size:13px">${esc(sub)}</p></div></div>
    <button type="button" class="btn btn-outline" data-pr-copy>${icon("copy")}Copy as PR comment</button></div>`;
}

function fixFor(c) {
  if (c.kind === "renamed") return `Update readers to <code>${esc(c.new_column)}</code>, or keep <code>${esc(c.column)}</code> as an alias for one release`;
  if (c.kind === "dropped") return "Keep the column, or update every reader listed above in the same PR";
  if (c.kind === "added") return "Nothing to do — document it in schema.yml";
  return "Check every reader listed above before merging";
}

function changeCard(c, i) {
  const imp = c.impact || { downstream: [], exposures: [], tests_on_impacted_columns: [] };
  const verb = c.kind === "renamed" ? `<span class="verb">renamed to</span> ${esc(c.new_column)}` : `<span class="verb">${esc(c.kind)}</span>`;
  const tests = unique((imp.tests_on_impacted_columns || []).flatMap((t) => t.tests));
  const row = (dt, dd) => `<div><dt>${dt}</dt><dd>${dd || '<span class="muted">—</span>'}</dd></div>`;
  return `<div class="card"><div style="padding:16px;border-bottom:1px solid var(--border);display:flex;gap:12px;justify-content:space-between;align-items:flex-start">
      <div style="min-width:0"><p class="change-title">${esc(c.id)} ${verb}</p>${c.detail ? `<p class="muted" style="margin:4px 0 0;font-size:13px">${esc(c.detail)}</p>` : ""}</div>
      <span class="badge risk-${esc(c.risk)}">${esc(c.risk)}</span></div>
    <dl class="dl">
      ${row("Breaks", esc(imp.exposures.map((x) => x.label || x.id).join(" · ")))}
      ${row("Columns", `<span class="mono" style="font-size:12.5px">${esc(imp.downstream.map((d) => d.id).join(", "))}</span>`)}
      ${row("Notify", esc(c.notify.map((n) => n.owner).join(", ")))}
      ${row("Re-run tests", tests.length ? `<span class="mono" style="font-size:12.5px">${esc(tests.join(", "))}</span>` : "")}
      ${row("Suggested fix", fixFor(c))}
    </dl>
    ${c.impact && imp.downstream.length && state.result.changes.length > 1 ? `<div class="card-foot"><span></span><button type="button" class="btn btn-ghost" data-pr-graph="${i}">${icon("waypoints")}Show in graph</button></div>` : ""}</div>`;
}

function rightColumn() {
  if (state.error) return errorBanner(state.error.title, state.error.message);
  if (state.busy) return `<div class="stack"><div class="skel" style="height:76px"></div><div class="skel" style="height:280px"></div></div>`;
  if (!state.result) return emptyRight();
  const r = state.result;
  const skipped = r.skipped.length ? `<div class="banner banner-warning">${icon("triangle-alert")}<div><p class="title">Skipped ${r.skipped.length} file(s)</p><p>${esc(r.skipped.join(" · "))}</p></div></div>` : "";
  return `<div class="stack">${banner(r)}${skipped}${r.changes.map(changeCard).join("")}</div>`;
}

function paint() {
  const c = state.result?.changes[state.graphFor];
  const graph = c?.impact?.downstream?.length
    ? `<div class="card wide"><div class="card-head"><span>Impact graph <span class="hint">· ${esc(c.id)}</span></span></div><div class="graph-scroll" id="pr-graph"></div></div>` : "";
  render($("#view-pr"), `<div class="pr-grid"><div>${diffCard()}</div><div>${rightColumn()}</div>${graph}</div>`);
  if (graph) drawGraph($("#pr-graph"), impactModel(c.impact), { label: `Impact graph for ${c.id}` });
}

async function run(fromEditor = true) {
  const ta = $("#diff-input");
  if (fromEditor && ta) state.diff = ta.value;
  if (!state.diff.trim()) {
    state.error = { title: "Nothing to analyze yet", message: "Paste a unified diff first — lines starting with --- a/ and +++ b/." };
    return paint();
  }
  const my = ++runSeq;
  Object.assign(state, { busy: true, error: null, result: null });
  paint();
  try {
    const result = await api.prImpact(state.diff);
    if (my !== runSeq) return;
    const first = result.changes.findIndex((c) => c.impact?.downstream?.length);
    Object.assign(state, { result, editing: false, graphFor: Math.max(0, first) });
  } catch (err) {
    if (my !== runSeq) return;
    const title = err.status === 422 ? "This is not a unified diff"
      : err.status === 503 ? "dbt artifacts unavailable" : "Couldn’t analyze the diff";
    state.error = { title, message: err.message };
  }
  state.busy = false;
  paint();
}

function loadExample(name) {
  const ex = examples.find((e) => e.name === name);
  if (!ex) return;
  Object.assign(state, { diff: ex.diff, editing: false, result: null, error: null });
  run(false);
}

document.addEventListener("click", (ev) => {
  const t = ev.target.closest("[data-pr-run],[data-pr-edit],[data-pr-example],[data-pr-copy],[data-pr-graph]");
  if (!t || !t.closest("#view-pr")) return;
  if (t.matches("[data-pr-run]")) run();
  if (t.matches("[data-pr-edit]")) Object.assign(state, { editing: true }) && paint();
  if (t.matches("[data-pr-example]")) loadExample(t.dataset.prExample);
  if (t.matches("[data-pr-copy]")) copyText(state.result.markdown, "PR comment copied (markdown)");
  if (t.matches("[data-pr-graph]")) Object.assign(state, { graphFor: Number(t.dataset.prGraph) }) && paint();
});
document.addEventListener("change", (ev) => {
  if (ev.target.id === "example-pick" && ev.target.value) loadExample(ev.target.value);
});

let started = false;
export async function showPr() {
  if (!started) {
    started = true;
    examples = await api.examples().catch(() => []);
  }
  paint();
}

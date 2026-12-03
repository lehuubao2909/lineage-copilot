// Impact screen (wireframe option A): result head, 4 stat cards, lineage graph + detail strip, who to notify.

import { api } from "./api.js";
import { $, copyText, errorBanner, esc, icon, initials, render } from "./dom.js";
import { detailStrip } from "./impact-detail-strip.js";
import { impactModel, readersOf, rootModel, tableOf } from "./lineage-graph-models.js";
import { drawGraph } from "./lineage-graph-svg-renderer.js";

const view = () => $("#view-impact");
let current = null; // {ref, dir, res, cypher, notify, model, selected}
let loadSeq = 0;

const stat = (label, tone, iconName, num, sub, alert = false) => `
  <div class="card stat"><div class="stat-top">${esc(label)}<span class="tile" style="--tone:var(${tone})">${icon(iconName)}</span></div>
  <p class="stat-num${alert && num > 0 ? " alert" : ""}">${num}</p><p class="stat-sub" title="${esc(sub)}">${esc(sub) || "&nbsp;"}</p></div>`;

function stats(res, dir) {
  if (dir === "impact") {
    const maxHop = Math.max(0, ...res.downstream.map((d) => d.hops));
    const unit = res.start.kind === "column" ? "Columns" : "Tables";
    return stat("Dashboards break", "--node-dash", "layout-dashboard", res.exposures.length, res.exposures.map((x) => x.label || x.id).join(", "), true)
      + stat("Owners to tell", "--node-owner", "users", res.owners.length, res.owners.map((o) => o.owner).join(", "))
      + stat(`${unit} downstream`, "--node-column", "columns-3", res.downstream.length, maxHop ? `up to ${maxHop} hop${maxHop > 1 ? "s" : ""}` : "nothing reads it")
      + stat("Tables", "--node-table", "table-2", res.impacted_tables.length, [...res.impacted_tables].sort().join(", "));
  }
  const maxHop = Math.max(0, ...res.upstream.map((u) => u.hops));
  const tables = [...new Set(res.upstream.map((u) => tableOf(u.id)))].sort();
  return stat("Raw sources", "--node-source", "database", res.sources.length, res.sources.join(", "))
    + stat("Upstream", "--node-column", "columns-3", res.upstream.length, res.start.kind === "column" ? "columns" : "tables")
    + stat("Hops to source", "--node-table", "route", maxHop, maxHop ? "longest chain" : "already a source")
    + stat("Tables", "--node-table", "table-2", tables.length, tables.join(", "));
}

const notifyText = (notify) => notify.map((n) => `- ${n.owner}: ${n.reasons.join("; ")}`).join("\n");

function notifyCard(notify) {
  if (!notify.length) return "";
  return `<div class="card" style="margin-top:16px"><div class="card-head">Who to notify</div><ul class="rows">${notify.map((n) =>
    `<li class="notify-row"><span class="avatar">${esc(initials(n.owner))}</span><div style="min-width:0"><p style="font-weight:500">${esc(n.owner)}</p>
     <p class="reason">${esc(n.reasons.join(" · "))}</p></div></li>`).join("")}</ul></div>`;
}

/** Pick a useful first selection: the deepest column a dashboard reads (impact) or a raw source (root). */
function defaultSelection(res, dir) {
  if (dir === "impact") {
    const deep = [...res.downstream].sort((a, b) => b.hops - a.hops);
    return (deep.find((d) => readersOf(res, d.id).length) || deep[0])?.id || res.start.id;
  }
  return res.sources[0] || res.upstream.at(-1)?.id || res.start.id;
}

function drawDetail() {
  const { res, dir, model, selected, cypher, notify } = current;
  const node = model.nodes.find((n) => n.id === selected);
  render($("#detail-host"), detailStrip({ res, dir, node, cypher, notify }));
}

function select(id) {
  current.selected = id;
  const host = $("#graph-host");
  const keep = host.scrollLeft;
  drawGraph(host, current.model, { selected: id, onSelect: select });
  host.scrollLeft = keep;
  drawDetail();
}

function renderResult() {
  const { res, dir, notify } = current;
  const kind = res.start.kind === "exposure" ? "dashboard" : res.start.kind;
  const eyebrow = dir === "impact" ? `Changing ${kind}` : `Tracing ${kind}`;
  const empty = dir === "impact" ? !res.downstream.length : !res.upstream.length;
  render(view(), `
    <div class="result-head"><div style="min-width:0"><p class="eyebrow">${esc(eyebrow)}</p><h2>${esc(res.start.id)}</h2></div>
      <div class="actions"><button type="button" class="btn btn-outline" data-goto-cypher>${icon("code-xml")}Cypher</button>
      ${dir === "impact" ? `<button type="button" class="btn btn-primary" data-copy-notify ${notify.length ? "" : "disabled"}>${icon("copy")}Copy notify list</button>` : ""}</div></div>
    <div class="segmented dir-mobile" role="tablist" aria-label="Direction">
      <button type="button" role="tab" aria-selected="${dir === "impact"}" data-dir="impact">What breaks</button>
      <button type="button" role="tab" aria-selected="${dir === "root"}" data-dir="root">Where it comes from</button></div>
    <div class="stats">${stats(res, dir)}</div>
    <div class="card">
      <div class="card-head"><span>Lineage graph <span class="hint">· click a node for its SQL · drag to pan · ⌘/Ctrl + scroll to zoom</span></span>
        <div class="legend"><span><i style="background:var(--node-column)"></i>${res.start.kind === "column" ? "column" : "table"}</span>
        ${dir === "impact" ? `<span><i style="background:var(--node-dash)"></i>dashboard</span><span><i style="background:var(--node-owner)"></i>owner</span>`
          : `<span><i style="background:var(--node-source)"></i>raw source</span>`}</div></div>
      ${empty ? `<p class="muted" style="margin:0;padding:16px">${dir === "impact" ? "Nothing downstream reads this — safe to change." : "This is already a raw source; nothing upstream."}</p>` : ""}
      <div class="graph-scroll" id="graph-host"></div>
      <div id="detail-host"></div>
    </div>
    ${dir === "impact" ? notifyCard(notify) : ""}`);
  select(current.selected);
}

function loading() {
  render(view(), `<div class="stack" aria-busy="true"><div class="stats">${'<div class="skel" style="height:104px"></div>'.repeat(4)}</div>
    <div class="skel" style="height:360px"></div>
    <p class="muted" style="margin:0;font-size:13px" hidden id="slow-note">Loading the embedding model for fuzzy search — first search takes ~20 s, later ones under 1 s.</p></div>`);
  setTimeout(() => { const n = $("#slow-note"); if (n) n.hidden = false; }, 1500);
}

export function emptyState(text) {
  loadSeq++; // an older in-flight load must not paint over this
  render(view(), `<div class="empty"><span class="tile" style="--tone:var(--muted)">${icon("search-x")}</span>
    <h2>No column, table or dashboard matches “${esc(text)}”</h2>
    <p>Try a dbt name like <code>orders.amount</code> or a dashboard name.</p>
    <div class="chips"><a class="btn btn-outline mono" href="#/impact?ref=orders.amount">orders.amount</a>
    <a class="btn btn-outline" href="#/impact?ref=board_kpi_deck&dir=root">Board KPI Deck</a></div></div>`);
}

/** Load ref in direction dir ("impact" | "root"). Dashboards are leaves: impact on one switches to root. */
export async function showImpact(ref, dir, onDirChange) {
  const seq = ++loadSeq;
  loading();
  try {
    let res;
    try {
      res = dir === "impact" ? await api.impact(ref) : await api.rootCause(ref);
    } catch (err) {
      if (dir !== "impact" || err.status !== 409) throw err; // 409: a dashboard is a leaf → trace it upstream
      if (seq !== loadSeq) return;
      dir = "root";
      onDirChange?.(dir);
      res = await api.rootCause(ref);
    }
    if (seq !== loadSeq) return; // a newer search won
    const result = res.result;
    current = { ref, dir, res: result, cypher: res.cypher || [], notify: res.notify || [],
      model: dir === "impact" ? impactModel(result) : rootModel(result) };
    current.selected = defaultSelection(result, dir);
    renderResult();
  } catch (err) {
    if (seq !== loadSeq) return;
    if (err.status === 404) emptyState(ref);
    else render(view(), errorBanner("Can’t read the lineage store", err.message));
  }
}

/** Search failed before any lookup could run (server down, store error). */
export function searchError(message) {
  loadSeq++;
  render(view(), errorBanner("Search failed", message));
}

// Delegated clicks for the result actions (bound once).
document.addEventListener("click", (ev) => {
  const t = ev.target.closest("[data-copy-notify],[data-goto-cypher],[data-copy-cypher]");
  if (!t || !current) return;
  if (t.matches("[data-copy-notify]")) copyText(notifyText(current.notify), "Notify list copied");
  if (t.matches("[data-copy-cypher]")) copyText(current.cypher.join(";\n\n"), "Cypher copied");
  if (t.matches("[data-goto-cypher]")) {
    const pre = $("#cypher-block");
    pre?.scrollIntoView({ behavior: "smooth", block: "center" });
    pre?.focus({ preventScroll: true });
  }
});

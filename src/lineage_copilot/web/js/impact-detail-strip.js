// Detail strip under the Impact graph (wireframe block 6): selected node's hops + the Cypher sent to Relate.

import { esc, icon } from "./dom.js";
import { hopsFor, readersOf } from "./lineage-graph-models.js";

function readByLine(readers) {
  if (!readers.length) return "";
  const items = readers.map((x) =>
    `<span style="display:inline-flex;align-items:center;gap:6px;color:var(--node-dash)">${icon("layout-dashboard")}<span style="color:var(--foreground)">${esc(x.label || x.id)}</span></span>` +
    (x.owners.length ? `<span class="muted">· ${esc(x.owners.join(", "))}</span>` : ""));
  return `<p class="read-by"><span class="muted">Read by</span>${items.join('<span class="muted">,</span>')}</p>`;
}

function hopList(hops) {
  if (!hops.length) return "";
  return `<ol class="hops">${hops.map((h) =>
    `<li><p class="from">${esc(h.from)} → ${esc(h.to)}</p>${h.sql ? `<p class="sql">${esc(h.sql)}</p>` : ""}</li>`).join("")}</ol>`;
}

/** Left half: what the selected node is and how it is reached. */
function selectedBlock(ctx) {
  const { res, dir, node, notify } = ctx;
  if (!node) return `<p class="eyebrow">Click a node in the graph to see its SQL.</p>`;
  if (node.kind === "exposure") {
    const xid = node.id.slice(2);
    const x = (res.exposures || []).find((e) => e.id === xid) || {};
    const owners = (res.owners || []).filter((o) => o.assets.includes(xid)).map((o) => o.owner);
    return `<p class="eyebrow">Selected ${esc(x.type || "dashboard")}</p><p class="detail-id">${esc(x.label || xid)}</p>
      <ol class="hops"><li><p class="from">reads</p><p class="sql">${esc((x.via_tables || []).join(", ") || "—")}</p></li>
      ${owners.length ? `<li><p class="from">owned by</p><p class="sql">${esc(owners.join(", "))}</p></li>` : ""}</ol>`;
  }
  if (node.kind === "owner") {
    const name = node.id.slice(2);
    const o = (res.owners || []).find((x) => x.owner === name) || { assets: [] };
    const reasons = (notify || []).find((n) => n.owner === name)?.reasons || [];
    return `<p class="eyebrow">Selected owner</p><p class="detail-id">${esc(name)}</p>
      <ol class="hops"><li><p class="from">owns</p><p class="sql">${esc(o.assets.join(", "))}</p></li>
      ${reasons.map((r) => `<li><p class="sql">${esc(r)}</p></li>`).join("")}</ol>`;
  }
  const what = node.kind === "column" ? "column" : "table";
  const hops = hopsFor(res, node.id, dir);
  const intro = node.start
    ? `<p class="read-by muted">${dir === "impact" ? "The asset you are changing." : "The asset you are tracing."} ${
        node.tf ? `Built by <code>${esc(node.tf)}</code>` : ""}</p>`
    : "";
  const src = node.source ? `<p class="read-by"><span class="badge risk-info">raw source</span></p>` : "";
  return `<p class="eyebrow">${node.start ? "Starting" : "Selected"} ${what}</p><p class="detail-id">${esc(node.id)}</p>
    ${intro}${hopList(hops)}${src}${dir === "impact" ? readByLine(readersOf(res, node.id)) : ""}`;
}

/** Right half: every Cypher query the tool sent, copyable. */
function cypherBlock(cypher) {
  const n = cypher.length;
  return `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
      <p class="eyebrow">Cypher sent to Relate${n > 1 ? ` · ${n} queries` : ""}</p>
      <button type="button" class="btn btn-ghost" data-copy-cypher>${icon("copy")}Copy</button></div>
    <pre class="code-block" id="cypher-block" tabindex="0" style="margin-top:8px;max-height:280px">${esc(cypher.join("\n\n")) || "—"}</pre>`;
}

export function detailStrip(ctx) {
  return `<div class="detail"><div>${selectedBlock(ctx)}</div><div>${cypherBlock(ctx.cypher || [])}</div></div>`;
}

// Draws a lane-based lineage graph as SVG at 1:1 (viewBox = real pixels, the card scrolls sideways).
// Model: { lanes: [name], nodes: [{id, kind, lane, label, sub, tf?, start?, source?}], edges: [{from, to, soft?}] }.
// Node look copied from the approved wireframe: rx 10, 3px colour bar, label / sub / transform lines.

import { edgePath } from "./lineage-graph-edge-routing.js";
import { attachPanZoom } from "./lineage-graph-pan-zoom.js";

const NS = "http://www.w3.org/2000/svg";
const CHAR_W = 7.2; // ~12px mono glyph width
const LANE_GAP = 35;
const ROW_GAP = 22;
const TOP = 24; // room for lane captions
const MIN_W = 140;
const MAX_W = 210;
let graphSeq = 0; // unique <marker> id per graph: several graphs share the page

function el(tag, attrs = {}, text) {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== undefined && v !== false && v !== null) n.setAttribute(k, v === true ? "" : v);
  if (text != null) n.textContent = text; // textContent: data never becomes markup
  return n;
}

const nodeH = (n) => (n.tf ? 62 : 46);
const clip = (s, max) => (s.length > max ? `${s.slice(0, max - 1)}…` : s);

/** Order nodes inside each lane by the mean position of their parents (fewer crossings). */
function orderLanes(model) {
  const lanes = model.lanes.map(() => []);
  for (const n of model.nodes) lanes[n.lane].push(n);
  const parents = new Map(model.nodes.map((n) => [n.id, []]));
  for (const e of model.edges) parents.get(e.to)?.push(e.from);
  const rank = new Map();
  lanes.forEach((lane, li) => {
    if (li > 0) {
      const score = (n) => {
        const ps = parents.get(n.id).filter((p) => rank.has(p));
        return ps.length ? ps.reduce((s, p) => s + rank.get(p), 0) / ps.length : Infinity;
      };
      lane.sort((a, b) => score(a) - score(b) || a.label.localeCompare(b.label));
    }
    lane.forEach((n, i) => rank.set(n.id, i));
  });
  return lanes;
}

/** Compute x/y/w for every node. Returns {lanes, width, height, laneX}. */
export function layout(model) {
  const lanes = orderLanes(model);
  const laneX = [];
  let x = 0;
  lanes.forEach((lane) => {
    const textMax = Math.max(MIN_W / CHAR_W, ...lane.map((n) => Math.max(n.label.length, n.sub.length * 0.9, (n.tf || "").length)));
    const w = Math.min(MAX_W, Math.max(MIN_W, Math.round(textMax * CHAR_W + 30)));
    lane.forEach((n) => (n.w = w));
    laneX.push(x);
    x += (lane.length ? w : 60) + LANE_GAP;
  });
  const laneH = lanes.map((lane) => lane.reduce((s, n) => s + nodeH(n), 0) + Math.max(0, lane.length - 1) * ROW_GAP);
  const height = TOP + Math.max(46, ...laneH) + 4;
  lanes.forEach((lane, li) => {
    let y = TOP + (height - TOP - 4 - laneH[li]) / 2; // centre each lane vertically
    for (const n of lane) {
      n.x = laneX[li];
      n.y = Math.round(y);
      y += nodeH(n) + ROW_GAP;
    }
  });
  return { lanes, laneX, width: Math.max(0, x - LANE_GAP), height };
}

/** Ids on the path(s) from the start node to `id` (for highlighting). */
function pathTo(model, id) {
  const parents = new Map();
  for (const e of model.edges) (parents.get(e.to) || parents.set(e.to, []).get(e.to)).push(e);
  const hot = new Set();
  const seen = new Set();
  const walk = (nid) => {
    if (seen.has(nid)) return;
    seen.add(nid);
    for (const e of parents.get(nid) || []) {
      hot.add(`${e.from}>${e.to}`);
      walk(e.from);
    }
  };
  if (id) walk(id);
  return hot;
}

/**
 * Render into host. onSelect(id) fires on click / Enter. selected: id to outline + highlight path.
 * Lines are clipped to the node width; the full SQL lives in the detail strip.
 */
export function drawGraph(host, model, { selected, onSelect, label = "Lineage graph" } = {}) {
  const placed = layout(model);
  const { laneX, width } = placed;
  let { height } = placed;
  const byId = new Map(model.nodes.map((n) => [n.id, n]));
  const hot = pathTo(model, selected);
  const routes = [];
  let low = height;
  for (const e of model.edges) {
    const a = byId.get(e.from);
    const b = byId.get(e.to);
    if (!a || !b) continue;
    const between = model.nodes.filter((n) => n.lane > Math.min(a.lane, b.lane) && n.lane < Math.max(a.lane, b.lane));
    const r = edgePath(a, b, between, nodeH, LANE_GAP);
    low = Math.max(low, r.low + 8);
    routes.push({ e, d: r.d });
  }
  height = Math.ceil(low);
  const svg = el("svg", { class: "lg", viewBox: `0 0 ${width} ${height}`, width, height, role: "group", "aria-label": label });
  const defs = el("defs");
  const arrowId = `lg-arrow-${++graphSeq}`;
  const marker = el("marker", { id: arrowId, viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 6, markerHeight: 6, orient: "auto-start-reverse" });
  marker.append(el("path", { d: "M0,0 L10,5 L0,10 z", fill: "#b5b5bd" }));
  defs.append(marker);
  svg.append(defs);
  model.lanes.forEach((name, i) => svg.append(el("text", { class: "lg-lane", x: laneX[i] + 2, y: 12 }, name)));

  const edgeLayer = el("g");
  for (const { e, d } of routes) {
    edgeLayer.append(el("path", {
      class: "lg-edge", d, "data-soft": !!e.soft, "data-hot": hot.has(`${e.from}>${e.to}`), "marker-end": `url(#${arrowId})`,
    }));
  }
  const nodeLayer = el("g");
  for (const n of model.nodes) {
    const h = nodeH(n);
    const chars = Math.floor((n.w - 26) / CHAR_W);
    const g = el("g", {
      class: "lg-node", tabindex: 0, role: "button", "data-id": n.id, "data-kind": n.kind,
      "data-start": !!n.start, "data-source": !!n.source, "data-selected": n.id === selected,
      "aria-label": `${n.label}, ${n.sub}${n.tf ? `, ${n.tf}` : ""}`, "aria-pressed": n.id === selected,
    });
    g.append(el("title", {}, [n.id, n.tf].filter(Boolean).join("\n")));
    g.append(el("rect", { class: "box", x: n.x, y: n.y, width: n.w, height: h, rx: 10 }));
    g.append(el("rect", { class: "bar", x: n.x + 8, y: n.y + 10, width: 3, height: h - 20, rx: 1.5 }));
    g.append(el("text", { class: "label", x: n.x + 18, y: n.y + 20 }, clip(n.label, chars)));
    g.append(el("text", { class: "sub", x: n.x + 18, y: n.y + 36 }, clip(n.sub, Math.floor(chars * 1.1))));
    if (n.tf) g.append(el("text", { class: "tf", x: n.x + 18, y: n.y + 52 }, clip(n.tf, chars)));
    nodeLayer.append(g);
  }
  svg.append(edgeLayer, nodeLayer);
  host.replaceChildren(svg);
  attachPanZoom(host, width, height);

  if (onSelect) {
    const pick = (ev) => {
      const g = ev.target.closest?.(".lg-node");
      if (g) onSelect(g.dataset.id);
    };
    svg.addEventListener("click", pick);
    svg.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        pick(ev);
      }
    });
  }
  return svg;
}

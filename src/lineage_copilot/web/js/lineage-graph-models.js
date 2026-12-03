// Turn impact / root_cause tool results into the lane model drawn by lineage-graph-svg-renderer.js.
// Tool alignment: impact chain[k] is produced by transforms[k-1]; root_cause chain[k] is produced
// from chain[k+1] by transforms[k].

const tableOf = (id) => (id.includes(".") ? id.split(".")[0] : id);
const shortName = (id) => (id.includes(".") ? id.slice(id.indexOf(".") + 1) : id);
const hopLane = (h) => (h === 1 ? "1 HOP" : `${h} HOPS`);

/** Node fields shared by both directions. */
function assetNode(id, kind, lane, extra = {}) {
  const isColumn = kind === "column" || (kind !== "table" && kind !== "exposure" && id.includes("."));
  return {
    id, lane, kind: isColumn ? "column" : kind === "exposure" ? "exposure" : "table",
    label: isColumn ? shortName(id) : id, sub: isColumn ? tableOf(id) : kind === "exposure" ? "dashboard" : "table",
    ...extra,
  };
}

/** impact result → model: changed → hops → dashboards → owners. */
export function impactModel(res) {
  const start = res.start;
  const maxHop = Math.max(0, ...res.downstream.map((d) => d.hops));
  const lanes = ["CHANGED", ...Array.from({ length: maxHop }, (_, i) => hopLane(i + 1))];
  const nodes = [assetNode(start.id, start.kind, 0, { start: true, label: start.id })];
  const edges = [];
  const seen = new Set([start.id]);
  for (const d of res.downstream) {
    if (!seen.has(d.id)) {
      seen.add(d.id);
      nodes.push(assetNode(d.id, start.kind === "column" ? "column" : "table", d.hops, { tf: d.transforms?.[d.hops - 1] }));
    }
    edges.push({ from: d.chain[d.hops - 1], to: d.id });
  }
  const dedup = new Set();
  const uniqEdges = edges.filter((e) => !dedup.has(`${e.from}>${e.to}`) && dedup.add(`${e.from}>${e.to}`));

  const dashLane = res.exposures.length ? lanes.push("DASHBOARDS") - 1 : -1;
  for (const x of res.exposures) {
    nodes.push({ id: `x:${x.id}`, kind: "exposure", lane: dashLane, label: x.label || x.id, sub: x.type || "dashboard" });
    const via = new Set(x.via_tables || []);
    const readers = nodes.filter((n) => (n.kind === "column" || n.kind === "table") && via.has(tableOf(n.id)) && n.lane > 0);
    const from = readers.length ? readers : [nodes[0]];
    for (const r of from) uniqEdges.push({ from: r.id, to: `x:${x.id}`, soft: true });
  }
  if (res.owners.length) {
    const ownerLane = lanes.push("OWNERS") - 1;
    for (const o of res.owners) {
      const oid = `o:${o.owner}`;
      nodes.push({ id: oid, kind: "owner", lane: ownerLane, label: o.owner, sub: "owner" });
      const dash = o.assets.filter((a) => res.exposures.some((x) => x.id === a)).map((a) => `x:${a}`);
      if (dash.length) dash.forEach((d) => uniqEdges.push({ from: d, to: oid }));
      else {
        const owned = nodes.find((n) => n.lane < ownerLane && n.kind !== "owner" && o.assets.includes(tableOf(n.id)));
        if (owned) uniqEdges.push({ from: owned.id, to: oid, soft: true });
      }
    }
  }
  return { lanes, nodes, edges: uniqEdges };
}

/** root_cause result → model, reversed so sources sit on the left and the queried asset on the right. */
export function rootModel(res) {
  const start = res.start;
  const maxHop = Math.max(0, ...res.upstream.map((u) => u.hops));
  const lane = (h) => maxHop - h;
  const lanes = Array.from({ length: maxHop + 1 }, (_, i) => {
    const h = maxHop - i;
    return h === 0 ? "SELECTED" : h === maxHop ? `SOURCE · ${hopLane(h)} UP` : `${hopLane(h)} UP`;
  });
  const sources = new Set(res.sources || []);
  const tfOf = new Map(); // node id → transform that produces it from its upstream
  const edges = new Map();
  for (const u of res.upstream) {
    for (let k = 0; k < u.chain.length - 1; k++) {
      const child = u.chain[k];
      const parent = u.chain[k + 1];
      if (u.transforms?.[k] && !tfOf.has(child)) tfOf.set(child, u.transforms[k]);
      edges.set(`${parent}>${child}`, { from: parent, to: child });
    }
  }
  const kindOf = (id) => (start.kind === "column" ? "column" : "table");
  const nodes = [assetNode(start.id, start.kind, lane(0), { start: true, label: start.id, tf: tfOf.get(start.id) })];
  if (start.kind === "exposure") nodes[0].sub = "dashboard";
  for (const u of res.upstream) {
    if (nodes.some((n) => n.id === u.id)) continue;
    nodes.push(assetNode(u.id, kindOf(u.id), lane(u.hops), { tf: tfOf.get(u.id), source: u.is_source || sources.has(u.id) }));
  }
  return { lanes, nodes, edges: [...edges.values()] };
}

/** Hop list (from → to, SQL) for the detail strip, in reading order (upstream first). */
export function hopsFor(res, id, dir) {
  if (dir === "impact") {
    const d = res.downstream.find((x) => x.id === id);
    if (!d) return [];
    return d.chain.slice(1).map((to, i) => ({ from: d.chain[i], to, sql: d.transforms?.[i] }));
  }
  const u = res.upstream.find((x) => x.id === id);
  if (!u) return [];
  const out = [];
  for (let k = u.chain.length - 1; k > 0; k--) out.push({ from: u.chain[k], to: u.chain[k - 1], sql: u.transforms?.[k - 1] });
  return out;
}

/** Dashboards (with owners) that read the table of `id` — the "Read by" line. */
export function readersOf(res, id) {
  if (!res.exposures) return [];
  const t = tableOf(id);
  return res.exposures
    .filter((x) => (x.via_tables || []).includes(t))
    .map((x) => ({ ...x, owners: res.owners.filter((o) => o.assets.includes(x.id)).map((o) => o.owner) }));
}

export { tableOf, shortName };

// Edge paths for the lane graph. Neighbouring lanes get a plain S-curve; an edge that skips lanes
// (e.g. a 1-hop column feeding a dashboard) runs along a free horizontal channel so it never
// crosses a node box or its text.

const PAD = 7; // clearance around node boxes

const sCurve = (x1, y1, x2, y2) => {
  const mx = (x1 + x2) / 2;
  return `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`;
};

/** Free y closest to `want` given blocked [top, bottom] intervals; may sit above or below all of them. */
function freeY(blocked, want) {
  const sorted = blocked.sort((p, q) => p[0] - q[0]);
  const merged = [];
  for (const [t, b] of sorted) {
    const last = merged.at(-1);
    if (last && t <= last[1]) last[1] = Math.max(last[1], b);
    else merged.push([t, b]);
  }
  const candidates = [merged[0][0] - 4, merged.at(-1)[1] + 4]; // just above the first / below the last box
  for (let i = 0; i < merged.length - 1; i++) {
    const gapTop = merged[i][1];
    const gapBottom = merged[i + 1][0];
    if (gapBottom > gapTop) candidates.push(Math.max(gapTop, Math.min(gapBottom, want)));
  }
  const usable = candidates.filter((y) => y >= 18); // stay below the lane captions
  return usable.reduce((best, y) => (Math.abs(y - want) < Math.abs(best - want) ? y : best));
}

/**
 * Path from node a to node b. `between` = nodes in the lanes strictly between them, `h(n)` = node height,
 * `gap` = horizontal space between lanes. Returns {d, low}: the SVG path and its lowest y (to size the SVG).
 */
export function edgePath(a, b, between, h, gap) {
  const x1 = a.x + a.w;
  const y1 = a.y + h(a) / 2;
  const x2 = b.x - 2;
  const y2 = b.y + h(b) / 2;
  if (!between.length) return { d: sCurve(x1, y1, x2, y2), low: Math.max(y1, y2) };

  const lineY = (x) => y1 + ((y2 - y1) * (x - x1)) / (x2 - x1 || 1); // straight-line estimate
  const hits = between.some((n) => {
    const y = lineY(n.x + n.w / 2);
    return y > n.y - PAD && y < n.y + h(n) + PAD;
  });
  if (!hits) return { d: sCurve(x1, y1, x2, y2), low: Math.max(y1, y2) };

  const blocked = between.map((n) => [n.y - PAD, n.y + h(n) + PAD]);
  const wy = Math.round(freeY(blocked, (y1 + y2) / 2));
  const half = gap / 2;
  const d = `M${x1},${y1} C${x1 + half},${y1} ${x1 + half},${wy} ${x1 + gap},${wy} `
    + `L${x2 - gap},${wy} C${x2 - half},${wy} ${x2 - half},${y2} ${x2},${y2}`;
  return { d, low: Math.max(y1, y2, wy) };
}

// Canvas-style pan & zoom for a graph host: drag to pan, Ctrl/⌘ + wheel or trackpad pinch to zoom,
// +/−/fit buttons. State lives per host, so redrawing the SVG (e.g. on node select) keeps the view.

const MIN = 0.35;
const MAX = 2.5;
const states = new WeakMap();
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

function apply(host) {
  const st = states.get(host);
  const svg = host.querySelector("svg.lg");
  if (svg) svg.style.transform = `translate(${st.x}px, ${st.y}px) scale(${st.k})`;
  const pct = host.querySelector("[data-pz-level]");
  if (pct) pct.textContent = `${Math.round(st.k * 100)}%`;
}

/** Zoom by factor around a point (host-relative px). */
function zoomAt(host, factor, px, py) {
  const st = states.get(host);
  const k = clamp(st.k * factor, MIN, MAX);
  st.x = px - ((px - st.x) * k) / st.k;
  st.y = py - ((py - st.y) * k) / st.k;
  st.k = k;
  apply(host);
}

/** Fit the whole graph inside the host (never upscale past 100%), centred. */
function fit(host) {
  const st = states.get(host);
  const { width: hw, height: hh } = host.getBoundingClientRect();
  const k = clamp(Math.min((hw - 32) / st.w, (hh - 24) / st.h, 1), MIN, 1);
  Object.assign(st, { k, x: (hw - st.w * k) / 2, y: (hh - st.h * k) / 2 });
  apply(host);
}

function controls() {
  const box = document.createElement("div");
  box.className = "pz-controls";
  box.innerHTML = `<button type="button" class="icon-btn" data-pz="out" aria-label="Zoom out">−</button>
    <span data-pz-level aria-live="polite">100%</span>
    <button type="button" class="icon-btn" data-pz="in" aria-label="Zoom in">+</button>
    <button type="button" class="btn btn-ghost" data-pz="fit">Fit</button>`;
  return box;
}

function bind(host) {
  let drag = null;
  host.addEventListener("pointerdown", (ev) => {
    if (ev.button !== 0 || ev.target.closest(".pz-controls")) return;
    const st = states.get(host);
    drag = { id: ev.pointerId, sx: ev.clientX, sy: ev.clientY, x: st.x, y: st.y, moved: false };
  });
  host.addEventListener("pointermove", (ev) => {
    if (!drag || ev.pointerId !== drag.id) return;
    const dx = ev.clientX - drag.sx;
    const dy = ev.clientY - drag.sy;
    if (!drag.moved && Math.hypot(dx, dy) < 4) return; // a click on a node, not a pan
    if (!drag.moved) host.setPointerCapture(ev.pointerId);
    drag.moved = true;
    host.dataset.panning = "";
    const st = states.get(host);
    st.x = drag.x + dx;
    st.y = drag.y + dy;
    apply(host);
  });
  const end = (ev) => {
    if (!drag || ev.pointerId !== drag.id) return;
    if (drag.moved) host.addEventListener("click", (e) => e.stopPropagation(), { capture: true, once: true });
    delete host.dataset.panning;
    drag = null;
  };
  host.addEventListener("pointerup", end);
  host.addEventListener("pointercancel", end);
  host.addEventListener("wheel", (ev) => {
    if (!ev.ctrlKey && !ev.metaKey) return; // plain wheel scrolls the page; pinch arrives as ctrl+wheel
    ev.preventDefault();
    const r = host.getBoundingClientRect();
    zoomAt(host, Math.exp(-ev.deltaY * 0.01), ev.clientX - r.left, ev.clientY - r.top);
  }, { passive: false });
  host.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-pz]");
    if (!b) return;
    const r = host.getBoundingClientRect();
    if (b.dataset.pz === "fit") fit(host);
    else zoomAt(host, b.dataset.pz === "in" ? 1.25 : 0.8, r.width / 2, r.height / 2);
  });
}

/** Call after drawing `svg` (width w, height h) into host. First call fits; later calls keep the view. */
export function attachPanZoom(host, w, h) {
  host.classList.add("pz");
  host.style.height = `${clamp(h + 24, 240, 520)}px`;
  host.append(controls());
  const first = !states.has(host);
  if (first) {
    states.set(host, { k: 1, x: 0, y: 0, w, h });
    bind(host);
    requestAnimationFrame(() => fit(host)); // after layout, so the host has its size
  } else Object.assign(states.get(host), { w, h });
  apply(host);
}

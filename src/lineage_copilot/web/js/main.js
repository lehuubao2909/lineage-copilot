// Boot + hash router: #/impact?ref=orders.amount&dir=root, #/pr, #/ask.

import { api } from "./api.js";
import { $, $$, refreshIcons } from "./dom.js";
import { showAsk } from "./ask-view.js";
import { initSearch } from "./impact-search-combobox.js";
import { showImpact } from "./impact-view.js";
import { showPr } from "./pr-view.js";

const DEFAULT_REF = "orders.amount";
let meta = null;
let lastImpactKey = "";

function parseHash() {
  const [path, query = ""] = location.hash.replace(/^#\/?/, "").split("?");
  const params = new URLSearchParams(query);
  const view = ["impact", "pr", "ask"].includes(path) ? path : "impact";
  return { view, ref: params.get("ref") || DEFAULT_REF, dir: params.get("dir") === "root" ? "root" : "impact" };
}

const impactHash = (ref, dir) => `#/impact?ref=${encodeURIComponent(ref)}${dir === "root" ? "&dir=root" : ""}`;

function setDir(dir) {
  $$("[data-dir]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.dir === dir)));
}

function route() {
  const { view, ref, dir } = parseHash();
  document.body.dataset.view = view;
  $$("[data-view-only]").forEach((el) => (el.hidden = el.dataset.viewOnly !== view));
  $$("[data-route]").forEach((a) => (a.dataset.route === view ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  delete document.body.dataset.menuOpen;
  document.title = `${{ impact: "Impact", pr: "PR check", ask: "Ask" }[view]} · Lineage Copilot`;
  if (view === "impact") {
    search.setValue(ref);
    setDir(dir);
    const key = `${ref}|${dir}`;
    if (key !== lastImpactKey) {
      lastImpactKey = key;
      showImpact(ref, dir, (d) => {
        setDir(d);
        lastImpactKey = `${ref}|${d}`;
        history.replaceState(null, "", impactHash(ref, d));
      });
    }
  } else if (view === "pr") showPr();
  else showAsk(meta);
}

const search = initSearch((id, kind) => {
  const dir = kind === "exposure" ? "root" : parseHash().dir; // dashboards are leaves: trace them upstream
  const next = impactHash(id, dir);
  if (location.hash === next) {
    lastImpactKey = ""; // same URL (e.g. retry after an empty/error screen): no hashchange, so reload here
    route();
  } else location.hash = next;
});

document.addEventListener("click", (ev) => { // header toggle + the mobile copy above the result
  const b = ev.target.closest("[data-dir]");
  if (b) location.hash = impactHash(parseHash().ref, b.dataset.dir);
});
$("[data-open-menu]").addEventListener("click", () => (document.body.dataset.menuOpen = ""));
$("[data-close-menu]").addEventListener("click", () => delete document.body.dataset.menuOpen);
document.addEventListener("keydown", (ev) => ev.key === "Escape" && delete document.body.dataset.menuOpen);

async function loadMeta() {
  try {
    meta = await api.meta();
    const nodes = meta.nodes;
    $("#store-path").textContent = meta.store;
    $("#store-counts").textContent = `Relate · read-only · ${nodes} nodes · ${meta.relationships} edges`;
    $("#model-line").innerHTML = "";
    const dot = Object.assign(document.createElement("span"), { className: meta.has_key ? "dot" : "dot off" });
    $("#model-line").append(dot, document.createTextNode(meta.has_key ? `Claude · ${meta.model}` : "Offline · no API key"));
    if (parseHash().view === "ask") showAsk(meta);
  } catch {
    $("#store-counts").textContent = "Store unavailable";
  }
}

window.addEventListener("hashchange", route);
window.addEventListener("load", refreshIcons); // the lucide CDN script is deferred
route();
loadMeta();

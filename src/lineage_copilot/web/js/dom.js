// Tiny DOM helpers: escaping, icons, toast, clipboard. Every untrusted string goes through esc().

const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

/** HTML-escape anything (null → ""). */
export const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ESC[c]);

/** Lucide placeholder; refreshIcons() turns it into an SVG. */
export const icon = (name, extra = "") => `<i data-lucide="${name}"${extra ? ` ${extra}` : ""}></i>`;

/** Swap every <i data-lucide> under root for its SVG (no-op if the CDN failed). */
export function refreshIcons() {
  if (window.lucide?.createIcons) window.lucide.createIcons();
}

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

/** Set innerHTML and refresh icons in one go. */
export function render(el, html) {
  el.innerHTML = html;
  refreshIcons();
}

let toastTimer;
export function toast(message) {
  let el = $(".toast");
  if (!el) {
    el = document.createElement("div");
    el.className = "toast";
    el.setAttribute("role", "status");
    document.body.append(el);
  }
  el.textContent = message;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), 2200);
}

/** Copy text; falls back to a hidden textarea where the async API is blocked. */
export async function copyText(text, done = "Copied") {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const ta = Object.assign(document.createElement("textarea"), { value: text });
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.append(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }
  toast(done);
}

/** Two-letter initials for an owner slug: "exec-reporting" → "ER". */
export const initials = (s) =>
  String(s).split(/[-_\s.]+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("") || "?";

/** Debounced fn with .cancel() for a pending call. */
export const debounce = (fn, ms) => {
  let t;
  const d = (...a) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...a), ms);
  };
  d.cancel = () => clearTimeout(t);
  return d;
};

/** Error banner markup (title + message), escaped. */
export const errorBanner = (title, message, iconName = "circle-alert") =>
  `<div class="banner banner-error" role="alert">${icon(iconName)}<div><p class="title">${esc(title)}</p><p>${esc(message)}</p></div></div>`;

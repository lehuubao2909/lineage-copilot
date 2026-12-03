// Header search for the Impact screen: debounced fuzzy resolve → matches dropdown (keyboard friendly).
// Picking a match calls onPick(id, kind). Enter with no highlighted match picks the top match.

import { api } from "./api.js";
import { $, debounce, esc } from "./dom.js";
import { emptyState, searchError } from "./impact-view.js";

const KIND = { column: "column", table: "table", exposure: "dashboard" };

export function initSearch(onPick) {
  const input = $("#search");
  const box = $("#matches");
  let items = [];
  let active = -1;
  let seq = 0;

  const close = () => {
    box.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    active = -1;
  };

  const paint = () => {
    box.innerHTML = items.map((m, i) =>
      `<button type="button" role="option" id="match-${i}" data-i="${i}" aria-selected="${i === active}" tabindex="-1">
        <span class="id">${esc(m.id)}</span><span class="kind">${esc(KIND[m.kind] || m.kind)}</span></button>`).join("");
    box.hidden = !items.length;
    input.setAttribute("aria-expanded", String(!!items.length));
    if (active >= 0) input.setAttribute("aria-activedescendant", `match-${active}`);
  };

  /** → {items} | {stale: true} | {error}. Typing ignores errors; Enter shows them. */
  const lookup = async (text) => {
    const my = ++seq;
    try {
      const { result } = await api.resolve(text);
      if (my !== seq) return { stale: true };
      items = result;
      active = -1;
      if (document.activeElement === input) paint();
      return { items: result };
    } catch (err) {
      return my === seq ? { error: err.message } : { stale: true };
    }
  };

  const pick = (m) => {
    close();
    input.value = m.id;
    onPick(m.id, m.kind);
  };

  const commit = async () => {
    const text = input.value.trim();
    if (!text) return;
    typed.cancel(); // a pending keystroke lookup would make this one stale
    if (active >= 0 && items[active]) return pick(items[active]);
    const exact = items.find((m) => m.id === text);
    if (exact) return pick(exact);
    const res = await lookup(text);
    if (res.stale) return; // a newer search (or Enter) owns the result
    close();
    if (res.error) searchError(res.error);
    else if (res.items.length) pick(res.items[0]);
    else emptyState(text);
  };

  const typed = debounce((text) => (text.length >= 2 ? lookup(text) : close()), 250);
  input.addEventListener("input", () => typed(input.value.trim()));
  input.addEventListener("focus", () => items.length && input.value.trim() && paint());
  input.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      if (!items.length) return;
      ev.preventDefault();
      active = (active + (ev.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
      paint();
    } else if (ev.key === "Enter") {
      ev.preventDefault();
      commit();
    } else if (ev.key === "Escape") close();
  });
  box.addEventListener("mousedown", (ev) => ev.preventDefault()); // keep focus in the input
  box.addEventListener("click", (ev) => {
    const b = ev.target.closest("button[data-i]");
    if (b) pick(items[Number(b.dataset.i)]);
  });
  input.addEventListener("blur", () => setTimeout(close, 100));

  return { setValue: (v) => (input.value = v) };
}

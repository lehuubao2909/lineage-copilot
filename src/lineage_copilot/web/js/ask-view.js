// Ask screen: chat thread (max 880px), tool-call chips, answer, evidence graph, sticky composer.

import { api } from "./api.js";
import { $, errorBanner, esc, icon, render } from "./dom.js";
import { impactModel, rootModel } from "./lineage-graph-models.js";
import { drawGraph } from "./lineage-graph-svg-renderer.js";
import { markdownLite } from "./markdown-lite.js";

const SUGGESTIONS = [
  "What breaks if I rename stg_payments.amount?",
  "Why could the Board KPI Deck revenue be wrong?",
  "Who should I tell before dropping customers.first_name?",
];
const turns = []; // {question, pending, reply?, error?}
let meta = null; // null until /api/meta answers: the composer stays disabled
let offline = false;

const stepLabel = (s) => {
  let arg = s.input.ref ?? s.input.text ?? s.input.column ?? Object.values(s.input)[0];
  if (arg != null && typeof arg === "object") arg = JSON.stringify(arg);
  return `${s.tool}${arg != null ? ` ${typeof arg === "string" && s.tool === "resolve" ? `“${arg}”` : arg}` : ""}`;
};

/** Last impact/root_cause step with a result → evidence graph. */
function evidence(steps) {
  const s = [...steps].reverse().find((x) => x.result && (x.result.downstream?.length || x.result.upstream?.length));
  if (!s) return null;
  const model = s.tool === "impact" ? impactModel(s.result) : rootModel(s.result);
  return { model, edges: model.edges.length, ref: s.result.start.id, dir: s.tool === "impact" ? "impact" : "root" };
}

function replyHtml(t, i) {
  const r = t.reply;
  const chips = r.steps.map((s) => `<span class="step${s.error ? " err" : ""}">${icon(s.error ? "triangle-alert" : "check")}${esc(stepLabel(s))}</span>`).join("");
  const ev = evidence(r.steps);
  const showNote = r.note && !(r.offline && !meta.has_key); // the page-level banner already says "offline"
  const note = showNote ? `<div class="banner banner-warning">${icon("key-round")}<div><p class="title">${r.offline ? "Answering offline" : "Note"}</p><p>${esc(r.note)}</p></div></div>` : "";
  return `${note}${chips ? `<div class="steps">${chips}</div>` : ""}<div class="answer">${markdownLite(r.answer)}</div>
    ${ev ? `<div class="card"><div class="card-head"><span>Evidence · ${ev.edges} edge${ev.edges === 1 ? "" : "s"}</span>
      <a class="btn btn-ghost" href="#/impact?ref=${encodeURIComponent(ev.ref)}${ev.dir === "root" ? "&dir=root" : ""}">Open in Impact</a></div>
      <div class="graph-scroll" data-evidence="${i}"></div></div>` : ""}
    <p class="foot-note">${esc(r.model || "offline plan")} · ${r.steps.length} tool call${r.steps.length === 1 ? "" : "s"} · every claim is a path in ${esc(meta?.store || "the store")}</p>`;
}

function turnHtml(t, i) {
  let body;
  if (t.pending) body = `<div class="skel" style="height:24px;width:60%"></div><div class="skel" style="height:96px"></div><p class="foot-note">Walking the lineage graph…</p>`;
  else if (t.error) body = errorBanner("Couldn’t answer", t.error);
  else body = replyHtml(t, i);
  return `<div class="bubble-user">${esc(t.question)}</div>
    <div class="turn"><span class="brand-mark" aria-hidden="true">${icon("git-fork")}</span><div class="turn-body">${body}</div></div>`;
}

function emptyHtml() {
  return `<div class="empty" style="max-width:520px"><span class="tile" style="--tone:var(--primary)">${icon("sparkles")}</span>
    <h2>Ask about lineage, impact or owners</h2><p>Claude walks the Relate graph one edge at a time and cites the chain.</p>
    <div class="suggest">${SUGGESTIONS.map((s) => `<button type="button" class="btn btn-outline" data-suggest>${esc(s)}</button>`).join("")}</div></div>`;
}

function paint() {
  const keyBanner = meta && !meta.has_key
    ? `<div class="banner banner-warning" style="margin-bottom:16px">${icon("key-round")}<div><p class="title">No ANTHROPIC_API_KEY — answering offline</p>
       <p>Same graph, fixed plan instead of Claude. Add a key to .env and restart for the agent.</p></div></div>` : "";
  const busy = !meta || turns.some((t) => t.pending);
  const draft = $("#ask-input")?.value || ""; // keep what the user typed across re-renders
  render($("#view-ask"), `<div class="ask">${keyBanner}
    <div class="thread" aria-live="polite">${turns.length ? turns.map(turnHtml).join("") : emptyHtml()}</div>
    <form class="composer-wrap" id="ask-form"><div class="composer">
      <label class="sr-only" for="ask-input">Ask</label>
      <input id="ask-input" type="text" maxlength="2000" autocomplete="off" placeholder="Ask about lineage, impact, owners…" ${busy ? "disabled" : ""}>
      ${meta?.has_key ? `<label class="switch"><input type="checkbox" id="ask-offline" ${offline ? "checked" : ""}><i></i>Offline</label>` : ""}
      <button type="submit" class="btn btn-primary" style="width:36px;padding:0" aria-label="Send" ${busy ? "disabled" : ""}>${icon("arrow-up")}</button>
    </div></form></div>`);
  if (draft && $("#ask-input")) $("#ask-input").value = draft;
  turns.forEach((t, i) => {
    const host = document.querySelector(`[data-evidence="${i}"]`);
    const ev = t.reply && evidence(t.reply.steps);
    if (host && ev) {
      drawGraph(host, ev.model, { label: "Evidence graph" });
    }
  });
  if (!busy) $("#ask-input")?.focus({ preventScroll: true });
}

async function ask(question) {
  question = question.trim();
  if (!question || !meta || turns.some((t) => t.pending)) return;
  const turn = { question, pending: true };
  turns.push(turn);
  paint();
  document.querySelector(".thread")?.lastElementChild?.scrollIntoView({ behavior: "smooth", block: "end" });
  try {
    turn.reply = await api.ask(question, offline || !meta.has_key);
  } catch (err) {
    turn.error = err.message;
  }
  turn.pending = false;
  paint();
}

document.addEventListener("submit", (ev) => {
  if (ev.target.id !== "ask-form") return;
  ev.preventDefault();
  ask($("#ask-input").value);
});
document.addEventListener("click", (ev) => {
  const b = ev.target.closest("[data-suggest]");
  if (b) ask(b.textContent);
});
document.addEventListener("change", (ev) => {
  if (ev.target.id === "ask-offline") offline = ev.target.checked;
});

export function showAsk(m) {
  if (m) meta = m;
  paint();
}

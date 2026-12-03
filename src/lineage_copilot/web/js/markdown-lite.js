// Minimal, safe markdown → HTML for agent answers: escape first, then add a few tags.
// Supports paragraphs, -/* and 1. lists, ### headings, **bold**, `code`, whole-line _italic_. No links, no raw HTML.

import { esc } from "./dom.js";

const inline = (s) =>
  esc(s)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");

/** A whole line wrapped in _…_ (agent notes) becomes <em>; underscores inside ids are left alone. */
const emphasisLine = (line) => {
  const m = line.match(/^_(.+?)(\.?)_$/);
  return m ? `<em>${inline(m[1])}${m[2]}</em>` : inline(line);
};

export function markdownLite(text) {
  const out = [];
  let list = null; // "ul" | "ol"
  let para = [];
  const flushPara = () => {
    if (para.length) out.push(`<p>${para.map(emphasisLine).join("<br>")}</p>`);
    para = [];
  };
  const closeList = () => {
    if (list) out.push(`</${list}>`);
    list = null;
  };
  for (const raw of String(text ?? "").split("\n")) {
    const line = raw.trimEnd();
    const ul = line.match(/^\s*[-*]\s+(.*)$/);
    const ol = line.match(/^\s*\d+[.)]\s+(.*)$/);
    const h = line.match(/^#{1,4}\s+(.*)$/);
    if (ul || ol) {
      flushPara();
      const kind = ul ? "ul" : "ol";
      if (list !== kind) {
        closeList();
        out.push(`<${kind}>`);
        list = kind;
      }
      out.push(`<li>${inline((ul || ol)[1])}</li>`);
    } else if (h) {
      flushPara();
      closeList();
      out.push(`<h3>${inline(h[1])}</h3>`);
    } else if (!line.trim()) {
      flushPara();
      closeList();
    } else {
      closeList();
      para.push(line);
    }
  }
  flushPara();
  closeList();
  return out.join("");
}

"""Offline `ask` (no Claude credentials): a fixed plan instead of an LLM.

  1. find the node: explicit ids in the question (`orders.amount`, a table or
     dashboard name), else the top `resolve` candidate;
  2. upstream wording ("where does … come from", "why", "root cause") →
     `root_cause`; otherwise `impact` + `who_to_notify`;
  3. render the tool results as markdown with the lineage chains.

Same tools and graph as the agent — only the planning and wording differ.
"""

from __future__ import annotations

import re

from .agent_loop import AgentResult, AgentStep
from .lineage_graph_access import LineageGraph, LineageToolError
from .lineage_tools import call_tool

# downstream intent wins: "where is X used", "what breaks if the source changes" are impact questions
_DOWNSTREAM = re.compile(r"\b(break[s]?|impact\w*|affect\w*|use[sd]?|used by|downstream|depend\w*|chang\w+|"
                         r"drop\w*|renam\w+|remov\w+|notify|who|derived from)\b", re.I)
_UPSTREAM = re.compile(r"\b(come[s]? from|root cause|why|upstream|origin\w*|lineage of|sources? of)\b",
                       re.I)
_TOKEN = re.compile(r"[A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)?")
MAX_CHAINS = 8


def _find_node(question: str, graph: LineageGraph, steps: list[AgentStep]) -> str | None:
    """Precedence: explicit column ids > dashboard named by label > table/other names > fuzzy resolve."""
    tokens = sorted(set(_TOKEN.findall(question)), key=lambda t: (-t.count("."), -len(t)))
    columns, words = [t for t in tokens if "." in t], [t for t in tokens if "." not in t]

    def first_located(candidates: list[str]) -> str | None:
        for token in candidates:
            try:
                return graph.locate(token).key
            except LineageToolError:
                continue
        return None

    found = first_located(columns)
    if found:
        return found
    for row in graph.rows("MATCH (e:Exposure) RETURN e.name AS id, e.label AS label ORDER BY id"):
        names = [n for n in (row["label"], row["id"], row["id"].replace("_", " ")) if n]
        if any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", question, re.I) for n in names):  # whole words only
            return row["id"]
    found = first_located(words)
    if found:
        return found
    result = call_tool(graph, "resolve", {"text": question, "limit": 3})
    steps.append(AgentStep("resolve", {"text": question, "limit": 3}, result))
    candidates = result.get("result") or []
    return candidates[0]["id"] if candidates else None


def _chain(row: dict) -> str:
    return " → ".join(f"`{n}`" for n in row["chain"])


def offline_answer(question: str, graph: LineageGraph) -> AgentResult:
    steps: list[AgentStep] = []
    node = _find_node(question, graph, steps)
    if node is None:
        return AgentResult("No matching column, table or dashboard found — name one explicitly "
                           "(e.g. `orders.amount`).", steps, "offline")

    def run(tool: str, **args) -> dict:
        result = call_tool(graph, tool, args)
        steps.append(AgentStep(tool, args, result))
        return result

    lines = [f"_Offline mode (Claude not used): fixed plan over the lineage graph for `{node}`._", ""]
    if _UPSTREAM.search(question) and not _DOWNSTREAM.search(question):
        res = run("root_cause", ref=node)
        if "error" in res:
            return AgentResult(res["error"], steps, "offline")
        r = res["result"]
        lines.append(f"**`{node}` comes from:** {', '.join(f'`{s}`' for s in r['sources']) or 'no upstream (it is a source)'}")
        for row in [u for u in r["upstream"] if u["is_source"]][:MAX_CHAINS]:  # chain is start → source
            transforms = [t for t in row.get("transforms") or [] if t]
            lines.append(f"- {' ← '.join(f'`{n}`' for n in row['chain'])}"
                         + (f" (transforms: {'; '.join(transforms)})" if transforms else ""))
    else:
        res = run("impact", ref=node)
        if "error" in res:
            return AgentResult(res["error"], steps, "offline")
        r = res["result"]
        lines.append(f"**Changing `{node}` affects** {r['summary']}.")
        lines += [f"- {_chain(d)}" for d in r["downstream"][:MAX_CHAINS]]
        if r["exposures"]:
            lines.append("")
            lines.append("**Dashboards/exposures:** " + ", ".join(f"{e['label'] or e['id']} ({e['type']})"
                                                                 for e in r["exposures"]))
        notify = run("who_to_notify", ref=node).get("result") or {}
        if notify.get("notify"):
            lines += ["", "**Notify:**"] + [f"- {n['owner']} — {'; '.join(n['reasons'])}" for n in notify["notify"]]
    if res.get("depth_limited") or res.get("truncated"):
        lines.append("\n_Result is partial (depth limit or row cap reached)._")
    return AgentResult("\n".join(lines), steps, "offline")

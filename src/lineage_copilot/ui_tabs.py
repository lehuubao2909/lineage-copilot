"""The three Streamlit tabs. Every graph call goes through the `GraphWorker`.

Streamlit re-runs every tab on every interaction, so tool results and the
rendered graph HTML (~4 MB each) are cached — the store is read-only, so a
(tool, args) pair always gives the same answer. The Ask tab keeps its chat in
`st.session_state` and only calls the agent for a *new* question.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from lineage_copilot.graph_worker import GraphWorker
from lineage_copilot.lineage_tools import call_tool
from lineage_copilot.pr_diff_analyzer import add_graph_impact, analyze_patch
from lineage_copilot.pr_impact_report import render_markdown
from lineage_copilot.question_answering import answer_question
from lineage_copilot.ui_graph_render import impact_graph, root_cause_graph, to_html

EXAMPLES_DIR = Path("examples")
SAMPLE_QUESTIONS = [
    "What breaks if I rename stg_payments.amount?",
    "Why could the Board KPI Deck revenue be wrong?",
    "Who should I tell before dropping customers.first_name?",
]
_MD_IMAGE = re.compile(r"!\[")


@st.cache_data(show_spinner=False, max_entries=256)
def _tool(_worker: GraphWorker, store: str, name: str, args_json: str) -> dict:
    """Cached tool call (`store` is part of the cache key; `_worker` is not hashed)."""
    return _worker.run(call_tool, name, json.loads(args_json))


def tool(worker: GraphWorker, name: str, **args) -> dict:
    return _tool(worker, worker.graph.path, name, json.dumps(args, sort_keys=True))


@st.cache_data(show_spinner=False, max_entries=32)
def _graph_html(kind: str, result_json: str, height: int) -> str:
    builder = impact_graph if kind == "impact" else root_cause_graph
    return to_html(builder(json.loads(result_json)), height)


def _graph(kind: str, result: dict, height: int = 520) -> None:
    if not (result.get("downstream") or result.get("upstream") or result.get("exposures")):
        st.info("Nothing to draw — no lineage in that direction.")
        return
    components.html(_graph_html(kind, json.dumps(result, sort_keys=True, default=str), height), height=height + 10)


def _cypher(queries: list[str], label: str = "Cypher sent to Relate") -> None:
    with st.expander(f"{label} ({len(queries)})"):
        for q in queries:
            st.code(q, language="cypher")


# ---------------------------------------------------------------- impact explorer
def impact_tab(worker: GraphWorker) -> None:
    text = st.text_input("Find a column, table or dashboard", value="order amount",
                         help="Fuzzy: exact ids, Relate full-text and vector search are fused.")
    if not text.strip():
        return
    found = tool(worker, "resolve", text=text, limit=8)
    candidates = found.get("result") or []
    if not candidates:
        st.warning(found.get("error") or found.get("hint") or "No match.")
        return
    labels = {f"{c['id']}  ·  {c['kind']}  ·  {'+'.join(c['matched_by'])}": c for c in candidates}
    pick = labels[st.selectbox("Matches", list(labels))]
    modes = ["Where does it come from?"] if pick["kind"] == "exposure" else [
        "What breaks if it changes?", "Where does it come from?"]
    mode = st.segmented_control("Question", modes, default=modes[0]) or modes[0]
    if mode.startswith("What breaks"):
        _show_impact(worker, pick["id"])
    else:
        _show_root_cause(worker, pick["id"])


def _show_impact(worker: GraphWorker, ref: str) -> None:
    res = tool(worker, "impact", ref=ref)
    if "error" in res:
        st.warning(res["error"])
        return
    r = res["result"]
    cols = st.columns(4)
    for col, (label, value) in zip(cols, [("Downstream", len(r["downstream"])), ("Tables", len(r["impacted_tables"])),
                                          ("Dashboards", len(r["exposures"])), ("Owners", len(r["owners"]))]):
        col.metric(label, value)
    if res.get("depth_limited") or res.get("truncated"):
        st.caption("⚠️ Partial result (depth limit or row cap reached).")
    _graph("impact", r)
    notify = tool(worker, "who_to_notify", ref=ref)
    left, right = st.columns(2)
    with left:
        st.markdown("**Dashboards / exposures**")
        st.markdown("\n".join(f"- **{e['label'] or e['id']}** ({e['type']}) ← {', '.join(e['via_tables'])}"
                              + (" _(reads the whole table, not this column)_" if e.get("via_start_table_only") else "")
                              for e in r["exposures"]) or "_none_")
    with right:
        st.markdown("**Notify**")
        st.markdown("\n".join(f"- **{n['owner']}** — {'; '.join(n['reasons'])}"
                              for n in (notify.get("result") or {}).get("notify", [])) or "_nobody_")
    if r["downstream"]:
        st.dataframe([{"node": d["id"], "hops": d["hops"], "chain": " → ".join(d["chain"])} for d in r["downstream"]],
                     width="stretch", hide_index=True)
    _cypher(res["cypher"] + notify.get("cypher", []))


def _show_root_cause(worker: GraphWorker, ref: str) -> None:
    res = tool(worker, "root_cause", ref=ref)
    if "error" in res:
        st.warning(res["error"])
        return
    r = res["result"]
    st.markdown(f"**Raw sources:** {', '.join(f'`{s}`' for s in r['sources']) or '_it is a source_'}")
    if res.get("depth_limited") or res.get("truncated"):
        st.caption("⚠️ Partial result (depth limit or row cap reached).")
    _graph("root_cause", r)
    _cypher(res["cypher"])


# ---------------------------------------------------------------- PR diff
def pr_diff_tab(worker: GraphWorker, load_project, repo_root: Path) -> None:
    try:
        project = load_project()
    except Exception as exc:  # noqa: BLE001 - missing/broken dbt artifacts must not kill the other tabs
        st.error(f"dbt artifacts unavailable: {exc}")
        return
    examples = sorted(EXAMPLES_DIR.glob("*.patch")) if EXAMPLES_DIR.is_dir() else []
    choice = st.selectbox("Start from", [p.name for p in examples] + ["Paste my own diff"])
    preset = (EXAMPLES_DIR / choice).read_text() if choice.endswith(".patch") else ""
    diff = st.text_area("Unified diff (`git diff`) of dbt model files", value=preset, height=220, key=f"diff-{choice}")
    if st.button("Analyze impact", type="primary"):
        if not diff.strip():
            st.warning("Paste a unified diff first.")
        else:
            try:  # kept in session state so later widget reruns (graph picker) do not lose it
                st.session_state["pr"] = (diff, worker.run(
                    lambda g: add_graph_impact(analyze_patch(diff, project, repo_root), g)))
            except Exception as exc:  # noqa: BLE001 - PatchError or anything odd: message, not traceback
                st.session_state.pop("pr", None)
                st.error(str(exc) or type(exc).__name__)
    analysed, result = st.session_state.get("pr", (None, None))
    if result is None or analysed != diff:
        return
    st.markdown(render_markdown(result))
    drawable = [c for c in result.changes if c.impact]
    if drawable:
        names = {f"{c.kind}: {c.id}": c for c in drawable}
        change = names[st.selectbox("Graph for", list(names))] if len(names) > 1 else drawable[0]
        _graph("impact", change.impact)


# ---------------------------------------------------------------- ask
def _queue_pill() -> None:
    """Pill click → queue that question once, then clear the pill so reruns don't re-ask it."""
    st.session_state["ask_pending"] = st.session_state.get("ask_pill")
    st.session_state["ask_pill"] = None


def _render_turn(turn: dict, draw_graph: bool) -> None:
    st.chat_message("user").markdown(turn["question"])
    result, note = turn["result"], turn["note"]
    with st.chat_message("assistant"):
        if note and not turn["offline"]:
            st.caption(f"ℹ️ {note}")
        st.markdown(_MD_IMAGE.sub(r"\\![", result.answer))  # no remote-image beacons from model/graph text
    steps = [s for s in result.steps if s.tool in ("impact", "root_cause") and "result" in s.result]
    if steps and draw_graph:  # evidence of the last multi-hop tool call (newest turn only: ~4 MB each)
        _graph(steps[-1].tool, steps[-1].result["result"], 440)
    with st.expander(f"Tool calls ({len(result.steps)}) — model {result.model or 'offline'}"):
        for i, step in enumerate(result.steps, 1):
            status = "⚠️ " + step.result["error"] if "error" in step.result else "ok"
            st.markdown(f"**{i}. `{step.tool}`** `{json.dumps(step.input)}` → {status}")
            for q in step.result.get("cypher", []):
                st.code(q, language="cypher")


def ask_tab(worker: GraphWorker) -> None:
    history: list[dict] = st.session_state.setdefault("ask_history", [])
    offline = st.toggle("Offline mode (no Claude — fixed plan over the graph)", value=False)
    st.pills("Try", SAMPLE_QUESTIONS, key="ask_pill", on_change=_queue_pill)
    typed = st.chat_input("Ask about lineage, impact, owners…")
    question = typed or st.session_state.pop("ask_pending", None)
    if question:
        with st.spinner("Walking the lineage graph…"):
            result, note = answer_question(question, offline=offline, worker=worker)
        history.append({"question": question, "result": result, "note": note, "offline": offline})
    for i, turn in enumerate(reversed(history)):  # newest first
        _render_turn(turn, draw_graph=i == 0)
        st.divider()

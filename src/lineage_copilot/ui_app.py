"""Streamlit UI — `lineage-copilot ui` (runs `streamlit run` on this file).

Three tabs over the same read-only Relate store: impact explorer, PR diff,
and Ask (Claude agent, offline fallback). The store is opened once per
server process inside a `GraphWorker` thread (Relate connections are
thread-affine and Streamlit reruns on fresh threads).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

import streamlit as st

from lineage_copilot.agent_loop import model_name
from lineage_copilot.column_embedder import embed_texts
from lineage_copilot.dbt_artifacts_loader import load_dbt_project
from lineage_copilot.graph_worker import GraphWorker
from lineage_copilot.ui_graph_render import COLORS
from lineage_copilot.ui_tabs import ask_tab, impact_tab, pr_diff_tab


def _args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--store", default="data/lineage.rl")
    parser.add_argument("--artifacts", default="dbt/jaffle_shop/dbt-artifacts")
    parser.add_argument("--repo-root", default=".")
    return parser.parse_known_args(sys.argv[1:])[0]


@st.cache_resource(show_spinner="Opening the Relate lineage store…")
def get_worker(store: str) -> GraphWorker:
    worker = GraphWorker(store)
    warm = worker.submit(lambda _g: embed_texts(["warm-up"]))  # torch import ~15 s: start now, not on first search
    warm.add_done_callback(lambda f: f.exception() and logging.getLogger(__name__).error(
        "embedding model warm-up failed: %s", f.exception()))
    return worker


@st.cache_resource(show_spinner="Loading dbt artifacts…")
def get_project(artifacts: str):
    return load_dbt_project(Path(artifacts))


def _counts(graph) -> dict:
    rows = graph.rows("MATCH (n) UNWIND labels(n) AS l RETURN l AS label, count(*) AS n ORDER BY label")
    return {r["label"]: r["n"] for r in rows}


def _sidebar(worker: GraphWorker, store: str) -> None:
    st.sidebar.markdown("### Lineage store")
    st.sidebar.caption(f"`{store}` · Relate embedded graph DB, read-only")
    counts = worker.run(_counts)
    st.sidebar.markdown(" · ".join(f"**{counts.get(k, 0)}** {k}" for k in ("Column", "Table", "Exposure", "Owner",
                                                                          "Test")))
    st.sidebar.markdown("### Legend")
    st.sidebar.markdown("  \n".join(f"<span style='color:{c}'>●</span> {k}" for k, c in COLORS.items()),
                        unsafe_allow_html=True)
    st.sidebar.markdown("### Claude")
    if os.environ.get("ANTHROPIC_API_KEY"):
        st.sidebar.success(f"API key found · model `{model_name()}`")
    else:
        st.sidebar.info("No `ANTHROPIC_API_KEY` set — Ask tries an `ant auth login` profile, else answers offline.")


def main() -> None:
    st.set_page_config(page_title="Lineage Copilot", page_icon="🧭", layout="wide")
    st.title("🧭 Lineage Copilot")  # drawn before the (slow, first-run) store + model warm-up
    st.caption("Change a dbt column → what breaks, why, and who to tell. Every answer is a path in the Relate graph.")
    args = _args()
    if not Path(args.store).is_file():
        st.error(f"Lineage store `{args.store}` not found — run `uv run lineage-copilot ingest` first.")
        st.stop()
    worker = get_worker(args.store)
    _sidebar(worker, args.store)
    impact, pr, ask = st.tabs(["🔎 Impact explorer", "🧩 PR diff", "💬 Ask"])
    with impact:
        impact_tab(worker)
    with pr:
        pr_diff_tab(worker, lambda: get_project(args.artifacts), Path(args.repo_root))
    with ask:
        ask_tab(worker)


main()

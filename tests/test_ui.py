"""UI: graph builders, GraphWorker thread affinity, and a headless Streamlit run."""

import threading
from pathlib import Path

import pytest

from lineage_copilot.graph_worker import GraphWorker
from lineage_copilot.lineage_tools_impact import impact, root_cause
from lineage_copilot.ui_graph_render import impact_graph, root_cause_graph, to_html

ROOT = Path(__file__).resolve().parents[1]


def _ids(vg):
    return {n.id for n in vg.nodes}


def test_impact_graph_has_evidence_nodes(graph):
    vg = impact_graph(impact(graph, "stg_payments.amount")["result"])
    ids = _ids(vg)
    assert "column:stg_payments.amount" in ids and "exposure:board_kpi_deck" in ids and "owner:exec-reporting" in ids
    edges = {(r.source, r.target) for r in vg.relationships}
    assert ("column:stg_payments.amount", "column:orders.amount") in edges  # data-flow direction
    assert all(r.source in ids and r.target in ids for r in vg.relationships)


def test_root_cause_graph_flows_from_sources(graph):
    vg = root_cause_graph(root_cause(graph, "board_kpi_deck")["result"])
    edges = {(r.source, r.target, r.caption) for r in vg.relationships}
    assert ("table:revenue_monthly", "exposure:board_kpi_deck", "USES") in edges
    assert any(s == "table:raw_payments" for s, _, _ in edges)


def test_to_html_is_self_contained(graph):
    html = to_html(impact_graph(impact(graph, "orders")["result"]), height=300)
    assert "<script" in html and "300px" in html


def test_graph_worker_serves_other_threads(built_store):
    out = {}
    with GraphWorker(built_store[0]) as worker:
        t = threading.Thread(target=lambda: out.update(r=worker.run(lambda g: g.locate("orders").kind)))
        t.start()
        t.join()
    assert out["r"] == "table"


@pytest.fixture()
def app(monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.chdir(ROOT)  # app defaults: data/lineage.rl, dbt artifacts, examples/
    at = AppTest.from_file(str(ROOT / "src" / "lineage_copilot" / "ui_app.py"), default_timeout=120)
    return at.run()


def test_streamlit_app_impact_pr_and_ask(app):
    assert not app.exception
    assert [m.label for m in app.metric] == ["Downstream", "Tables", "Dashboards", "Owners"]
    analyze = next(b for b in app.button if b.label == "Analyze impact")
    analyze.click().run()
    assert not app.exception
    assert any("breaking column change" in m.value for m in app.markdown)
    app.toggle[0].set_value(True).run()  # offline mode for Ask
    app.chat_input[0].set_value("what breaks if customers.first_name changes").run()
    assert not app.exception
    assert any("crm_customer_export.full_name" in m.value for m in app.markdown)


# ---------------------------------------------------------------- phase-5 review regressions
def test_chat_history_survives_reruns_and_does_not_re_ask(app):
    app.toggle[0].set_value(True).run()  # offline: deterministic, no network
    app.chat_input[0].set_value("what breaks if customers.first_name changes").run()
    app.chat_input[0].set_value("where does revenue_monthly.net_revenue come from?").run()
    history = app.session_state["ask_history"]
    assert len(history) == 2
    app.text_input[0].set_value("customer").run()  # unrelated widget rerun
    assert len(app.session_state["ask_history"]) == 2  # nothing re-asked, nothing lost
    assert sum(1 for m in app.chat_message if m.name == "user") == 2


def test_graph_worker_is_reentrant(built_store):
    with GraphWorker(built_store[0]) as worker:
        assert worker.run(lambda g: worker.run(lambda g2: g2 is g)) is True


def test_answer_question_with_worker_offline(built_store):
    from lineage_copilot.question_answering import answer_question

    with GraphWorker(built_store[0]) as worker:
        result, note = answer_question("what breaks if orders.amount changes", offline=True, worker=worker)
    assert note == "offline mode requested" and "Revenue Dashboard" in result.answer


def test_agent_tools_run_through_custom_runner():
    from types import SimpleNamespace as NS

    from lineage_copilot.agent_loop import run_agent

    calls = []
    responses = [NS(content=[NS(type="tool_use", id="t1", name="describe", input={"ref": "orders"})],
                    stop_reason="tool_use", model="m"),
                 NS(content=[NS(type="text", text="done")], stop_reason="end_turn", model="m")]
    client = NS(beta=NS(messages=NS(create=lambda **_: responses.pop(0))))
    result = run_agent("q", None, client=client, run_tool=lambda n, a: calls.append((n, a)) or {"tool": n})
    assert calls == [("describe", {"ref": "orders"})] and result.answer == "done"


def test_owner_without_drawn_assets_is_not_drawn():
    result = {"start": {"kind": "column", "id": "a.x"}, "downstream": [], "exposures": [],
              "owners": [{"owner": "ghost-team", "assets": ["not_drawn_table_zzz"]}]}
    ids = _ids(impact_graph(result))
    assert "owner:ghost-team" not in ids


def test_report_escapes_diff_controlled_paths():
    from lineage_copilot.pr_diff_analyzer import PrImpact
    from lineage_copilot.pr_impact_report import render_markdown

    md = render_markdown(PrImpact([], ["![pwn](https://evil/beacon.png) [click](https://evil)x.sql: not a model"]))
    assert "](https://evil" not in md.replace("\\]\\(", "")  # brackets/parens escaped
    assert "\\!\\[pwn\\]" in md


def test_offline_label_beats_bare_table_word(graph):
    from lineage_copilot.offline_answer import offline_answer

    res = offline_answer("Why could the Board KPI Deck revenue for orders be wrong?", graph)
    assert res.steps[0].input["ref"] == "board_kpi_deck"

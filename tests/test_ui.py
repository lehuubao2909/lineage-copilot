"""Web UI: FastAPI endpoints (TestClient), static page, GraphWorker thread affinity, agent plumbing."""

import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lineage_copilot.graph_worker import GraphWorker
from lineage_copilot.web_app import create_app

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def client(built_store, artifacts_dir):
    app = create_app(built_store[0], artifacts_dir, repo_root=ROOT, examples_dir=ROOT / "examples",
                     warm_embeddings=False, allowed_hosts=("testserver",))
    try:
        with TestClient(app) as c:
            yield c
    finally:
        app.state.worker.close()  # release the store before the next test opens it


def test_index_and_static_assets_are_served(client):
    page = client.get("/")
    assert page.status_code == 200 and "Lineage Copilot" in page.text and "/static/js/main.js" in page.text
    assert client.get("/static/js/main.js").status_code == 200
    assert client.get("/static/tokens.css").status_code == 200


def test_meta_counts_the_store(client):
    meta = client.get("/api/meta").json()
    assert meta["counts"]["Column"] > 0 and meta["counts"]["Exposure"] >= 1 and meta["relationships"] > 0
    assert set(meta) >= {"store", "model", "has_key"}
    assert meta["nodes"] < sum(meta["counts"].values())  # multi-label nodes counted once


def test_impact_returns_paths_notify_and_cypher(client):
    body = client.get("/api/impact", params={"ref": "orders.amount"}).json()
    res = body["result"]
    assert {d["id"] for d in res["downstream"]} >= {"revenue_daily.total_revenue", "revenue_monthly.net_revenue"}
    assert {x["label"] for x in res["exposures"]} == {"Board KPI Deck", "Revenue Dashboard"}
    assert {n["owner"] for n in body["notify"]} == {"exec-reporting", "finance-analytics"}
    assert any("DERIVES_FROM" in q for q in body["cypher"])


def test_unknown_ref_is_404_with_the_tool_message(client):
    r = client.get("/api/impact", params={"ref": "no_such_table_zzz.col"})
    assert r.status_code == 404 and r.json()["detail"]


def test_dashboard_impact_points_to_root_cause(client):
    r = client.get("/api/impact", params={"ref": "board_kpi_deck"})
    assert r.status_code == 409 and "root_cause" in r.json()["detail"]  # the page switches direction on this
    up = client.get("/api/root-cause", params={"ref": "board_kpi_deck"}).json()["result"]
    assert "raw_payments" in up["sources"]


def test_foreign_host_header_is_rejected(client):
    assert client.get("/api/meta", headers={"host": "evil.example"}).status_code == 400  # DNS rebinding


def test_resolve_finds_fuzzy_matches(client):
    body = client.get("/api/resolve", params={"text": "order amount"}).json()
    assert body["result"] and body["result"][0]["id"] == "orders.amount"


def test_pr_impact_on_rename_example(client):
    examples = {e["name"]: e["diff"] for e in client.get("/api/examples").json()}
    body = client.post("/api/pr-impact", json={"diff": examples["rename-amount.patch"]}).json()
    assert body["risk"] == "high" and body["breaking"] == 1
    change = body["changes"][0]
    assert change["id"] == "orders.amount" and change["new_column"] == "order_amount"
    assert "PR impact" in body["markdown"]


@pytest.mark.parametrize("diff", ["", "not a diff at all"])
def test_pr_impact_rejects_bad_input(client, diff):
    assert client.post("/api/pr-impact", json={"diff": diff}).status_code == 422


def test_pr_impact_caps_diff_size(client):
    assert client.post("/api/pr-impact", json={"diff": "x" * 200_001}).status_code == 422


def test_ask_offline_walks_the_graph(client):
    body = client.post("/api/ask", json={"question": "what breaks if customers.first_name changes",
                                         "offline": True}).json()
    assert body["offline"] is True and "crm_customer_export.full_name" in body["answer"]
    assert body["steps"] and body["steps"][0]["tool"] == "impact" and body["steps"][0]["result"]


def test_ask_rejects_empty_question(client):
    assert client.post("/api/ask", json={"question": ""}).status_code == 422


# ---------------------------------------------------------------- worker + agent plumbing
def test_graph_worker_serves_other_threads(built_store):
    out = {}
    with GraphWorker(built_store[0]) as worker:
        t = threading.Thread(target=lambda: out.update(r=worker.run(lambda g: g.locate("orders").kind)))
        t.start()
        t.join()
    assert out["r"] == "table"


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

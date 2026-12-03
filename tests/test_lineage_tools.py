"""Golden tests for the agent tools on the jaffle_shop lineage store."""

import time

import pytest

from lineage_copilot.lineage_tools import TOOLS, call_tool


def run(graph, name, **args):
    out = call_tool(graph, name, args)
    assert "error" not in out, out
    assert out["cypher"], "every tool must expose the Cypher it ran"
    return out["result"]


def test_impact_of_staging_amount_reaches_all_four_exposures(graph):
    r = run(graph, "impact", ref="stg_payments.amount")
    assert {e["id"] for e in r["exposures"]} == {
        "board_kpi_deck", "crm_customer_sync", "customer_ltv_report", "revenue_dashboard"}
    chains = {d["id"]: d["chain"] for d in r["downstream"]}
    assert chains["revenue_monthly.revenue"] == [
        "stg_payments.amount", "orders.amount", "revenue_daily.total_revenue", "revenue_monthly.revenue"]
    assert "exec-reporting" in {o["owner"] for o in r["owners"]}


def test_pii_column_only_reaches_crm(graph):
    r = run(graph, "impact", ref="customers.first_name")
    assert [e["id"] for e in r["exposures"]] == ["crm_customer_sync"]


def test_table_impact_uses_depends_on(graph):
    r = run(graph, "impact", ref="stg_customers")
    assert {d["id"] for d in r["downstream"]} == {"customers", "customer_segments", "crm_customer_export"}


def test_root_cause_finds_raw_sources_with_transforms(graph):
    r = run(graph, "root_cause", ref="revenue_monthly.net_revenue")
    assert r["sources"] == ["raw_orders.status", "raw_payments.amount"]
    raw = next(u for u in r["upstream"] if u["id"] == "raw_payments.amount")
    assert raw["transforms"][-1] == "source.amount / 100"


def test_root_cause_of_exposure_walks_tables(graph):
    assert run(graph, "root_cause", ref="Board KPI Deck")["sources"] == ["raw_orders", "raw_payments"]


def test_path_from_raw_pii_to_crm(graph):
    r = run(graph, "path", from_ref="raw_customers.first_name", to_ref="crm_customer_sync")
    assert r["chain"][0] == "raw_customers.first_name" and r["chain"][-1] == "crm_customer_sync"
    assert r["hops"] == 5


def test_who_to_notify_explains_reasons(graph):
    notify = {n["owner"]: n["reasons"] for n in run(graph, "who_to_notify", ref="customers.first_name")["notify"]}
    assert set(notify) == {"growth-analytics", "marketing-ops"}
    assert any("CRM Customer Sync" in r for r in notify["marketing-ops"])


def test_next_hop_only_returns_real_edges_ranked_by_goal(graph):
    r = run(graph, "next_hop", ref="orders.amount", direction="downstream", goal="revenue after returns")
    ids = [n["id"] for n in r["neighbours"]]
    assert set(ids) == {"revenue_daily.total_revenue", "revenue_daily.returned_revenue"}
    assert all("relevance" in n for n in r["neighbours"])
    leaf = call_tool(graph, "next_hop", {"ref": "board_kpi_deck", "direction": "downstream"})
    assert leaf["result"]["neighbours"] == [] and "end of the lineage" in leaf["hint"]


def test_resolve_finds_fuzzy_targets(graph):
    assert run(graph, "resolve", text="Revenue Dashboard")[0]["id"] == "revenue_dashboard"
    top = [c["id"] for c in run(graph, "resolve", text="customer name PII")[:3]]
    assert "customers.first_name" in top


def test_describe_flags_doc_drift(graph):
    r = run(graph, "describe", ref="customers.total_order_amount")
    assert r["exists"] is False and "doc drift" in r["warning"]


@pytest.mark.parametrize("name,args,msg", [
    ("impact", {"ref": "nope"}, "resolve("),
    ("impact", {"ref": "board_kpi_deck"}, "root_cause"),
    ("next_hop", {"ref": "orders", "direction": "sideways"}, "upstream"),
    ("impact", {"reff": "x"}, "bad arguments"),
    ("impact", {"ref": "orders", "max_depth": "lots"}, "integer"),
    ("drop_table", {}, "unknown tool"),
])
def test_errors_tell_agent_how_to_recover(graph, name, args, msg):
    assert msg in call_tool(graph, name, args)["error"]


def test_graph_queries_are_fast(graph):
    for name, args in [("impact", {"ref": "raw_payments.amount"}), ("root_cause", {"ref": "board_kpi_deck"}),
                       ("path", {"from_ref": "raw_orders.status", "to_ref": "board_kpi_deck"})]:
        t = time.perf_counter()
        run(graph, name, **args)
        assert time.perf_counter() - t < 0.2, name


def test_registry_schemas_are_valid():
    for tool in TOOLS.values():
        schema = tool.input_schema()
        assert set(schema["required"]) <= set(schema["properties"])

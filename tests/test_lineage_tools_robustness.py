"""Robustness: realistic graph shapes (fan-out diamonds, hub tables), hostile agent
input, and path() direction semantics. Regression tests for the phase-3 review."""

import time

import pytest
import relate

from lineage_copilot.lineage_graph_access import LineageGraph
from lineage_copilot.lineage_tools import call_tool

LAYERS, WIDTH, PARENTS = 12, 30, 4


@pytest.fixture(scope="module")
def stress_graph(tmp_path_factory):
    """Diamond column lineage (12 layers x 30 cols, 4 parents each) + a hub table."""
    path = tmp_path_factory.mktemp("stress") / "stress.rl"
    conn = relate.connect(str(path))
    for i in range(LAYERS):
        conn.execute("CREATE (t:Table:Model {name: $t, unique_id: $t}) WITH t "
                     "UNWIND $cols AS c CREATE (t)-[:HAS_COLUMN]->(:Column {id: c, name: c})",
                     {"t": f"L{i}", "cols": [f"L{i}.c{j}" for j in range(WIDTH)]})
    edges = [{"d": f"L{i}.c{j}", "u": f"L{i - 1}.c{(j + k) % WIDTH}"}
             for i in range(1, LAYERS) for j in range(WIDTH) for k in range(PARENTS)]
    conn.execute("UNWIND $e AS e MATCH (d:Column {id: e.d}), (u:Column {id: e.u}) "
                 "CREATE (d)-[:DERIVES_FROM {transform: ''}]->(u)", {"e": edges})
    conn.execute("CREATE (h:Table:Model {name: 'hub', unique_id: 'hub'}) WITH h "
                 "UNWIND range(1, 150) AS i CREATE (h)-[:HAS_COLUMN]->(:Column {id: 'hub.c' + toString(i), name: 'c' + toString(i)})")
    conn.execute("MATCH (h:Table {name: 'hub'}) UNWIND range(1, 120) AS i "
                 "CREATE (:Table:Model {name: 'd' + toString(i)})-[:DEPENDS_ON]->(h)")
    conn.execute("MATCH (h:Table {name: 'hub'}) UNWIND range(1, 8) AS i "
                 "CREATE (h)-[:DEPENDS_ON]->(:Table:Model {name: 'u' + toString(i)})")
    conn.execute("MATCH (h:Table {name: 'hub'}) UNWIND range(1, 15) AS i "
                 "CREATE (:Exposure {name: 'e' + toString(i), label: 'E', type: 'dashboard'})-[:USES]->(h)")
    conn.close()
    with LineageGraph(path) as g:
        yield g


def ok(graph, name, **args):
    out = call_tool(graph, name, args)
    assert "error" not in out, out
    return out


def test_root_cause_default_depth_survives_diamond_fanout(stress_graph):
    t = time.perf_counter()
    out = ok(stress_graph, "root_cause", ref=f"L{LAYERS - 1}.c0")
    assert time.perf_counter() - t < 2
    assert out.get("depth_limited") is True  # 11 layers up, default max_depth 10
    assert out["truncated"] is True  # far more than 50 upstream columns; list capped


def test_impact_survives_diamond_fanout(stress_graph):
    out = ok(stress_graph, "impact", ref="L0.c0", max_depth=10)
    assert out["truncated"] is True and len(out["result"]["downstream"]) == 50


def test_describe_hub_table_has_no_row_explosion(stress_graph):
    t = time.perf_counter()
    r = ok(stress_graph, "describe", ref="hub")["result"]
    assert time.perf_counter() - t < 1
    assert r["columns_truncated"] and len(r["dependents"]) == 50 and len(r["exposures"]) == 15


@pytest.mark.parametrize("name,args", [
    ("resolve", {"text": "orders", "limit": "abc"}),
    ("resolve", {"text": "orders", "limit": float("inf")}),
    ("resolve", {"text": 123}),
    ("impact", {"ref": "orders", "max_depth": float("inf")}),
    ("impact", {"ref": ["orders"]}),
    ("impact", {"ref": "orders", "max_depth": True}),
    ("next_hop", {"ref": "orders", "direction": 5}),
    ("next_hop", {"ref": "orders", "direction": "upstream", "goal": 7}),
    ("next_hop", {"ref": "orders", "direction": "upstream", "limit": "x"}),
])
def test_hostile_inputs_return_errors_not_crashes(graph, name, args):
    assert "error" in call_tool(graph, name, args)


def test_non_dict_arguments(graph):
    assert "object" in call_tool(graph, "impact", ["orders"])["error"]


def test_fulltext_operators_do_not_crash_resolve(graph):
    ok(graph, "resolve", text="revenue AND NOT margin OR x")


def test_resolve_drops_weak_semantic_matches(graph):
    for c in ok(graph, "resolve", text="zzqx qwv")["result"]:
        assert "fulltext" in c["matched_by"] or "exact" in c["matched_by"] or c["similarity"] >= 0.3


def test_path_directions(graph):
    assert ok(graph, "path", from_ref="orders", to_ref="orders")["result"]["direction"] == "same_node"
    r = ok(graph, "path", from_ref="crm_customer_sync", to_ref="raw_customers.first_name")["result"]
    assert r["direction"] == "b_feeds_a" and r["chain"][0] == "raw_customers.first_name"
    unrelated = ok(graph, "path", from_ref="customers.first_name", to_ref="revenue_monthly.revenue")
    assert unrelated["result"]["direction"] == "related_only" and "no data flows" in unrelated["note"]


def test_path_column_to_table_is_column_precise(graph):
    r = ok(graph, "path", from_ref="raw_payments.amount", to_ref="board_kpi_deck")["result"]
    assert r["direction"] == "a_feeds_b" and "DEPENDS_ON" not in r["edges"]
    assert "revenue_monthly.revenue" in r["chain"] or "revenue_monthly.net_revenue" in r["chain"] \
        or "revenue_monthly.coupon_share" in r["chain"]


def test_column_impact_flags_start_table_only_exposures(graph):
    # orders.status reaches revenue_daily via returned_revenue, so no exposure is start-table-only;
    # a column of revenue_daily itself reaches Revenue Dashboard only through its own table.
    exps = ok(graph, "impact", ref="revenue_daily.order_count")["result"]["exposures"]
    dash = next(e for e in exps if e["id"] == "revenue_dashboard")
    assert dash["via_start_table_only"] is True


def test_every_tool_logs_locate_queries(graph):
    assert len(ok(graph, "describe", ref="orders.amount")["cypher"]) >= 2  # locate + describe

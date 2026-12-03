"""End-to-end: ingest into a temp single-file store and query it."""

import pytest

from lineage_copilot.graph_ingest import ingest
from lineage_copilot.relate_store import open_store, query


@pytest.fixture()
def store(built_store):
    return built_store


def test_store_is_single_file_and_stats(store):
    out, stats = store
    assert out.is_file()
    assert not list(out.parent.glob(".ingest-*"))  # per-run temp dir cleaned up
    assert stats.nodes["Column"] == 61 and stats.relationships["DERIVES_FROM"] == 59
    assert stats.missing_documented_columns == ["customers.total_order_amount"]


def test_raw_column_impacts_every_exposure(store):
    out, _ = store
    with open_store(out) as conn:
        rows = query(
            conn,
            "MATCH (:Column {id: $id})<-[:DERIVES_FROM]-+(:Column)<-[:HAS_COLUMN]-(:Table)"
            "<-[:USES]-(e:Exposure) RETURN DISTINCT e.name AS name ORDER BY name",
            {"id": "raw_payments.amount"},
        )
    assert [r["name"] for r in rows] == [
        "board_kpi_deck", "crm_customer_sync", "customer_ltv_report", "revenue_dashboard",
    ]


def test_vector_search_finds_revenue_columns(store):
    from lineage_copilot.column_embedder import embed_texts

    out, _ = store
    with open_store(out) as conn:
        rows = query(
            conn,
            "MATCH (c:Column) SEARCH c IN (VECTOR INDEX column_embedding FOR $q LIMIT 3) "
            "SCORE AS s RETURN c.id AS id",
            {"q": embed_texts(["monthly revenue after returns"])[0]},
        )
    assert "revenue_monthly.net_revenue" in [r["id"] for r in rows]


def test_refuses_non_rl_output(artifacts_dir, tmp_path):
    with pytest.raises(ValueError, match=r"\.rl"):
        ingest(artifacts_dir, tmp_path / "lineage.db")


def test_refuses_swap_while_store_open(store, artifacts_dir):
    out, _ = store
    with open_store(out):  # another process/connection holds the lock
        with pytest.raises(RuntimeError, match="open in another process"):
            ingest(artifacts_dir, out)

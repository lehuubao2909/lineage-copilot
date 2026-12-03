"""Regression tests on a tiny hand-written dbt project covering real-world edge cases:
a source sharing its name with a model, upper-case catalog (Snowflake style),
a model missing from the catalog (ephemeral), and a list-valued owner."""

import json

import pytest

from lineage_copilot.column_lineage_extractor import extract_column_lineage
from lineage_copilot.dbt_artifacts_loader import load_dbt_project


def _node(uid, name, schema, sql=None, columns=None, meta=None, rtype="model"):
    return {
        "unique_id": uid, "name": name, "resource_type": rtype, "database": "db", "schema": schema,
        "alias": name, "compiled_code": sql, "columns": columns or {}, "config": {"meta": meta or {}},
        "depends_on": {"nodes": []}, "description": "", "original_file_path": f"models/{name}.sql",
    }


def _cat(name, schema, cols):
    return {"metadata": {"database": "db", "schema": schema, "name": name},
            "columns": {c: {"name": c, "type": "INT"} for c in cols}}


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    d = tmp_path_factory.mktemp("synthetic")
    manifest = {
        "metadata": {"adapter_type": "snowflake"},
        "nodes": {
            "model.p.stg_orders": _node("model.p.stg_orders", "stg_orders", "main",
                                        'select id as order_id from "db"."raw"."orders"',
                                        {"order_id": {"description": "Order key"}}),
            "model.p.orders": _node("model.p.orders", "orders", "main",
                                    'select order_id from "db"."main"."stg_orders"',
                                    meta={"owner": ["finance", "ops"]}),
            "model.p.eph": _node("model.p.eph", "eph", "main", "select 1 as x",
                                 {"x": {"description": "Ephemeral col"}}),
        },
        "sources": {
            "source.p.raw.orders": {**_node("source.p.raw.orders", "orders", "raw", rtype="source"),
                                    "source_name": "raw", "identifier": "orders"},
        },
        "exposures": {},
    }
    catalog = {
        "nodes": {"model.p.stg_orders": _cat("STG_ORDERS", "MAIN", ["ORDER_ID"]),
                  "model.p.orders": _cat("orders", "main", ["order_id"])},
        "sources": {"source.p.raw.orders": _cat("orders", "raw", ["id"])},
    }
    (d / "manifest.json").write_text(json.dumps(manifest))
    (d / "catalog.json").write_text(json.dumps(catalog))
    return load_dbt_project(d)


def test_source_and_model_with_same_name_do_not_collide(project):
    edges = {(e.downstream, e.upstream) for e in extract_column_lineage(project).edges}
    assert ("stg_orders.order_id", "raw.orders.id") in edges  # source, not the `orders` model
    assert ("orders.order_id", "stg_orders.order_id") in edges
    assert ("stg_orders.order_id", "orders.order_id") not in edges


def test_uppercase_catalog_is_not_drift(project):
    cols = project.table_by_name("stg_orders").columns
    assert [(c.name, c.exists, c.documented) for c in cols] == [("order_id", True, True)]


def test_table_missing_from_catalog_claims_no_drift(project):
    (col,) = project.table_by_name("eph").columns
    assert col.exists is None


def test_list_owner_is_normalised(project):
    assert project.table_by_name("orders").owner == "finance"
    assert project.adapter_type == "snowflake"

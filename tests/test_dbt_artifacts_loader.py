from pathlib import Path

import pytest

from lineage_copilot.dbt_artifacts_loader import load_dbt_project


def test_loads_models_seeds_exposures_tests(project):
    kinds = sorted(t.resource_type for t in project.tables.values())
    assert kinds.count("model") == 9 and kinds.count("seed") == 3
    assert {e.name for e in project.exposures} >= {"revenue_dashboard", "board_kpi_deck"}
    assert any(t.name == "unique" and t.column_name == "customer_id" for t in project.tests)


def test_owner_meta_is_read(project):
    assert project.table_by_name("revenue_monthly").owner == "finance-analytics"
    assert project.table_by_name("stg_orders").owner == "data-platform"


def test_doc_drift_flags_documented_but_missing_column(project):
    cols = {c.name: c for c in project.table_by_name("customers").columns}
    assert cols["total_order_amount"].exists is False and cols["total_order_amount"].documented
    assert cols["customer_lifetime_value"].exists is True
    assert cols["customer_lifetime_value"].documented is False  # real but undocumented


def test_missing_artifacts_gives_actionable_error(tmp_path: Path):
    with pytest.raises(FileNotFoundError, match="dbt docs generate"):
        load_dbt_project(tmp_path)

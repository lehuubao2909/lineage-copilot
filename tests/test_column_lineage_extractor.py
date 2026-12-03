from lineage_copilot.column_lineage_extractor import extract_column_lineage


def _edges(project):
    return {(e.downstream, e.upstream): e.transform for e in extract_column_lineage(project).edges}


def test_all_model_columns_resolve(project):
    assert extract_column_lineage(project).unresolved == []


def test_known_edges_and_transforms(project):
    edges = _edges(project)
    assert edges[("orders.amount", "stg_payments.amount")] == "SUM(payments.amount)"
    assert edges[("stg_payments.amount", "raw_payments.amount")] == "source.amount / 100"
    assert ("revenue_monthly.revenue", "revenue_daily.total_revenue") in edges
    # string concat: one downstream column, two upstream columns
    assert ("crm_customer_export.full_name", "customers.first_name") in edges
    assert ("crm_customer_export.full_name", "customers.last_name") in edges


def test_pass_through_has_empty_transform(project):
    assert _edges(project)[("stg_payments.order_id", "raw_payments.order_id")] == ""


def test_missing_columns_are_not_traced(project):
    assert not any(d == "customers.total_order_amount" for d, _ in _edges(project))

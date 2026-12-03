"""PR diff → column changes → graph impact → markdown report."""

from pathlib import Path

import pytest

from lineage_copilot.pr_diff_analyzer import add_graph_impact, analyze_patch, classify
from lineage_copilot.pr_diff_parser import PatchError, apply_patch, parse_unified_diff, render_dbt_sql
from lineage_copilot.pr_impact_report import render_markdown, risk

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
ORDERS = "dbt/jaffle_shop/models/orders.sql"


def _patch(old: str, new: str, path: str = ORDERS) -> str:
    import difflib

    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"a/{path}", f"b/{path}"))


def test_rename_example_detected_with_dashboards(project, graph):
    result = add_graph_impact(analyze_patch((EXAMPLES / "rename-amount.patch").read_text(), project, ROOT), graph)
    assert result.skipped == []
    [change] = result.changes
    assert (change.kind, change.id, change.new_column) == ("renamed", "orders.amount", "order_amount")
    assert {e["id"] for e in change.impact["exposures"]} == {"revenue_dashboard", "board_kpi_deck"}
    assert risk(change) == "high"
    assert {n["owner"] for n in change.notify} == {"finance-analytics", "exec-reporting"}


def test_drop_example_reaches_only_crm(project, graph):
    result = add_graph_impact(analyze_patch((EXAMPLES / "drop-first-name.patch").read_text(), project, ROOT), graph)
    [change] = result.changes
    assert (change.kind, change.id) == ("dropped", "customers.first_name")
    assert [e["id"] for e in change.impact["exposures"]] == ["crm_customer_sync"]
    report = render_markdown(result)
    assert "customers.first_name` dropped" in report and "marketing-ops" in report


def test_changed_and_added_columns(project):
    old = (ROOT / ORDERS).read_text()
    new = old.replace("order_payments.total_amount as amount",
                      "order_payments.credit_card_amount as amount,\n        orders.status as status_copy")
    changes = {c.kind: c for c in analyze_patch(_patch(old, new), project, ROOT).changes}
    assert changes["changed"].id == "orders.amount"
    assert changes["added"].id == "orders.status_copy"
    assert risk(changes["added"]) == "info"


def test_classify_rename_needs_identical_lineage():
    sig = (("stg.x", ""),)
    assert [c.kind for c in classify("m", {"a": sig}, {"b": sig})] == ["renamed"]
    assert sorted(c.kind for c in classify("m", {"a": sig}, {"b": (("stg.y", ""),)})) == ["added", "dropped"]
    assert sorted(c.kind for c in classify("m", {"a": None}, {"b": None})) == ["added", "dropped"]  # untraceable


def test_jinja_loop_and_ref_render(project):
    sql = render_dbt_sql((ROOT / ORDERS).read_text(), project)
    assert "gift_card_amount" in sql and '"jaffle_shop"."main"."stg_orders"' in sql and "{{" not in sql


def test_jinja_is_sandboxed(project):
    with pytest.raises(PatchError):
        render_dbt_sql("{{ ''.__class__.__mro__[1].__subclasses__() }}", project)


def test_patch_not_matching_checkout_is_reported(project):
    bad = _patch("select 1 as nope\n", "select 2 as nope\n")
    result = analyze_patch(bad, project, ROOT)
    assert result.changes == [] and "does not match" in result.skipped[0]


def test_non_model_and_traversal_paths_are_skipped(project, tmp_path):
    text = _patch("a\n", "b\n", "README.md") + _patch("x\n", "y\n", "../../etc/models/orders.sql")
    result = analyze_patch(text, project, ROOT)
    assert result.changes == []
    assert len(result.skipped) == 1 and "not found" in result.skipped[0]


def test_deleted_model_drops_every_column(project):
    old = (ROOT / ORDERS).read_text()
    text = "".join(__import__("difflib").unified_diff(old.splitlines(True), [], f"a/{ORDERS}", "/dev/null"))
    kinds = {c.kind for c in analyze_patch(text, project, ROOT).changes}
    assert kinds == {"dropped"}


def test_parser_errors():
    with pytest.raises(PatchError):
        parse_unified_diff("not a diff")
    [fp] = parse_unified_diff(_patch("a\nb\n", "a\nc\n", "x.sql"))
    assert apply_patch("a\nb\n", fp) == "a\nc\n"


def test_report_without_changes():
    from lineage_copilot.pr_diff_analyzer import PrImpact

    assert "No output-column changes" in render_markdown(PrImpact([], []))

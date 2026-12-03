"""Regression tests for the phase-4 review findings on the PR-diff path."""

import difflib
from pathlib import Path

import pytest

from lineage_copilot.pr_diff_analyzer import PrImpact, analyze_patch
from lineage_copilot.pr_diff_parser import PatchError, apply_patch, parse_unified_diff, render_dbt_sql
from lineage_copilot.pr_impact_report import render_markdown

ROOT = Path(__file__).resolve().parents[1]
ORDERS = "dbt/jaffle_shop/models/orders.sql"
RENAME = (ROOT / "examples" / "rename-amount.patch").read_text()


def _patch(old: str, new: str, path: str = ORDERS, n: int = 3) -> str:
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"a/{path}", f"b/{path}", n=n))


def test_trailing_blank_lines_and_signature_are_ignored(project):  # finding 1
    text = RENAME + "\n\n-- \n2.43.0\n\n"
    [change] = analyze_patch(text, project, ROOT).changes
    assert change.kind == "renamed"


def test_sql_comment_lines_are_not_file_headers():  # finding 1
    old = "select 1 as a\n-- c\nfrom t\n"
    new = "select 1 as a\n++ d\nfrom t\n"  # removed '-- c', added '++ d'
    [fp] = parse_unified_diff(_patch(old, new, "x.sql"))
    assert apply_patch(old, fp) == new


def test_zero_context_insertion_goes_after_line():  # finding 7
    old, new = "a\nb\nc\n", "a\nb\nNEW\nc\n"
    [fp] = parse_unified_diff(_patch(old, new, "x.sql", n=0))
    assert apply_patch(old, fp) == new


def test_truncated_hunk_is_an_error():
    with pytest.raises(PatchError):
        parse_unified_diff("--- a/x.sql\n+++ b/x.sql\n@@ -1,3 +1,3 @@\n a\n")


def test_git_pure_model_rename_is_reported(project):  # finding 2
    text = (f"diff --git a/{ORDERS} b/dbt/jaffle_shop/models/orders_v2.sql\nsimilarity index 100%\n"
            f"rename from {ORDERS}\nrename to dbt/jaffle_shop/models/orders_v2.sql\n")
    [change] = analyze_patch(text, project, ROOT).changes
    assert (change.kind, change.id, change.new_column) == ("model_renamed", "orders", "orders_v2")
    assert "model `orders` renamed" in render_markdown(PrImpact([change], []))


@pytest.mark.parametrize("bad", ["{{ ref() }}", "{{ 1/0 }}", "{{ source('x') }}", "{% if %}"])
def test_render_errors_are_per_file(project, bad):  # finding 3
    with pytest.raises(PatchError):
        render_dbt_sql(bad, project)


@pytest.mark.parametrize("bomb", ["{{ 'x' * 3000000000 }}", "{{ 9 ** 99999999 }}",
                                  "{% for i in range(100000) %}{% for j in range(100000) %}{% endfor %}{% endfor %}",
                                  "{{ lipsum(100000) }}", "{% for i in 'x' * 10000 %}" + "y" * 100 + "{% endfor %}"])
def test_jinja_bombs_are_refused_fast(project, bomb):  # finding 4
    with pytest.raises(PatchError):
        render_dbt_sql(bomb, project)


def test_alias_only_refactor_is_not_a_change(project):  # finding 5
    path = "dbt/jaffle_shop/models/customers.sql"
    old = (ROOT / path).read_text()
    new = old.replace("    from payments\n", "    from payments as p\n").replace("        sum(amount) as total_amount",
                                                                                  "        sum(p.amount) as total_amount")
    assert new != old
    assert analyze_patch(_patch(old, new, path), project, ROOT).changes == []


def test_all_skipped_report_is_a_warning(project):  # finding 6
    result = analyze_patch(_patch("nope\n", "nah\n"), project, ROOT)
    assert result.skipped and "Could not analyse 1 file" in render_markdown(result)


def test_cli_exit_code_when_nothing_analysed(built_store, artifacts_dir, tmp_path, monkeypatch):  # finding 6
    from lineage_copilot.cli import main

    monkeypatch.chdir(ROOT)
    diff = tmp_path / "bad.patch"
    diff.write_text(_patch("nope\n", "nah\n"))
    assert main(["pr-impact", "--diff", str(diff), "--store", str(built_store[0]),
                 "--artifacts", str(artifacts_dir), "--out", str(tmp_path / "r.md")]) == 1


def test_cli_ask_falls_back_offline_on_api_status_error(built_store, monkeypatch, capsys):  # finding 10
    import anthropic
    import httpx2

    from lineage_copilot import agent_loop
    from lineage_copilot.cli import main

    def boom(*_, **__):
        request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
        raise anthropic.NotFoundError("model not found", response=httpx2.Response(404, request=request), body=None)

    monkeypatch.setattr(agent_loop, "run_agent", boom)
    assert main(["ask", "--store", str(built_store[0]), "what breaks if orders.amount changes"]) == 0
    captured = capsys.readouterr()
    assert "404" in captured.err and "Revenue Dashboard" in captured.out


@pytest.mark.parametrize("question,tool", [
    ("Where is orders.amount used?", "impact"),
    ("What breaks if the source raw_payments.amount changes?", "impact"),
    ("where does revenue_monthly.net_revenue come from?", "root_cause"),
    ("why is revenue_monthly.net_revenue wrong", "root_cause"),
])
def test_offline_routing(graph, question, tool):  # finding 8
    from lineage_copilot.offline_answer import offline_answer

    assert offline_answer(question, graph).steps[0].tool == tool


def test_unknown_leaf_keeps_known_edges(project):  # finding 9
    from lineage_copilot.column_lineage_extractor import relation_index, trace_column

    sql = ('select o.amount + x.fee as total from "jaffle_shop"."main"."orders" as o '
           'join ext.fees as x on o.order_id = x.order_id')
    sources, complete = trace_column("total", sql, project, relation_index(project))
    assert not complete and [up for up, _ in sources] == ["orders.amount"]


def test_offline_matches_dashboard_label(graph):
    from lineage_copilot.offline_answer import offline_answer

    result = offline_answer("Why could the Board KPI Deck revenue be wrong?", graph)
    assert result.steps[0].tool == "root_cause" and result.steps[0].input["ref"] == "board_kpi_deck"

"""CLI wiring for ask (offline) and pr-impact."""

from pathlib import Path

from lineage_copilot.cli import main

ROOT = Path(__file__).resolve().parents[1]


def test_pr_impact_writes_report(built_store, artifacts_dir, tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    out = tmp_path / "report.md"
    code = main(["pr-impact", "--diff", "examples/drop-first-name.patch", "--store", str(built_store[0]),
                 "--artifacts", str(artifacts_dir), "--out", str(out)])
    assert code == 0 and "CRM Customer Sync" in out.read_text()


def test_ask_offline(built_store, capsys):
    assert main(["ask", "--offline", "--store", str(built_store[0]), "what breaks if orders.amount changes"]) == 0
    assert "Revenue Dashboard" in capsys.readouterr().out


def test_missing_store_is_a_clean_error(tmp_path, capsys):
    assert main(["ask", "--offline", "--store", str(tmp_path / "x.rl"), "q"]) in (1, 2)
    assert "error" in capsys.readouterr().err

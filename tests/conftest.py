"""Shared fixtures: the committed jaffle_shop dbt artifacts."""

from pathlib import Path

import pytest

from lineage_copilot.dbt_artifacts_loader import load_dbt_project

ARTIFACTS = Path(__file__).resolve().parents[1] / "dbt" / "jaffle_shop" / "dbt-artifacts"


@pytest.fixture(scope="session")
def artifacts_dir() -> Path:
    return ARTIFACTS


@pytest.fixture(scope="session")
def project(artifacts_dir):
    return load_dbt_project(artifacts_dir)


@pytest.fixture(scope="session")
def built_store(artifacts_dir, tmp_path_factory):
    """(path, stats) of a store ingested once per test session."""
    from lineage_copilot.graph_ingest import ingest

    out = tmp_path_factory.mktemp("store") / "lineage.rl"
    return out, ingest(artifacts_dir, out)


@pytest.fixture()
def graph(built_store):
    from lineage_copilot.lineage_graph_access import LineageGraph

    with LineageGraph(built_store[0]) as g:
        yield g

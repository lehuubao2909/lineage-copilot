"""Build the lineage graph in a Relate single-file store from a dbt project.

Graph model
  (:Table:Model | :Table:Seed | :Table:Snapshot | :Table:Source
     {unique_id, name, description, materialized, path, owner})
  (:Column {id, table, name, data_type, description, exists, documented, embedding})
  (:Exposure {unique_id, name, label, type, url, description})
  (:Owner {name})   (:Test {unique_id, name})
  (Table)-[:HAS_COLUMN]->(Column)        (Table)-[:DEPENDS_ON]->(Table)
  (Column)-[:DERIVES_FROM {transform}]->(Column)
  (Exposure)-[:USES]->(Table)            (Owner)-[:OWNS]->(Table|Exposure)
  (Test)-[:TESTS]->(Column|Table)

The store is rebuilt from scratch on every ingest (deterministic output):
written into a per-run temp dir first, then swapped in, so a failed run never
leaves a half-written store behind, and the swap is refused while another
process holds the store open.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

import relate

from .column_embedder import column_text, embed_texts
from .column_lineage_extractor import LineageResult, extract_column_lineage
from .dbt_artifacts_loader import DbtProject, load_dbt_project
from .relate_store import create_indexes, open_store, query


@dataclass
class IngestStats:
    nodes: dict[str, int]
    relationships: dict[str, int]
    unresolved_columns: list[str]
    missing_documented_columns: list[str]


def _table_rows(project: DbtProject, resource_type: str) -> list[dict]:
    return [
        {
            "unique_id": t.unique_id,
            "name": t.name,
            "description": t.description,
            "materialized": t.materialized,
            "path": t.path,
            "owner": t.owner,
        }
        for t in project.tables.values()
        if t.resource_type == resource_type
    ]


def _column_rows(project: DbtProject) -> list[dict]:
    cols = [(t.unique_id, c) for t in project.tables.values() for c in t.columns]
    vectors = embed_texts([column_text(c.id, c.description) for _, c in cols])
    return [
        {
            "tid": tid,
            "props": {
                "id": c.id,
                "table": c.table,
                "name": c.name,
                "data_type": c.data_type,
                "description": c.description,
                "exists": c.exists,  # None (unknown) is simply not stored
                "documented": c.documented,
                "embedding": v,
            },
        }
        for (tid, c), v in zip(cols, vectors)
    ]


# dbt resource type → secondary label next to :Table (labels can't be Cypher parameters)
TABLE_LABELS = {"model": "Model", "seed": "Seed", "snapshot": "Snapshot", "source": "Source"}


def _write_graph(conn, project: DbtProject, result: LineageResult) -> None:
    by_id = project.tables
    create_indexes(conn)
    for rtype, label in TABLE_LABELS.items():
        conn.execute(f"UNWIND $rows AS r CREATE (t:Table:{label}) SET t = r", {"rows": _table_rows(project, rtype)})
    # attach each column to its table by unique_id while creating it (no name-based join)
    conn.execute(
        "UNWIND $rows AS r MATCH (t:Table {unique_id: r.tid}) "
        "CREATE (t)-[:HAS_COLUMN]->(c:Column) SET c = r.props",
        {"rows": _column_rows(project)},
    )
    deps = [{"a": t.unique_id, "b": d} for t in by_id.values() for d in t.depends_on if d in by_id]
    conn.execute(
        "UNWIND $rows AS r MATCH (a:Table {unique_id: r.a}), (b:Table {unique_id: r.b}) "
        "CREATE (a)-[:DEPENDS_ON]->(b)",
        {"rows": deps},
    )
    conn.execute(
        "UNWIND $rows AS r MATCH (d:Column {id: r.d}), (u:Column {id: r.u}) "
        "CREATE (d)-[:DERIVES_FROM {transform: r.t}]->(u)",
        {"rows": [{"d": e.downstream, "u": e.upstream, "t": e.transform} for e in result.edges]},
    )
    _write_exposures_owners_tests(conn, project)


def _write_exposures_owners_tests(conn, project: DbtProject) -> None:
    by_id = project.tables
    exposures = [
        {"unique_id": e.unique_id, "name": e.name, "label": e.label, "type": e.type,
         "url": e.url, "description": e.description}
        for e in project.exposures
    ]
    conn.execute("UNWIND $rows AS r CREATE (e:Exposure) SET e = r", {"rows": exposures})
    uses = [{"e": e.unique_id, "t": d} for e in project.exposures for d in e.depends_on if d in by_id]
    conn.execute(
        "UNWIND $rows AS r MATCH (e:Exposure {unique_id: r.e}), (t:Table {unique_id: r.t}) "
        "CREATE (e)-[:USES]->(t)",
        {"rows": uses},
    )
    owned = [{"o": t.owner, "id": t.unique_id} for t in by_id.values() if t.owner]
    owned += [{"o": e.owner, "id": e.unique_id} for e in project.exposures if e.owner]
    conn.execute("UNWIND $names AS n CREATE (:Owner {name: n})", {"names": sorted({r["o"] for r in owned})})
    conn.execute(
        "UNWIND $rows AS r MATCH (o:Owner {name: r.o}), (x {unique_id: r.id}) "
        "WHERE x:Table OR x:Exposure CREATE (o)-[:OWNS]->(x)",
        {"rows": owned},
    )
    tests = [
        {"unique_id": t.unique_id, "name": t.name,
         "target": f"{by_id[t.table_unique_id].name}.{t.column_name}" if t.column_name else None,
         "table": t.table_unique_id}
        for t in project.tests
        if t.table_unique_id in by_id
    ]
    conn.execute("UNWIND $rows AS r CREATE (:Test {unique_id: r.unique_id, name: r.name})", {"rows": tests})
    conn.execute(
        "UNWIND $rows AS r MATCH (x:Test {unique_id: r.unique_id}), (c:Column {id: r.target}) "
        "CREATE (x)-[:TESTS]->(c)",
        {"rows": [t for t in tests if t["target"]]},
    )
    conn.execute(
        "UNWIND $rows AS r MATCH (x:Test {unique_id: r.unique_id}), (t:Table {unique_id: r.table}) "
        "CREATE (x)-[:TESTS]->(t)",
        {"rows": [t for t in tests if not t["target"]]},
    )


def _collect_stats(conn, project: DbtProject, result: LineageResult) -> IngestStats:
    nodes = {r["label"]: r["n"] for r in query(conn, "MATCH (n) UNWIND labels(n) AS label RETURN label, count(*) AS n")}
    rels = {r["t"]: r["n"] for r in query(conn, "MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS n")}
    missing = [c.id for t in project.tables.values() for c in t.columns if c.exists is False]
    return IngestStats(nodes, rels, result.unresolved, missing)


def _ensure_not_in_use(out: Path) -> None:
    """Swapping the file under an open connection would leave that process on stale data."""
    if not out.exists():
        return
    try:
        relate.connect(str(out)).close()
    except Exception as exc:  # Relate raises "storage locked" while another process has it open
        raise RuntimeError(f"{out} is open in another process (close the agent/UI first): {exc}") from exc


def ingest(artifacts_dir: Path, out: Path) -> IngestStats:
    """Load dbt artifacts, extract lineage, and (re)build the Relate store at `out`."""
    # Relate picks the store format from the suffix: only a name ending in ".rl"
    # gives a single file (anything else becomes a directory store).
    if out.suffix != ".rl":
        raise ValueError(f"{out}: output must end in .rl (single-file Relate store)")
    if out.is_dir():
        raise IsADirectoryError(f"{out} is a directory; expected a single-file .rl store")
    project = load_dbt_project(artifacts_dir)
    result = extract_column_lineage(project)

    out.parent.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix=".ingest-", dir=out.parent))  # unique per run, same filesystem
    try:
        tmp = work_dir / out.name
        with open_store(tmp) as conn:
            _write_graph(conn, project, result)
            stats = _collect_stats(conn, project, result)
        _ensure_not_in_use(out)
        os.replace(tmp, out)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    return stats

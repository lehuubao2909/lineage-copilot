"""Column-level lineage from dbt compiled SQL using sqlglot.

For every real column of every model, sqlglot builds a lineage tree whose
leaves are physical upstream columns (`exp.Table` sources). Each leaf becomes
one edge `downstream column -[:DERIVES_FROM]-> upstream column`, annotated
with the non-trivial SQL expressions met on the way (e.g. `SUM(amount)`,
`amount / 100`) so the agent can explain *how* a value was derived.

Leaf tables are matched to dbt nodes by their relation (database, schema,
identifier), so a source `raw.orders` and a model `orders` never collide.

Known limit: `lineage()` re-parses the model SQL per column — fine for demo
sized projects, slow on very large CTE-heavy models (parse-once is a TODO).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.lineage import Node, lineage

from .dbt_artifacts_loader import DbtProject, TableInfo

MAX_TRANSFORM_CHARS = 200
_SQL_COMMENT = re.compile(r"/\*.*?\*/", re.S)


@dataclass(frozen=True)
class ColumnEdge:
    downstream: str  # column id "table.column"
    upstream: str  # column id "table.column"
    transform: str  # "" when the value is passed through unchanged


@dataclass
class LineageResult:
    edges: list[ColumnEdge]
    unresolved: list[str]  # column ids sqlglot could not trace


class _RelationIndex:
    """Find the dbt table behind a sqlglot leaf `exp.Table`."""

    def __init__(self, tables: list[TableInfo]):
        self.by_relation = {t.relation: t for t in tables}
        self.by_schema_ident: dict[tuple[str, str], list[TableInfo]] = {}
        self.by_ident: dict[str, list[TableInfo]] = {}
        for t in tables:
            _, schema, ident = t.relation
            self.by_schema_ident.setdefault((schema, ident), []).append(t)
            self.by_ident.setdefault(ident, []).append(t)

    def find(self, leaf: exp.Table) -> TableInfo | None:
        db, schema, ident = leaf.catalog.lower(), leaf.db.lower(), leaf.name.lower()
        if (db, schema, ident) in self.by_relation:
            return self.by_relation[(db, schema, ident)]
        for candidates in (self.by_schema_ident.get((schema, ident)) if schema else None,
                           self.by_ident.get(ident)):
            if candidates and len(candidates) == 1:  # only accept unambiguous fallbacks
                return candidates[0]
        return None


def _dialect(adapter_type: str | None) -> str | None:
    """sqlglot dialect for a dbt adapter, None (generic SQL) when unknown."""
    if not adapter_type:
        return None
    try:
        sqlglot.Dialect.get_or_raise(adapter_type)
        return adapter_type
    except ValueError:
        return None


def _transform_of(node: Node, dialect: str | None) -> str | None:
    """SQL of a computed projection (`SUM(x) AS y`), None for plain pass-through."""
    expr = node.expression
    inner = expr.this if isinstance(expr, exp.Alias) else expr
    if isinstance(inner, (exp.Column, exp.Table, exp.Star)):
        return None
    return " ".join(_SQL_COMMENT.sub("", inner.sql(dialect=dialect)).split())


def _leaves(node: Node, dialect: str | None, path: tuple[str, ...] = ()):
    """Depth-first walk → (leaf exp.Table, upstream column name, transforms on the path)."""
    if isinstance(node.expression, exp.Table):
        column = node.name.split(".", 1)[-1]  # strip only the table alias (keeps struct paths)
        return [(node.expression, column.lower(), path)]
    step = _transform_of(node, dialect)
    path = path + (step,) if step and step not in path else path
    return [leaf for child in node.downstream for leaf in _leaves(child, dialect, path)]


class UnresolvedColumn(Exception):
    """sqlglot could not parse/trace a column at all."""


def trace_column(name: str, sql: str, project: DbtProject, index: "_RelationIndex", self_uid: str | None = None
                 ) -> tuple[list[tuple[str, str]], bool]:
    """Direct upstream `(column id, transform)` pairs of one output column of `sql`.

    Returns (sources, complete). `complete` is False when some leaf table is
    unknown (external table, `{{ this }}`): the known sources are still kept so
    impact is never silently dropped. Raises UnresolvedColumn when sqlglot fails.
    An empty, complete list means a constant/literal column.
    """
    dialect = _dialect(project.adapter_type)
    try:
        tree = lineage(name, sql, schema=project.catalog_schema, dialect=dialect)
        leaves = _leaves(tree, dialect)
    except Exception as exc:  # noqa: BLE001 - sqlglot raises many types on odd SQL
        raise UnresolvedColumn(name) from exc
    out, complete = [], True
    for leaf_table, up_col, transforms in leaves:
        upstream = index.find(leaf_table)
        if upstream is None or upstream.unique_id == self_uid:
            complete = False
            continue
        out.append((f"{upstream.name}.{up_col}", "; ".join(reversed(transforms))[:MAX_TRANSFORM_CHARS]))
    return out, complete


def relation_index(project: DbtProject) -> _RelationIndex:
    return _RelationIndex(list(project.tables.values()))


def extract_column_lineage(project: DbtProject) -> LineageResult:
    """Trace every existing model column back to its direct upstream columns."""
    edges: set[ColumnEdge] = set()
    unresolved: list[str] = []
    index = relation_index(project)

    for table in project.tables.values():
        if table.resource_type not in ("model", "snapshot") or not table.compiled_sql:
            continue
        for col in table.columns:
            if not col.exists:
                continue
            try:  # one odd column must not abort the whole ingest
                sources, complete = trace_column(col.name, table.compiled_sql, project, index, table.unique_id)
            except UnresolvedColumn:
                unresolved.append(col.id)
                continue
            if not complete:  # partial: keep the known edges, flag the column
                unresolved.append(col.id)
            edges.update(ColumnEdge(col.id, up, transform) for up, transform in sources)

    return LineageResult(sorted(edges, key=lambda e: (e.downstream, e.upstream)), sorted(set(unresolved)))

"""`pr-impact`: which output columns does a PR rename, drop or change — and
what does that break downstream?

For each changed dbt model file: render old + new SQL, expand `select *`
with sqlglot's qualifier, trace every output column to its upstream
columns, then classify:
  dropped   column gone, nothing equivalent added
  renamed   gone, but a new column has the identical lineage signature
  changed   same name, different upstream columns or transform
  added     new column (informational — nothing downstream can depend on it)
Renaming the model file itself renames the dbt model (every `ref()` to it
breaks), so that is reported as a model-level change with table impact.
Signatures ignore table aliases, so a no-op `from payments as p` refactor
is not flagged as a logic change.
Each dropped/renamed/changed column is then run through `impact` and
`who_to_notify` on the Relate graph.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify

from .column_lineage_extractor import UnresolvedColumn, _dialect, relation_index, trace_column
from .dbt_artifacts_loader import DbtProject, TableInfo
from .lineage_graph_access import LineageGraph, LineageToolError
from .lineage_tools_impact import impact, who_to_notify
from .pr_diff_parser import FilePatch, PatchError, apply_patch, parse_unified_diff, render_dbt_sql

Signature = tuple[tuple[str, str], ...] | None  # sorted (upstream id, transform); None = untraceable


@dataclass
class ColumnChange:
    model: str
    kind: str  # dropped | renamed | changed | added | model_renamed
    column: str  # "" for model-level changes
    new_column: str | None = None
    detail: str = ""
    impact: dict | None = None
    notify: list = field(default_factory=list)

    @property
    def id(self) -> str:
        return f"{self.model}.{self.column}" if self.column else self.model


@dataclass
class PrImpact:
    changes: list[ColumnChange]
    skipped: list[str]  # files/models we could not analyse, with the reason


PARTIAL = ("<unknown upstream table>", "")  # marker: some leaves could not be matched to dbt nodes


def _unaliased(transform: str, dialect: str | None) -> str:
    """Transform SQL with table qualifiers removed (`SUM(p.amount)` == `SUM(payments.amount)`)."""
    parts = []
    for part in transform.split("; ") if transform else []:
        try:
            tree = sqlglot.parse_one(part, dialect=dialect).transform(
                lambda n: exp.column(n.name) if isinstance(n, exp.Column) else n)
            parts.append(tree.sql(dialect=dialect))
        except Exception:  # noqa: BLE001 - keep the raw text if it does not re-parse
            parts.append(part)
    return "; ".join(parts)


def output_columns(sql: str, project: DbtProject, table: TableInfo) -> dict[str, Signature]:
    """Output column name -> lineage signature for one rendered model SQL."""
    dialect = _dialect(project.adapter_type)
    try:
        tree = qualify(sqlglot.parse_one(sql, dialect=dialect), schema=project.catalog_schema, dialect=dialect,
                       validate_qualify_columns=False)
    except Exception as exc:  # noqa: BLE001 - sqlglot raises many types on odd SQL
        raise PatchError(f"{table.name}: SQL could not be parsed ({type(exc).__name__})") from exc
    names = [s.alias_or_name.lower() for s in tree.selects if s.alias_or_name and s.alias_or_name != "*"]
    index = relation_index(project)
    cols: dict[str, Signature] = {}
    for name in names:
        try:
            sources, complete = trace_column(name, sql, project, index, table.unique_id)
            sig = {(up, _unaliased(t, dialect)) for up, t in sources} | (set() if complete else {PARTIAL})
            cols[name] = tuple(sorted(sig))
        except UnresolvedColumn:
            cols[name] = None
    return cols


def _describe(sig: Signature) -> str:
    if not sig:
        return "untraceable" if sig is None else "constant"
    return ", ".join(f"{up}" + (f" via {t}" if t else "") for up, t in sig if (up, t) != PARTIAL) + \
        (" (+ unknown upstream)" if PARTIAL in sig else "")


def classify(model: str, old: dict[str, Signature], new: dict[str, Signature]) -> list[ColumnChange]:
    removed = [c for c in old if c not in new]
    added = [c for c in new if c not in old]
    changes: list[ColumnChange] = []
    for col in removed:
        twin = next((a for a in added if old[col] and PARTIAL not in old[col] and new[a] == old[col]), None)
        if twin:
            added.remove(twin)
            changes.append(ColumnChange(model, "renamed", col, twin, f"same lineage: {_describe(old[col])}"))
        else:
            changes.append(ColumnChange(model, "dropped", col, detail=f"was {_describe(old[col])}"))
    for col in old:
        if col in new and old[col] != new[col]:
            changes.append(ColumnChange(model, "changed", col,
                                        detail=f"{_describe(old[col])} → {_describe(new[col])}"))
    changes.extend(ColumnChange(model, "added", col, detail=_describe(new[col])) for col in added)
    return changes


def _model_for(path: str, project: DbtProject) -> TableInfo | None:
    models = [t for t in project.tables.values() if t.resource_type == "model" and t.path]
    return next((t for t in models if path == t.path or path.endswith("/" + t.path)), None)


def analyze_patch(diff_text: str, project: DbtProject, repo_root: Path) -> PrImpact:
    """Column-level changes of every model file touched by the diff (no graph needed)."""
    changes: list[ColumnChange] = []
    skipped: list[str] = []
    root = repo_root.resolve()
    for patch in parse_unified_diff(diff_text):
        if not patch.path.endswith(".sql"):
            continue
        table = _model_for(patch.old_path or patch.path, project)
        if table is None:
            skipped.append(f"{patch.path}: not a known dbt model (new model or outside the project)")
            continue
        try:
            changes.extend(_analyze_file(patch, table, project, root))
            new_name = Path(patch.new_path).stem if patch.new_path else None
            if new_name and new_name != table.name:  # file rename = dbt model rename
                changes.append(ColumnChange(table.name, "model_renamed", "", new_name,
                                            f"model file renamed to {patch.new_path}: every ref('{table.name}') breaks"))
        except PatchError as exc:
            skipped.append(str(exc))
    return PrImpact(changes, skipped)


def _analyze_file(patch: FilePatch, table: TableInfo, project: DbtProject, root: Path) -> list[ColumnChange]:
    file = (root / (patch.old_path or "")).resolve()
    if root not in file.parents or not file.is_file():
        raise PatchError(f"{patch.path}: file not found under {root} — run from the repo root or pass --repo-root")
    old_raw = file.read_text()
    old = output_columns(render_dbt_sql(old_raw, project, table), project, table)
    new = {} if patch.new_path is None else output_columns(
        render_dbt_sql(apply_patch(old_raw, patch), project, table), project, table)
    return classify(table.name, old, new)


def add_graph_impact(result: PrImpact, graph: LineageGraph, max_depth: int = 6) -> PrImpact:
    """Attach `impact` + `who_to_notify` to every breaking change."""
    for change in result.changes:
        if change.kind == "added":
            continue
        try:
            change.impact = impact(graph, change.id, max_depth=max_depth)["result"]
            change.notify = who_to_notify(graph, change.id, max_depth=max_depth)["result"]["notify"]
        except LineageToolError as exc:
            change.detail += f" (not in lineage graph: {exc})"
    return result

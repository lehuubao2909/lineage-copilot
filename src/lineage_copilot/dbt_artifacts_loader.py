"""Load dbt artifacts (manifest.json + catalog.json) into plain dataclasses.

Only what the lineage graph needs is kept. Column truth comes from the
catalog (what really exists in the warehouse); descriptions come from the
manifest (what is documented). Comparing the two gives "doc drift":
columns documented in YAML that no longer exist, and real columns nobody
documented. Names are compared case-insensitively (Snowflake upper-cases).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

# manifest["nodes"] resource types that become table nodes (sources live in manifest["sources"])
NODE_TABLE_TYPES = ("model", "seed", "snapshot")


@dataclass
class ColumnInfo:
    table: str  # table key, e.g. "orders" (model) or "raw.orders" (source)
    name: str
    data_type: str | None
    description: str
    exists: bool | None  # in catalog; None = table absent from catalog (unknown, no drift claim)
    documented: bool  # declared in YAML with a description

    @property
    def id(self) -> str:
        return f"{self.table}.{self.name}"


@dataclass
class TableInfo:
    unique_id: str
    name: str  # unique key in the graph: model name, or "<source_name>.<table>" for sources
    resource_type: str  # "model" | "seed" | "snapshot" | "source"
    relation: tuple[str, str, str]  # lowercased (database, schema, identifier) as it appears in SQL
    description: str
    materialized: str | None
    path: str
    owner: str | None
    compiled_sql: str | None
    depends_on: list[str]
    columns: list[ColumnInfo] = field(default_factory=list)


@dataclass
class ExposureInfo:
    unique_id: str
    name: str
    label: str
    type: str
    url: str | None
    description: str
    owner: str | None
    depends_on: list[str]


@dataclass
class TestInfo:
    unique_id: str
    name: str  # test kind, e.g. "unique", "not_null"
    table_unique_id: str
    column_name: str | None


@dataclass
class DbtProject:
    tables: dict[str, TableInfo]  # keyed by unique_id
    exposures: list[ExposureInfo]
    tests: list[TestInfo]
    catalog_schema: dict  # {database: {schema: {table: {column: type}}}} for sqlglot
    adapter_type: str | None = None  # e.g. "duckdb", "snowflake" → sqlglot dialect

    def table_by_name(self, name: str) -> TableInfo | None:
        return next((t for t in self.tables.values() if t.name == name), None)


def _owner_name(value) -> str | None:
    """meta.owner may be a string, list, or {name: …}; normalise to one string."""
    if isinstance(value, str):
        return value or None
    if isinstance(value, dict):
        return _owner_name(value.get("name"))
    if isinstance(value, (list, tuple)) and value:
        return _owner_name(value[0])
    return None


def _catalog_entries(catalog: dict) -> dict:
    return {**catalog.get("nodes", {}), **catalog.get("sources", {})}


def _catalog_schema(catalog: dict) -> dict:
    schema: dict = {}
    for node in _catalog_entries(catalog).values():
        meta = node["metadata"]
        schema.setdefault(meta["database"], {}).setdefault(meta["schema"], {})[meta["name"]] = {
            c["name"]: c["type"] for c in node["columns"].values()
        }
    return schema


def _merge_columns(table: str, catalog_node: dict | None, documented: dict) -> list[ColumnInfo]:
    """Union of catalog columns and YAML-documented columns, flagging drift."""
    docs = {k.lower(): (v.get("description") or "") for k, v in documented.items()}
    if catalog_node is None:  # ephemeral / not built / not selected: no ground truth
        return [ColumnInfo(table, k, None, d, exists=None, documented=bool(d)) for k, d in docs.items()]
    cols, seen = [], set()
    for c in catalog_node["columns"].values():
        key = c["name"].lower()
        seen.add(key)
        desc = docs.get(key, "")
        cols.append(ColumnInfo(table, key, c["type"], desc, exists=True, documented=bool(desc)))
    for key, desc in docs.items():
        if key not in seen:  # documented in YAML but gone from the warehouse
            cols.append(ColumnInfo(table, key, None, desc, exists=False, documented=True))
    return cols


def _relation(node: dict) -> tuple[str, str, str]:
    ident = node.get("alias") or node.get("identifier") or node["name"]
    return (str(node.get("database") or "").lower(), str(node.get("schema") or "").lower(), ident.lower())


def _table(uid: str, node: dict, name: str, catalog: dict) -> TableInfo:
    meta = node.get("config", {}).get("meta") or node.get("meta") or {}
    table = TableInfo(
        unique_id=uid,
        name=name,
        resource_type=node["resource_type"],
        relation=_relation(node),
        description=node.get("description", "") or "",
        materialized=node.get("config", {}).get("materialized"),
        path=node.get("original_file_path", ""),
        owner=_owner_name(meta.get("owner")),
        compiled_sql=node.get("compiled_code"),
        depends_on=node.get("depends_on", {}).get("nodes", []),
    )
    table.columns = _merge_columns(name, catalog.get(uid), node.get("columns", {}))
    return table


def load_dbt_project(artifacts_dir: Path) -> DbtProject:
    """Parse manifest + catalog from a dbt target directory."""
    try:
        manifest = json.loads((artifacts_dir / "manifest.json").read_text())
        catalog = json.loads((artifacts_dir / "catalog.json").read_text())
    except FileNotFoundError as exc:
        raise FileNotFoundError(
            f"{exc.filename} missing — run `dbt build && dbt docs generate` in the dbt project first"
        ) from exc

    cat = _catalog_entries(catalog)
    tables: dict[str, TableInfo] = {}
    tests: list[TestInfo] = []
    for uid, node in manifest["nodes"].items():
        rtype = node["resource_type"]
        if rtype in NODE_TABLE_TYPES:
            tables[uid] = _table(uid, node, node["name"], cat)
        elif rtype == "test" and node.get("attached_node"):
            kind = (node.get("test_metadata") or {}).get("name") or "custom"
            col = node.get("column_name")
            tests.append(TestInfo(uid, kind, node["attached_node"], col.lower() if col else None))
    for uid, node in manifest.get("sources", {}).items():
        tables[uid] = _table(uid, node, f"{node['source_name']}.{node['name']}", cat)

    exposures = [
        ExposureInfo(
            unique_id=uid,
            name=e["name"],
            label=e.get("label") or e["name"],
            type=e.get("type", ""),
            url=e.get("url"),
            description=e.get("description", "") or "",
            owner=_owner_name(e.get("owner")),
            depends_on=e.get("depends_on", {}).get("nodes", []),
        )
        for uid, e in manifest.get("exposures", {}).items()
    ]
    adapter = (manifest.get("metadata") or {}).get("adapter_type")
    return DbtProject(tables, exposures, tests, _catalog_schema(catalog), adapter)

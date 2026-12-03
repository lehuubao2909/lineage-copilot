"""Multi-hop lineage tools: impact, root_cause, path, who_to_notify.

These are the core "connected context" questions — each answer is a walk
over real DERIVES_FROM / DEPENDS_ON / USES / OWNS edges, returned together
with the shortest chain that justifies it.

All walks use Relate's per-target `SHORTEST 1` path selector: cost grows with
the number of reached nodes, not the number of paths (enumerating every path
blows up on diamond-shaped lineage and hits Relate's 256 MB value limit).
"""

from __future__ import annotations

from .lineage_graph_access import LineageGraph, LineageToolError, NodeRef, QueryLog, cap, clamp_depth

_COLUMN_FLOW = "DERIVES_FROM|USES|HAS_COLUMN"  # column-precise (no table-level shortcut)
_TABLE_FLOW = "DEPENDS_ON|USES"


def _walk(log: QueryLog, node: NodeRef, depth: int, downstream: bool) -> list[dict]:
    """Shortest chain to every node reached up/downstream; `has_more` marks depth cut-offs."""
    if node.kind == "column":
        hop, label, key, rel = ("<-[:DERIVES_FROM]-" if downstream else "-[:DERIVES_FROM]->"), "Column", "id", "DERIVES_FROM"
        start = node.pattern("s", "k")
        extra = ", [r IN relationships(p) | r.transform] AS transforms"
    else:
        hop, label, key, rel = ("<-[:DEPENDS_ON]-" if downstream else "-[:DEPENDS_ON]->"), "Table", "name", "DEPENDS_ON"
        start = node.pattern("s", "k") + ("-[:USES]->(:Table)" if node.kind == "exposure" else "")
        extra = ""
    more = f"EXISTS {{ (n)<-[:{rel}]-() }}" if downstream else f"EXISTS {{ (n)-[:{rel}]->() }}"
    lo = 0 if node.kind == "exposure" else 1
    return log.run(
        f"MATCH p = SHORTEST 1 {start}{hop}{{{lo},{depth}}}(n:{label}) "
        f"RETURN n.{key} AS id, length(p) AS hops, {more} AS has_more, "
        f"[x IN nodes(p) | coalesce(x.id, x.name)] AS chain{extra} ORDER BY hops, id",
        {"k": node.key},
    )


def _depth_note(rows: list[dict], depth: int) -> dict:
    if any(r["has_more"] and r["hops"] >= depth for r in rows):
        return {"depth_limited": True, "hint": f"walk stopped at max_depth={depth}; retry with a larger max_depth"}
    return {}


def _impact_data(log: QueryLog, node: NodeRef, depth: int) -> dict:
    """Full (uncapped) impact; tools cap only what they return to the agent."""
    reached = _walk(log, node, depth, downstream=True)
    if node.kind == "column":
        ids = [node.key] + [r["id"] for r in reached]
        tables = [t["t"] for t in log.run(
            "MATCH (t:Table)-[:HAS_COLUMN]->(c:Column) WHERE c.id IN $ids RETURN DISTINCT t.name AS t", {"ids": ids})]
        start_table = log.run("MATCH (t:Table)-[:HAS_COLUMN]->(:Column {id: $k}) RETURN t.name AS t",
                              {"k": node.key})[0]["t"]
    else:
        tables, start_table = [node.key] + [r["id"] for r in reached], None
    exposures = log.run(
        "MATCH (e:Exposure)-[:USES]->(t:Table) WHERE t.name IN $tables "
        "RETURN e.name AS id, e.label AS label, e.type AS type, collect(t.name) AS via_tables ORDER BY id",
        {"tables": tables},
    )
    for e in exposures:  # exposures link to whole tables: flag ones reached only via the start column's table
        if start_table and e["via_tables"] == [start_table]:
            e["via_start_table_only"] = True
    owners = log.run(
        "MATCH (o:Owner)-[:OWNS]->(x) WHERE (x:Table AND x.name IN $tables) OR (x:Exposure AND x.name IN $exps) "
        "RETURN o.name AS owner, collect(DISTINCT x.name) AS assets ORDER BY owner",
        {"tables": tables, "exps": [e["id"] for e in exposures]},
    )
    tests = log.run(
        "MATCH (x:Test)-[:TESTS]->(c:Column) WHERE c.id IN $ids RETURN c.id AS column, collect(x.name) AS tests "
        "ORDER BY column", {"ids": [node.key] + [r["id"] for r in reached]},
    ) if node.kind == "column" else []
    return {"reached": reached, "tables": tables, "exposures": exposures, "owners": owners, "tests": tests}


def impact(graph: LineageGraph, ref, max_depth=6) -> dict:
    """Everything downstream of a column or table: columns/tables, exposures, owners, tests."""
    log = QueryLog(graph)
    node = log.locate(ref)
    if node.kind == "exposure":
        raise LineageToolError(f"'{node.key}' is a dashboard/exposure (a lineage leaf) — use root_cause on it instead")
    depth = clamp_depth(max_depth)
    d = _impact_data(log, node, depth)
    downstream, truncated = cap(d["reached"])
    return log.result("impact", {
        "start": {"kind": node.kind, "id": node.key},
        "downstream": downstream,
        "impacted_tables": d["tables"],
        "exposures": d["exposures"],
        "owners": d["owners"],
        "tests_on_impacted_columns": d["tests"],
        "summary": f"{len(d['reached'])} downstream {node.kind}s, {len(d['tables'])} tables, "
                   f"{len(d['exposures'])} exposures, {len(d['owners'])} owners",
    }, truncated=truncated, **_depth_note(d["reached"], depth))


def root_cause(graph: LineageGraph, ref, max_depth=10) -> dict:
    """Everything upstream: where a value comes from, with the transforms on the way."""
    log = QueryLog(graph)
    node = log.locate(ref)
    depth = clamp_depth(max_depth)
    rows = _walk(log, node, depth, downstream=False)
    for r in rows:
        r["is_source"] = not r.pop("has_more")
    upstream, truncated = cap(rows)
    note = _depth_note([{**r, "has_more": not r["is_source"]} for r in rows], depth)
    return log.result("root_cause", {"start": {"kind": node.kind, "id": node.key}, "upstream": upstream,
                                     "sources": sorted(r["id"] for r in rows if r["is_source"])},
                      truncated=truncated, **note)


def _directed(log: QueryLog, up: NodeRef, down: NodeRef, flow: str) -> list[dict]:
    """Shortest chain along edge direction from `down` to `up` (i.e. `up` feeds `down`)."""
    ret = "RETURN [x IN nodes(p) | coalesce(x.id, x.name)] AS chain, [r IN relationships(p) | type(r)] AS edges"
    params = {"u": up.key, "d": down.key}
    rows = log.run(f"MATCH p = SHORTEST 1 {down.pattern('d', 'd')}-[:{flow}]->{{1,12}}{up.pattern('u', 'u')} {ret}",
                   params)
    if not rows and up.kind == "table" and flow == _COLUMN_FLOW:  # column-level walk ending in a table
        rows = log.run(f"MATCH p = SHORTEST 1 {down.pattern('d', 'd')}-[:{flow}]->{{0,12}}(:Column)"
                       f"<-[:HAS_COLUMN]-{up.pattern('u', 'u')} {ret}", params)
    return rows


def path(graph: LineageGraph, from_ref, to_ref) -> dict:
    """How data flows between two nodes: a_feeds_b, b_feeds_a, or related_only (shared ancestor/table)."""
    log = QueryLog(graph)
    a, b = log.locate(from_ref), log.locate(to_ref)
    if a == b:
        return log.result("path", {"chain": [a.key], "hops": 0, "direction": "same_node"})
    flow = _COLUMN_FLOW if "column" in (a.kind, b.kind) else _TABLE_FLOW
    for direction, up, down in (("a_feeds_b", a, b), ("b_feeds_a", b, a)):
        rows = _directed(log, up, down, flow)
        if rows:  # reverse so the chain reads in data-flow order: upstream -> downstream
            chain, edges = rows[0]["chain"][::-1], rows[0]["edges"][::-1]
            return log.result("path", {"chain": chain, "edges": edges, "hops": len(edges), "direction": direction})
    rows = log.run(
        f"MATCH p = SHORTEST 1 {a.pattern('a', 'a')}-[:DERIVES_FROM|HAS_COLUMN|DEPENDS_ON|USES]-{{1,12}}"
        f"{b.pattern('b', 'b')} RETURN [x IN nodes(p) | coalesce(x.id, x.name)] AS chain", {"a": a.key, "b": b.key})
    if not rows:
        return log.result("path", None, message=f"no lineage connection between {a.key} and {b.key} within 12 hops")
    return log.result("path", {"chain": rows[0]["chain"], "hops": len(rows[0]["chain"]) - 1,
                               "direction": "related_only"},
                      note="no data flows between them; they only share an ancestor or a table")


def who_to_notify(graph: LineageGraph, ref, max_depth=6) -> dict:
    """Owners affected by a change, each with the assets and the reason."""
    log = QueryLog(graph)
    node = log.locate(ref)
    if node.kind == "exposure":
        raise LineageToolError(f"'{node.key}' is an exposure — use describe to see its owner")
    d = _impact_data(log, node, clamp_depth(max_depth))
    exposures = {e["id"]: e for e in d["exposures"]}
    impacted_cols = [r["id"] for r in d["reached"]] if node.kind == "column" else []
    notify = []
    for o in d["owners"]:
        reasons = []
        for asset in sorted(o["assets"]):
            if asset in exposures:
                e = exposures[asset]
                reasons.append(f"{e['label']} ({e['type']}) reads {', '.join(e['via_tables'])}")
            else:
                cols = sorted(c for c in impacted_cols if c.rsplit(".", 1)[0] == asset)
                shown, cut = cap(cols, 10)
                reasons.append(f"owns table {asset}" + (f" (impacted columns: {', '.join(shown)}"
                                                        f"{', …' if cut else ''})" if cols else ""))
        notify.append({"owner": o["owner"], "reasons": reasons})
    return log.result("who_to_notify", {"start": {"kind": node.kind, "id": node.key}, "notify": notify})

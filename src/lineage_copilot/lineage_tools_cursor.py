"""`next_hop` — the graph-walking cursor.

Instead of letting an agent write free-form Cypher (and hallucinate labels or
edges that don't exist), the agent walks the lineage one real edge at a time:
every call returns only neighbours that actually exist in the store, ranked
by how relevant they are to the agent's stated `goal`. The agent then picks
one `id` and calls `next_hop` again. Every step is grounded in the graph.

Neighbours per node kind:
  column   upstream: columns it DERIVES_FROM
           downstream: columns deriving from it + exposures reading its table
  table    upstream: tables it DEPENDS_ON
           downstream: dependent tables + exposures that USE it
  exposure upstream: tables it USES      downstream: (none — lineage leaf)
"""

from __future__ import annotations

from .column_embedder import column_text, embed_texts
from .lineage_graph_access import LineageGraph, LineageToolError, QueryLog, as_int, as_str

_RETURN = "RETURN n.{key} AS id, '{kind}' AS kind, '{edge}' AS edge, {transform} AS transform, n.description AS d"

# (node kind, direction) -> list of (match clause, return clause) — all fixed strings.
_NEIGHBOUR_QUERIES = {
    ("column", "upstream"): [
        ("MATCH (s:Column {id: $k})-[r:DERIVES_FROM]->(n:Column) ",
         _RETURN.format(key="id", kind="column", edge="DERIVES_FROM", transform="r.transform")),
    ],
    ("column", "downstream"): [
        ("MATCH (s:Column {id: $k})<-[r:DERIVES_FROM]-(n:Column) ",
         _RETURN.format(key="id", kind="column", edge="DERIVED_INTO", transform="r.transform")),
        ("MATCH (s:Column {id: $k})<-[:HAS_COLUMN]-(:Table)<-[:USES]-(n:Exposure) ",
         _RETURN.format(key="name", kind="exposure", edge="READ_BY", transform="null")),
    ],
    ("table", "upstream"): [
        ("MATCH (s:Table {name: $k})-[:DEPENDS_ON]->(n:Table) ",
         _RETURN.format(key="name", kind="table", edge="DEPENDS_ON", transform="null")),
    ],
    ("table", "downstream"): [
        ("MATCH (s:Table {name: $k})<-[:DEPENDS_ON]-(n:Table) ",
         _RETURN.format(key="name", kind="table", edge="FEEDS", transform="null")),
        ("MATCH (s:Table {name: $k})<-[:USES]-(n:Exposure) ",
         _RETURN.format(key="name", kind="exposure", edge="READ_BY", transform="null")),
    ],
    ("exposure", "upstream"): [
        ("MATCH (s:Exposure {name: $k})-[:USES]->(n:Table) ",
         _RETURN.format(key="name", kind="table", edge="USES", transform="null")),
    ],
    ("exposure", "downstream"): [],
}


def next_hop(graph: LineageGraph, ref, direction="downstream", goal=None, limit=10) -> dict:
    """Real neighbours of one node, optionally ranked by relevance to `goal`."""
    direction = (as_str(direction, "direction") or "").lower()
    if direction not in ("upstream", "downstream"):
        raise LineageToolError("direction must be 'upstream' (where data comes from) or 'downstream' (who uses it)")
    goal = as_str(goal, "goal", optional=True) or None
    limit = as_int(limit, "limit", 1, 50, default=10)
    log = QueryLog(graph)
    node = log.locate(ref)
    neighbours = []
    for match, ret in _NEIGHBOUR_QUERIES[(node.kind, direction)]:
        neighbours.extend(log.run(match + ret, {"k": node.key}))

    unique = {(n["kind"], n["id"]): n for n in neighbours}  # an exposure may be reached via several tables
    neighbours = list(unique.values())
    if goal and neighbours:
        goal_vec = embed_texts([goal])[0]
        vecs = embed_texts([column_text(n["id"], n["d"] or "") for n in neighbours])
        for n, v in zip(neighbours, vecs):
            n["relevance"] = round(sum(a * b for a, b in zip(goal_vec, v)), 4)
        neighbours.sort(key=lambda n: -n["relevance"])
    else:
        neighbours.sort(key=lambda n: (n["kind"], n["id"]))

    shown = [
        {k: v for k, v in {"id": n["id"], "kind": n["kind"], "edge": n["edge"], "transform": n["transform"] or None,
                           "description": n["d"] or None, "relevance": n.get("relevance")}.items() if v is not None}
        for n in neighbours[:limit]
    ]
    hint = ("call next_hop on one neighbour id to keep walking" if shown else
            f"no {direction} neighbours — this is the end of the lineage in that direction")
    return log.result("next_hop", {"at": {"kind": node.kind, "id": node.key}, "direction": direction,
                                   "goal": goal, "neighbours": shown, "total": len(neighbours)},
                      truncated=len(neighbours) > limit, hint=hint)

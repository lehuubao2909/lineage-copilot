"""Finding and describing nodes: `resolve` (fuzzy text → ids) and `describe`.

`resolve` is hybrid on purpose — the phase-1 spike showed a small embedding
model alone ranks synonyms badly. It fuses, with reciprocal-rank fusion:
  1. exact / case-insensitive key matches (always first),
  2. Relate full-text index over column names + descriptions,
  3. Relate vector index over column embeddings,
  4. embeddings of tables and exposures (computed once per store, cached).
Semantic hits below MIN_SIMILARITY are dropped so garbage input does not
come back looking like real matches.
"""

from __future__ import annotations

import re

import relate

from .column_embedder import column_text, embed_texts
from .lineage_graph_access import LineageGraph, LineageToolError, QueryLog, as_int, as_str, cap

RRF_K = 60  # standard reciprocal-rank-fusion constant
MIN_SIMILARITY = 0.3  # cosine floor for vector/semantic candidates
_NON_WORD = re.compile(r"[^\w\s]+")


def _rrf(rankings: list[list[str]]) -> dict[str, float]:
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking):
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank + 1)
    return scores


def _table_exposure_vectors(log: QueryLog) -> list[tuple[dict, list[float]]]:
    """Tables + exposures with embeddings, memoised on the (read-only) graph."""
    if "others" not in log.graph.cache:
        others = log.run(
            "MATCH (t:Table) RETURN t.name AS id, 'table' AS kind, t.description AS d "
            "UNION ALL MATCH (e:Exposure) RETURN e.name AS id, 'exposure' AS kind, e.label + ': ' + e.description AS d"
        )
        vecs = embed_texts([column_text(o["id"], o["d"] or "") for o in others])
        log.graph.cache["others"] = list(zip(others, vecs))
    return log.graph.cache["others"]


def resolve(graph: LineageGraph, text, limit=5) -> dict:
    """Map free text ("revenue field", "board deck") to candidate node ids."""
    log = QueryLog(graph)
    text = as_str(text, "text")
    if not text:
        raise LineageToolError("resolve needs some text, e.g. resolve('order amount')")
    limit = as_int(limit, "limit", 1, 20, default=5)
    info: dict[str, dict] = {}  # id -> {kind, description, similarity?}

    exact = []
    try:
        ref = log.locate(text)
        exact = [ref.key]
        info[ref.key] = {"kind": ref.kind, "description": ""}
    except LineageToolError:
        pass

    # lowercase: uppercase AND/OR/NOT are operators in Relate's full-text parser
    words = " ".join(_NON_WORD.sub(" ", text).lower().split())
    fulltext = []
    if words:
        try:
            rows = log.run(
                "MATCH (c:Column) SEARCH c IN (FULLTEXT INDEX column_text FOR $q LIMIT 10) SCORE AS s "
                "RETURN c.id AS id, c.description AS d", {"q": words})
            fulltext = [r["id"] for r in rows]
            info.update({r["id"]: {"kind": "column", "description": r["d"]} for r in rows})
        except relate.Error:
            pass  # odd query syntax: rely on semantic search

    query_vec = embed_texts([text])[0]
    rows = log.run(
        "MATCH (c:Column) SEARCH c IN (VECTOR INDEX column_embedding FOR $v LIMIT 10) SCORE AS s "
        "RETURN c.id AS id, c.description AS d, s", {"v": query_vec})
    rows = [r for r in rows if r["s"] >= MIN_SIMILARITY]
    vector = [r["id"] for r in rows]
    for r in rows:
        info.setdefault(r["id"], {"kind": "column", "description": r["d"]})["similarity"] = round(r["s"], 3)

    scored = [(o, sum(a * b for a, b in zip(query_vec, v))) for o, v in _table_exposure_vectors(log)]
    scored = sorted((x for x in scored if x[1] >= MIN_SIMILARITY), key=lambda x: -x[1])[:10]
    semantic = [o["id"] for o, _ in scored]
    info.update({o["id"]: {"kind": o["kind"], "description": o["d"], "similarity": round(s, 3)} for o, s in scored})

    scores = _rrf([fulltext, vector, semantic])
    for key in exact:
        scores[key] = 1.0  # exact match always wins
    best = sorted(scores, key=lambda k: -scores[k])[:limit]
    candidates = [
        {"id": k, **info[k], "score": round(scores[k], 4),
         "matched_by": [n for n, lst in (("exact", exact), ("fulltext", fulltext), ("vector", vector),
                                            ("semantic", semantic)) if k in lst]}
        for k in best
    ]
    hint = ("pass a candidate id to describe/impact/root_cause/next_hop" if candidates else
            "no strong match — rephrase with a column, table or dashboard name")
    return log.result("resolve", candidates, hint=hint)


# Pattern comprehensions (not chained OPTIONAL MATCH): each list is computed
# independently, so a hub table never multiplies rows into a cartesian blow-up.
_DESCRIBE = {
    "column": "MATCH (t:Table)-[:HAS_COLUMN]->(c:Column {id: $k}) "
              "RETURN c.id AS id, c.data_type AS data_type, c.description AS description, c.exists AS exists, "
              "c.documented AS documented, t.name AS table, t.owner AS owner, "
              "[(x:Test)-[:TESTS]->(c) | x.name] AS tests, [(c)-[:DERIVES_FROM]->(u:Column) | u.id] AS derives_from, "
              "[(c)<-[:DERIVES_FROM]-(d:Column) | d.id] AS used_by",
    "table": "MATCH (t:Table {name: $k}) "
             "RETURN t.name AS name, labels(t) AS labels, t.description AS description, "
             "t.materialized AS materialized, t.path AS path, t.owner AS owner, "
             "[(t)-[:HAS_COLUMN]->(c:Column) | c.name] AS columns, [(t)-[:DEPENDS_ON]->(u:Table) | u.name] AS depends_on, "
             "[(t)<-[:DEPENDS_ON]-(d:Table) | d.name] AS dependents, [(t)<-[:USES]-(e:Exposure) | e.name] AS exposures",
    "exposure": "MATCH (e:Exposure {name: $k}) "
                "RETURN e.name AS name, e.label AS label, e.type AS type, e.url AS url, e.description AS description, "
                "[(e)-[:USES]->(t:Table) | t.name] AS uses, [(o:Owner)-[:OWNS]->(e) | o.name] AS owners",
}


def describe(graph: LineageGraph, ref) -> dict:
    """Properties, owner, tests and immediate neighbours of one node."""
    log = QueryLog(graph)
    node = log.locate(ref)
    rows = log.run(_DESCRIBE[node.kind], {"k": node.key})
    detail = rows[0] if rows else {}
    for key, value in list(detail.items()):
        if isinstance(value, list):
            detail[key], cut = cap(sorted({v for v in value if v is not None}))
            if cut:
                detail[f"{key}_truncated"] = True
    if node.kind == "column" and detail.get("exists") is False:
        detail["warning"] = "documented in YAML but missing from the warehouse (doc drift)"
    return log.result("describe", {"kind": node.kind, **detail})

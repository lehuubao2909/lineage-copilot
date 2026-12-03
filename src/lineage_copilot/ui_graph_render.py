"""Turn lineage tool results into neo4j-viz graphs for the UI.

Only data the tools returned is drawn — every edge is a hop of a returned
lineage chain or a USES / OWNS / HAS_COLUMN fact from the same result — so
the picture is exactly the evidence behind the answer.
Every edge points left → right in data-flow order: lineage hops upstream →
downstream, then column → its table (IN_TABLE, reverse of the stored HAS_COLUMN),
table → exposure (USES), asset → owner (OWNED_BY, reverse of OWNS). Reversing the
two membership edges keeps the hierarchical layout one readable row instead of a
tall tangle.
"""

from __future__ import annotations

from neo4j_viz import Node, Relationship, VisualizationGraph

COLORS = {"column": "#4C8EDA", "table": "#8E6BD8", "exposure": "#F79767", "owner": "#57C7A3", "start": "#E5484D"}
SIZES = {"column": 22, "table": 28, "exposure": 32, "owner": 24}
MAX_NODES = 300  # keep the canvas readable; tools already cap their lists


class _Builder:
    def __init__(self, start: str | None = None):
        self.start = start
        self.nodes: dict[str, Node] = {}
        self.edges: dict[tuple[str, str, str], Relationship] = {}

    def node(self, key: str, kind: str, caption: str | None = None) -> str:
        nid = f"{kind}:{key}"
        if nid not in self.nodes and len(self.nodes) < MAX_NODES:
            is_start = key == self.start and kind in ("column", "table")
            self.nodes[nid] = Node(id=nid, caption=caption or key, size=SIZES[kind] + (10 if is_start else 0),
                                   color=COLORS["start" if is_start else kind], properties={"kind": kind, "id": key})
        return nid

    def edge(self, source: str, target: str, caption: str) -> None:
        key = (source, target, caption)
        if source in self.nodes and target in self.nodes and key not in self.edges:
            self.edges[key] = Relationship(source=source, target=target, caption=caption)

    def chain(self, ids: list[str], kind: str, captions: list[str] | None = None) -> None:
        """Consecutive hops of a lineage chain, given in data-flow order."""
        nids = [self.node(i, kind) for i in ids]
        for n, (a, b) in enumerate(zip(nids, nids[1:])):
            self.edge(a, b, (captions[n] if captions and n < len(captions) and captions[n] else "feeds")[:40])

    def build(self) -> VisualizationGraph:
        return VisualizationGraph(nodes=list(self.nodes.values()), relationships=list(self.edges.values()))


def _table_of(column_id: str) -> str:
    return column_id.rsplit(".", 1)[0]


def impact_graph(impact: dict) -> VisualizationGraph:
    """Downstream chains + the exposures and owners they reach (an `impact` result)."""
    start = impact["start"]
    b = _Builder(start["id"])
    b.node(start["id"], start["kind"])
    for row in impact["downstream"]:  # chain = start → … → reached node; transforms align with hops
        transforms = row.get("transforms")
        b.chain(row["chain"], start["kind"], transforms)
    if start["kind"] == "column":  # columns → their table, so exposures/owners have something to attach to
        for nid in [n for n in list(b.nodes) if n.startswith("column:")]:
            col = b.nodes[nid].properties["id"]
            b.edge(nid, b.node(_table_of(col), "table"), "IN_TABLE")
    for e in impact["exposures"]:
        exp = b.node(e["id"], "exposure", e.get("label") or e["id"])
        caption = "USES (whole table)" if e.get("via_start_table_only") else "USES"
        for t in e["via_tables"]:
            b.edge(b.node(t, "table"), exp, caption)
    for o in impact.get("owners", []):
        drawn = [f"{k}:{a}" for a in o["assets"] for k in ("exposure", "table") if f"{k}:{a}" in b.nodes]
        if drawn:  # never an isolated owner node (e.g. when MAX_NODES cut its assets)
            own = b.node(o["owner"], "owner")
            for nid in drawn:
                b.edge(nid, own, "OWNED_BY")
    return b.build()


def root_cause_graph(result: dict) -> VisualizationGraph:
    """Upstream chains, drawn source → … → the questioned node."""
    start = result["start"]
    b = _Builder(start["id"])
    b.node(start["id"], start["kind"])
    kind = "table" if start["kind"] == "exposure" else start["kind"]
    for row in result["upstream"]:  # chain is start → … → upstream node: reverse into flow order
        chain = row["chain"]
        if start["kind"] == "exposure":  # exposure → table hop comes first in the walk
            exp_id, chain = chain[0], chain[1:]
            if chain:
                b.edge(b.node(chain[0], "table"), b.node(exp_id, "exposure"), "USES")
        transforms = list(reversed(row.get("transforms") or []))
        b.chain(list(reversed(chain)), kind, transforms)
    return b.build()


def to_html(graph: VisualizationGraph, height: int = 520) -> str:
    """Self-contained HTML (neo4j-viz bundles its JS inline) for `st.components.v1.html`."""
    return graph.render(layout="hierarchical", layout_options={"direction": "right"},
                        height=f"{height}px", theme="light", fit=True).data

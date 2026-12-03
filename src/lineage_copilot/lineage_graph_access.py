"""Read-only access to the lineage store, shared by every agent tool.

- `LineageGraph` opens the `.rl` store with `read_only=True`: several readers
  (MCP server, UI) can share it, and tools can never mutate the graph.
- `QueryLog` records each Cypher statement a tool runs, so every tool result
  can show judges/users exactly which graph queries produced the answer.
- `locate()` turns a user/agent reference ("orders.amount", "orders",
  "Revenue Dashboard") into a typed node reference, with an actionable error
  when nothing matches.
- `as_int()` / `as_str()` validate agent-supplied arguments: anything odd
  becomes a `LineageToolError` the agent can recover from, never a crash.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

import relate

from .relate_store import DEFAULT_STORE

MAX_ROWS = 50  # cap every list returned to an agent (token budget)
MAX_ECHO = 80  # never echo more than this many chars of agent input back into errors

# node kind -> (label, key property). Labels/keys are fixed strings, never user input.
NODE_KINDS = {
    "column": ("Column", "id"),
    "table": ("Table", "name"),
    "exposure": ("Exposure", "name"),
}


class LineageToolError(ValueError):
    """Error whose message tells the agent how to recover."""


def as_str(value, name: str, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str):
        raise LineageToolError(f"{name} must be a string")
    return value.strip()


def as_int(value, name: str, lo: int, hi: int, default: int | None = None) -> int:
    """Lenient int (accepts 5, 5.0, "5") clamped to [lo, hi]; bools/NaN/inf rejected."""
    if value is None and default is not None:
        return default
    try:
        if isinstance(value, bool):
            raise TypeError
        number = float(value)
        if not math.isfinite(number):
            raise ValueError
        return max(lo, min(int(number), hi))
    except (TypeError, ValueError, OverflowError) as exc:
        raise LineageToolError(f"{name} must be an integer {lo}-{hi}") from exc


def clamp_depth(depth, maximum: int = 10) -> int:
    """Hop bound for variable-length patterns (inlined in Cypher, so must be a safe int)."""
    return as_int(depth, "max_depth", 1, maximum)


@dataclass(frozen=True)
class NodeRef:
    kind: str  # "column" | "table" | "exposure"
    key: str  # Column.id / Table.name / Exposure.name

    @property
    def label(self) -> str:
        return NODE_KINDS[self.kind][0]

    @property
    def prop(self) -> str:
        return NODE_KINDS[self.kind][1]

    def pattern(self, var: str, param: str) -> str:
        """Cypher node pattern like `(a:Column {id: $a})` — label/prop from the fixed map."""
        return f"({var}:{self.label} {{{self.prop}: ${param}}})"


class LineageGraph:
    def __init__(self, path: Path | str = DEFAULT_STORE):
        if not Path(path).is_file():
            raise FileNotFoundError(f"{path} not found — run `lineage-copilot ingest` first")
        self.path = str(path)
        self.conn = relate.connect(self.path, read_only=True)
        self.cache: dict = {}  # per-store memo (e.g. table/exposure embeddings); store is read-only

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "LineageGraph":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def rows(self, cypher: str, params: dict | None = None) -> list[dict]:
        return [dict(r) for r in self.conn.execute(cypher, params or {}).fetchall()]

    def locate(self, ref, log: "QueryLog | None" = None) -> NodeRef:
        """Exact key match first, then case-insensitive key / exposure label."""
        ref = as_str(ref, "ref")
        if not ref:
            raise LineageToolError("empty reference — pass a column id like 'orders.amount', a table or a dashboard")
        run = log.run if log else self.rows
        for kind, (label, prop) in NODE_KINDS.items():
            if run(f"MATCH (n:{label} {{{prop}: $r}}) RETURN n.{prop} AS k LIMIT 1", {"r": ref}):
                return NodeRef(kind, ref)
        for kind, (label, prop) in NODE_KINDS.items():
            extra = " OR toLower(n.label) = toLower($r)" if kind == "exposure" else ""
            hit = run(f"MATCH (n:{label}) WHERE toLower(n.{prop}) = toLower($r){extra} RETURN n.{prop} AS k LIMIT 1",
                      {"r": ref})
            if hit:
                return NodeRef(kind, hit[0]["k"])
        shown = ref[:MAX_ECHO]
        raise LineageToolError(f"no column, table or exposure named '{shown}' — call resolve('{shown}') to find the id")


@dataclass
class QueryLog:
    """Runs queries for one tool call and keeps the Cypher for transparency."""

    graph: LineageGraph
    cypher: list[str] = field(default_factory=list)

    def run(self, cypher: str, params: dict | None = None) -> list[dict]:
        self.cypher.append(" ".join(cypher.split()))
        return self.graph.rows(cypher, params)

    def locate(self, ref) -> NodeRef:
        return self.graph.locate(ref, self)

    def result(self, tool: str, result, **extra) -> dict:
        return {"tool": tool, "result": result, **extra, "cypher": self.cypher}


def cap(rows: list, limit: int = MAX_ROWS) -> tuple[list, bool]:
    """Truncate a list to the agent row budget; second value says if it was cut."""
    return rows[:limit], len(rows) > limit

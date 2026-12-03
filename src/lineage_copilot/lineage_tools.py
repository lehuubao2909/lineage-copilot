"""Registry of agent tools — one source of truth for the MCP server, the
Claude tool-use loop and the UI (phase 4/5), so descriptions never drift.

Each tool is a plain function `fn(graph, **args) -> dict` returning
{"tool", "result", "cypher", ...}; errors raise `LineageToolError` with a
message that tells the agent how to recover.
"""

from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass
from typing import Callable

import relate

from .lineage_graph_access import LineageGraph, LineageToolError
from .lineage_tools_cursor import next_hop
from .lineage_tools_impact import impact, path, root_cause, who_to_notify
from .lineage_tools_search import describe, resolve

log = logging.getLogger(__name__)

REF = {"type": "string", "description": "column id 'table.column', table name, or exposure (dashboard) name"}


@dataclass(frozen=True)
class Tool:
    name: str
    fn: Callable[..., dict]
    description: str
    parameters: dict  # JSON schema "properties"
    required: tuple[str, ...]

    def input_schema(self) -> dict:
        return {"type": "object", "properties": self.parameters, "required": list(self.required)}


TOOLS: dict[str, Tool] = {t.name: t for t in [
    Tool("resolve", resolve,
         "Find node ids from fuzzy text (e.g. 'revenue field', 'board deck'). Call this first when unsure of an id.",
         {"text": {"type": "string"}, "limit": {"type": "integer", "default": 5}}, ("text",)),
    Tool("describe", describe,
         "Properties, owner, tests and direct neighbours of one column, table or exposure.",
         {"ref": REF}, ("ref",)),
    Tool("impact", impact,
         "Everything downstream of a column or table: affected columns (with transform chains), tables, "
         "dashboards/exposures, owners and tests. Use for 'what breaks if I change X'.",
         {"ref": REF, "max_depth": {"type": "integer", "default": 6}}, ("ref",)),
    Tool("root_cause", root_cause,
         "Everything upstream of a node back to raw sources, with SQL transforms on each hop. "
         "Use for 'where does this number come from' / 'why is this dashboard wrong'.",
         {"ref": REF, "max_depth": {"type": "integer", "default": 10}}, ("ref",)),
    Tool("path", path,
         "How data flows between two nodes: direction a_feeds_b / b_feeds_a with the chain in flow order, "
         "or related_only when they merely share an ancestor or table.",
         {"from_ref": REF, "to_ref": REF}, ("from_ref", "to_ref")),
    Tool("who_to_notify", who_to_notify,
         "Owners affected by changing a column or table, each with the assets and the reason.",
         {"ref": REF, "max_depth": {"type": "integer", "default": 6}}, ("ref",)),
    Tool("next_hop", next_hop,
         "Walk the lineage one real edge at a time: returns only neighbours that exist in the graph, ranked by "
         "relevance to your goal. Prefer this over guessing ids.",
         {"ref": REF, "direction": {"type": "string", "enum": ["upstream", "downstream"]},
          "goal": {"type": "string", "description": "what you are looking for, used to rank neighbours"},
          "limit": {"type": "integer", "default": 10}}, ("ref", "direction")),
]}


def call_tool(graph: LineageGraph, name: str, args: dict) -> dict:
    """Dispatch by name. Never raises: every failure becomes {"error": ...} the agent can act on."""
    tool = TOOLS.get(name)
    if tool is None:
        return {"tool": name, "error": f"unknown tool — available: {', '.join(TOOLS)}"}
    if not isinstance(args, dict):
        return {"tool": name, "error": f"arguments must be an object. Schema: {tool.input_schema()}"}
    try:  # validate argument names up front so a TypeError inside a tool is not misreported
        inspect.signature(tool.fn).bind(graph, **args)
    except TypeError as exc:
        return {"tool": name, "error": f"bad arguments: {exc}. Schema: {tool.input_schema()}"}
    try:
        return tool.fn(graph, **args)
    except LineageToolError as exc:
        return {"tool": name, "error": str(exc)}
    except relate.Error as exc:
        log.warning("graph query failed in %s: %s", name, exc)
        return {"tool": name, "error": "graph query failed — try a smaller max_depth or a more specific ref"}
    except Exception:  # noqa: BLE001 - keep the agent loop alive; details go to the server log only
        log.exception("tool %s crashed", name)
        return {"tool": name, "error": "internal error in tool — try a different tool or arguments"}

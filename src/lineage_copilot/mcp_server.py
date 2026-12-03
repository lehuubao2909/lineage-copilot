"""MCP server (stdio) exposing the lineage tools to any MCP client
(Claude Code, Claude Desktop, ...).

Uses the low-level MCP server so tool names, descriptions and JSON schemas
come straight from the `TOOLS` registry — the same definitions the built-in
Claude agent loop uses, so the two surfaces never drift.

Relate connections are thread-affine, so a `GraphWorker` thread owns the
(read-only) store and runs every tool call; the event loop only awaits it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import mcp_types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from .graph_worker import GraphWorker
from .lineage_tools import TOOLS, call_tool

SERVER_NAME = "lineage-copilot"


def tool_definitions() -> list[types.Tool]:
    return [types.Tool(name=t.name, description=t.description, input_schema=t.input_schema()) for t in TOOLS.values()]


def build_server(worker: GraphWorker) -> Server:
    async def on_list_tools(ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tool_definitions())

    async def on_call_tool(ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        future = worker.submit(call_tool, params.name, params.arguments or {})
        result = await asyncio.wrap_future(future)
        text = json.dumps(result, default=str, ensure_ascii=False)
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)],
                                    is_error="error" in result)

    return Server(SERVER_NAME, on_list_tools=on_list_tools, on_call_tool=on_call_tool)


async def _serve(store: Path) -> None:
    with GraphWorker(store) as worker:
        server = build_server(worker)
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())


def run_stdio(store: Path | str) -> None:
    store = Path(store)
    if not store.is_file():
        raise FileNotFoundError(f"lineage store {store} not found — run `lineage-copilot ingest` first")
    logging.basicConfig(level=logging.WARNING)  # stderr only: stdout carries the MCP protocol
    asyncio.run(_serve(store))

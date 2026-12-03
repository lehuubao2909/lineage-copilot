"""Real MCP handshake over stdio: spawn `lineage-copilot mcp`, list + call tools."""

import json
import sys

import anyio
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


def test_mcp_stdio_roundtrip(built_store):
    store = str(built_store[0])

    async def run():
        params = StdioServerParameters(command=sys.executable,
                                       args=["-m", "lineage_copilot.cli", "mcp", "--store", store])
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            ok = await session.call_tool("impact", {"ref": "stg_payments.amount"})
            bad = await session.call_tool("impact", {"ref": "nope.nope"})
            return tools, ok, bad

    tools, ok, bad = anyio.run(run)
    names = {t.name for t in tools.tools}
    assert names == {"resolve", "describe", "impact", "root_cause", "path", "who_to_notify", "next_hop"}
    impact = json.loads(ok.content[0].text)
    assert not ok.is_error and len(impact["result"]["exposures"]) == 4
    assert bad.is_error and "resolve" in json.loads(bad.content[0].text)["error"]

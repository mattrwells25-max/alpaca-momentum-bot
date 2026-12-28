"""Starts Alpaca's official MCP server with the same limits as .mcp.json and makes one
read-only call through it. Fails if any order-placing tool is exposed.

Run:  uv run --no-project --with alpaca-mcp-server==2.4.1 python research/check_alpaca_mcp.py
"""
import asyncio
import json
import os
import sys
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport

WRITES = ("place_", "cancel_", "close_", "replace_", "exercise_", "create_", "update_", "delete_", "add_", "remove_",
          "do_not_")


async def main() -> int:
    server = json.loads((Path(__file__).resolve().parents[1] / ".mcp.json").read_text())["mcpServers"]["alpaca"]
    env = {**os.environ, **{k: os.path.expandvars(v) for k, v in server["env"].items()}}
    async with Client(StdioTransport(server["command"], server["args"], env=env)) as c:
        names = [t.name for t in await c.list_tools()]
        bad = [n for n in names if n.startswith(WRITES)]
        print(f"{len(names)} tools, {len(bad)} that can change the account: {bad}")
        if bad:
            return 1
        if "--list-only" not in sys.argv:
            print("get_clock:", (await c.call_tool("get_clock", {})).content[0].text[:300])
    return 0


sys.exit(asyncio.run(main()))

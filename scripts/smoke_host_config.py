"""Smoke-test a host MCP config entry over STDIO, exactly as the host would launch it.

Usage:
    python scripts/smoke_host_config.py --config C:/Users/me/.workbuddy/mcp.json \
        --server jobseeker-copilot --expect-tools 42

Reads one ``mcpServers.<server>`` entry, spawns it with that command / args / env
from an unrelated working directory, then checks: initialize, tool discovery,
workspace_initialize (idempotent) and read-only status / summary.

This does not replace a host-side trust / load check; it proves the config
entry itself is correct and the server starts without cwd assumptions.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def run(config_path: Path, server_name: str, expect_tools: int, cwd: str) -> int:
    config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    servers = config.get("mcpServers", {})
    if server_name not in servers:
        print(f"FAIL: server '{server_name}' not found in {config_path} (have: {', '.join(servers)})")
        return 1
    entry = servers[server_name]
    env = dict(os.environ)
    env.update({str(k): str(v) for k, v in (entry.get("env") or {}).items()})
    params = StdioServerParameters(
        command=entry["command"],
        args=list(entry.get("args", [])),
        env=env,
        cwd=cwd,
    )
    print(f"config: {config_path}")
    print(f"command: {entry['command']} {' '.join(entry.get('args', []))}")
    print(f"cwd: {cwd}")

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            tools = await session.list_tools()
            names = sorted(t.name for t in tools.tools)
            print(f"server: {init.server_info.name} {init.server_info.version}")
            print(f"tools: {len(names)}")
            if len(names) != expect_tools:
                print(f"FAIL: expected {expect_tools} tools, got {len(names)}")
                return 1

            async def call(name: str, **args):
                result = await session.call_tool(name, args)
                if result.is_error:
                    raise AssertionError(f"{name} returned is_error: {result.content}")
                data = result.structured_content
                if data is None:
                    data = json.loads(result.content[0].text)
                if "error" in data:
                    raise AssertionError(f"{name} error: {data}")
                return data

            init_result = await call("workspace_initialize")
            print(f"workspace: {init_result['workspace_path']}")
            print(f"schema_version: {init_result['schema_version']} (created={init_result['created']})")
            if init_result["schema_version"] != 3:
                print("FAIL: unexpected schema version")
                return 1
            status = await call("workspace_status")
            if not status["initialized"]:
                print("FAIL: workspace not initialized after workspace_initialize")
                return 1
            summary = await call("get_workspace_summary", days=7)
            print(f"summary: {summary['counts']}")
            print(f"today: {summary['today']} open_risks={summary['open_risk_count']}")
            print("HOST CONFIG SMOKE PASSED")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--server", default="jobseeker-copilot")
    parser.add_argument("--expect-tools", type=int, default=42)
    parser.add_argument("--cwd", default="C:/Windows" if os.name == "nt" else "/")
    args = parser.parse_args()
    try:
        return asyncio.run(run(Path(args.config), args.server, args.expect_tools, args.cwd))
    except AssertionError as exc:
        print(f"HOST CONFIG SMOKE FAILED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

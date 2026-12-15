"""Entry point: runs the MCP server over STDIO.

stdout is reserved for the MCP protocol; diagnostics go to stderr only.
"""

from __future__ import annotations

import argparse
import os
import sys

from . import __version__
from .config import ENV_WORKSPACE
from .server import create_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="jobseeker-copilot-mcp",
        description="JobSeeker Copilot MCP Server (local-first, STDIO).",
    )
    parser.add_argument(
        "--workspace",
        default="",
        help="工作区目录；不传时读取环境变量 JOBSEEKER_MCP_WORKSPACE，否则使用默认本地路径。",
    )
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    args = parser.parse_args(argv)

    if args.workspace:
        os.environ[ENV_WORKSPACE] = args.workspace

    server = create_server(workspace_path=args.workspace or None)
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())

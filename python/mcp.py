"""Stdio MCP server entry point with the npm-bundled Python package on sys.path."""

import sys

if sys.version_info < (3, 10):
    sys.exit("TileLang Harness MCP server requires Python 3.10 or newer")

from tilelang_harness.mcp import main

sys.exit(main())

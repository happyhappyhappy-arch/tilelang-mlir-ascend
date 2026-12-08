"""Thin pure-stdlib MCP server facade over TileLang Harness Core."""

from .protocol import (
    DEFAULT_PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    MCPServer,
    ToolRegistry,
    ToolSpec,
)
from .tools import DEFAULT_INSTRUCTIONS, create_server, register_default_tools


def main() -> int:
    return create_server().serve_stdio()


__all__ = [
    "DEFAULT_INSTRUCTIONS",
    "DEFAULT_PROTOCOL_VERSION",
    "MCPServer",
    "SUPPORTED_PROTOCOL_VERSIONS",
    "ToolRegistry",
    "ToolSpec",
    "create_server",
    "main",
    "register_default_tools",
]

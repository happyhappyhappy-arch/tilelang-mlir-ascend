"""Minimal pure-stdlib JSON-RPC 2.0 MCP server over stdio."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from contextlib import redirect_stdout
from dataclasses import dataclass
from typing import Any, TextIO

from tilelang_harness import __version__ as PACKAGE_VERSION
from tilelang_harness.core.history import dumps_json, sanitize_json

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2025-03-26"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


@dataclass(frozen=True)
class ToolSpec:
    """Declarative specification for a single MCP tool."""

    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], dict[str, Any]]

    def to_mcp(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }


class ToolRegistry:
    """Ordered registry of MCP tools, extensible by core or optional modules."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec, *, replace: bool = False) -> None:
        if not spec.name or not isinstance(spec.name, str):
            raise ValueError("tool name must be a non-empty string")
        if not replace and spec.name in self._tools:
            raise ValueError(f"tool already registered: {spec.name!r}")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def list_specs(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def to_mcp_list(self) -> list[dict[str, Any]]:
        return [spec.to_mcp() for spec in self._tools.values()]


def _error_response(request_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = sanitize_json(data)
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _result_response(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": sanitize_json(result)}


class MCPServer:
    """Thin stdio JSON-RPC 2.0 MCP server wrapping a ToolRegistry."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        name: str = "tilelang-harness",
        version: str = PACKAGE_VERSION,
        instructions: str | None = None,
    ) -> None:
        self.registry = registry
        self.name = name
        self.version = version
        self.instructions = instructions

    def handle_message(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict):
            return _error_response(None, INVALID_REQUEST, "Invalid Request: expected JSON object")

        has_id = "id" in message
        request_id = message.get("id")
        if message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            if not has_id:
                return None
            return _error_response(request_id, INVALID_REQUEST, "Invalid Request: missing jsonrpc 2.0 or method")

        method = message["method"]
        params = message.get("params")
        if params is None:
            params = {}

        # JSON-RPC notifications (no "id") never produce a response.
        if not has_id:
            return None

        if not isinstance(params, dict):
            return _error_response(request_id, INVALID_PARAMS, "Invalid params: expected JSON object")

        if method == "initialize":
            requested = params.get("protocolVersion")
            negotiated = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
            result: dict[str, Any] = {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": self.name, "version": self.version},
            }
            if self.instructions:
                result["instructions"] = self.instructions
            return _result_response(request_id, result)

        if method == "ping":
            return _result_response(request_id, {})

        if method == "tools/list":
            return _result_response(request_id, {"tools": self.registry.to_mcp_list()})

        if method == "tools/call":
            return self._handle_tool_call(request_id, params)

        return _error_response(request_id, METHOD_NOT_FOUND, f"Method not found: {method}")

    def _handle_tool_call(self, request_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name:
            return _error_response(request_id, INVALID_PARAMS, "Invalid params: 'name' must be a non-empty string")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _error_response(request_id, INVALID_PARAMS, "Invalid params: 'arguments' must be an object")

        spec = self.registry.get(tool_name)
        if spec is None:
            return _error_response(request_id, INVALID_PARAMS, f"Unknown tool: {tool_name}")

        try:
            # Never allow tool code to print directly to stdout and corrupt stdio framing.
            with redirect_stdout(sys.stderr):
                payload = spec.handler(arguments)
        except Exception as exc:
            error_payload = {
                "operation": tool_name,
                "ok": False,
                "result": None,
                "error": str(exc) or type(exc).__name__,
            }
            return _result_response(request_id, {
                "content": [{"type": "text", "text": dumps_json(error_payload)}],
                "structuredContent": sanitize_json(error_payload),
                "isError": True,
            })

        sanitized = sanitize_json(payload)
        is_error = isinstance(sanitized, dict) and sanitized.get("ok") is False
        return _result_response(request_id, {
            "content": [{"type": "text", "text": dumps_json(sanitized)}],
            "structuredContent": sanitized,
            "isError": is_error,
        })

    def serve_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
        in_stream = sys.stdin if stdin is None else stdin
        out_stream = sys.stdout if stdout is None else stdout
        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError as exc:
                response: dict[str, Any] | None = _error_response(None, PARSE_ERROR, f"Parse error: {exc.msg}")
            else:
                response = self.handle_message(message)
            if response is not None:
                out_stream.write(dumps_json(response) + "\n")
                out_stream.flush()
        return 0

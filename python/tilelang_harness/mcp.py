"""Newline-delimited JSON-RPC transport for the core operations."""

import json
import sys
from contextlib import redirect_stdout

from . import __version__
from .core import operations
from .core.history import dumps_json


def _schema(properties, required=()):
    return {
        "type": "object",
        "properties": {
            "target": {"type": "string"},
            "project": _NULLABLE_STRING,
            "run": _NULLABLE_STRING,
            **properties,
            "history": {"type": ["string", "null"], "description": "History path, or null to disable."},
        },
        "required": ["target", *required],
        "additionalProperties": False,
    }


_FN = {"type": "string", "description": "Importable module:callable taking no arguments."}
_STRING = {"type": "string"}
_NULLABLE_STRING = {"type": ["string", "null"]}
_TOOLS = {
    "eval": (
        "Measure execution latency of a zero-argument callable on the selected target.",
        _schema({"fn": _FN, "warmup": {"type": "integer", "default": 3, "minimum": 0},
                 "repeats": {"type": "integer", "default": 10, "minimum": 1}}, ["fn"]),
    ),
    "profile": (
        "Profile a zero-argument callable on the selected target.",
        _schema({"fn": _FN, "output_dir": _NULLABLE_STRING}, ["fn"]),
    ),
    "roofline": (
        "Compute roofline throughput, arithmetic intensity, and bottleneck for a device.",
        _schema({
            "device": _STRING, "ops": {"type": "integer", "minimum": 0},
            "bytes_moved": {"type": "integer", "minimum": 0},
            "duration_ms": {"type": "number", "exclusiveMinimum": 0},
            "dtype": {"type": "string", "default": "fp32"},
            "engine": {"type": "string", "default": "default"},
        }, ["device", "ops", "bytes_moved", "duration_ms"]),
    ),
    "verify": (
        "Verify JSON outputs within tolerance (actual + expected) or check target environment (env_only).",
        _schema({"actual": _NULLABLE_STRING, "expected": _NULLABLE_STRING,
                 "rtol": {"type": "number", "default": 1e-3, "minimum": 0},
                 "atol": {"type": "number", "default": 1e-3, "minimum": 0},
                 "env_only": {"type": "boolean", "default": False}}),
    ),
    "kb": (
        "Search, read, or distill knowledge cards using the selected backend.",
        _schema({"query": _NULLABLE_STRING, "read": _NULLABLE_STRING,
                 "distill": {"type": ["object", "null"]}, "kb_backend": _NULLABLE_STRING,
                 "limit": {"type": "integer", "default": 20, "minimum": 0}}),
    ),
}


def _call_tool(params):
    name = params.get("name")
    if not isinstance(name, str) or not name.startswith("tilelang_harness_"):
        raise ValueError(f"unknown tool: {name!r}")
    verb = name.removeprefix("tilelang_harness_")
    if verb not in _TOOLS:
        raise ValueError(f"unknown tool: {name!r}")
    arguments = params.get("arguments", {})
    _, schema = _TOOLS[verb]
    if not isinstance(arguments, dict) or arguments.keys() - schema["properties"].keys():
        raise ValueError("expected an object containing only declared tool arguments")
    if not arguments.keys() >= set(schema["required"]):
        raise ValueError(f"required arguments: {', '.join(schema['required'])}")
    types = {str: "string", int: "integer", float: "number", bool: "boolean", dict: "object",
             type(None): "null"}
    for key, value in arguments.items():
        expected = schema["properties"][key]["type"]
        actual = types.get(type(value))
        if actual == "integer" and expected == "number":
            continue
        if actual not in (expected if isinstance(expected, list) else [expected]):
            raise ValueError(f"invalid type for {key}")
    with redirect_stdout(sys.stderr):
        envelope = getattr(operations, f"run_{verb}")(**arguments)
    return {"content": [{"type": "text", "text": dumps_json(envelope)}],
            "structuredContent": envelope, "isError": not envelope["ok"]}


def _error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def handle_request(request):
    if (not isinstance(request, dict) or request.get("jsonrpc") != "2.0"
            or not isinstance(request.get("method"), str)):
        return _error(None, -32600, "invalid JSON-RPC request")
    if "id" not in request:
        return None
    request_id = request["id"]
    if type(request_id) not in (str, int, type(None)):
        return _error(None, -32600, "invalid request id")
    method = request["method"]
    params = request.get("params", {})
    if not isinstance(params, dict):
        return _error(request_id, -32602, "expected a params object")
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "tilelang-harness", "version": __version__}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [{"name": f"tilelang_harness_{verb}", "description": description,
                             "inputSchema": schema}
                            for verb, (description, schema) in _TOOLS.items()]}
    elif method == "tools/call":
        try:
            result = _call_tool(params)
        except ValueError as exc:
            return _error(request_id, -32602, str(exc))
        except OSError as exc:
            return _error(request_id, -32603, f"could not write history: {exc}")
    else:
        return _error(request_id, -32601, f"method not found: {method}")
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def serve_stdio(stdin=None, stdout=None):
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    for line in stdin:
        if not line.strip():
            continue
        try:
            request = json.loads(line)
        except ValueError as exc:
            response = _error(None, -32700, str(exc))
        else:
            response = handle_request(request)
        if response is not None:
            print(dumps_json(response), file=stdout, flush=True)

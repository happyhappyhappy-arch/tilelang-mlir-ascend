"""Thin MCP tool definitions delegating directly to Harness Core."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from tilelang_harness import __version__ as PACKAGE_VERSION
from tilelang_harness import bench
from tilelang_harness.core import operations
from tilelang_harness.core.history import DEFAULT_HISTORY, RUNTIME_DIR, resolve_project, validate_slug
from tilelang_harness.spi import discover_targets, load_target

from .protocol import MCPServer, ToolRegistry, ToolSpec

DEFAULT_INSTRUCTIONS = (
    "Use TileLang Harness MCP tools to query micro-architecture knowledge (harness_kb), "
    "inspect verified device specs and compute roofline bounds (harness_roofline), "
    "and inspect project evaluation state or promote deferred evaluations (harness_trace). "
    "Pass `workspace` (the operator repository path) when the host MCP server runs outside the active repo. "
    "Run accuracy and paired timing in-process via tilelang_harness.bench."
)


@contextmanager
def _in_workspace(workspace: str | None):
    if workspace is None:
        yield
        return
    target_dir = Path(workspace).expanduser().resolve()
    if not target_dir.is_dir():
        raise ValueError(f"workspace directory does not exist: {workspace!r}")
    previous = Path.cwd()
    os.chdir(target_dir)
    try:
        yield
    finally:
        os.chdir(previous)


def _history_arg(arguments: dict[str, Any]):
    if arguments.get("no_history"):
        return None
    if "history" in arguments:
        return arguments["history"]
    return DEFAULT_HISTORY


def _optional_str(arguments: dict[str, Any], key: str) -> str | None:
    value = arguments.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    return value


def _require_str(arguments: dict[str, Any], key: str) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _require_int(arguments: dict[str, Any], key: str) -> int:
    value = arguments.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    return value


def _require_number(arguments: dict[str, Any], key: str) -> int | float:
    value = arguments.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number")
    return value


def _handle_kb(arguments: dict[str, Any]) -> dict[str, Any]:
    action = arguments.get("action", "search")
    if action not in ("search", "read", "distill"):
        raise ValueError(f"unsupported kb action: {action!r}; choose 'search', 'read', or 'distill'")

    workspace = _optional_str(arguments, "workspace")
    kwargs: dict[str, Any] = {
        "target": _optional_str(arguments, "target"),
        "kb_backend": _optional_str(arguments, "kb_backend"),
        "project": _optional_str(arguments, "project"),
        "run": _optional_str(arguments, "run"),
        "history": _history_arg(arguments),
    }
    if action == "search":
        kwargs["query"] = _optional_str(arguments, "query")
        if "limit" in arguments and arguments["limit"] is not None:
            kwargs["limit"] = _require_int(arguments, "limit")
    elif action == "read":
        kwargs["read"] = _require_str(arguments, "card_id")
    elif action == "distill":
        entry = arguments.get("entry")
        if not isinstance(entry, dict):
            raise ValueError("entry must be a JSON object when action='distill'")
        kwargs["distill"] = entry

    with _in_workspace(workspace):
        return operations.run_kb(**kwargs)


def _handle_roofline(arguments: dict[str, Any]) -> dict[str, Any]:
    action = arguments.get("action", "compute")
    if action not in ("compute", "hardware_spec", "targets"):
        raise ValueError(f"unsupported roofline action: {action!r}; choose 'compute', 'hardware_spec', or 'targets'")

    if action == "targets":
        discovered = []
        for manifest in discover_targets().values():
            discovered.append({
                "name": manifest.name,
                "display_name": manifest.display_name,
                "status": manifest.status,
                "capabilities": list(manifest.capabilities),
                "description": manifest.description,
            })
        return {
            "operation": "targets",
            "target": None,
            "ok": True,
            "result": {"targets": discovered},
            "error": None,
        }

    if action == "hardware_spec":
        target = _require_str(arguments, "target")
        try:
            plugin = load_target(target)
        except KeyError as exc:
            if exc.args == (target,):
                return {"operation": "hardware_spec", "target": target, "ok": False,
                        "result": None, "error": f"unknown target: {target!r}"}
            raise
        except ValueError as exc:
            return {"operation": "hardware_spec", "target": target, "ok": False,
                    "result": None, "error": str(exc)}
        if plugin.hardware is None:
            return {"operation": "hardware_spec", "target": target, "ok": False,
                    "result": None, "error": f"target {target!r} has no hardware catalog"}
        device = _optional_str(arguments, "device")
        try:
            if device is None:
                data: dict[str, Any] = {"devices": plugin.hardware.list_devices()}
            else:
                data = {"device": device, "spec": plugin.hardware.get_device(device)}
        except Exception as exc:
            return {"operation": "hardware_spec", "target": target, "ok": False,
                    "result": None, "error": str(exc) or type(exc).__name__}
        return {"operation": "hardware_spec", "target": target, "ok": True, "result": data, "error": None}

    workspace = _optional_str(arguments, "workspace")
    kwargs: dict[str, Any] = {
        "target": _require_str(arguments, "target"),
        "device": _require_str(arguments, "device"),
        "ops": _require_int(arguments, "ops"),
        "bytes_moved": _require_int(arguments, "bytes_moved"),
        "duration_ms": _require_number(arguments, "duration_ms"),
        "dtype": _optional_str(arguments, "dtype") or "fp32",
        "engine": _optional_str(arguments, "engine") or "default",
        "project": _optional_str(arguments, "project"),
        "run": _optional_str(arguments, "run"),
        "history": _history_arg(arguments),
    }
    if "actual_ops" in arguments and arguments["actual_ops"] is not None:
        kwargs["actual_ops"] = _require_int(arguments, "actual_ops")
    if "layer_bytes" in arguments and arguments["layer_bytes"] is not None:
        layer_bytes = arguments["layer_bytes"]
        if not isinstance(layer_bytes, dict):
            raise ValueError("layer_bytes must be an object mapping layer names to integer bytes")
        kwargs["layer_bytes"] = layer_bytes

    with _in_workspace(workspace):
        return operations.run_roofline(**kwargs)


def _read_json_if_exists(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _summarize_run_history(history_path: Path) -> dict[str, Any]:
    last_eval: dict[str, Any] | None = None
    last_op: str | None = None
    event_count = 0
    for line in history_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        event_count += 1
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = entry.get("response") if isinstance(entry, dict) else None
        args = entry.get("arguments") if isinstance(entry, dict) else None
        if not isinstance(resp, dict):
            continue
        op = resp.get("operation") or (args.get("operation") if isinstance(args, dict) else None)
        if isinstance(op, str):
            last_op = op
        if op == "bench":
            last_eval = {
                "evaluation_id": resp.get("evaluation_id"),
                "ok": resp.get("ok"),
                "official_comparison": resp.get("official_comparison"),
                "promoted": resp.get("promoted"),
                "promotion_deferred": resp.get("promotion_deferred"),
                "weighted_ms": resp.get("weighted_ms"),
                "clocks_verified": resp.get("clocks_verified"),
                "ineligible_reasons": resp.get("ineligible_reasons"),
                "groups": resp.get("groups"),
            }
    return {"events": event_count, "last_operation": last_op, "last_bench": last_eval}


def _summarize_project(project_slug: str, limit: int) -> dict[str, Any]:
    root = Path(RUNTIME_DIR) / project_slug
    if not root.exists():
        return {
            "project": project_slug,
            "exists": False,
            "spec": None,
            "baseline": None,
            "best": None,
            "group_best": None,
            "runs": [],
        }

    spec = _read_json_if_exists(root / "spec.json")
    baseline = _read_json_if_exists(root / "baseline.json")
    best = _read_json_if_exists(root / "best.json")
    group_best = _read_json_if_exists(root / "group_best.json")

    baseline_summary = None
    if isinstance(baseline, dict):
        baseline_summary = {
            "generation": baseline.get("generation"),
            "target": baseline.get("target"),
            "run": baseline.get("run"),
            "clocks_verified": baseline.get("clocks_verified"),
            "cache_flushed": baseline.get("cache_flushed"),
            "timings_ms": baseline.get("timings_ms"),
            "frozen_files": sorted((baseline.get("frozen_files") or {}).keys()),
        }

    runs_summary = []
    runs_dir = root / "runs"
    if runs_dir.is_dir():
        run_dirs = sorted(
            (p for p in runs_dir.iterdir() if p.is_dir() and (p / "history.jsonl").is_file()),
            key=lambda p: (p / "history.jsonl").stat().st_mtime,
            reverse=True,
        )
        for run_dir in run_dirs[:limit]:
            runs_summary.append({
                "run": run_dir.name,
                **_summarize_run_history(run_dir / "history.jsonl"),
            })

    return {
        "project": project_slug,
        "exists": True,
        "spec": spec,
        "baseline": baseline_summary,
        "best": best,
        "group_best": group_best,
        "runs": runs_summary,
    }


def _handle_trace(arguments: dict[str, Any]) -> dict[str, Any]:
    action = arguments.get("action", "summary")
    if action not in ("summary", "promote"):
        raise ValueError(f"unsupported trace action: {action!r}; choose 'summary' or 'promote'")

    workspace = _optional_str(arguments, "workspace")
    with _in_workspace(workspace):
        if action == "promote":
            project = _require_str(arguments, "project")
            run = _require_str(arguments, "run")
            evaluation_id = _optional_str(arguments, "evaluation_id")
            try:
                outcome = bench.promote_evaluation(project=project, run=run, evaluation_id=evaluation_id)
                return {"operation": "promote", "target": None, "ok": True, "result": outcome, "error": None}
            except (OSError, ValueError) as exc:
                return {"operation": "promote", "target": None, "ok": False, "result": None, "error": str(exc)}

        project_arg = _optional_str(arguments, "project")
        project_slug = resolve_project(project_arg)
        validate_slug(project_slug, "project")
        limit = 10
        if "limit" in arguments and arguments["limit"] is not None:
            limit = _require_int(arguments, "limit")
            if limit < 0:
                raise ValueError("limit must be a non-negative integer")
        summary = _summarize_project(project_slug, limit)
        return {"operation": "trace_summary", "target": None, "ok": True, "result": summary, "error": None}


def register_default_tools(registry: ToolRegistry) -> ToolRegistry:
    """Register the core TileLang Harness MCP tools onto a ToolRegistry."""
    registry.register(ToolSpec(
        name="harness_kb",
        description="Search, read, or distill micro-architecture knowledge cards through tilelang_harness.kb.",
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["search", "read", "distill"], "default": "search"},
                "target": {"type": "string", "description": "Target backend slug (omit for shared core knowledge)."},
                "query": {"type": "string", "description": "Search query when action='search'."},
                "card_id": {"type": "string", "description": "Card ID to read when action='read'."},
                "entry": {"type": "object", "description": "Card object (title, summary, kind, body, tags) when action='distill'."},
                "kb_backend": {"type": "string", "description": "Optional KB backend override ('local', 'none', or plugin spec)."},
                "limit": {"type": "integer", "minimum": 0, "description": "Max search results (default 20)."},
                "project": {"type": "string", "description": "Project slug for history and default distillation scope."},
                "run": {"type": "string", "description": "Run slug for history logging."},
                "workspace": {"type": "string", "description": "Optional operator workspace directory containing .tilelang-harness/."},
                "no_history": {"type": "boolean", "description": "Disable history logging for this call."},
            },
            "additionalProperties": False,
        },
        handler=_handle_kb,
    ))

    registry.register(ToolSpec(
        name="harness_roofline",
        description="Compute roofline utilization/ceilings, inspect verified device peak specs, or list discovered targets.",
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["compute", "hardware_spec", "targets"], "default": "compute"},
                "target": {"type": "string", "description": "Active target backend slug (required for compute/hardware_spec)."},
                "device": {"type": "string", "description": "Device SKU slug (required for compute; optional for hardware_spec)."},
                "ops": {"type": "integer", "minimum": 0, "description": "Effective algorithmic op count (action='compute')."},
                "bytes_moved": {"type": "integer", "minimum": 0, "description": "Total off-chip bytes moved (action='compute')."},
                "duration_ms": {"type": "number", "exclusiveMinimum": 0, "description": "Measured kernel duration in ms (action='compute')."},
                "dtype": {"type": "string", "description": "Data type for peak lookup (default 'fp32')."},
                "engine": {"type": "string", "description": "Compute engine identifier (default 'default')."},
                "actual_ops": {"type": "integer", "minimum": 0, "description": "Optional issued hardware op count."},
                "layer_bytes": {"type": "object", "description": "Optional per-memory-layer byte map."},
                "project": {"type": "string", "description": "Project slug for history logging."},
                "run": {"type": "string", "description": "Run slug for history logging."},
                "workspace": {"type": "string", "description": "Optional operator workspace directory containing .tilelang-harness/."},
                "no_history": {"type": "boolean", "description": "Disable history logging for this call."},
            },
            "additionalProperties": False,
        },
        handler=_handle_roofline,
    ))

    registry.register(ToolSpec(
        name="harness_trace",
        description="Inspect .tilelang-harness/<project>/ state (spec, baseline, best, group_best, recent runs) or promote a deferred evaluation.",
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["summary", "promote"], "default": "summary"},
                "project": {"type": "string", "description": "Project slug (defaults to TILELANG_HARNESS_PROJECT or '_adhoc')."},
                "workspace": {"type": "string", "description": "Optional operator workspace directory containing .tilelang-harness/."},
                "run": {"type": "string", "description": "Run slug containing the evaluation (required when action='promote')."},
                "evaluation_id": {"type": "string", "description": "Optional evaluation_id to promote (defaults to latest bench in run)."},
                "limit": {"type": "integer", "minimum": 0, "description": "Max recent runs to include when action='summary' (default 10)."},
            },
            "additionalProperties": False,
        },
        handler=_handle_trace,
    ))
    return registry


def create_server(*, extra_tools: list[ToolSpec] | None = None, version: str = PACKAGE_VERSION) -> MCPServer:
    """Create a configured MCPServer backed by Harness Core tools."""
    registry = register_default_tools(ToolRegistry())
    for spec in extra_tools or ():
        registry.register(spec)
    return MCPServer(registry, name="tilelang-harness", version=version, instructions=DEFAULT_INSTRUCTIONS)

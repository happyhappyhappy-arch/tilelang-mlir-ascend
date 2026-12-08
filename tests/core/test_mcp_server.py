import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tilelang_harness import bench
from tilelang_harness.mcp import (
    DEFAULT_PROTOCOL_VERSION,
    MCPServer,
    ToolRegistry,
    ToolSpec,
    create_server,
)

PYTHON = Path(__file__).resolve().parents[2] / "python"


class _DummyRuntime:
    def check_environment(self):
        return {"ok": True, "device": "sim-0"}

    def synchronize(self):
        return None

    def flush_cache(self):
        return True

    def read_clocks_mhz(self):
        return 1000.0

    def time_callable(self, fn):
        return float(fn())

    def capture_profile(self, fn, output_dir):
        fn()
        path = Path(output_dir) / "profile.txt"
        path.write_text("ok", encoding="utf-8")
        return path

    def check_fallback(self, fn):
        fn()
        return {"ok": True, "reason": None}


def _call_tool(server: MCPServer, name: str, arguments: dict, req_id: int = 1):
    resp = server.handle_message({
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    })
    assert resp is not None and "result" in resp, resp
    result = resp["result"]
    assert result["content"][0]["type"] == "text"
    parsed_text = json.loads(result["content"][0]["text"])
    assert parsed_text == result["structuredContent"]
    return result


def test_mcp_protocol_handshake_errors_and_stdout_isolation():
    registry = ToolRegistry()

    def noisy_tool(args):
        print("stray stdout should never corrupt jsonrpc")
        return {"operation": "noisy", "ok": True, "result": {"echo": args.get("msg")}, "error": None}

    registry.register(ToolSpec(
        name="noisy",
        description="Test stdout redirection.",
        input_schema={"type": "object", "properties": {"msg": {"type": "string"}}},
        handler=noisy_tool,
    ))
    with pytest.raises(ValueError, match="already registered"):
        registry.register(ToolSpec(name="noisy", description="dup", input_schema={}, handler=noisy_tool))

    server = MCPServer(registry, instructions="test instructions")

    # Initialize echoes supported protocol version and falls back cleanly on unknown versions.
    init_ok = server.handle_message({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
    })
    assert init_ok["result"]["protocolVersion"] == "2025-06-18"
    assert init_ok["result"]["serverInfo"]["name"] == "tilelang-harness"
    assert init_ok["result"]["instructions"] == "test instructions"

    init_fallback = server.handle_message({
        "jsonrpc": "2.0", "id": 2, "method": "initialize",
        "params": {"protocolVersion": "1999-01-01"},
    })
    assert init_fallback["result"]["protocolVersion"] == DEFAULT_PROTOCOL_VERSION

    # Notifications emit no response.
    assert server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "ping"}) == {"jsonrpc": "2.0", "id": 3, "result": {}}

    # Unknown method and unknown tool produce proper JSON-RPC errors.
    assert server.handle_message({"jsonrpc": "2.0", "id": 4, "method": "unknown/method"})["error"]["code"] == -32601
    assert server.handle_message({
        "jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "missing", "arguments": {}},
    })["error"]["code"] == -32602
    assert server.handle_message({
        "jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "noisy", "arguments": "bad"},
    })["error"]["code"] == -32602

    # Stdio framing stays clean even when tool prints to stdout and input contains malformed lines.
    stdin = io.StringIO(
        "\n"
        "{bad json\n"
        + json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                      "params": {"name": "noisy", "arguments": {"msg": "hi"}}}) + "\n"
        + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
    )
    stdout = io.StringIO()
    assert server.serve_stdio(stdin=stdin, stdout=stdout) == 0
    lines = stdout.getvalue().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["error"]["code"] == -32700
    call_resp = json.loads(lines[1])
    assert call_resp["id"] == 7
    assert call_resp["result"]["isError"] is False
    assert call_resp["result"]["structuredContent"]["result"] == {"echo": "hi"}


def test_default_tools_compact_schema_and_extensibility():
    extra = ToolSpec(
        name="harness_custom",
        description="Extension hook.",
        input_schema={"type": "object", "properties": {}},
        handler=lambda args: {"ok": True, "result": {}},
    )
    server = create_server(extra_tools=[extra])
    listed = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    names = [t["name"] for t in listed]
    assert names == ["harness_kb", "harness_roofline", "harness_trace", "harness_custom"]
    # Keep default tool schemas compact so they do not bloat agent context.
    default_only = create_server().handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    assert len(json.dumps(default_only)) < 4500


def test_mcp_kb_and_roofline_tools(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TILELANG_HARNESS_HISTORY", raising=False)
    server = create_server()

    # Targets discovery
    targets_res = _call_tool(server, "harness_roofline", {"action": "targets"})
    assert targets_res["isError"] is False
    target_names = [t["name"] for t in targets_res["structuredContent"]["result"]["targets"]]
    assert "ascend" in target_names

    # Hardware spec listing & lookup via existing HardwareCatalog SPI
    devices_res = _call_tool(server, "harness_roofline", {"action": "hardware_spec", "target": "ascend"})
    assert devices_res["isError"] is False
    devices = devices_res["structuredContent"]["result"]["devices"]
    assert devices and "ascend950dt-32" in devices

    spec_res = _call_tool(server, "harness_roofline", {
        "action": "hardware_spec", "target": "ascend", "device": "ascend950dt-32",
    })
    assert spec_res["isError"] is False
    assert spec_res["structuredContent"]["result"]["device"] == "ascend950dt-32"
    assert isinstance(spec_res["structuredContent"]["result"]["spec"], dict)

    # Roofline computation delegates to run_roofline
    rf_res = _call_tool(server, "harness_roofline", {
        "action": "compute",
        "target": "ascend",
        "device": "ascend950dt-32",
        "ops": 1000,
        "bytes_moved": 250,
        "duration_ms": 1.0,
        "dtype": "fp16",
        "project": "mcp-proj",
        "run": "r1",
    })
    assert rf_res["isError"] is False
    assert "arithmetic_intensity" in rf_res["structuredContent"]["result"]

    # Placeholder target returns structured error
    err_res = _call_tool(server, "harness_roofline", {"action": "hardware_spec", "target": "cuda"})
    assert err_res["isError"] is True
    assert "cuda" in err_res["structuredContent"]["error"]

    # KB search, read, and distill
    kb_search = _call_tool(server, "harness_kb", {"action": "search", "target": "ascend", "no_history": True})
    assert kb_search["isError"] is False
    paths = kb_search["structuredContent"]["result"]["paths"]
    assert paths

    kb_read = _call_tool(server, "harness_kb", {
        "action": "read", "target": "ascend", "card_id": paths[0], "no_history": True,
    })
    assert kb_read["isError"] is False
    assert isinstance(kb_read["structuredContent"]["result"]["content"], str)

    kb_distill = _call_tool(server, "harness_kb", {
        "action": "distill",
        "target": "ascend",
        "project": "mcp-proj",
        "no_history": True,
        "entry": {"title": "MCP Pattern", "summary": "Verified through MCP.", "kind": "pattern", "tags": ["mcp"]},
    })
    assert kb_distill["isError"] is False
    written = Path(kb_distill["structuredContent"]["result"]["distilled"]["path"])
    assert written.is_file()


def test_mcp_trace_summary_and_deferred_promote(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TILELANG_HARNESS_HISTORY", raising=False)
    server = create_server()

    # Non-existent project returns exists=False cleanly
    missing = _call_tool(server, "harness_trace", {"action": "summary", "project": "none-yet"})
    assert missing["isError"] is False
    assert missing["structuredContent"]["result"]["exists"] is False

    # Set up a minimal frozen exam and deferred evaluation via bench
    exam_file = tmp_path / "exam.py"
    cand_file = tmp_path / "cand.py"
    exam_file.write_text("# exam\n", encoding="utf-8")
    cand_file.write_text("# cand\n", encoding="utf-8")

    spec_dir = tmp_path / ".tilelang-harness" / "demo"
    spec_dir.mkdir(parents=True)
    (spec_dir / "spec.json").write_text(json.dumps({
        "cases": {"c1": {"weight": 1, "group": "decode"}},
        "warmup": 1,
        "pairs": 2,
    }), encoding="utf-8")

    cases = {"c1": bench.Case(check=lambda impl: True, prepare=lambda impl: impl)}
    rt = _DummyRuntime()
    bench.freeze_baseline(
        project="demo", target="sim", cases=cases, baseline=lambda: 2.0,
        frozen_files=["exam.py"], runtime=rt, run="base",
    )
    eval_res = bench.run_suite(
        project="demo", target="sim", cases=cases, baseline=lambda: 2.0,
        candidate=lambda: 1.0, candidate_files=["cand.py"],
        runtime=rt, run="cand-run", defer_promotion=True,
    )
    assert eval_res["promotion_deferred"] is True
    assert not (spec_dir / "best.json").exists()

    # Summary reports baseline and deferred run cleanly
    summary = _call_tool(server, "harness_trace", {"action": "summary", "project": "demo"})
    assert summary["isError"] is False
    body = summary["structuredContent"]["result"]
    assert body["exists"] is True
    assert body["baseline"]["timings_ms"] == {"c1": 2.0}
    assert body["best"] is None
    assert any(r["run"] == "cand-run" and r["last_bench"]["promotion_deferred"] is True for r in body["runs"])

    # Promote via MCP commits best.json & group_best.json
    promoted = _call_tool(server, "harness_trace", {
        "action": "promote", "project": "demo", "run": "cand-run",
        "evaluation_id": eval_res["evaluation_id"],
    })
    assert promoted["isError"] is False
    assert promoted["structuredContent"]["result"]["promoted"] is True
    assert promoted["structuredContent"]["result"]["promoted_groups"] == ["decode"]
    assert (spec_dir / "best.json").is_file()
    assert (spec_dir / "group_best.json").is_file()


def test_mcp_workspace_override_for_multi_workspace_hosts(tmp_path, monkeypatch):
    host_cwd = tmp_path / "host_home"
    op_repo = tmp_path / "operator_repo"
    host_cwd.mkdir()
    (op_repo / ".tilelang-harness" / "kda").mkdir(parents=True)
    (op_repo / ".tilelang-harness" / "kda" / "spec.json").write_text(
        json.dumps({"cases": {"c1": {"weight": 1, "group": "decode"}}}), encoding="utf-8",
    )
    monkeypatch.chdir(host_cwd)
    monkeypatch.delenv("TILELANG_HARNESS_HISTORY", raising=False)
    server = create_server()

    # Without workspace, project is absent in host_cwd
    missing = _call_tool(server, "harness_trace", {"action": "summary", "project": "kda"})
    assert missing["structuredContent"]["result"]["exists"] is False

    # With explicit workspace, reads/writes target operator_repo and restores host_cwd
    found = _call_tool(server, "harness_trace", {
        "action": "summary", "project": "kda", "workspace": str(op_repo),
    })
    assert found["isError"] is False
    assert found["structuredContent"]["result"]["exists"] is True
    assert Path.cwd() == host_cwd

    distilled = _call_tool(server, "harness_kb", {
        "action": "distill",
        "target": "ascend",
        "project": "kda",
        "workspace": str(op_repo),
        "no_history": True,
        "entry": {"title": "Cross Workspace", "summary": "Saved into operator repo."},
    })
    assert distilled["isError"] is False
    written = Path(distilled["structuredContent"]["result"]["distilled"]["path"])
    assert written.is_relative_to(op_repo / ".tilelang-harness" / "kda")
    assert Path.cwd() == host_cwd

    bad_ws = _call_tool(server, "harness_trace", {
        "action": "summary", "project": "kda", "workspace": str(tmp_path / "does_not_exist"),
    })
    assert bad_ws["isError"] is True
    assert "workspace directory does not exist" in bad_ws["structuredContent"]["error"]


@pytest.mark.parametrize("module_args", [["-m", "tilelang_harness.mcp"], ["-m", "tilelang_harness", "mcp"]])
def test_mcp_stdio_subprocess_roundtrip(tmp_path, module_args):
    requests = "\n".join([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                    "params": {"name": "harness_roofline", "arguments": {"action": "targets"}}}),
    ]) + "\n"
    proc = subprocess.run(
        [sys.executable, *module_args],
        cwd=tmp_path,
        input=requests,
        env={**os.environ, "PYTHONPATH": str(PYTHON), "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert len(lines) == 3
    init_resp, list_resp, call_resp = [json.loads(line) for line in lines]
    assert init_resp["result"]["serverInfo"]["name"] == "tilelang-harness"
    assert [t["name"] for t in list_resp["result"]["tools"]] == ["harness_kb", "harness_roofline", "harness_trace"]
    assert call_resp["result"]["isError"] is False
    assert any(t["name"] == "ascend" for t in call_resp["result"]["structuredContent"]["result"]["targets"])

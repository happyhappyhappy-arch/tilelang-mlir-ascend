import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tilelang_harness.core.history import dumps_json
from tilelang_harness.mcp import handle_request, serve_stdio


def request(method, **params):
    return {"jsonrpc": "2.0", "id": 7, "method": method, "params": params}


def call(verb, **arguments):
    return handle_request(request("tools/call", name=f"tilelang_harness_{verb}", arguments=arguments))


def test_lifecycle_and_tools():
    init = handle_request(request("initialize", protocolVersion="2025-06-18"))["result"]
    assert init["protocolVersion"] == "2025-06-18" and "tools" in init["capabilities"]
    assert handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert handle_request(request("ping")) == {"jsonrpc": "2.0", "id": 7, "result": {}}
    required = {"eval": ["fn"], "profile": ["fn"],
                "roofline": ["device", "ops", "bytes_moved", "duration_ms"], "verify": [], "kb": []}
    tools = handle_request(request("tools/list"))["result"]["tools"]
    assert sorted(t["name"] for t in tools) == sorted(f"tilelang_harness_{name}" for name in required)
    for tool in tools:
        assert isinstance(tool["description"], str) and tool["description"]
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        assert "oneOf" not in schema
        assert schema["required"] == ["target", *required[tool["name"].removeprefix("tilelang_harness_")]]
        assert set(schema["properties"]["history"]["type"]) == {"string", "null"}
        for key in ("project", "run"):
            assert schema["properties"][key] == {"type": ["string", "null"]}
        if tool["name"] == "tilelang_harness_kb":
            assert schema["properties"]["distill"]["type"] == ["object", "null"]
            assert schema["properties"]["limit"] == {"type": "integer", "default": 20, "minimum": 0}
            assert schema["properties"]["kb_backend"]["type"] == ["string", "null"]
        assert schema["additionalProperties"] is False


@pytest.mark.parametrize("verb,args", [
    ("eval", dict(fn="time:monotonic", repeats=1, warmup=0)),
    ("profile", dict(fn="builtins:print")),
    ("roofline", dict(device="generic-cpu", ops=1, bytes_moved=0, duration_ms=2)),
    ("verify", dict(env_only=True)),
    ("kb", dict(query="example")),
])
def test_call_tools(verb, args, tmp_path, monkeypatch):
    history = tmp_path / "env" / "log"
    monkeypatch.setenv("TILELANG_HARNESS_HISTORY", str(history))
    payload = call(verb, target="cpu", history=None, **args)["result"]
    assert not history.exists()
    envelope = payload["structuredContent"]
    assert envelope["operation"] == verb and envelope["ok"] is True and payload["isError"] is False
    assert payload["content"] == [{"type": "text", "text": dumps_json(envelope)}]
    logged = call(verb, target="cpu", **args)["result"]["structuredContent"]
    record = json.loads(history.read_text())
    assert record["response"] == logged
    assert record["arguments"].items() >= {"target": "cpu", **args}.items()
    assert "history" not in record["arguments"]


def test_mcp_scoped_history(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TILELANG_HARNESS_HISTORY", raising=False)
    for project, run in [("first", "one"), ("first", "two"), ("second", "one")]:
        args = dict(target="cpu", project=project, run=run, kb_backend="none")
        envelope = call("kb", **args)["result"]["structuredContent"]
        record = json.loads(Path(".tilelang-harness", project, "runs", run, "history.jsonl").read_text())
        assert record["arguments"] == args and record["response"] == envelope
    assert not Path("history.jsonl").exists()
    assert call("kb", target="cpu", run="../bad")["result"]["isError"]


def test_tool_failure_and_history_failure(tmp_path):
    path = tmp_path / "history"
    payload = call("eval", target="cuda", fn="builtins:list", history=str(path))["result"]
    assert payload["isError"] and payload["structuredContent"]["ok"] is False
    assert json.loads(path.read_text())["response"] == payload["structuredContent"]
    actual, expected = tmp_path / "actual.json", tmp_path / "expected.json"
    actual.write_text("1")
    expected.write_text("0")
    failed_verify = call("verify", target="cpu", actual=str(actual), expected=str(expected),
                         history=None)["result"]
    assert failed_verify["isError"] is True
    assert failed_verify["structuredContent"]["ok"] is False
    assert failed_verify["structuredContent"]["error"] is None
    assert failed_verify["structuredContent"]["result"]["max_rel_err"] is None
    failure = call("kb", target="cpu", history=str(tmp_path))["error"]
    assert failure["code"] == -32603 and "history" in failure["message"]


@pytest.mark.parametrize("message,code", [
    ([], -32600), (request("unknown"), -32601),
    (request("tools/call", name="unknown"), -32602),
    (request("tools/call", name="tilelang_harness_eval", arguments={"target": "cpu"}), -32602),
    (request("tools/call", name="tilelang_harness_kb", arguments={"target": "cpu", "targets_dir": "x"}), -32602),
    (request("tools/call", name="tilelang_harness_kb", arguments={"target": "cpu", "query": []}), -32602),
])
def test_rpc_errors(message, code):
    assert handle_request(message)["error"]["code"] == code


@pytest.mark.parametrize("subprocess_mode", [False, True])
def test_stdio_framing_and_parse_error(subprocess_mode, tmp_path):
    messages = [{"jsonrpc": "2.0", "method": "notifications/initialized"},
                request("tools/call", name="tilelang_harness_profile",
                        arguments=dict(target="cpu", fn="builtins:print", history=None)),
                request("ping")]
    wire = "\n{\n  \n" + "".join(json.dumps(message) + "\n" for message in messages)
    if subprocess_mode:
        python = Path(__file__).resolve().parents[2] / "python"
        run = subprocess.run([sys.executable, "-m", "tilelang_harness", "mcp"], input=wire,
                             text=True, capture_output=True, cwd=tmp_path,
                             env={**os.environ, "PYTHONPATH": str(python)})
        assert run.returncode == 0, run.stderr
        output = run.stdout
    else:
        stream = io.StringIO()
        serve_stdio(io.StringIO(wire), stream)
        output = stream.getvalue()
    error, profile, ping = map(json.loads, output.splitlines())
    assert error["id"] is None and error["error"]["code"] == -32700
    assert profile["result"]["structuredContent"]["result"]["backend"] == "cpu"
    assert ping == {"jsonrpc": "2.0", "id": 7, "result": {}}

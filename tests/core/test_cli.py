import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tilelang_harness import cli


PYTHON = Path(__file__).resolve().parents[2] / "python"


@pytest.mark.parametrize("subprocess_mode", [False, True], ids=["cli.main", "python-m"])
@pytest.mark.parametrize("verb, flags, key", [
    ("eval", ["--fn", "builtins:list", "--warmup", "0", "--repeats", "2"], "samples_ms"),
    ("profile", ["--fn", "builtins:print", "--output-dir", "report"], "top_functions"),
    ("roofline", ["--device", "generic-cpu", "--ops", "1", "--bytes-moved", "0",
                  "--duration-ms", "1", "--dtype", "fp16", "--engine", "test"], "arithmetic_intensity"),
    ("verify", ["--env-only"], "python"),
    ("kb", [], "paths"),
])
def test_cli_operations(tmp_path, monkeypatch, capsys, subprocess_mode, verb, flags, key):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TILELANG_HARNESS_HISTORY", raising=False)
    argv = [verb, "--target", "cpu", "--project", "suite", "--run", verb, *flags]
    if subprocess_mode:
        run = subprocess.run([sys.executable, "-m", "tilelang_harness", *argv],
                             env={**os.environ, "PYTHONPATH": str(PYTHON)},
                             capture_output=True, text=True)
        assert run.returncode == 0, run.stderr
        output = run.stdout
    else:
        assert cli.main(argv) == 0
        output = capsys.readouterr().out
    assert len(output.splitlines()) == 1
    envelope = json.loads(output)
    report = envelope["result"]
    assert envelope == dict(operation=verb, target="cpu", ok=True, result=report, error=None)
    assert key in report
    if verb == "eval":
        assert len(report[key]) == 2
    if verb == "profile":
        assert json.loads(Path("report/cpu_profile.json").read_text()) == report
    if verb == "roofline":
        assert report[key] is None
        assert (report["dtype"], report["engine"]) == ("fp16", "test")
    record = json.loads(Path(".tilelang-harness", "suite", "runs", verb, "history.jsonl").read_text())
    assert record["arguments"]["project"] == "suite" and record["arguments"]["run"] == verb
    assert not Path("history.jsonl").exists()
    assert record["response"] == envelope
    assert not Path(".workspace").exists()


@pytest.mark.parametrize("flag", ["--project", "--run"])
def test_invalid_scope_prevents_execution(flag, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    args = ["profile", "--target", "cpu", "--fn", "builtins:list", "--output-dir", "profile"]
    assert cli.main(args + [flag, "../escape", "--history", "explicit"]) == 1
    envelope = json.loads(capsys.readouterr().out)
    assert not envelope["ok"] and f"invalid {flag[2:]}" in envelope["error"]
    assert list(tmp_path.iterdir()) == []


def test_history_switches_and_write_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TILELANG_HARNESS_HISTORY", "env/history")
    args = ["kb", "--target", "cpu"]
    assert cli.main(args) == 0
    original = Path("env/history").read_bytes()
    assert cli.main(args + ["--history", "flag/history"]) == 0
    assert cli.main(args + ["--no-history"]) == 0
    assert Path("env/history").read_bytes() == original
    assert Path("flag/history").read_bytes().count(b"\n") == 1
    assert not Path("history.jsonl").exists()
    with pytest.raises(SystemExit):
        cli.main(args + ["--no-history", "--history", "bad"])
    capsys.readouterr()
    assert cli.main(args + ["--history", "."]) == 1
    captured = capsys.readouterr()
    assert "history" in captured.err and not captured.out


@pytest.mark.parametrize("target", ["cuda", "rocm", "unknown-slot"])
@pytest.mark.parametrize("args", [["eval", "--fn", "builtins:list"], ["kb"]])
def test_target_errors_and_exit_codes(tmp_path, target, args, capsys):
    history = tmp_path / "log"
    assert cli.main([*args, "--target", target, "--history", str(history)]) == 1
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["ok"] is False and envelope["result"] is None
    assert target in envelope["error"]
    if target == "unknown-slot":
        assert "unknown target" in envelope["error"]
    assert json.loads(history.read_text())["response"] == envelope


def test_verify_exit_and_tolerances(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    Path("actual").write_text("1")
    Path("expected").write_text("0")
    args = ["verify", "--target", "cpu", "--actual", "actual", "--expected", "expected", "--no-history"]
    assert cli.main(args) == 1
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["ok"] is envelope["result"]["ok"] is False
    assert envelope["error"] is envelope["result"]["max_rel_err"] is None
    assert cli.main(args + ["--rtol", "0", "--atol", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["result"]["ok"] is True


def test_package_boundary():
    for path in (PYTHON / "tilelang_harness").rglob("*.py"):
        text = path.read_text(encoding="utf-8").casefold()
        assert not any(term in text for term in ("ascend", "cann", "torch_npu", "aicpu", "msprof")), path
        if "autopilot" not in path.parts:
            assert "autopilot" not in text and ".workspace" not in text, path

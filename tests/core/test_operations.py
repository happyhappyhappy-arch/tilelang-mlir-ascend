import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from tilelang_harness.cli import main
from tilelang_harness.core import operations as ops
from tilelang_harness.core import (DEFAULT_PROJECT, HISTORY_SCHEMA, RUNTIME_DIR, append_history,
                                  dumps_json, resolve_history_path, resolve_project, resolve_run, validate_slug)


def test_strict_encoding():
    data = {"é": (float("nan"), [float("inf"), -float("inf"), 1.5, False, 7])}
    assert dumps_json(data) == '{"é": [null, [null, null, 1.5, false, 7]]}'


def test_append_only_history(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TILELANG_HARNESS_HISTORY", raising=False)
    monkeypatch.delenv("TILELANG_HARNESS_PROJECT", raising=False)
    monkeypatch.delenv("TILELANG_HARNESS_RUN", raising=False)
    path = resolve_history_path()
    assert resolve_project() == DEFAULT_PROJECT == "_adhoc"
    assert RUNTIME_DIR == ".tilelang-harness"
    assert re.fullmatch(rf"\d{{8}}T\d{{6}}Z-p{os.getpid()}", resolve_run())
    assert path == Path(RUNTIME_DIR, "_adhoc", "runs", resolve_run(), "history.jsonl")
    assert not path.parent.exists()
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{"prior": true}\n')
    first = ops.run_verify("cpu", env_only=True)
    prior = path.read_bytes()
    assert prior.startswith(b'{"prior": true}\n')
    failure = ops.run_verify("cpu", actual=tmp_path / "actual")
    assert failure["error"] and failure["result"] is None
    assert path.read_bytes().startswith(prior)
    _, a, b = [json.loads(line) for line in path.read_text().splitlines()]
    for record, response in [(a, first), (b, failure)]:
        assert record.keys() == {"schema", "arguments", "response", "timestamp"}
        assert record["schema"] == HISTORY_SCHEMA == "tilelang-harness/history@1"
        stamp = record["timestamp"]
        assert stamp.endswith("Z")
        assert datetime.fromisoformat(stamp[:-1] + "+00:00").utcoffset() == timedelta()
        assert record["response"] == response
    assert a["arguments"] == dict(target="cpu", env_only=True, rtol=1e-3, atol=1e-3)
    assert b["arguments"] == dict(target="cpu", env_only=False, rtol=1e-3, atol=1e-3,
                                  actual=str(tmp_path / "actual"))
    assert not Path("history.jsonl").exists()
    with pytest.raises(OSError):
        ops.run_verify("cpu", env_only=True, history=tmp_path)


def test_history_project_and_run_precedence(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TILELANG_HARNESS_HISTORY", raising=False)
    monkeypatch.setenv("TILELANG_HARNESS_PROJECT", "from-env")
    monkeypatch.setenv("TILELANG_HARNESS_RUN", "run.1")
    for project, run, subpath in [(None, None, "from-env/runs/run.1"), ("other", None, "other/runs/run.1"),
                                  ("other", "run_2", "other/runs/run_2")]:
        path = append_history({}, {}, project=project, run=run)
        assert path == Path(RUNTIME_DIR, subpath, "history.jsonl")
        assert len(path.read_text().splitlines()) == 1
    monkeypatch.setenv("TILELANG_HARNESS_HISTORY", "")
    monkeypatch.setenv("TILELANG_HARNESS_RUN", "../escape")
    report = ops.run_verify("cpu", env_only=True)
    assert not report["ok"] and "invalid run" in report["error"]
    assert resolve_history_path(None) is None
    assert resolve_history_path("explicit") == Path("explicit")


@pytest.mark.parametrize("value", ["", "../x", "ab..cd", "a/b", ".dot", "-first", "a"*65, "a\n", True, 1])
def test_invalid_slug(value):
    with pytest.raises(ValueError, match="invalid slug"):
        validate_slug(value)


@pytest.mark.parametrize("actual,reason,absolute", [("NaN", "non-finite value", None),
                                                    ("1", "tolerance exceeded", 1)])
def test_verify_metrics_and_json(tmp_path, actual, reason, absolute):
    a, b = tmp_path / "actual", tmp_path / "expected"
    a.write_text(actual)
    b.write_text("0")
    report = ops.run_verify("cpu", actual=a, expected=b, history=None)
    assert report["ok"] is False and report["error"] is None
    assert report["result"] == dict(ok=False, checked_elements=1, max_abs_err=absolute,
                                    max_rel_err=None, rtol=0.001, atol=0.001, reason=reason)
    assert json.loads(dumps_json(report)) == report


@pytest.mark.parametrize("arguments", [{}, {"expected": "only"}, {"actual": "only"},
                                       {"actual": "a", "expected": "b", "env_only": True}])
def test_invalid_verify_modes(arguments):
    report = ops.run_verify("cpu", history=None, **arguments)
    assert report["ok"] is False and report["result"] is None and report["error"]


def test_file_and_backend_errors(tmp_path, monkeypatch):
    path = tmp_path / "data"
    for invalid_input in [None, "{"]:
        if invalid_input:
            path.write_text(invalid_input)
        report = ops.run_verify("cpu", actual=path, expected=path, history=None)
        assert report["error"] and report["result"] is None
    for ref in ["bad", "builtins:None", "builtins:len", "builtins:missing"]:
        assert ops.run_eval("cpu", ref, history=None)["ok"] is False
    plugin = SimpleNamespace(profiler=None, hardware=None,
                             verifier=SimpleNamespace(check_environment=lambda: {"ok": False, "ready": 0}))
    monkeypatch.setattr(ops, "load_target", lambda *args: plugin)
    assert "profil" in ops.run_profile("cpu", "bad", history=None)["error"]
    assert "roofline" in ops.run_roofline("cpu", "x", 1, 2, 1, history=None)["error"]
    report = ops.run_verify("cpu", env_only=True, history=None)
    assert report["error"] is None and report["ok"] is False and report["result"]["ready"] == 0


@pytest.fixture
def knowledge(tmp_path, monkeypatch):
    core = tmp_path / "shared"
    core.mkdir()
    (core / "Intro.md").write_text("Café layout", encoding="utf-8")
    target = tmp_path / "targets" / "example"
    cards = target / "cards" / "nested"
    cards.mkdir(parents=True)
    (cards / "layout.md").write_text("Vector\nloads", encoding="utf-8")
    (cards / "trace.txt").write_text("ignore")
    manifest = dict(schema="tilelang-harness/target@1", name="example", display_name="Example",
                    status="active", adapter="adapter.py:create", knowledge_dir="cards")
    (target / "target.json").write_text(json.dumps(manifest))
    (target / "adapter.py").write_text("raise AssertionError('adapter executed')")
    monkeypatch.setenv("TILELANG_HARNESS_TARGETS_DIR", str(target.parent))
    monkeypatch.setenv("TILELANG_HARNESS_KNOWLEDGE_DIR", str(core))
    (tmp_path / "private.md").write_text("private")
    (cards / "escape.md").symlink_to(tmp_path / "private.md")
    return target


def test_kb_cards(knowledge, tmp_path):
    def kb(**kwargs):
        return ops.run_kb("example", history=None, **kwargs)["result"]

    cards = ["core/Intro.md", "example/nested/layout.md"]
    assert kb() == {"backend": "local", "paths": cards, "content": None, "items": [
        {"id": cards[0], "source": "core", "title": "Intro"},
        {"id": cards[1], "source": "example", "title": "layout"},
    ]}
    assert kb(query="  INTRO  café")["paths"] == cards[:1]
    assert kb(query="layOUT vEc")["paths"] == cards[1:]
    assert kb(read=cards[1])["content"] == "Vector\nloads"
    assert kb(query="private")["paths"] == []
    log = tmp_path / "history"
    ops.run_kb("example", history=log, core_knowledge_dir=tmp_path / "absent",
               targets_dir=knowledge.parent)
    record = json.loads(log.read_text())
    assert record["arguments"] == {"target": "example"}
    assert record["response"]["result"]["paths"] == cards[1:]


@pytest.mark.parametrize("read", ["../private.md", "example/../core/Intro.md", "/etc/card.md",
                                  "C:/card.md", "core\\Intro.md", "core/a\0b.md",
                                  "example/nested/escape.md", "core/missing.md"])
def test_invalid_card(knowledge, read):
    report = ops.run_kb("example", read=read, history=None)
    assert report["ok"] is False and report["result"] is None and report["error"]


def test_kb_cli_flags(knowledge, capsys):
    args = ["kb", "--target", "example", "--no-history"]
    assert main(args + ["--query", "iNTrO layout", "--read", "core/Intro.md"]) == 0
    assert json.loads(capsys.readouterr().out)["result"] == {
        "backend": "local", "paths": ["core/Intro.md"], "content": "Café layout",
        "items": [{"id": "core/Intro.md", "source": "core", "title": "Intro"}],
    }
    assert main(args + ["--read", "../private.md"]) == 1
    assert json.loads(capsys.readouterr().out)["error"]


@pytest.mark.parametrize("directory", ["cards/../cards", "escape", "/outside"])
def test_invalid_manifest_directory(knowledge, directory):
    (knowledge / "escape").symlink_to(knowledge.parent, target_is_directory=True)
    path = knowledge / "target.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "knowledge_dir": directory}))
    assert ops.run_kb("example", history=None)["error"]

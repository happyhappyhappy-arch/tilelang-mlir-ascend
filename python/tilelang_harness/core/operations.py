"""Target-independent operations shared by the CLI and MCP transports."""

import importlib
import json
import os
from pathlib import Path, PureWindowsPath

from tilelang_harness.spi import discover_targets, load_target

from .history import DEFAULT_HISTORY, append_history, sanitize_json


def _complete(operation, target, arguments, history, execute):
    try:
        result = sanitize_json(execute())
        ok = bool(result["ok"]) if operation == "verify" else True
        error = None
    except Exception as exc:
        result, ok, error = None, False, str(exc) or type(exc).__name__
    response = {"operation": operation, "target": target, "ok": ok, "result": result, "error": error}
    arguments = {key: str(value) if isinstance(value, Path) else value
                 for key, value in arguments.items() if value is not None}
    append_history({"target": target, **arguments}, response, history=history)
    return response


def _load_target(target, targets_dir):
    try:
        return load_target(target, targets_dir)
    except KeyError as exc:
        if exc.args == (target,):
            raise ValueError(f"unknown target: {target!r}") from None
        raise


def _callable(ref):
    module, sep, name = ref.partition(":")
    if not sep or not module or not name:
        raise ValueError("fn must be a module:callable reference")
    fn = importlib.import_module(module)
    for part in name.split("."):
        fn = getattr(fn, part)
    if not callable(fn):
        raise ValueError(f"{ref!r} is not callable")
    return fn


def run_eval(target, fn, *, warmup=3, repeats=10, history=DEFAULT_HISTORY, targets_dir=None):
    def execute():
        plugin = _load_target(target, targets_dir)
        return plugin.measurement.measure(_callable(fn), warmup=warmup, repeats=repeats)

    return _complete("eval", target, dict(fn=fn, warmup=warmup, repeats=repeats), history, execute)


def run_profile(target, fn, *, output_dir=None, history=DEFAULT_HISTORY, targets_dir=None):
    def execute():
        plugin = _load_target(target, targets_dir)
        if plugin.profiler is None:
            raise ValueError(f"target {target!r} does not support profiling")
        directory = Path(output_dir) if output_dir else None
        return plugin.profiler.profile(_callable(fn), output_dir=directory)

    return _complete("profile", target, dict(fn=fn, output_dir=output_dir), history, execute)


def run_roofline(target, device, ops, bytes_moved, duration_ms, *, dtype="fp32", engine="default",
                 history=DEFAULT_HISTORY, targets_dir=None):
    arguments = dict(device=device, ops=ops, bytes_moved=bytes_moved, duration_ms=duration_ms,
                     dtype=dtype, engine=engine)

    def execute():
        plugin = _load_target(target, targets_dir)
        if plugin.hardware is None:
            raise ValueError(f"target {target!r} does not support roofline")
        return plugin.hardware.compute_roofline(**arguments)

    return _complete("roofline", target, arguments, history, execute)


def run_verify(target, *, actual=None, expected=None, rtol=1e-3, atol=1e-3, env_only=False,
               history=DEFAULT_HISTORY, targets_dir=None):
    def execute():
        if env_only and (actual is not None or expected is not None):
            raise ValueError("env_only requires both actual and expected to be omitted")
        if not env_only and (actual is None or expected is None):
            raise ValueError("both actual and expected are required for output verification")
        verifier = _load_target(target, targets_dir).verifier
        if env_only:
            return verifier.check_environment()
        actual_data = json.loads(Path(actual).read_text(encoding="utf-8"))
        expected_data = json.loads(Path(expected).read_text(encoding="utf-8"))
        return verifier.verify_output(actual_data, expected_data, rtol=rtol, atol=atol)

    arguments = dict(actual=actual, expected=expected, rtol=rtol, atol=atol, env_only=env_only)
    return _complete("verify", target, arguments, history, execute)


def default_knowledge_dir() -> Path:
    override = os.environ.get("TILELANG_HARNESS_KNOWLEDGE_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return Path(__file__).resolve().parents[3] / "knowledge"


def _relative_path(value):
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ValueError(f"invalid relative knowledge path: {value!r}")
    path = Path(value)
    if path.is_absolute() or PureWindowsPath(value).anchor or ".." in path.parts:
        raise ValueError(f"invalid relative knowledge path: {value!r}")
    return path


def run_kb(target, *, query=None, read=None, history=DEFAULT_HISTORY, targets_dir=None,
           core_knowledge_dir=None):
    def execute():
        manifest = discover_targets(targets_dir).get(target)
        if manifest is None:
            raise ValueError(f"unknown target: {target!r}")
        if manifest.status == "placeholder":
            raise ValueError(f"target {target!r} is a placeholder")

        roots = [("core", Path(core_knowledge_dir or default_knowledge_dir()).resolve())]
        if manifest.knowledge_dir:
            if manifest.root is None:
                raise ValueError("target knowledge_dir requires a manifest root")
            root = manifest.root.resolve()
            directory = (root / _relative_path(manifest.knowledge_dir)).resolve()
            if not directory.is_relative_to(root):
                raise ValueError("knowledge_dir escapes the target root")
            roots.append((target, directory))

        requested = _relative_path(read).as_posix() if read is not None else None
        tokens = query.casefold().split() if query else []
        paths = []
        content = None
        for prefix, root in roots:
            for card in root.rglob("*.md"):
                resolved = card.resolve()
                if not resolved.is_relative_to(root) or not resolved.is_file():
                    continue
                name = f"{prefix}/{card.relative_to(root).as_posix()}"
                if tokens or name == requested:
                    body = resolved.read_text(encoding="utf-8")
                    if name == requested:
                        content = body
                    if tokens:
                        searchable = f"{name}\n{body}".casefold()
                        if not all(token in searchable for token in tokens):
                            continue
                paths.append(name)
        if requested is not None and content is None:
            raise ValueError(f"knowledge card not found: {read!r}")
        return {"paths": sorted(paths), "content": content}

    return _complete("kb", target, dict(query=query, read=read), history, execute)

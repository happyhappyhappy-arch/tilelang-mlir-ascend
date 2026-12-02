"""In-process evaluation. All case callbacks execute in the operator's interpreter."""

import hashlib
import json
import math
import os
import tempfile
from warnings import warn
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from uuid import uuid4

from ..core.history import RUNTIME_DIR, append_history, resolve_project, resolve_run
from ..spi import load_target


@dataclass(frozen=True)
class Case:
    """check(implementation) asserts against the independent reference.
    prepare(implementation) creates fresh inputs and returns a zero-argument launch.
    """
    check: Callable
    prepare: Callable


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _replace(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(json.dumps(data, indent=2, allow_nan=False).encode())
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def _locked(root):
    with (root / ".bench.lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            if not stream.tell():
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _files(paths):
    result = {}
    for path in paths:
        path = Path(path)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("use workspace-relative source paths")
        result[path.as_posix()] = _digest(path)
    return result


def verify_frozen_files(baseline):
    """Return missing or modified exam files, relative to the operator workspace."""
    return [name for name, digest in baseline["frozen_files"].items()
            if not Path(name).is_file() or _digest(name) != digest]


def _number(value, label, *, positive=True):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0 or (positive and value == 0):
        raise ValueError(f"invalid {label}: {value!r}")
    return value


def _settings(root):
    spec = _read(root / "spec.json")
    cases = spec["cases"]
    if not isinstance(cases, dict) or not cases:
        raise ValueError("spec.cases must map required case names to their settings")
    for name, rule in cases.items():
        _number(rule.get("weight", 1), f"{name} weight", positive=False)
        for key in ("max_ms", "max_ratio"):
            if key in rule:
                _number(rule[key], key)
    if not any(rule.get("weight", 1) for rule in cases.values()):
        raise ValueError("at least one required case must have positive weight")
    for key, default, minimum in (("pairs", 3, 1), ("warmup", 1, 0)):
        value = spec.get(key, default)
        if type(value) is not int or value < minimum:
            raise ValueError(f"invalid {key}")
    if spec.get("check_fallback", "all") not in ("all", "once", "off"):
        raise ValueError("check_fallback must be all, once or off")
    if type(spec.get("check_baseline_fallback", False)) is not bool:
        raise ValueError("check_baseline_fallback must be boolean")
    return spec


def _accuracy(cases, impl, rows):
    for name, case in cases.items():
        rows[name] = {"accuracy": False}
        # Comparator checks may raise an assertion, return a bool, or report errors.
        outcome = case.check(impl)
        if isinstance(outcome, dict):
            rows[name]["comparison"] = outcome
            outcome = outcome["ok"]
        if outcome is not None and outcome is not True:
            raise ValueError(f"accuracy failed for {name}")
        rows[name]["accuracy"] = True


def _warmup(runtime, case, impls, count):
    for _ in range(count):
        for impl in impls:
            case.prepare(impl)()
    runtime.synchronize()


def _sample(runtime, case, impl, row):
    launch = case.prepare(impl)
    runtime.synchronize()
    flushed = runtime.flush_cache()
    row["cache_flushed"] = row.get("cache_flushed", True) and flushed is True
    row.setdefault("clocks_mhz", []).append(runtime.read_clocks_mhz())
    runtime.synchronize()
    return _number(runtime.time_callable(launch), "sample duration")


def _paired(runtime, case, baseline, candidate, row, spec):
    _warmup(runtime, case, [baseline, candidate], spec.get("warmup", 1))
    reference_times, candidate_times, ratios = [], [], []
    for _ in range(spec.get("pairs", 3)):
        a1 = _sample(runtime, case, baseline, row)
        b1 = _sample(runtime, case, candidate, row)
        b2 = _sample(runtime, case, candidate, row)
        a2 = _sample(runtime, case, baseline, row)
        reference_times.extend((a1, a2))
        candidate_times.extend((b1, b2))
        ratios.extend((b1 / a1, b2 / a2))
    row.update(baseline_ms=reference_times, candidate_ms=candidate_times, ratio=median(ratios))


def resolve_runtime(target):
    runtime = load_target(target).runtime
    if runtime is None:
        raise ValueError(f"target {target!r} has no runtime hooks")
    return runtime


def _environment(runtime):
    env = runtime.check_environment()
    if env.get("ok") is not True:
        raise RuntimeError(env.get("reason") or "device environment unavailable")
    return env


def _record(root, run, operation, result):
    history = root / "runs" / run / "history.jsonl"
    append_history({"operation": operation}, result, history=history)


def freeze_baseline(*, project, target, cases, baseline, frozen_files, runtime=None, run=None):
    """Validate and measure the benchmark, then install a new exam generation."""
    root = Path(RUNTIME_DIR) / resolve_project(project)
    run = resolve_run(run)
    result = {"operation": "freeze", "ok": False, "cases": {}}
    try:
        runtime = resolve_runtime(target) if runtime is None else runtime
        files = _files([root / "spec.json", *frozen_files])
        if len(files) < 2:
            raise ValueError("freeze the exam source as well as spec.json")
        spec = _settings(root)
        if set(cases) != set(spec["cases"]):
            raise ValueError("baseline requires every spec case")
        env = _environment(runtime)
        _accuracy(cases, baseline, result["cases"])
        timings = {}
        for name, case in cases.items():
            row = result["cases"][name]
            row["fallback"] = {"checked": False}
            if spec.get("check_baseline_fallback"):
                row["fallback"] = runtime.check_fallback(case.prepare(baseline))
                if row["fallback"].get("ok") is not True:
                    raise ValueError(f"baseline fallback check failed for {name}")
            _warmup(runtime, case, [baseline], spec.get("warmup", 1))
            row["samples_ms"] = [_sample(runtime, case, baseline, row)
                                 for _ in range(2 * spec.get("pairs", 3))]
            timings[name] = median(row["samples_ms"])
        cache_flushed = all(row["cache_flushed"] for row in result["cases"].values())
        if not cache_flushed:
            warn("Baseline cache eviction unverified; timings are diagnostic", stacklevel=2)
        frozen = dict(cache_flushed=cache_flushed, generation=uuid4().hex, frozen_files=files, target=target,
                      environment=env, timings_ms=timings, run=run)
        with _locked(root):
            if verify_frozen_files(frozen):
                raise ValueError("exam changed while measuring baseline")
            _replace(root / "baseline.json", frozen)
            (root / "best.json").unlink(missing_ok=True)
        result.update(ok=True, generation=frozen["generation"])
        return frozen
    except Exception as exc:
        result["error"] = str(exc) or type(exc).__name__
        raise
    finally:
        _record(root, run, "freeze", result)


def run_suite(*, project, target, cases, baseline, candidate, candidate_files,
              runtime=None, run=None, profile=False):
    """Record a validated paired comparison. A subset of cases is diagnostic only."""
    root = Path(RUNTIME_DIR) / resolve_project(project)
    run = resolve_run(run)
    root.mkdir(parents=True, exist_ok=True)
    baseline_path, best_path = root / "baseline.json", root / "best.json"
    evaluation_id = uuid4().hex
    reasons = []
    result = dict(ineligible_reasons=reasons, evaluation_id=evaluation_id, ok=False, official_comparison=False, comparable_to_baseline=False,
                  exam_modified=False, promoted=False, target=target, run=run, cases={})
    try:
        with _locked(root):
            frozen = _read(baseline_path) if baseline_path.exists() else None
            changed = verify_frozen_files(frozen) if frozen else []
            spec = _settings(root)
        result["exam_modified"] = bool(changed)
        if not frozen:
            reasons.append("no_frozen_baseline")
        if changed:
            reasons.append("exam_modified")
        if changed or not frozen:
            warn(f"Unofficial comparison: {changed or 'no frozen baseline'}", stacklevel=2)
        if not cases or set(cases) - spec["cases"].keys():
            raise ValueError("select one or more declared cases")
        identity = _files(candidate_files)
        if not identity or frozen and identity.keys() & frozen["frozen_files"].keys():
            raise ValueError("identify candidate sources separately from exam files")
        runtime = resolve_runtime(target) if runtime is None else runtime
        env = _environment(runtime)
        result.update(environment=env, candidate_files=identity,
                      generation=frozen["generation"] if frozen else None)
        _accuracy(cases, candidate, result["cases"])
        result["missing_cases"] = sorted(spec["cases"].keys() - cases.keys())
        if result["missing_cases"]:
            reasons.append("missing_cases")
        if frozen:
            if frozen["target"] != target:
                reasons.append("target_mismatch")
            if frozen["environment"] != env:
                reasons.append("environment_mismatch")
            # Older baselines required a successful flush to freeze.
            if not frozen.get("cache_flushed", True):
                reasons.append("baseline_cache_not_flushed")
        policy = spec.get("check_fallback", "all")
        score = 0.0
        constraints_met = True
        for index, (name, case) in enumerate(cases.items()):
            row = result["cases"][name]
            if policy == "all" or (policy == "once" and index == 0):
                row["fallback"] = runtime.check_fallback(case.prepare(candidate))
                if row["fallback"].get("ok") is not True:
                    reasons.append("fallback_check_failed")
                    raise ValueError(f"candidate fallback check failed for {name}: {row['fallback'].get('reason')}")
            else:
                row["fallback"] = {"checked": False}
                if "fallback_not_checked" not in reasons:
                    reasons.append("fallback_not_checked")
            _paired(runtime, case, baseline, candidate, row, spec)
            if not row["cache_flushed"] and "cache_not_flushed" not in reasons:
                reasons.append("cache_not_flushed")
            rule = spec["cases"][name]
            row["constraints_met"] = (median(row["candidate_ms"]) <= rule.get("max_ms", math.inf)
                                      and row["ratio"] <= rule.get("max_ratio", math.inf))
            constraints_met = constraints_met and row["constraints_met"]
            if frozen and name in frozen["timings_ms"]:
                score += rule.get("weight", 1) * row["ratio"] * frozen["timings_ms"][name]
        if profile:
            for index, (name, case) in enumerate(cases.items()):
                directory = root / "runs" / run / "profile" / evaluation_id / str(index)
                directory.mkdir(parents=True, exist_ok=True)
                capture = str(runtime.capture_profile(case.prepare(candidate), directory))
                result["cases"][name]["profile"] = capture
                result.setdefault("profiles", []).append(capture)
        with _locked(root):
            if frozen:
                drift = verify_frozen_files(frozen)
                result["exam_modified"] = bool(changed or drift)
                if drift and not changed:
                    warn("Exam changed during measurement", stacklevel=2)
                    reasons.append("exam_modified")
                if not baseline_path.exists() or _read(baseline_path)["generation"] != frozen["generation"]:
                    reasons.append("generation_changed")
            if any(not Path(name).is_file() or _digest(name) != digest for name, digest in identity.items()):
                reasons.append("candidate_modified_during_run")
            eligible = not reasons
            result.update(ok=True, official_comparison=eligible, comparable_to_baseline=eligible)
            if eligible:
                result["weighted_ms"] = score
                incumbent = sum(spec["cases"][k].get("weight", 1) * v for k, v in frozen["timings_ms"].items())
                if best_path.exists():
                    best = _read(best_path)
                    if best["generation"] == frozen["generation"]:
                        incumbent = best["weighted_ms"]
                if constraints_met and score < incumbent:
                    # Persist evidence before publishing its pointer.
                    result["promoted"] = True
                    _record(root, run, "bench", result)
                    _replace(best_path, dict(run=run, evaluation_id=evaluation_id, generation=frozen["generation"],
                                             candidate_files=identity, weighted_ms=score))
                    return result
        _record(root, run, "bench", result)
        return result
    except Exception as exc:
        if not reasons:
            reasons.append("evaluation_failed")
        result.update(ok=False, promoted=False, error=str(exc) or type(exc).__name__)
        _record(root, run, "bench", result)
        raise

"""In-process evaluation. All case callbacks execute in the operator's interpreter."""

import hashlib
import inspect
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
        for key in ("max_ms", "max_ratio", "max_event_ms", "max_event_ratio"):
            if key in rule:
                _number(rule[key], key)
        if "group" in rule:
            group = rule["group"]
            if not isinstance(group, str) or not group.strip():
                raise ValueError(f"invalid group for {name}: must be a non-empty string")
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
    if spec.get("promotion_metric", "event") not in ("event", "device_kernel"):
        raise ValueError("promotion_metric must be event or device_kernel")
    return spec


def _resolve_timer(runtime, metric):
    if metric == "event":
        return runtime.time_callable
    timer = getattr(runtime, "time_device_kernel", None)
    if not callable(timer):
        raise ValueError("target runtime does not support device_kernel timing")
    return timer


def _check_fallback(runtime, launch, failure_dir):
    try:
        params = inspect.signature(runtime.check_fallback).parameters
    except (TypeError, ValueError):
        params = {}
    if "failure_dir" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return runtime.check_fallback(launch, failure_dir=failure_dir)
    return runtime.check_fallback(launch)


def _clocks_verified(row):
    clocks = row.get("clocks_mhz") or []
    return bool(clocks) and all(c is not None for c in clocks)


def _merge_unknown_tasks(samples):
    counts = {}
    total_us = 0.0
    for sample in samples:
        for task, count in (sample.get("unknown_hardware_tasks") or {}).items():
            counts[task] = counts.get(task, 0) + count
        total_us += float(sample.get("unknown_hardware_us") or 0.0)
    return counts, total_us


def _summarize_profile(target, capture_path):
    try:
        parser = load_target(target).parser
        if parser is None:
            return None
        page = parser.parse(Path(capture_path), view="summary")
        rows = page.get("rows") or []
        return rows[0] if rows else None
    except Exception:
        return None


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


def _sample(runtime, case, impl, row, timer):
    launch = case.prepare(impl)
    runtime.synchronize()
    flushed = runtime.flush_cache()
    row["cache_flushed"] = row.get("cache_flushed", True) and flushed is True
    row.setdefault("clocks_mhz", []).append(runtime.read_clocks_mhz())
    runtime.synchronize()
    return _number(timer(launch), "sample duration")


def _paired(runtime, case, baseline, candidate, row, spec, timer):
    _warmup(runtime, case, [baseline, candidate], spec.get("warmup", 1))
    reference_times, candidate_times, ratios = [], [], []
    for _ in range(spec.get("pairs", 3)):
        a1 = _sample(runtime, case, baseline, row, timer)
        b1 = _sample(runtime, case, candidate, row, timer)
        b2 = _sample(runtime, case, candidate, row, timer)
        a2 = _sample(runtime, case, baseline, row, timer)
        reference_times.extend((a1, a2))
        candidate_times.extend((b1, b2))
        ratios.extend((b1 / a1, b2 / a2))
    row.update(baseline_ms=reference_times, candidate_ms=candidate_times, ratio=median(ratios))


def _paired_event(runtime, case, baseline, candidate, spec):
    """Run lightweight unprofiled AB/BA event timing alongside device_kernel timing."""
    scratch = {}
    _paired(runtime, case, baseline, candidate, scratch, spec, runtime.time_callable)
    return scratch["baseline_ms"], scratch["candidate_ms"], scratch["ratio"]


def _prepare_before(runtime, row):
    def _before():
        runtime.synchronize()
        flushed = runtime.flush_cache()
        row["cache_flushed"] = row.get("cache_flushed", True) and flushed is True
        row.setdefault("clocks_mhz", []).append(runtime.read_clocks_mhz())
        runtime.synchronize()
    return _before


def _batch_device_kernel_freeze(runtime, case, baseline, row, spec, *, check_fallback, failure_dir):
    _warmup(runtime, case, [baseline], spec.get("warmup", 1))
    count = 2 * spec.get("pairs", 3)
    specs = []
    for idx in range(count):
        specs.append({
            "fn": case.prepare(baseline),
            "before": _prepare_before(runtime, row),
            "failure_dir": failure_dir if (check_fallback and idx == 0) else None,
        })
    samples = runtime.measure_device_kernel_batch(specs, allow_invalid=True)
    if check_fallback:
        row["fallback"] = samples[0]["fallback"]
        if row["fallback"].get("ok") is not True:
            raise ValueError(f"baseline fallback check failed: {row['fallback'].get('reason')}")
    durations = []
    for idx, sample in enumerate(samples):
        if row["clocks_mhz"][idx] is None and sample.get("clock_mhz") is not None:
            row["clocks_mhz"][idx] = sample["clock_mhz"]
        if sample.get("duration_ms") is None:
            raise ValueError("no positive-duration device kernel events observed")
        durations.append(_number(sample["duration_ms"], "sample duration"))
    row["samples_ms"] = durations
    row["kernel_count"] = samples[0].get("kernel_count")
    row["kernels"] = samples[0].get("kernels", [])
    unknown, unknown_us = _merge_unknown_tasks(samples)
    if unknown:
        row["unknown_hardware_tasks"] = unknown
        row["unknown_hardware_us"] = unknown_us
    return samples


def _batch_device_kernel_paired(runtime, case, baseline, candidate, row, spec, *,
                                check_fallback, failure_dir, save_dir):
    _warmup(runtime, case, [baseline, candidate], spec.get("warmup", 1))
    specs = []
    order = []
    first_cand_seen = False
    for _ in range(spec.get("pairs", 3)):
        for role, impl in (("A", baseline), ("B", candidate), ("B", candidate), ("A", baseline)):
            is_first_cand = role == "B" and not first_cand_seen
            if is_first_cand:
                first_cand_seen = True
            specs.append({
                "fn": case.prepare(impl),
                "before": _prepare_before(runtime, row),
                "failure_dir": failure_dir if (check_fallback and is_first_cand) else None,
                "save_dir": save_dir if (save_dir is not None and is_first_cand) else None,
            })
            order.append(role)
    samples = runtime.measure_device_kernel_batch(specs, allow_invalid=True)
    first_cand_idx = order.index("B")
    first_base_idx = order.index("A")
    if check_fallback:
        row["fallback"] = samples[first_cand_idx]["fallback"]
        if row["fallback"].get("ok") is not True:
            raise ValueError(f"candidate fallback check failed: {row['fallback'].get('reason')}")
    reference_times, candidate_times, ratios = [], [], []
    pair_buf = []
    for idx, (role, sample) in enumerate(zip(order, samples)):
        if row["clocks_mhz"][idx] is None and sample.get("clock_mhz") is not None:
            row["clocks_mhz"][idx] = sample["clock_mhz"]
        if sample.get("duration_ms") is None:
            raise ValueError("no positive-duration device kernel events observed")
        val = _number(sample["duration_ms"], "sample duration")
        pair_buf.append(val)
        if len(pair_buf) == 4:
            a1, b1, b2, a2 = pair_buf
            reference_times.extend((a1, a2))
            candidate_times.extend((b1, b2))
            ratios.extend((b1 / a1, b2 / a2))
            pair_buf = []
    row.update(
        baseline_ms=reference_times, candidate_ms=candidate_times, ratio=median(ratios),
        baseline_kernel_count=samples[first_base_idx].get("kernel_count"),
        kernel_count=samples[first_cand_idx].get("kernel_count"),
        kernels=samples[first_cand_idx].get("kernels", []),
    )
    unknown, unknown_us = _merge_unknown_tasks(samples)
    if unknown:
        row["unknown_hardware_tasks"] = unknown
        row["unknown_hardware_us"] = unknown_us
    return samples[first_cand_idx]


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


def _defer_promotion_flag(explicit):
    if explicit is not None:
        return bool(explicit)
    return os.getenv("TILELANG_HARNESS_DEFER_PROMOTION", "").strip().lower() in ("1", "true", "yes")


def _compute_promotions(*, root, frozen, spec, metric, run, evaluation_id, identity, result,
                        declared_groups, eligible, group_eligible, constraints_met, score):
    best_path, group_best_path = root / "best.json", root / "group_best.json"
    group_snapshot = None
    promoted_groups = []
    if group_eligible and declared_groups and result.get("groups"):
        stored = _read(group_best_path) if group_best_path.exists() else None
        if not stored or stored.get("generation") != frozen["generation"]:
            stored = {"generation": frozen["generation"], "promotion_metric": metric, "groups": {}}
        for group_name, entry in result["groups"].items():
            if not entry["constraints_met"] or "weighted_ms" not in entry:
                continue
            prev = stored["groups"].get(group_name)
            incumbent_group = prev["weighted_ms"] if prev else entry["baseline_weighted_ms"]
            if entry["weighted_ms"] < incumbent_group:
                stored["groups"][group_name] = dict(
                    run=run, evaluation_id=evaluation_id, candidate_files=identity,
                    weighted_ms=entry["weighted_ms"], cases=entry["cases"],
                )
                promoted_groups.append(group_name)
        if promoted_groups:
            group_snapshot = stored

    best_snapshot = None
    if eligible:
        incumbent = sum(spec["cases"][k].get("weight", 1) * v for k, v in frozen["timings_ms"].items())
        if best_path.exists():
            best = _read(best_path)
            if best["generation"] == frozen["generation"]:
                incumbent = best["weighted_ms"]
        if constraints_met and score < incumbent:
            best_snapshot = dict(run=run, evaluation_id=evaluation_id, generation=frozen["generation"],
                                 promotion_metric=metric, candidate_files=identity, weighted_ms=score)
    return best_snapshot, group_snapshot, promoted_groups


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
        metric = spec.get("promotion_metric", "event")
        timer = _resolve_timer(runtime, metric)
        has_batch_dk = metric == "device_kernel" and callable(getattr(runtime, "measure_device_kernel_batch", None))
        result["promotion_metric"] = metric
        if set(cases) != set(spec["cases"]):
            raise ValueError("baseline requires every spec case")
        env = _environment(runtime)
        _accuracy(cases, baseline, result["cases"])
        timings = {}
        event_timings = {}
        for index, (name, case) in enumerate(cases.items()):
            row = result["cases"][name]
            if "group" in spec["cases"][name]:
                row["group"] = spec["cases"][name]["group"].strip()
            row["fallback"] = {"checked": False}
            if has_batch_dk:
                failure_dir = root / "runs" / run / "fallback_failures" / f"freeze_{index}"
                _batch_device_kernel_freeze(
                    runtime, case, baseline, row, spec,
                    check_fallback=spec.get("check_baseline_fallback", False),
                    failure_dir=failure_dir,
                )
            else:
                if spec.get("check_baseline_fallback"):
                    failure_dir = root / "runs" / run / "fallback_failures" / f"freeze_{index}"
                    row["fallback"] = _check_fallback(runtime, case.prepare(baseline), failure_dir)
                    if row["fallback"].get("ok") is not True:
                        raise ValueError(f"baseline fallback check failed for {name}")
                _warmup(runtime, case, [baseline], spec.get("warmup", 1))
                row["samples_ms"] = [_sample(runtime, case, baseline, row, timer)
                                     for _ in range(2 * spec.get("pairs", 3))]
            if metric == "device_kernel":
                ev_scratch = {}
                _warmup(runtime, case, [baseline], spec.get("warmup", 1))
                row["event_samples_ms"] = [_sample(runtime, case, baseline, ev_scratch, runtime.time_callable)
                                           for _ in range(2 * spec.get("pairs", 3))]
                event_timings[name] = median(row["event_samples_ms"])
            row["clocks_verified"] = _clocks_verified(row)
            timings[name] = median(row["samples_ms"])
            _record(root, run, "freeze_case", {
                "operation": "freeze_case", "case": name, "ok": True,
                "promotion_metric": metric, "data": row,
            })
        cache_flushed = all(row["cache_flushed"] for row in result["cases"].values())
        clocks_verified = all(row["clocks_verified"] for row in result["cases"].values())
        if not cache_flushed:
            warn("Baseline cache eviction unverified; timings are diagnostic", stacklevel=2)
        frozen = dict(cache_flushed=cache_flushed, clocks_verified=clocks_verified,
                      generation=uuid4().hex, promotion_metric=metric, frozen_files=files,
                      target=target, environment=env, timings_ms=timings, run=run,
                      **({"event_timings_ms": event_timings} if event_timings else {}))
        with _locked(root):
            if verify_frozen_files(frozen):
                raise ValueError("exam changed while measuring baseline")
            _replace(root / "baseline.json", frozen)
            (root / "best.json").unlink(missing_ok=True)
            (root / "group_best.json").unlink(missing_ok=True)
        result.update(ok=True, generation=frozen["generation"], clocks_verified=clocks_verified)
        return frozen
    except Exception as exc:
        result["error"] = str(exc) or type(exc).__name__
        raise
    finally:
        _record(root, run, "freeze", result)


def run_suite(*, project, target, cases, baseline, candidate, candidate_files,
              runtime=None, run=None, profile=False, defer_promotion=None):
    """Record a validated paired comparison. A subset of cases is diagnostic only."""
    root = Path(RUNTIME_DIR) / resolve_project(project)
    run = resolve_run(run)
    root.mkdir(parents=True, exist_ok=True)
    baseline_path, best_path, group_best_path = (
        root / "baseline.json", root / "best.json", root / "group_best.json",
    )
    evaluation_id = uuid4().hex
    reasons = []
    defer = _defer_promotion_flag(defer_promotion)
    result = dict(ineligible_reasons=reasons, evaluation_id=evaluation_id, ok=False, official_comparison=False, comparable_to_baseline=False,
                  exam_modified=False, promoted=False, target=target, run=run, cases={})
    try:
        with _locked(root):
            frozen = _read(baseline_path) if baseline_path.exists() else None
            changed = verify_frozen_files(frozen) if frozen else []
            spec = _settings(root)
        metric = spec.get("promotion_metric", "event")
        result["promotion_metric"] = metric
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
        timer = _resolve_timer(runtime, metric)
        has_batch_dk = metric == "device_kernel" and callable(getattr(runtime, "measure_device_kernel_batch", None))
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
            if frozen.get("promotion_metric", "event") != metric:
                reasons.append("metric_mismatch")
            # Older baselines required a successful flush to freeze.
            if not frozen.get("cache_flushed", True):
                reasons.append("baseline_cache_not_flushed")
        policy = spec.get("check_fallback", "all")
        score = 0.0
        constraints_met = True
        profiled_cases = set()
        for index, (name, case) in enumerate(cases.items()):
            row = result["cases"][name]
            rule = spec["cases"][name]
            if "group" in rule:
                row["group"] = rule["group"].strip()
            need_fb = policy == "all" or (policy == "once" and index == 0)
            if not need_fb:
                row["fallback"] = {"checked": False}
                if "fallback_not_checked" not in reasons:
                    reasons.append("fallback_not_checked")
            if has_batch_dk:
                failure_dir = root / "runs" / run / "fallback_failures" / f"{evaluation_id}_{index}"
                save_dir = (root / "runs" / run / "profile" / evaluation_id / str(index)) if profile else None
                try:
                    cand_sample = _batch_device_kernel_paired(
                        runtime, case, baseline, candidate, row, spec,
                        check_fallback=need_fb, failure_dir=failure_dir, save_dir=save_dir,
                    )
                except ValueError as exc:
                    if need_fb and row.get("fallback", {}).get("ok") is False:
                        reasons.append("fallback_check_failed")
                    raise ValueError(f"{exc} ({name})") from exc
                if row.get("unknown_hardware_tasks") and "unknown_hardware_tasks" not in reasons:
                    reasons.append("unknown_hardware_tasks")
                if profile and cand_sample.get("trace"):
                    capture = cand_sample["trace"]
                    row["profile"] = capture
                    summary = _summarize_profile(target, capture)
                    if summary is not None:
                        row["profile_summary"] = summary
                    result.setdefault("profiles", []).append(capture)
                    profiled_cases.add(name)
            else:
                if need_fb:
                    failure_dir = root / "runs" / run / "fallback_failures" / f"{evaluation_id}_{index}"
                    row["fallback"] = _check_fallback(runtime, case.prepare(candidate), failure_dir)
                    if row["fallback"].get("ok") is not True:
                        reasons.append("fallback_check_failed")
                        raise ValueError(f"candidate fallback check failed for {name}: {row['fallback'].get('reason')}")
                _paired(runtime, case, baseline, candidate, row, spec, timer)

            if metric == "device_kernel":
                ev_base, ev_cand, ev_ratio = _paired_event(runtime, case, baseline, candidate, spec)
                row.update(event_baseline_ms=ev_base, event_candidate_ms=ev_cand, event_ratio=ev_ratio)

            row["clocks_verified"] = _clocks_verified(row)
            if not row["cache_flushed"] and "cache_not_flushed" not in reasons:
                reasons.append("cache_not_flushed")
            ev_ok = True
            if "event_candidate_ms" in row:
                ev_ok = (median(row["event_candidate_ms"]) <= rule.get("max_event_ms", math.inf)
                         and row["event_ratio"] <= rule.get("max_event_ratio", math.inf))
            row["constraints_met"] = (median(row["candidate_ms"]) <= rule.get("max_ms", math.inf)
                                      and row["ratio"] <= rule.get("max_ratio", math.inf)
                                      and ev_ok)
            constraints_met = constraints_met and row["constraints_met"]
            if frozen and name in frozen["timings_ms"]:
                score += rule.get("weight", 1) * row["ratio"] * frozen["timings_ms"][name]
            _record(root, run, "bench_case", {
                "operation": "bench_case", "evaluation_id": evaluation_id, "case": name,
                "ok": True, "promotion_metric": metric, "data": row,
            })
        result["clocks_verified"] = all(row["clocks_verified"] for row in result["cases"].values())

        declared_groups = {}
        for name, rule in spec["cases"].items():
            if "group" in rule:
                declared_groups.setdefault(rule["group"].strip(), []).append(name)
        if declared_groups:
            group_scores = {}
            for group_name, group_cases in sorted(declared_groups.items()):
                ordered = sorted(group_cases)
                if not all(k in cases for k in ordered):
                    continue
                g_constraints = all(result["cases"][k]["constraints_met"] for k in ordered)
                entry = {"cases": ordered, "constraints_met": g_constraints}
                if frozen and all(k in frozen["timings_ms"] for k in ordered):
                    g_score = sum(spec["cases"][k].get("weight", 1) * result["cases"][k]["ratio"] * frozen["timings_ms"][k]
                                  for k in ordered)
                    g_base = sum(spec["cases"][k].get("weight", 1) * frozen["timings_ms"][k] for k in ordered)
                    entry["weighted_ms"] = g_score
                    entry["baseline_weighted_ms"] = g_base
                    if g_base > 0:
                        entry["ratio"] = g_score / g_base
                group_scores[group_name] = entry
            result["groups"] = group_scores
            result["promoted_groups"] = []

        if profile:
            for index, (name, case) in enumerate(cases.items()):
                if name in profiled_cases:
                    continue
                directory = root / "runs" / run / "profile" / evaluation_id / str(index)
                directory.mkdir(parents=True, exist_ok=True)
                capture = str(runtime.capture_profile(case.prepare(candidate), directory))
                result["cases"][name]["profile"] = capture
                summary = _summarize_profile(target, capture)
                if summary is not None:
                    result["cases"][name]["profile_summary"] = summary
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
            group_eligible = not [r for r in reasons if r != "missing_cases"]
            result.update(ok=True, official_comparison=eligible, comparable_to_baseline=eligible)
            if eligible:
                result["weighted_ms"] = score
            best_snapshot, group_snapshot, promoted_groups = _compute_promotions(
                root=root, frozen=frozen, spec=spec, metric=metric, run=run,
                evaluation_id=evaluation_id, identity=identity, result=result,
                declared_groups=declared_groups, eligible=eligible,
                group_eligible=group_eligible, constraints_met=constraints_met, score=score,
            )
            if defer:
                result["promotion_deferred"] = True
                result["would_promote"] = best_snapshot is not None
                if declared_groups:
                    result["would_promote_groups"] = promoted_groups
                _record(root, run, "bench", result)
                return result
            if promoted_groups:
                result["promoted_groups"] = promoted_groups
            if best_snapshot is not None:
                result["promoted"] = True
            # Persist evidence before publishing any best pointer.
            _record(root, run, "bench", result)
            if group_snapshot is not None:
                _replace(group_best_path, group_snapshot)
            if best_snapshot is not None:
                _replace(best_path, best_snapshot)
            return result
    except Exception as exc:
        if not reasons:
            reasons.append("evaluation_failed")
        result.update(ok=False, promoted=False, error=str(exc) or type(exc).__name__)
        _record(root, run, "bench", result)
        raise


def promote_evaluation(*, project, run, evaluation_id=None):
    """Commit a recorded evaluation from history.jsonl to best.json and group_best.json."""
    project_slug = resolve_project(project)
    run_slug = resolve_run(run)
    root = Path(RUNTIME_DIR) / project_slug
    history_path = root / "runs" / run_slug / "history.jsonl"
    if not history_path.is_file():
        raise FileNotFoundError(f"run history not found: {history_path}")
    matches = []
    for line in history_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        if entry.get("arguments", {}).get("operation") != "bench":
            continue
        resp = entry.get("response") or {}
        if evaluation_id is None or resp.get("evaluation_id") == evaluation_id:
            matches.append(resp)
    if not matches:
        raise ValueError(f"no bench evaluation found for run={run_slug!r}, evaluation_id={evaluation_id!r}")
    record = matches[-1]
    if not record.get("ok"):
        raise ValueError("failed evaluation is ineligible for promotion")
    baseline_path, best_path, group_best_path = (
        root / "baseline.json", root / "best.json", root / "group_best.json",
    )
    with _locked(root):
        if not baseline_path.exists():
            raise ValueError("no frozen baseline to promote against")
        frozen = _read(baseline_path)
        if frozen["generation"] != record.get("generation"):
            raise ValueError("evaluation generation does not match current baseline")
        if verify_frozen_files(frozen):
            raise ValueError("frozen exam files have been modified")
        spec = _settings(root)
        metric = record.get("promotion_metric", "event")
        if frozen.get("promotion_metric", "event") != metric:
            raise ValueError("evaluation promotion_metric does not match current baseline")
        reasons = list(record.get("ineligible_reasons") or [])
        eligible = not reasons and bool(record.get("official_comparison"))
        group_eligible = not [r for r in reasons if r != "missing_cases"]
        declared_groups = {}
        for name, rule in spec["cases"].items():
            if "group" in rule:
                declared_groups.setdefault(rule["group"].strip(), []).append(name)
        constraints_met = all(row.get("constraints_met", False) for row in (record.get("cases") or {}).values())
        score = record.get("weighted_ms", math.inf)
        best_snapshot, group_snapshot, promoted_groups = _compute_promotions(
            root=root, frozen=frozen, spec=spec, metric=metric, run=run_slug,
            evaluation_id=record["evaluation_id"], identity=record["candidate_files"],
            result=record, declared_groups=declared_groups, eligible=eligible,
            group_eligible=group_eligible, constraints_met=constraints_met, score=score,
        )
        outcome = {
            "operation": "promote", "ok": True, "project": project_slug, "run": run_slug,
            "evaluation_id": record["evaluation_id"], "generation": frozen["generation"],
            "promotion_metric": metric, "promoted": best_snapshot is not None,
            "promoted_groups": promoted_groups,
        }
        _record(root, run_slug, "promote", outcome)
        if group_snapshot is not None:
            _replace(group_best_path, group_snapshot)
        if best_snapshot is not None:
            _replace(best_path, best_snapshot)
        return outcome

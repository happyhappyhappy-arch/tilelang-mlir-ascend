import json
from pathlib import Path

import pytest

from tilelang_harness.bench import Case, freeze_baseline, run_suite
from tilelang_harness.spi import load_target


@pytest.fixture
def suite(tmp_path, monkeypatch):
    runtime = load_target("cpu", Path(__file__).resolve().parents[1] / "fixtures/targets",
                          include_entry_points=False).runtime
    monkeypatch.chdir(tmp_path)
    root = Path(".tilelang-harness/demo")
    root.mkdir(parents=True)
    (root / "spec.json").write_text(json.dumps({"pairs": 1, "warmup": 0,
        "cases": {"small": {"weight": 1}, "large": {"weight": 3, "max_ratio": 1.1}}}))
    Path("exam.py").write_text("# exam")
    Path("kernel.py").write_text("# candidate")
    calls = []

    def make_case(key):
        def check(fn):
            # Reuse one metadata object at the same address.
            meta = [1]
            for value in (1, 2):
                meta[0] = value
                assert fn(key, meta) == value

        def prepare(fn):
            def launch():
                calls.append((fn.__name__, key))
                return fn(key, None)
            return launch
        return Case(check, prepare)

    def reference(key, meta):
        return meta[0] if meta else 4

    def candidate(key, meta):
        return meta[0] if meta else {"small": 5, "large": 2}[key]

    common = dict(project="demo", target="cpu", runtime=runtime, baseline=reference,
                  cases={k: make_case(k) for k in ("small", "large")})

    def freeze():
        return freeze_baseline(**common, frozen_files=["exam.py"])

    def run(**kwargs):
        return run_suite(**{**common, "candidate": candidate, "candidate_files": ["kernel.py"],
                            "run": "trial", **kwargs})
    return root, calls, freeze, run, common


def test_weighted_promotion_and_isolated_capture(suite):
    root, calls, freeze, run, common = suite
    freeze()
    calls.clear()
    result = run(profile=True)
    assert calls[:4] == [("reference", "small"), ("candidate", "small"),
                         ("candidate", "small"), ("reference", "small")]
    assert len(calls) == 10 and calls[-2:] == [("candidate", "small"), ("candidate", "large")]
    assert result["promoted"] and result["weighted_ms"] == 11
    assert result["cases"]["small"]["ratio"] > 1
    assert all(Path(p).is_file() for p in result["profiles"])
    assert not run()["promoted"]
    assert not run(cases={"small": common["cases"]["small"]})["official_comparison"]
    best = (root / "best.json").read_bytes()
    def violates(key, meta):
        return meta[0] if meta else {"small": 0.1, "large": 4.5}[key]
    assert not run(candidate=violates)["promoted"]
    assert (root / "best.json").read_bytes() == best


def test_missing_baseline_drift_and_accuracy(suite):
    root, calls, freeze, run, common = suite
    with pytest.warns(UserWarning):
        assert not run()["official_comparison"]
    freeze()
    calls.clear()

    def incorrect(key, meta):
        return -1

    with pytest.raises(AssertionError):
        run(candidate=incorrect)
    assert calls == []
    history = root / "runs/trial/history.jsonl"
    assert not json.loads(history.read_text().splitlines()[-1])["response"]["ok"]
    Path("exam.py").write_text("# modified")
    with pytest.warns(UserWarning):
        result = run()
    assert result["exam_modified"] and not result["promoted"]
    assert not (root / "best.json").exists()


def test_refreeze_during_evaluation(suite):
    root, _, freeze, run, common = suite
    first = freeze()
    refrozen = False

    def concurrent(key, meta):
        nonlocal refrozen
        if not refrozen:
            refrozen = True
            freeze()
        return meta[0] if meta else 1

    result = run(candidate=concurrent)
    assert result["generation"] == first["generation"]
    assert "generation_changed" in result["ineligible_reasons"]
    assert not result["official_comparison"] and not (root / "best.json").exists()


def test_concurrent_candidates_keep_fastest(suite):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    root, _, freeze, run, _ = suite
    freeze()
    barrier = Barrier(2)

    def compete(duration):
        label = f"candidate-{duration}"
        path = Path(label + ".py")
        path.write_text(label)
        started = False

        def candidate(key, meta):
            nonlocal started
            if not started:
                started = True
                barrier.wait(timeout=5)
            return meta[0] if meta else duration

        return run(candidate=candidate, candidate_files=[path], run=label)

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(compete, (1, 2)))
    assert all(result["ok"] for result in results)
    best = json.loads((root / "best.json").read_text())
    assert best["run"] == "candidate-1" and best["weighted_ms"] == 4


def test_unverified_hardware_and_partial_accuracy(suite):
    root, calls, freeze, run, common = suite
    freeze()
    calls.clear()
    result = run(cases={"large": common["cases"]["large"]}, profile=True)
    assert result["missing_cases"] == ["small"] and result["ineligible_reasons"] == ["missing_cases"]
    assert calls and Path(result["profiles"][0]).exists()
    assert not result["official_comparison"] and not result["promoted"]
    calls.clear()
    common["runtime"].check_fallback = lambda fn: {"ok": False, "reason": "missing evidence"}
    with pytest.raises(ValueError, match="fallback"):
        run()
    assert not calls and not (root / "best.json").exists()


@pytest.mark.parametrize("policy,checks", [("once", 1), ("off", 0), ("all", 2)])
def test_fallback_coverage(suite, policy, checks):
    root, _, freeze, run, common = suite
    path = root / "spec.json"
    path.write_text(json.dumps(dict(json.loads(path.read_text()), check_fallback=policy)))
    probes = []
    common["runtime"].check_fallback = lambda fn: probes.append(fn) or {"ok": True}
    freeze()
    assert not probes
    result = run()
    assert len(probes) == checks
    assert result["ineligible_reasons"] == ([] if checks == 2 else ["fallback_not_checked"])
    assert result["promoted"] == (checks == 2)


def test_diagnostic_baseline_and_drift(suite):
    root, _, freeze, run, common = suite
    common["runtime"].flush_cache = lambda: False
    with pytest.warns(UserWarning, match="unverified"):
        assert freeze()["cache_flushed"] is False
    common["runtime"].check_environment = lambda: {"ok": True, "device": "different"}
    def changed(key, meta):
        if not meta:
            Path("kernel.py").unlink(missing_ok=True)
        return meta[0] if meta else 1
    result = run(candidate=changed)
    assert set(result["ineligible_reasons"]) == {"baseline_cache_not_flushed", "cache_not_flushed",
                                                "environment_mismatch", "candidate_modified_during_run"}
    assert not (root / "best.json").exists()


def test_baseline_can_require_device_only(suite):
    root, _, freeze, _, common = suite
    path = root / "spec.json"
    path.write_text(json.dumps(dict(json.loads(path.read_text()), check_baseline_fallback=True)))
    common["runtime"].check_fallback = lambda fn: {"ok": False}
    with pytest.raises(ValueError, match="baseline fallback"):
        freeze()
    assert not (root / "baseline.json").exists()


def test_freeform_groups_and_group_best_tracking(suite):
    root, _, freeze, run, common = suite
    # Three arbitrary free-form group names (not limited to prefill/decode).
    spec = {
        "pairs": 1, "warmup": 0,
        "cases": {
            "small": {"weight": 1, "group": "skinny_path"},
            "large": {"weight": 3, "group": "chunk_wide"},
            "tail": {"weight": 1, "group": "odd_tail_regime"},
        },
    }
    (root / "spec.json").write_text(json.dumps(spec))
    extra_case = common["cases"]["small"]
    all_cases = {**common["cases"], "tail": Case(extra_case.check, lambda fn: (lambda: fn("tail", None)))}

    def ref(key, meta):
        return meta[0] if meta else {"small": 10.0, "large": 10.0, "tail": 10.0}[key]

    def cand_r1(key, meta):
        return meta[0] if meta else {"small": 6.0, "large": 4.0, "tail": 5.0}[key]

    def cand_r2(key, meta):
        # Beats R1 on skinny_path, regresses on chunk_wide so overall weighted_ms is worse than R1.
        return meta[0] if meta else {"small": 2.0, "large": 9.0, "tail": 6.0}[key]

    Path("r1.py").write_text("# r1")
    Path("r2.py").write_text("# r2")
    frozen = freeze_baseline(project="demo", target="cpu", runtime=common["runtime"],
                             baseline=ref, cases=all_cases, frozen_files=["exam.py"])
    assert frozen["clocks_verified"] is False
    assert not (root / "group_best.json").exists()

    r1 = run_suite(project="demo", target="cpu", runtime=common["runtime"], baseline=ref,
                   candidate=cand_r1, candidate_files=["r1.py"], cases=all_cases, run="r1")
    assert r1["promoted"] is True
    assert set(r1["promoted_groups"]) == {"skinny_path", "chunk_wide", "odd_tail_regime"}
    assert r1["clocks_verified"] is False

    r2 = run_suite(project="demo", target="cpu", runtime=common["runtime"], baseline=ref,
                   candidate=cand_r2, candidate_files=["r2.py"], cases=all_cases, run="r2")
    assert r2["promoted"] is False
    assert r2["promoted_groups"] == ["skinny_path"]
    best = json.loads((root / "best.json").read_text())
    group_best = json.loads((root / "group_best.json").read_text())
    assert best["run"] == "r1"
    assert group_best["groups"]["skinny_path"]["run"] == "r2"
    assert group_best["groups"]["chunk_wide"]["run"] == "r1"
    assert group_best["groups"]["odd_tail_regime"]["run"] == "r1"

    # Subset run covering all cases of one group updates group_best without promoting overall best.
    Path("r3.py").write_text("# r3")
    def cand_r3(key, meta):
        return meta[0] if meta else 1.0
    r3 = run_suite(project="demo", target="cpu", runtime=common["runtime"], baseline=ref,
                   candidate=cand_r3, candidate_files=["r3.py"],
                   cases={"tail": all_cases["tail"]}, run="r3")
    assert r3["official_comparison"] is False and r3["promoted"] is False
    assert r3["promoted_groups"] == ["odd_tail_regime"]
    group_best = json.loads((root / "group_best.json").read_text())
    assert group_best["groups"]["odd_tail_regime"]["run"] == "r3"

    # Re-freezing clears stale group_best.json.
    freeze_baseline(project="demo", target="cpu", runtime=common["runtime"],
                    baseline=ref, cases=all_cases, frozen_files=["exam.py"])
    assert not (root / "group_best.json").exists()

    # Blank or non-string group names are rejected.
    for bad_group in ("", "   ", 123):
        bad_spec = {"pairs": 1, "warmup": 0, "cases": {"small": {"weight": 1, "group": bad_group}}}
        (root / "spec.json").write_text(json.dumps(bad_spec))
        with pytest.raises(ValueError, match="invalid group"):
            freeze_baseline(project="demo", target="cpu", runtime=common["runtime"],
                            baseline=ref, cases={"small": all_cases["small"]}, frozen_files=["exam.py"])


def test_explicit_promotion_metric_and_clock_and_failure_dir(suite):
    root, _, freeze, run, common = suite
    # Event time favors ref (candidate slower), device_kernel time favors candidate (2x faster).
    def ref(key, meta):
        return meta[0] if meta else {"event": 10.0, "device_kernel": 10.0}

    def cand(key, meta):
        return meta[0] if meta else {"event": 15.0, "device_kernel": 4.0}

    common["runtime"].time_callable = lambda fn: fn()["event"]
    common["runtime"].time_device_kernel = lambda fn: fn()["device_kernel"]
    common["runtime"].read_clocks_mhz = lambda: 1650.0

    spec_path = root / "spec.json"
    spec = json.loads(spec_path.read_text())
    spec["promotion_metric"] = "device_kernel"
    spec_path.write_text(json.dumps(spec))

    frozen = freeze_baseline(project="demo", target="cpu", runtime=common["runtime"],
                             baseline=ref, cases=common["cases"], frozen_files=["exam.py"])
    assert frozen["promotion_metric"] == "device_kernel" and frozen["clocks_verified"] is True

    res = run_suite(project="demo", target="cpu", runtime=common["runtime"], baseline=ref,
                    candidate=cand, candidate_files=["kernel.py"], cases=common["cases"], run="dk")
    assert res["promoted"] is True and res["promotion_metric"] == "device_kernel"
    assert res["clocks_verified"] is True
    assert json.loads((root / "best.json").read_text())["promotion_metric"] == "device_kernel"

    # Switching promotion_metric without refreezing marks comparison ineligible.
    spec["promotion_metric"] = "event"
    spec_path.write_text(json.dumps(spec))
    with pytest.warns(UserWarning):
        mismatch = run_suite(project="demo", target="cpu", runtime=common["runtime"], baseline=ref,
                             candidate=cand, candidate_files=["kernel.py"], cases=common["cases"], run="ev")
    assert "metric_mismatch" in mismatch["ineligible_reasons"] and not mismatch["promoted"]

    # Runtime without device_kernel hook fails clearly.
    spec["promotion_metric"] = "device_kernel"
    spec_path.write_text(json.dumps(spec))
    delattr(common["runtime"], "time_device_kernel")
    with pytest.raises(ValueError, match="does not support device_kernel"):
        freeze_baseline(project="demo", target="cpu", runtime=common["runtime"],
                        baseline=ref, cases=common["cases"], frozen_files=["exam.py"])

    # Fallback failure receives failure_dir and preserves trace path in history.
    spec["promotion_metric"] = "event"
    spec_path.write_text(json.dumps(spec))
    freeze_baseline(project="demo", target="cpu", runtime=common["runtime"],
                    baseline=ref, cases=common["cases"], frozen_files=["exam.py"])
    saved = []

    def fail_with_dir(fn, *, failure_dir=None):
        assert failure_dir is not None
        failure_dir.mkdir(parents=True, exist_ok=True)
        trace = failure_dir / "trace.json"
        trace.write_text("{}")
        saved.append(trace)
        return {"ok": False, "reason": "missing device kernel events", "trace": str(trace)}

    common["runtime"].check_fallback = fail_with_dir
    with pytest.raises(ValueError, match="missing device kernel events"):
        run_suite(project="demo", target="cpu", runtime=common["runtime"], baseline=ref,
                  candidate=cand, candidate_files=["kernel.py"], cases=common["cases"], run="fb")
    assert saved and saved[0].is_file()
    last = json.loads((root / "runs/fb/history.jsonl").read_text().splitlines()[-1])["response"]
    assert last["cases"]["small"]["fallback"]["trace"] == str(saved[0])

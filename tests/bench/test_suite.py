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

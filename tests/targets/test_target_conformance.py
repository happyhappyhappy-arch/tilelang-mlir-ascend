import json
import math
import statistics
from dataclasses import replace
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace

import pytest

from tilelang_harness.spi import (
    HardwareCatalog, MeasurementBackend, ProfileBackend, TargetPlugin, TargetVerifier,
    default_targets_dir, discover_targets, list_active_targets, list_placeholder_targets,
    load_manifest, load_target, validate_manifest,
)

ROOT = Path(__file__).resolve().parents[2]
TARGETS = ROOT / "targets"
LOCAL = {"targets_dir": TARGETS, "include_entry_points": False}


@pytest.fixture
def cpu():
    return load_target("cpu", **LOCAL)


def test_discovery(monkeypatch, tmp_path):
    monkeypatch.delenv("TILELANG_HARNESS_TARGETS_DIR", raising=False)
    assert default_targets_dir() == TARGETS
    assert set(discover_targets(**LOCAL)) == {"ascend", "cpu", "cuda", "rocm"}
    assert [m.name for m in list_active_targets(**LOCAL)] == ["ascend", "cpu"]
    assert [m.name for m in list_placeholder_targets(**LOCAL)] == ["cuda", "rocm"]
    monkeypatch.setenv("TILELANG_HARNESS_TARGETS_DIR", str(tmp_path))
    assert discover_targets(include_entry_points=False) == {}
    with pytest.raises(KeyError):
        load_target("absent", **LOCAL)


@pytest.mark.parametrize("name", ["cuda", "rocm"])
def test_placeholder(name):
    manifest = discover_targets(**LOCAL)[name]
    assert manifest.status == "placeholder" and manifest.capabilities == ()
    assert manifest.adapter is manifest.hardware_catalog is manifest.knowledge_dir is None
    assert not list(manifest.root.rglob("*.py"))
    with pytest.raises(ValueError, match="placeholder"):
        load_target(name, **LOCAL)


def test_measurement(cpu):
    assert isinstance(cpu, TargetPlugin) and cpu.name == cpu.manifest.name == "cpu"
    assert isinstance(cpu.measurement, MeasurementBackend)
    calls = []
    report = cpu.measurement.measure(lambda: calls.append(1), warmup=2, repeats=4)
    samples = report["samples_ms"]
    assert len(calls) == 6 and len(samples) == 4 and min(samples) >= 0
    assert report == {"backend": "cpu", "unit": "ms", "warmup": 2, "repeats": 4,
                      "samples_ms": samples, "median_ms": statistics.median(samples),
                      "mean_ms": statistics.mean(samples), "min_ms": min(samples), "max_ms": max(samples)}
    assert cpu.measurement.synchronize() is None
    for options in ({"warmup": -1}, {"repeats": 0}):
        with pytest.raises(ValueError):
            cpu.measurement.measure(lambda: None, **options)


def test_profile(cpu, tmp_path):
    assert isinstance(cpu.profiler, ProfileBackend)

    def workload():
        return sum(range(100))

    report = cpu.profiler.profile(workload, output_dir=tmp_path)
    row = next(row for row in report["top_functions"] if "workload" in row["name"])
    assert row["calls"] == 1 and row["cumtime_ms"] >= row["tottime_ms"] >= 0
    path = tmp_path / "cpu_profile.json"
    assert cpu.profiler.parse_trace(path) == json.loads(path.read_text()) == report
    path.write_text(json.dumps({"backend": "cpu", "top_functions": [{"name": "broken"}]}))
    with pytest.raises(ValueError):
        cpu.profiler.parse_trace(path)


@pytest.mark.parametrize("traffic,bound", [(500_000, "compute"), (2_000_000, "memory")])
def test_roofline(cpu, traffic, bound):
    assert isinstance(cpu.hardware, HardwareCatalog)
    device, = cpu.hardware.list_devices()
    spec = cpu.hardware.get_device(device)
    assert device == "generic-cpu" and spec["nominal"] and spec["cpu_count"] >= 1
    r = cpu.hardware.compute_roofline(device=device, ops=1_000_000, bytes_moved=traffic, duration_ms=2)
    assert r["arithmetic_intensity"] == 1_000_000 / traffic
    assert r["achieved_gflops"] == 0.5 and r["achieved_gbps"] == traffic / 2_000_000
    assert r["mfu_percent"] == 50 / spec["peak_gflops"]
    assert r["bwu_percent"] == 100 * r["achieved_gbps"] / spec["memory_bandwidth_gbps"]
    assert r["bottleneck"] == bound and r["nominal"] is True


def test_verifier(cpu):
    assert isinstance(cpu.verifier, TargetVerifier)
    env = cpu.verifier.check_environment()
    assert env["ok"] and env["python"] and env["platform"] and env["cpu_count"] >= 1
    verify = cpu.verifier.verify_output
    actual = SimpleNamespace(tolist=lambda: {"x": (1, [11, 7])})
    expected = {"x": [1, [10, 4]]}
    report = verify(actual, expected, atol=3)
    assert report == {"ok": True, "max_abs_err": 3, "max_rel_err": 0.75, "checked_elements": 3,
                      "atol": 3, "rtol": 1e-3, "reason": None}
    assert verify(actual, expected)["max_rel_err"] == 0.75
    for a, b in [(actual, expected), (math.nan, math.nan), (math.inf, math.inf),
                 ([1], [1, 2]), ({"x": 1}, {"y": 1}), ([1], 1), (True, 1)]:
        failure = verify(a, b)
        assert failure["ok"] is False and failure["reason"]
    assert verify(1, 0)["max_rel_err"] == math.inf


@pytest.mark.parametrize("patch", [
    {"schema": "v2"}, {"status": "pending"}, {"adapter": None}, {"adapter": "bad"},
    {"adapter": "../escape.py:create_plugin"}, {"adapter": ".py:create_plugin"},
    {"status": "placeholder"}, {"capabilities": ["unknown"]}, {"capabilities": "verify"},
    {"name": "1bad"}, {"name": "CPU"}, {"unexpected": 5}, {"root": "."},
])
def test_invalid_manifest(patch):
    data = json.loads((TARGETS / "cpu/target.json").read_text())
    with pytest.raises(ValueError):
        validate_manifest({**data, **patch})


def test_load_manifest(tmp_path):
    data = json.loads((TARGETS / "cpu/target.json").read_text())
    path = tmp_path / "target.json"
    path.write_text(json.dumps({**data, "capabilities": ["verify", "measure", "verify"]}))
    manifest = load_manifest(tmp_path)
    assert manifest == load_manifest(path) and manifest.root == tmp_path
    assert manifest.capabilities == ("verify", "measure")
    for invalid in ('{"schema":', '{"name":"x","name":"y"}', '[]'):
        path.write_text(invalid)
        with pytest.raises(ValueError):
            load_manifest(path)


def test_entry_point_adapters(monkeypatch, tmp_path):
    cpu = load_manifest(TARGETS / "cpu")
    extra = replace(cpu, name="extra", adapter="dummy_adapter:create_plugin")
    path = tmp_path / "target.json"
    data = json.loads((TARGETS / "cpu/target.json").read_text())
    path.write_text(json.dumps({**data, "adapter": "dummy_adapter.py:create_plugin"}))
    source = (TARGETS / "cpu/adapter.py").read_text()
    (tmp_path / "dummy_adapter.py").write_text("from __future__ import annotations\n" + source)

    def entries(*, group):
        assert group == "tilelang_harness.targets"
        return [SimpleNamespace(load=lambda: lambda: extra), SimpleNamespace(load=lambda: lambda: path)]

    monkeypatch.setattr(metadata, "entry_points", entries)
    monkeypatch.syspath_prepend(str(tmp_path))
    assert load_target("extra", TARGETS).manifest == extra
    assert load_target("cpu", tmp_path).manifest.root == tmp_path
    assert load_target("cpu", TARGETS).manifest == cpu
    monkeypatch.setattr("dummy_adapter.create_plugin", lambda manifest: object())
    with pytest.raises(TypeError, match="TargetPlugin"):
        load_target("extra", TARGETS)


def test_core_is_vendor_neutral():
    forbidden = (b"ascend", b"cann", b"torch_npu", b"aicpu", b"msprof")
    for path in (ROOT / "python/tilelang_harness").rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            content = path.read_bytes().lower()
            assert not any(word in content for word in forbidden), path

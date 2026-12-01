"""Synchronous CPU reference implementation of the target SPI."""

import cProfile
import json
import math
import os
import platform
import pstats
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path

from tilelang_harness.spi import TargetManifest


class CpuMeasurementBackend:
    def synchronize(self) -> None:
        pass

    def measure(self, fn, *, warmup=3, repeats=10, **options):
        if warmup < 0 or repeats < 1:
            raise ValueError("warmup must be non-negative and repeats must be positive")
        for _ in range(warmup):
            fn()
        samples = []
        for _ in range(repeats):
            start = time.perf_counter_ns()
            fn()
            samples.append((time.perf_counter_ns() - start) / 1_000_000)
        return {
            "backend": "cpu", "unit": "ms", "warmup": warmup, "repeats": repeats,
            "samples_ms": samples, "median_ms": statistics.median(samples),
            "mean_ms": statistics.mean(samples), "min_ms": min(samples), "max_ms": max(samples),
        }


class CpuProfileBackend:
    def profile(self, fn, *, output_dir=None, **options):
        profiler = cProfile.Profile()
        profiler.runcall(fn)
        rows = [
            {"name": pstats.func_std_string(key), "calls": calls,
             "tottime_ms": own * 1000, "cumtime_ms": total * 1000}
            for key, (_, calls, own, total, _) in pstats.Stats(profiler).stats.items()
        ]
        rows.sort(key=lambda row: (-row["cumtime_ms"], row["name"]))
        report = {"backend": "cpu", "top_functions": rows[:20]}
        if output_dir is not None:
            out = Path(output_dir)
            out.mkdir(parents=True, exist_ok=True)
            (out / "cpu_profile.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report

    def parse_trace(self, path: Path):
        report = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(report, dict) or report.get("backend") != "cpu":
            raise ValueError("expected a CPU profile report")
        rows = report.get("top_functions")
        if not isinstance(rows, list):
            raise ValueError("expected top_functions array")
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                raise ValueError("invalid profile function name")
            if type(row.get("calls")) is not int or row["calls"] < 0:
                raise ValueError("invalid profile call count")
            for key in ("tottime_ms", "cumtime_ms"):
                value = row.get(key)
                if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                    raise ValueError(f"invalid profile duration: {key}")
        return report


class CpuHardwareCatalog:
    def list_devices(self):
        return ["generic-cpu"]

    def get_device(self, device):
        if device != "generic-cpu":
            raise ValueError(f"unknown CPU device: {device!r}")
        return {"device": device, "nominal": True, "peak_gflops": 1.0,
                "memory_bandwidth_gbps": 1.0, "cpu_count": os.cpu_count() or 1}

    def compute_roofline(self, *, device, ops, bytes_moved, duration_ms, dtype="fp32", engine="default"):
        spec = self.get_device(device)
        if ops < 0 or bytes_moved < 0 or duration_ms <= 0 or not math.isfinite(duration_ms):
            raise ValueError("counts must be non-negative and duration_ms must be finite and positive")
        intensity = ops / bytes_moved if bytes_moved else (math.inf if ops else 0.0)
        gflops = ops / (duration_ms * 1_000_000)
        gbps = bytes_moved / (duration_ms * 1_000_000)
        ridge = spec["peak_gflops"] / spec["memory_bandwidth_gbps"]
        return {
            "device": device, "dtype": dtype, "engine": engine, "nominal": True,
            "arithmetic_intensity": intensity, "achieved_gflops": gflops, "achieved_gbps": gbps,
            "mfu_percent": 100 * gflops / spec["peak_gflops"],
            "bwu_percent": 100 * gbps / spec["memory_bandwidth_gbps"],
            "bottleneck": "compute" if intensity >= ridge else "memory",
        }


class CpuTargetVerifier:
    def check_environment(self):
        return {"ok": True, "python": platform.python_version(), "platform": platform.platform(),
                "cpu_count": os.cpu_count() or 1}

    def verify_output(self, actual, expected, *, rtol=1e-3, atol=1e-3):
        if not all(math.isfinite(tol) and tol >= 0 for tol in (rtol, atol)):
            raise ValueError("tolerances must be finite and non-negative")
        max_abs = max_rel = 0.0
        checked = 0
        reason = None

        def compare(a, b):
            nonlocal max_abs, max_rel, checked, reason
            a = a.tolist() if hasattr(a, "tolist") else a
            b = b.tolist() if hasattr(b, "tolist") else b
            if isinstance(a, dict) and isinstance(b, dict) and a.keys() == b.keys():
                for key in b:
                    compare(a[key], b[key])
            elif isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)) and len(a) == len(b):
                for left, right in zip(a, b):
                    compare(left, right)
            elif (
                isinstance(a, (int, float))
                and isinstance(b, (int, float))
                and not isinstance(a, bool)
                and not isinstance(b, bool)
            ):
                checked += 1
                if not (math.isfinite(a) and math.isfinite(b)):
                    max_abs = max_rel = math.inf
                    reason = reason or "non-finite value"
                    return
                error = abs(a - b)
                relative = error / abs(b) if b else (math.inf if error else 0.0)
                max_abs = max(max_abs, error)
                max_rel = max(max_rel, relative)
                if error > atol + rtol * abs(b):
                    reason = reason or "tolerance exceeded"
            else:
                reason = reason or "shape, keys, or scalar type mismatch"

        compare(actual, expected)
        return {"ok": reason is None, "max_abs_err": float(max_abs), "max_rel_err": max_rel,
                "checked_elements": checked, "rtol": rtol, "atol": atol, "reason": reason}


@dataclass
class CpuTargetPlugin:
    manifest: TargetManifest
    measurement: CpuMeasurementBackend = field(default_factory=CpuMeasurementBackend)
    profiler: CpuProfileBackend = field(default_factory=CpuProfileBackend)
    hardware: CpuHardwareCatalog = field(default_factory=CpuHardwareCatalog)
    verifier: CpuTargetVerifier = field(default_factory=CpuTargetVerifier)

    @property
    def name(self) -> str:
        return self.manifest.name


def create_plugin(manifest: TargetManifest) -> CpuTargetPlugin:
    return CpuTargetPlugin(manifest)

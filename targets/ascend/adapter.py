"""Ascend target SPI. Catalog lookup and trace analysis run entirely offline."""

import csv
import gzip
import importlib
import importlib.util
import inspect
import json
import math
import os
import platform
import re
import shutil
import statistics
import tempfile
import time
import zlib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from pathlib import Path
from typing import Any

from tilelang_harness.spi import TargetManifest


_STAMP = re.compile(r"(Region|MarkStamp)(\d+)")
_PIPES = {"SCALAR", "CUBE", "VECTOR", "FIXP", "MTE1", "MTE2", "MTE3"}
_COMPUTE_ENGINES = {
    "kernel", "ai_core", "ai_vector", "ai_vector_core", "aicore", "aivectorcore",
    "cube", "vector", "mix_aic", "mix_aiv", "mix_aic_core", "mix_aiv_core",
    "kernel_aicore", "kernel_aivec", "kernel_aic", "kernel_aiv",
    "kernel_mix_aic", "kernel_mix_aiv",
}
_KNOWN_NON_COMPUTE_TASKS = {
    "sdma_sqe", "pcie_dma_sqe", "pcie_dma", "dma", "sdma",
    "event_record_sqe", "event_wait_sqe", "event_record", "event_wait",
    "notify_record", "notify_wait", "memcpy_async", "dsa_sqe", "stars_common",
    "hccl", "write_value",
}


def _norm_token(value):
    return re.sub(r"[\s\-]+", "_", str(value or "").strip().lower())


def _is_compute_token(value):
    token = _norm_token(value)
    if not token or "aicpu" in token or "ai_cpu" in token:
        return False
    return token in _COMPUTE_ENGINES


def _decimal_nonneg(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    if not dec.is_finite() or dec < 0:
        return None
    return dec


def _merge_intervals(spans):
    end = None
    total = Decimal(0)
    for start, stop in sorted(spans):
        if end is None or start >= end:
            total += stop - start
            end = stop
        elif stop > end:
            total += stop - end
            end = stop
    return float(total)


def _classify_hardware_trace(raw):
    records = raw.get("traceEvents") if isinstance(raw, dict) else raw
    if not isinstance(records, list):
        raise ValueError("expected a Chrome trace event list")
    processes = {}
    lanes = {}
    clocks = []
    complete = []
    for event in records:
        if not isinstance(event, dict):
            continue
        ph = event.get("ph")
        if ph == "M":
            meta_name = event.get("name")
            label = str((event.get("args") or {}).get("name", ""))
            if meta_name == "process_name":
                processes[event.get("pid")] = label
            elif meta_name == "thread_name":
                lanes[(event.get("pid"), event.get("tid"))] = label
        elif ph == "C":
            args = event.get("args") or {}
            mhz = args.get("MHz")
            if isinstance(mhz, (int, float)) and not isinstance(mhz, bool) and math.isfinite(mhz) and mhz > 0:
                clocks.append(float(mhz))
        elif ph == "X":
            complete.append(event)

    recognized_tasks = Counter()
    known_non_compute_tasks = Counter()
    unknown_hardware_tasks = Counter()
    unknown_hardware_dur = Decimal(0)
    unrecognized_tasks = Counter()
    hardware_events = []
    spans = []
    by_kernel = defaultdict(list)
    active_lanes = []
    for event in complete:
        pid, tid = event.get("pid"), event.get("tid")
        proc_name = processes.get(pid, "")
        lane = lanes.get((pid, tid), "")
        active_lanes.append(lane)
        args = event.get("args") if isinstance(event.get("args"), dict) else {}
        category = str(event.get("cat", "") or "")
        task_type = str(args.get("Task Type") or args.get("task_type") or "")
        name = str(event.get("name", ""))

        proc_norm = _norm_token(proc_name)
        cat_norm = _norm_token(category)
        on_hw_process = proc_norm == "ascend_hardware" or cat_norm == "ascend_hardware"
        is_compute = _is_compute_token(category) or (
            (on_hw_process or bool(task_type))
            and any(_is_compute_token(t) for t in (task_type, lane, tid))
        )
        if is_compute:
            label = task_type or category or lane or "kernel"
            ts_dec = _decimal_nonneg(event.get("ts"))
            dur_dec = _decimal_nonneg(event.get("dur")) or Decimal(0)
            dur = float(dur_dec)
            recognized_tasks[label] += 1
            hardware_events.append({
                "name": name, "task_type": label, "dur_us": dur,
                **({"ts_us": float(ts_dec)} if ts_dec is not None else {}),
                **({"stream": lane} if lane else {}),
            })
            if ts_dec is not None:
                spans.append((ts_dec, ts_dec + dur_dec))
            by_kernel[(name, label)].append(dur)
        elif on_hw_process or task_type:
            label = task_type or category or name or "unknown"
            dur_dec = _decimal_nonneg(event.get("dur")) or Decimal(0)
            unrecognized_tasks[label] += 1
            norm_label = _norm_token(label)
            if norm_label in _KNOWN_NON_COMPUTE_TASKS:
                known_non_compute_tasks[label] += 1
            elif "aicpu" not in norm_label and "ai_cpu" not in norm_label:
                unknown_hardware_tasks[label] += 1
                unknown_hardware_dur += dur_dec

    kernels = [
        {"name": name, "task_type": task_type, "count": len(durs),
         "total_us": sum(durs), "mean_us": statistics.mean(durs)}
        for (name, task_type), durs in by_kernel.items()
    ]
    kernels.sort(key=lambda row: (-row["total_us"], row["name"]))
    total_us = sum(e["dur_us"] for e in hardware_events)
    busy_us = _merge_intervals(spans) if spans else total_us
    clock_summary = None
    if clocks:
        clock_summary = {
            "samples": len(clocks), "min": min(clocks),
            "median": statistics.median(clocks), "max": max(clocks),
        }
    return {
        "complete": complete,
        "active_lanes": active_lanes,
        "recognized_tasks": dict(recognized_tasks),
        "known_non_compute_tasks": dict(known_non_compute_tasks),
        "unknown_hardware_tasks": dict(unknown_hardware_tasks),
        "unknown_hardware_us": float(unknown_hardware_dur),
        "unrecognized_tasks": dict(unrecognized_tasks),
        "hardware_kernels": kernels,
        "hardware_events": hardware_events,
        "device_kernel_count": len(hardware_events),
        "device_kernel_sum_us": total_us,
        "device_kernel_busy_us": busy_us,
        "clock_mhz": clock_summary,
    }


def _nonnegative(value, name):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a finite non-negative number")
    return value


class AscendHardwareCatalog:
    def __init__(self, manifest):
        root = manifest.root / (manifest.hardware_catalog or "hardware")
        self.peaks = json.loads((root / "peaks.json").read_text(encoding="utf-8"))
        hardware = json.loads((root / "hardware.json").read_text(encoding="utf-8"))
        self.variants = {Path(v["config_file"]).stem.lower(): v for v in hardware["variants"]}

    def list_devices(self):
        return sorted(f"ascend{family}-{cores}" for family, rows in self.peaks["devices"].items()
                      for cores in rows)

    def get_device(self, device):
        if not isinstance(device, str):
            raise ValueError(f"unknown Ascend device: {device!r}")
        key = device.strip().lower()
        variant = self.variants.get(key.removesuffix(".ini"))
        raw = variant["raw_config"] if variant else {}
        soc = raw.get("SoCInfo", {})
        if variant:
            family = key.split("_")[0].removeprefix("ascend")
            cores = soc["cube_core_cnt"]
        elif key in self.list_devices():
            family, cores = key.removeprefix("ascend").split("-")
        else:
            raise ValueError(f"unknown Ascend device: {device!r}")
        peaks = self.peaks["devices"][family].get(cores, {})
        bandwidth = variant and variant["verified_main_memory_bandwidth_gbps"]
        nominal = bandwidth is None
        if nominal:
            bandwidth = 4000.0 if family == "950dt" else 1600.0
            if family == "950pr" and int(soc.get("memory_size", 0)) == 112 * 2**30:
                bandwidth = 1400.0
        device_id = f"ascend{family}-{cores}" if peaks else Path(variant["config_file"]).stem
        return {"device": device_id, "family": family, "aic_cores": int(cores),
                "aiv_cores": int(soc.get("vector_core_cnt") or peaks["aiv_cores"]),
                "cube_peaks_tflops": peaks.get("cube", {}), "vector_peaks_tflops": peaks.get("vector", {}),
                "memory_bandwidth_gbps": bandwidth, "nominal": nominal,
                "peak_source": self.peaks["source_url"] if peaks else None,
                **({"raw_config": raw} if variant else {})}

    def compute_roofline(self, *, device, ops, bytes_moved, duration_ms, dtype="fp32", engine="default",
                         actual_ops=None, layer_bytes=None):
        spec = self.get_device(device)
        for name, value in (("ops", ops), ("bytes_moved", bytes_moved), ("duration_ms", duration_ms)):
            _nonnegative(value, name)
        if not duration_ms:
            raise ValueError("duration_ms must be positive")
        if not isinstance(dtype, str) or not isinstance(engine, str):
            raise ValueError("dtype and engine must be strings")
        dtype, engine = dtype.strip().lower(), engine.strip().lower()
        if engine == "default":
            engine = "cube" if dtype in spec["cube_peaks_tflops"] else "vector"
        if engine not in ("cube", "vector") or dtype not in spec[f"{engine}_peaks_tflops"]:
            raise ValueError(f"unsupported engine/dtype for {device}: {engine}/{dtype}")
        peak = spec[f"{engine}_peaks_tflops"][dtype] * 1000.0
        bandwidth = spec["memory_bandwidth_gbps"]
        intensity = ops / bytes_moved if bytes_moved else (math.inf if ops else 0.0)
        gflops, gbps = ops / (duration_ms * 1e6), bytes_moved / (duration_ms * 1e6)
        extra = {}
        if actual_ops is not None:
            _nonnegative(actual_ops, "actual_ops")
            extra["actual_gflops"] = actual_ops / (duration_ms * 1e6)
        if layer_bytes is not None:
            if not isinstance(layer_bytes, dict):
                raise ValueError("layer_bytes must be an object")
            extra["layer_gbps"] = {layer: _nonnegative(count, layer) / (duration_ms * 1e6)
                                   for layer, count in layer_bytes.items()}
        return {**extra, "device": spec["device"], "dtype": dtype, "engine": engine, "nominal": spec["nominal"],
                "peak_gflops": peak, "memory_bandwidth_gbps": bandwidth, "arithmetic_intensity": intensity,
                "achieved_gflops": gflops, "achieved_gbps": gbps, "mfu_percent": 100 * gflops / peak,
                "bwu_percent": 100 * gbps / bandwidth,
                "bottleneck": "compute" if intensity >= peak / bandwidth else "memory"}


def _runtime():
    try:
        runtime = importlib.import_module("torch_npu")
        if runtime.npu.is_available():
            return runtime
    except Exception as exc:
        raise RuntimeError(f"torch_npu unavailable on this host: {exc}") from exc
    raise RuntimeError("Ascend NPU unavailable on this host")


class AscendMeasurementBackend:
    """timer_fn returns seconds. measure_fn(fn) runs one sample and returns milliseconds."""

    def __init__(self, *, sync_fn=None, timer_fn=None, measure_fn=None):
        self.sync_fn, self.timer_fn, self.measure_fn = sync_fn, timer_fn, measure_fn

    def synchronize(self):
        if self.sync_fn is not None:
            self.sync_fn()
        elif self.timer_fn is None and self.measure_fn is None:
            _runtime().npu.synchronize()

    def measure(self, fn, *, warmup=3, repeats=10, **options):
        if type(warmup) is not int or warmup < 0 or type(repeats) is not int or repeats < 1:
            raise ValueError("warmup and repeats must be integers with warmup >= 0 and repeats >= 1")
        timer = options.get("timer_fn", self.timer_fn)
        measure = options.get("measure_fn", self.measure_fn)
        sync = options.get("sync_fn", self.sync_fn)
        if sync is None:
            sync = _runtime().npu.synchronize if timer is None and measure is None else lambda: None
        timer = timer or time.perf_counter
        for _ in range(warmup):
            fn()
        sync()
        samples = []
        for _ in range(repeats):
            if measure is None:
                start = timer()
                fn()
                sync()
                elapsed = (timer() - start) * 1000
            else:
                elapsed = measure(fn)
            samples.append(_nonnegative(elapsed, "sample duration"))
        return {"backend": "ascend", "unit": "ms", "warmup": warmup, "repeats": repeats,
                "samples_ms": samples, "median_ms": statistics.median(samples),
                "mean_ms": statistics.mean(samples), "min_ms": min(samples), "max_ms": max(samples)}


def _mark_stamp(events):
    intervals = defaultdict(list)
    regions, points = defaultdict(lambda: defaultdict(list)), defaultdict(lambda: defaultdict(list))
    balance = Counter()
    warnings = set()
    for name, pipe, core, ts, dur, _ in events:
        if name == pipe:
            intervals[pipe, core].append((ts, ts + dur))
        marker = _STAMP.fullmatch(name)
        if not marker:
            continue
        tag = int(marker[2])
        if pipe in ("MTE1", "MTE2", "MTE3"):
            warnings.add(f"MTE pipe barrier warning: {name} on {pipe} inserts an implicit barrier")
        if marker[1] == "Region":
            regions[tag][pipe, core].append((ts, dur))
        elif tag < 0x400:
            points[tag, pipe][core].append(ts)
        elif 0x400 <= tag < 0x800 or 0xc00 <= tag < 0x1000:
            balance[tag & 0x3ff, pipe, core] += 1 if tag < 0x800 else -1
    for (tag, pipe, core), delta in balance.items():
        if delta:
            warnings.add(f"Unbalanced start/stop for tag {tag} on {core}/{pipe}")

    busy = defaultdict(list)
    for (pipe, core), spans in intervals.items():
        end, total = -math.inf, 0.0
        for start, stop in sorted(spans):
            total += max(0, stop - max(start, end))
            end = max(end, stop)
        busy[pipe].append(total)
    rows = []
    for tag, tracks in sorted(regions.items()):
        pipes = sorted({pipe for pipe, _ in tracks} - {"SCALAR"}) or ["SCALAR"]
        for pipe in pipes:
            durations, lags = [], []
            for (lane, core), spans in tracks.items():
                if lane != pipe:
                    continue
                durations.extend(dur for _, dur in spans)
                issues = sorted(tracks.get(("SCALAR", core), []))
                if pipe != "SCALAR" and len(issues) == len(spans):
                    deltas = [ex[0] - issue[0] for ex, issue in zip(sorted(spans), issues)]
                    if min(deltas) >= 0:
                        lags.extend(deltas)
            rows.append({"name": f"Region{tag}", "tag": tag, "exec_pipe": pipe, "count": len(durations),
                         "mean_us": statistics.mean(durations), "total_us": sum(durations),
                         "issue_to_exec_lag_mean_us": statistics.mean(lags) if lags else None})
    markers = []
    for (tag, pipe), tracks in sorted(points.items()):
        strides = [b - a for times in tracks.values() for a, b in pairwise(sorted(times))]
        markers.append({"name": f"MarkStamp{tag}", "tag": tag, "pipe": pipe,
                        "count": sum(map(len, tracks.values())),
                        "mean_stride_us": statistics.mean(strides) if strides else None})
    return {"kind": "mark_stamp", "regions": rows, "point_markers": markers, "warnings": sorted(warnings),
            "pipe_busy_summary": {pipe: {"cores_seen": len(times), "mean_busy_us": statistics.mean(times),
                                         "min_busy_us": min(times), "max_busy_us": max(times)}
                                  for pipe, times in sorted(busy.items())}}


def _is_wait(name):
    return name.upper().startswith(("WAIT_", "SYNC_ALL")) or "BARRIER" in name.upper()


def _instr_timeline(events):
    groups = defaultdict(list)
    for name, pipe, _, _, dur, args in events:
        if name.upper().startswith(("SET_FLAG", "SET_INTRA_BLOCK", "SET_CROSS_CORE")):
            continue
        frames = [Path(line.strip()).name for line in reversed(str(args.get("code") or "").splitlines())
                  if line.strip()]
        source = next((frame for ext in (".asc", ".cce", ".cpp", ".cu") for frame in frames
                       if frame.split(":")[0].lower().endswith(ext)), next(iter(frames), "<no-debug-info>"))
        groups[name, pipe, source].append(dur)
    waits, execs = [], []
    for (name, pipe, source), values in sorted(groups.items()):
        rows = waits if _is_wait(name) else execs
        rows.append({"name": name, "pipe": pipe, "source_loc": source, "count": len(values),
                     "total_us": sum(values), "mean_us": statistics.mean(values)})
    total_wait = sum(row["total_us"] for row in waits)
    for row in waits:
        row["share_of_total_wait_pct"] = 100 * row["total_us"] / total_wait if total_wait else 0.0
    for row in execs:
        row["share_of_total_wait_pct"] = 0.0
    for rows in (waits, execs):
        rows.sort(key=lambda row: -row["total_us"])
    return {"kind": "instr_timeline", "total_wait_us": total_wait, "top_waits": waits,
            "top_execs": execs}


def _chrome_trace(raw):
    records = raw.get("traceEvents") if isinstance(raw, dict) else raw
    if not isinstance(records, list):
        raise ValueError("expected a Chrome trace event list")
    stamps, instructions = [], []
    complete = 0
    for event in records:
        if not isinstance(event, dict) or not isinstance(event.get("ph"), str):
            raise ValueError("invalid Chrome trace event")
        if event["ph"] != "X":
            continue
        name, args = event.get("name"), event.get("args", {})
        if not isinstance(name, str) or not isinstance(args, dict):
            raise ValueError("invalid Chrome trace event name or args")
        ts, dur = event.get("ts"), event.get("dur")
        ts = _nonnegative(float(ts) if isinstance(ts, str) else ts, "ts")
        dur = _nonnegative(float(dur) if isinstance(dur, str) else dur, "dur")
        complete += 1
        pipe = str(event.get("tid", ""))
        row = (name, pipe, str(event.get("pid", "")), ts, dur, args)
        if _STAMP.fullmatch(name) or name == pipe:
            stamps.append(row)
        elif pipe in _PIPES or args.get("code") or _is_wait(name):
            instructions.append(row)
    if stamps and instructions:
        return {**_mark_stamp(stamps), **_instr_timeline(instructions), "kind": "mixed_timeline"}
    if stamps:
        return _mark_stamp(stamps)
    if instructions:
        return _instr_timeline(instructions)
    if not complete:
        raise ValueError("trace contains no complete events")
    hw = _classify_hardware_trace(raw)
    report = {"kind": "chrome_trace", "complete_events": complete}
    if hw["device_kernel_count"] or hw["unrecognized_tasks"] or hw["clock_mhz"]:
        report.update(
            device_kernel_count=hw["device_kernel_count"],
            device_kernel_sum_us=hw["device_kernel_sum_us"],
            device_kernel_busy_us=hw["device_kernel_busy_us"],
            recognized_tasks=hw["recognized_tasks"],
            known_non_compute_tasks=hw["known_non_compute_tasks"],
            unknown_hardware_tasks=hw["unknown_hardware_tasks"],
            unknown_hardware_us=hw["unknown_hardware_us"],
            unrecognized_tasks=hw["unrecognized_tasks"],
            hardware_kernels=hw["hardware_kernels"],
            hardware_events=hw["hardware_events"],
        )
        if hw["clock_mhz"] is not None:
            report["clock_mhz"] = hw["clock_mhz"]
    return report


class AscendProfileBackend:
    tables = ("OpBasicInfo.csv", "PipeUtilization.csv", "L2Cache.csv", "ArithmeticUtilization.csv", "kernel_details.csv")

    def _artifacts(self, path):
        path = Path(path).resolve()
        if not path.exists():
            raise FileNotFoundError(path)
        if path.is_dir():
            runs = [d for d in path.glob("OPPROF_*") if d.is_dir()]
            if len(runs) > 1:
                raise ValueError("multiple OPPROF runs; select one directory")
            files = [d / name for d in [path, *runs] for name in (*self.tables, "trace.json", "trace.json.gz")
                     if (d / name).is_file()]
            if not files:
                # Native bench captures one trace per case under an evaluation id.
                batches = sorted(d for d in path.iterdir() if d.is_dir()
                                 and re.fullmatch(r"[0-9a-f]{32}", d.name))
                if len(batches) > 1:
                    raise ValueError("multiple benchmark captures; select one evaluation directory")
                batch = batches[0] if batches else path
                case_dirs = sorted(d for d in batch.iterdir() if d.is_dir() and d.name.isdigit())
                captured = [p for d in case_dirs for p in (d / "trace.json", d / "kernel_details.csv") if p.is_file()]
                if captured:
                    return captured
            if not files or len({p.name for p in files}) != len(files):
                raise ValueError("empty or ambiguous msprof directory")
            return files
        return [path]

    def parse_trace(self, path: Path, *, csv_page=None) -> dict[str, Any]:
        path = Path(path).resolve()
        report = {"backend": "ascend", "source": str(path)}
        if path.is_dir():
            return {**report, "kind": "msprof_directory", "files": {
                str(p.relative_to(path)) if p.parent.name.isdigit() else p.name: self.parse_trace(p, csv_page=csv_page) for p in self._artifacts(path)}}
        try:
            if path.name in self.tables:
                with path.open(encoding="utf-8-sig", newline="") as stream:
                    reader = csv.reader(stream, strict=True)
                    fields = next(reader, [])
                    # msprof may terminate every line, including the header, with a comma.
                    trailing = fields[-1:] == [""]
                    if trailing:
                        fields.pop()
                    if not fields or not all(fields) or len(set(fields)) != len(fields):
                        raise ValueError(f"invalid CSV header in {path}")
                    rows = []
                    count = 0
                    for values in reader:
                        if not values:
                            continue
                        if trailing and values[-1] == "" and len(values) == len(fields) + 1:
                            values.pop()
                        if len(values) != len(fields):
                            raise ValueError(f"malformed row {reader.line_num} in {path}")
                        if csv_page is None or csv_page[0] <= count < csv_page[1]:
                            rows.append(dict(zip(fields, values)))
                        count += 1
                    if not count:
                        raise ValueError(f"no CSV rows in {path}")
                    return {**report, "kind": "msprof_csv", "table": path.stem, "rows": rows,
                            **({"total": count} if csv_page is not None else {})}
            if path.name.endswith((".json", ".json.gz")):
                opener = gzip.open if path.suffix == ".gz" else open
                with opener(path, "rt", encoding="utf-8-sig") as stream:
                    return {**report, **_chrome_trace(json.load(stream))}
        except (csv.Error, gzip.BadGzipFile, EOFError, zlib.error) as exc:
            raise ValueError(f"malformed trace {path}: {exc}") from exc
        raise ValueError(f"unsupported trace format: {path}")

    def _views(self, path):
        views = {"summary": []}
        artifacts = self._artifacts(path)
        table_counts = Counter(a.stem for a in artifacts if a.name in self.tables)
        root = Path(path).resolve()
        for artifact in artifacts:
            source = str(artifact.relative_to(root)) if root.is_dir() else artifact.name
            if artifact.name in self.tables:
                view_name = artifact.stem if table_counts[artifact.stem] == 1 else f"{artifact.parent.name}/{artifact.stem}"
                views["summary"].append({"file": source, "kind": "msprof_csv", "view": view_name})
                views[view_name] = artifact
                continue
            data = self.parse_trace(artifact)
            summary = {"file": source, "kind": data["kind"]}
            for key in ("complete_events", "total_wait_us", "device_kernel_count", "device_kernel_sum_us",
                        "device_kernel_busy_us", "recognized_tasks", "known_non_compute_tasks",
                        "unknown_hardware_tasks", "unknown_hardware_us", "unrecognized_tasks", "clock_mhz"):
                if key in data:
                    summary[key] = data[key]
            views["summary"].append(summary)
            if data.get("hardware_kernels") or data.get("unrecognized_tasks"):
                for row in data.get("hardware_kernels", []):
                    views.setdefault("hardware_kernels", []).append(
                        {"section": "recognized", "value": row, "file": source}
                    )
                for task_type, count in sorted(data.get("unrecognized_tasks", {}).items()):
                    views.setdefault("hardware_kernels", []).append(
                        {"section": "unrecognized", "value": {"task_type": task_type, "count": count}, "file": source}
                    )
            for view, keys in (("mark_stamp", ("regions", "point_markers", "warnings", "pipe_busy_summary")),
                               ("instr_timeline", ("top_waits", "top_execs"))):
                for key in keys:
                    if key not in data:
                        continue
                    rows = data[key]
                    if isinstance(rows, dict):
                        rows = [{"pipe": pipe, **stats} for pipe, stats in rows.items()]
                    views.setdefault(view, []).extend({"section": key, "value": row, "file": source} for row in rows)
        return views

    def list_views(self, path):
        return list(self._views(path))

    def parse(self, path, *, view="summary", limit=20, offset=0):
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("invalid page bounds")
        views = self._views(path)
        if view not in views:
            raise ValueError(f"unknown view {view!r}; available: {list(views)}")
        rows = views[view]
        if isinstance(rows, Path):
            page = self.parse_trace(rows, csv_page=(offset, offset + limit))
            return {"view": view, "offset": offset, "total": page["total"], "rows": page["rows"]}
        return {"view": view, "offset": offset, "total": len(rows), "rows": rows[offset:offset + limit]}


class AscendTargetVerifier:
    def check_environment(self):
        env = {"ok": False, "python": platform.python_version(), "platform": platform.platform(),
               "torch_npu": False, "npu_available": False, "device_count": 0,
               "cann_home": os.getenv("ASCEND_HOME_PATH") or os.getenv("ASCEND_TOOLKIT_HOME"),
               "msprof_available": shutil.which("msprof") is not None, "reason": None}
        try:
            env["torch_npu"] = importlib.util.find_spec("torch_npu") is not None
            if not env["torch_npu"]:
                raise RuntimeError("torch_npu unavailable on this host")
            env["device_count"] = _runtime().npu.device_count()
            env["ok"] = env["npu_available"] = env["device_count"] > 0
            if not env["ok"]:
                env["reason"] = "No Ascend NPU devices found"
        except Exception as exc:
            env["reason"] = str(exc)
        return env

    def verify_output(self, actual, expected, *, rtol=1e-3, atol=1e-3):
        _nonnegative(rtol, "rtol")
        _nonnegative(atol, "atol")
        max_abs = max_rel = 0.0
        checked, reason = 0, None

        def unpack(value):
            if hasattr(value, "cpu"):
                value = value.cpu()
            return value.tolist() if hasattr(value, "tolist") else value

        def compare(a, b):
            nonlocal max_abs, max_rel, checked, reason
            a, b = unpack(a), unpack(b)
            if isinstance(a, dict) and isinstance(b, dict) and a.keys() == b.keys():
                for key in b:
                    compare(a[key], b[key])
            elif isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)) and len(a) == len(b):
                for left, right in zip(a, b):
                    compare(left, right)
            elif type(a) in (int, float) and type(b) in (int, float):
                checked += 1
                if not (math.isfinite(a) and math.isfinite(b)):
                    max_abs = max_rel = math.inf
                    reason = reason or "non-finite value"
                    return
                error = abs(a - b)
                max_abs = max(max_abs, error)
                max_rel = max(max_rel, error / abs(b) if b else (math.inf if error else 0.0))
                if error > atol + rtol * abs(b):
                    reason = reason or "tolerance exceeded"
            else:
                reason = reason or "shape, keys, or scalar type mismatch"

        compare(actual, expected)
        return {"ok": reason is None, "max_abs_err": max_abs, "max_rel_err": max_rel,
                "checked_elements": checked, "rtol": rtol, "atol": atol, "reason": reason}

    def check_no_aicpu_fallback(self, payload):
        if isinstance(payload, str):
            try:
                if Path(payload).is_file():
                    payload = Path(payload)
            except (ValueError, OSError):
                pass  # A log string need not be a valid filename.
        if isinstance(payload, Path):
            payload = payload.read_text(encoding="utf-8-sig")
        if not isinstance(payload, str):
            payload = json.dumps(payload, ensure_ascii=False)
        matches = re.findall(r"ai_?cpu(?:_(?:tf_|cust_)?kernels)?", payload, re.I)
        return {"ok": not matches, "aicpu_status": "detected" if matches else "not_used",
                "matches": matches, "reason": "AICPU fallback marker detected" if matches else None}


class AscendRuntime(AscendMeasurementBackend, AscendTargetVerifier):
    def __init__(self, *, catalog=None, **options):
        super().__init__(**options)
        self.catalog = catalog
        self._cache_buffer = None
        self._cache_key = None
        self._cache_oom = False

    def check_environment(self):
        env = super().check_environment()
        if env["ok"]:
            runtime = _runtime()
            env.update(device=runtime.npu.get_device_name(runtime.npu.current_device()),
                       runtime_version=getattr(runtime, "__version__", None))
            if "TILELANG_HARNESS_FLUSH_BYTES" in os.environ:
                env["flush_bytes"] = int(os.environ["TILELANG_HARNESS_FLUSH_BYTES"])
        return env

    def time_callable(self, fn):
        npu = _runtime().npu
        start, end = npu.Event(enable_timing=True), npu.Event(enable_timing=True)
        start.record()
        fn()
        end.record()
        end.synchronize()
        return start.elapsed_time(end)

    def _flush_size(self, npu, device):
        override = os.getenv("TILELANG_HARNESS_FLUSH_BYTES")
        if override is not None:
            if not override.isascii() or not override.isdecimal() or int(override) <= 0:
                raise ValueError("TILELANG_HARNESS_FLUSH_BYTES must be a positive byte count")
            return int(override), True
        probe = getattr(npu, "get_device_properties", None)
        try:
            props = probe(device) if probe else None
        except (NotImplementedError, AttributeError):
            props = None
        size = getattr(props, "L2_cache_size", None) or getattr(props, "l2_cache_size", None)
        if not size and self.catalog is not None:
            variant = self.catalog.variants.get(npu.get_device_name(device).lower())
            if variant:
                size = int(variant["raw_config"]["SoCInfo"]["l2_size"])
        if size and size > 0:
            return 2 * size, True
        # An eviction sweep is still useful on unknown SKUs. Its coverage is unverified.
        return 128 * 1024**2, False

    def flush_cache(self):
        npu = _runtime().npu
        device = npu.current_device()
        size, verified = self._flush_size(npu, device)
        key = (device, size)
        if self._cache_key != key:
            self._cache_buffer = None
            self._cache_oom = False
            self._cache_key = key
        if self._cache_oom:
            return False
        torch = importlib.import_module("torch")
        try:
            if self._cache_buffer is None:
                self._cache_buffer = torch.empty(size, dtype=torch.uint8, device="npu")
            self._cache_buffer.fill_(1)
            self.synchronize()
        except (MemoryError, RuntimeError) as exc:
            if not isinstance(exc, MemoryError) and "out of memory" not in str(exc).lower():
                raise
            self._cache_buffer = None
            self._cache_oom = True
            return False
        return verified

    def read_clocks_mhz(self):
        probe = getattr(_runtime().npu, "clock_rate", None)
        try:
            return probe() if callable(probe) else None
        except (RuntimeError, NotImplementedError):
            return None

    def _accepts_kwarg(self, fn, name):
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            return False
        return name in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())

    def _resolve_analyse_fn(self, profiler):
        fn = getattr(profiler, "analyse", None)
        if callable(fn):
            return fn
        sub = getattr(profiler, "profiler", None)
        fn = getattr(sub, "analyse", None)
        if callable(fn):
            return fn
        try:
            mod = importlib.import_module("torch_npu.profiler.profiler")
            fn = getattr(mod, "analyse", None)
            if callable(fn):
                return fn
        except Exception:
            pass
        return None

    def _build_profiler_options(self, profiler, stage, *, analyse_flag=True):
        options = {"activities": [profiler.ProfilerActivity.NPU]}
        handler = getattr(profiler, "tensorboard_trace_handler", None)
        if callable(handler):
            if not analyse_flag and self._accepts_kwarg(handler, "analyse_flag"):
                options["on_trace_ready"] = handler(stage, analyse_flag=False)
            else:
                options["on_trace_ready"] = handler(stage)
        if self._accepts_kwarg(profiler.profile, "schedule") and callable(getattr(profiler, "schedule", None)):
            options["schedule"] = profiler.schedule(wait=0, warmup=0, active=1, repeat=1)
        if (self._accepts_kwarg(profiler.profile, "experimental_config")
                and callable(getattr(profiler, "_ExperimentalConfig", None))):
            exp_kwargs = {}
            exp_cls = profiler._ExperimentalConfig
            level_enum = getattr(profiler, "ProfilerLevel", None)
            if level_enum is not None and hasattr(level_enum, "Level0") and self._accepts_kwarg(exp_cls, "profiler_level"):
                exp_kwargs["profiler_level"] = level_enum.Level0
            aic_enum = getattr(profiler, "AiCMetrics", None)
            if aic_enum is not None and hasattr(aic_enum, "AiCoreNone") and self._accepts_kwarg(exp_cls, "aic_metrics"):
                exp_kwargs["aic_metrics"] = aic_enum.AiCoreNone
            export_enum = getattr(profiler, "ExportType", None)
            if export_enum is not None and hasattr(export_enum, "Text") and self._accepts_kwarg(exp_cls, "export_type"):
                exp_kwargs["export_type"] = [export_enum.Text]
            if self._accepts_kwarg(exp_cls, "data_simplification"):
                exp_kwargs["data_simplification"] = True
            if exp_kwargs:
                try:
                    options["experimental_config"] = exp_cls(**exp_kwargs)
                except Exception:
                    pass
        return options

    def _extract_stage_artifacts(self, stage, out, prof=None):
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        trace = out / "trace.json"
        traces = [p for p in Path(stage).rglob("*.json") if p.name in {"trace_view.json", "trace.json"}]
        if not traces and prof is not None and callable(getattr(prof, "export_chrome_trace", None)):
            direct = Path(stage) / "export.json"
            prof.export_chrome_trace(str(direct))
            traces = [direct] if direct.is_file() else []
        if len(traces) != 1 or not traces[0].stat().st_size:
            raise RuntimeError("profiler did not produce one nonempty Chrome trace")
        traces[0].replace(trace)
        csvs = [p for p in Path(stage).rglob("kernel_details.csv") if p.is_file() and p.stat().st_size]
        if len(csvs) == 1:
            csvs[0].replace(out / "kernel_details.csv")
        return trace

    def _classify_and_build_fallback(self, raw, *, output_dir=None, failure_dir=None):
        info = _classify_hardware_trace(raw)
        fallback = self.check_no_aicpu_fallback([info["complete"], info["active_lanes"]])
        diag = {
            "recognized_tasks": info["recognized_tasks"],
            "known_non_compute_tasks": info["known_non_compute_tasks"],
            "unknown_hardware_tasks": info["unknown_hardware_tasks"],
            "unknown_hardware_us": info["unknown_hardware_us"],
            "unrecognized_tasks": info["unrecognized_tasks"],
            "kernel_count": info["device_kernel_count"],
            "kernel_sum_us": info["device_kernel_sum_us"],
            "kernel_busy_us": info["device_kernel_busy_us"],
            "kernels": info["hardware_kernels"][:20],
        }
        if not fallback["ok"]:
            saved = self._persist_failure_artifacts(output_dir, failure_dir) if output_dir else None
            return info, {**fallback, **diag, **({"trace": saved} if saved else {})}
        if info["device_kernel_count"] > 0:
            return info, {**fallback, **diag}
        saved = self._persist_failure_artifacts(output_dir, failure_dir) if output_dir else None
        return info, {
            "ok": False, "reason": "missing device kernel events", **diag,
            **({"trace": saved} if saved else {}),
        }

    def _build_device_kernel_sample(self, trace_path, *, save_dir=None, failure_dir=None):
        raw = json.loads(Path(trace_path).read_text(encoding="utf-8-sig"))
        info, fallback = self._classify_and_build_fallback(
            raw, output_dir=Path(trace_path).parent, failure_dir=failure_dir,
        )
        saved_trace = None
        if save_dir is not None:
            saved_trace = self._persist_failure_artifacts(Path(trace_path).parent, save_dir)
        busy_us = info["device_kernel_busy_us"]
        return {
            "duration_ms": (busy_us / 1000.0) if (info["device_kernel_count"] and busy_us > 0) else None,
            "busy_us": busy_us,
            "sum_us": info["device_kernel_sum_us"],
            "kernel_count": info["device_kernel_count"],
            "kernels": info["hardware_kernels"][:20],
            "recognized_tasks": info["recognized_tasks"],
            "known_non_compute_tasks": info["known_non_compute_tasks"],
            "unknown_hardware_tasks": info["unknown_hardware_tasks"],
            "unknown_hardware_us": info["unknown_hardware_us"],
            "unrecognized_tasks": info["unrecognized_tasks"],
            "clock_mhz": info["clock_mhz"]["median"] if info["clock_mhz"] else None,
            "fallback": fallback,
            **({"trace": saved_trace} if saved_trace else {}),
        }

    def measure_device_kernel(self, fn, *, save_dir=None, failure_dir=None, allow_invalid=False):
        with tempfile.TemporaryDirectory() as output:
            trace = self.capture_profile(fn, Path(output))
            sample = self._build_device_kernel_sample(trace, save_dir=save_dir, failure_dir=failure_dir)
        if not allow_invalid and sample["duration_ms"] is None:
            raise ValueError("no positive-duration device kernel events observed")
        return sample

    def measure_device_kernel_batch(self, specs, *, allow_invalid=False):
        """Capture multiple samples back-to-back on NPU, then parse offline in parallel when supported."""
        if not specs:
            return []
        use_deferred = "capture_profile" not in self.__dict__
        if use_deferred:
            try:
                runtime = _runtime()
                profiler = runtime.profiler
                handler = getattr(profiler, "tensorboard_trace_handler", None)
                analyse_fn = self._resolve_analyse_fn(profiler)
                use_deferred = (
                    callable(handler)
                    and self._accepts_kwarg(handler, "analyse_flag")
                    and callable(analyse_fn)
                )
            except Exception:
                use_deferred = False

        if not use_deferred:
            results = []
            for spec in specs:
                if callable(spec.get("before")):
                    spec["before"]()
                results.append(self.measure_device_kernel(
                    spec["fn"], save_dir=spec.get("save_dir"), failure_dir=spec.get("failure_dir"),
                    allow_invalid=allow_invalid,
                ))
            return results

        with tempfile.TemporaryDirectory(prefix="ascend_batch_prof_") as batch_root:
            batch_path = Path(batch_root)
            stages = []
            # Phase 1: fast back-to-back NPU capture (no blocking CANN parse between samples).
            for index, spec in enumerate(specs):
                if callable(spec.get("before")):
                    spec["before"]()
                stage = batch_path / f"stage_{index}"
                stage.mkdir(parents=True, exist_ok=True)
                options = self._build_profiler_options(profiler, str(stage), analyse_flag=False)
                with profiler.profile(**options) as prof:
                    spec["fn"]()
                    runtime.npu.synchronize()
                    if "schedule" in options and callable(getattr(prof, "step", None)):
                        prof.step()
                stages.append((stage, batch_path / f"out_{index}", spec))

            # Phase 2: parallel offline CPU parsing across captured raw directories.
            def _parse_one(item):
                stage, out_dir, spec = item
                analyse_fn(str(stage))
                trace = self._extract_stage_artifacts(stage, out_dir)
                sample = self._build_device_kernel_sample(
                    trace, save_dir=spec.get("save_dir"), failure_dir=spec.get("failure_dir"),
                )
                if not allow_invalid and sample["duration_ms"] is None:
                    raise ValueError("no positive-duration device kernel events observed")
                return sample

            workers = min(4, len(stages))
            if workers <= 1:
                return [_parse_one(item) for item in stages]
            with ThreadPoolExecutor(max_workers=workers) as pool:
                return list(pool.map(_parse_one, stages))

    def time_device_kernel(self, fn):
        return self.measure_device_kernel(fn)["duration_ms"]

    def _persist_failure_artifacts(self, output_dir, failure_dir):
        if failure_dir is None:
            return None
        dest = Path(failure_dir)
        dest.mkdir(parents=True, exist_ok=True)
        saved_trace = None
        for name in ("trace.json", "kernel_details.csv"):
            src = Path(output_dir) / name
            if src.is_file():
                target = dest / name
                shutil.copy2(src, target)
                if name == "trace.json":
                    saved_trace = str(target)
        return saved_trace

    def check_fallback(self, fn, *, failure_dir=None):
        with tempfile.TemporaryDirectory() as output:
            trace = self.capture_profile(fn, Path(output))
            raw = json.loads(trace.read_text(encoding="utf-8-sig"))
            _, report = self._classify_and_build_fallback(raw, output_dir=output, failure_dir=failure_dir)
            return report

    def capture_profile(self, fn, output_dir):
        runtime = _runtime()
        out = Path(output_dir) if output_dir is not None else Path(tempfile.mkdtemp(prefix="ascend_profile_"))
        out.mkdir(parents=True, exist_ok=True)
        profiler = runtime.profiler
        # Both exporters write to a fresh directory so a failed or silent export
        # cannot return a trace from a previous capture.
        with tempfile.TemporaryDirectory(dir=out) as stage:
            options = self._build_profiler_options(profiler, stage, analyse_flag=True)
            with profiler.profile(**options) as prof:
                fn()
                runtime.npu.synchronize()
                if "schedule" in options and callable(getattr(prof, "step", None)):
                    prof.step()
            return self._extract_stage_artifacts(stage, out, prof=prof)


class AscendTargetPlugin:
    def __init__(self, manifest):
        self.manifest, self.name = manifest, manifest.name
        self.hardware = AscendHardwareCatalog(manifest)
        self.runtime = AscendRuntime(catalog=self.hardware)
        self.parser = AscendProfileBackend()


def create_plugin(manifest: TargetManifest) -> AscendTargetPlugin:
    return AscendTargetPlugin(manifest)

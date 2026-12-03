import gzip
import json
import math
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from tilelang_harness import spi

ROOT = Path(__file__).resolve().parents[2]
PACK = ROOT / "targets/ascend"
DEVICE = "ascend950dt-36"


@pytest.fixture(scope="module")
def plugin():
    return spi.load_target("ascend", ROOT / "targets", include_entry_points=False)


def test_spi_and_lazy_load(plugin):
    for obj, protocol in [(plugin, spi.TargetPlugin), (plugin.hardware, spi.HardwareCatalog),
                          (plugin.runtime, spi.DeviceRuntimeHooks), (plugin.parser, spi.ProfileParser)]:
        assert isinstance(obj, protocol)
    assert plugin.manifest.root == PACK and plugin.name == "ascend"
    assert set(plugin.manifest.capabilities) == {"runtime", "profile_parse", "roofline", "knowledge"}
    probe = """
import sys
from tilelang_harness import spi
class NoVendorImport:
    def find_spec(self, fullname, *args):
        if fullname in ('torch', 'torch_npu'):
            raise AssertionError(fullname)
sys.meta_path.insert(0, NoVendorImport())
plugin = spi.load_target('ascend')
assert plugin.hardware.list_devices()
assert 'torch_npu' not in sys.modules and 'torch' not in sys.modules
"""
    subprocess.run([sys.executable, "-c", probe], check=True,
                   env={**os.environ, "PYTHONPATH": str(ROOT / "python"),
                        "TILELANG_HARNESS_TARGETS_DIR": str(PACK.parent)})


def test_catalog(plugin):
    hw = plugin.hardware
    assert hw.list_devices() == ["ascend950dt-28", "ascend950dt-32", DEVICE, "ascend950pr-28",
                                 "ascend950pr-32"]
    spec = hw.get_device(DEVICE.upper())
    assert spec["cube_peaks_tflops"]["bf16"] == 486 and spec["vector_peaks_tflops"]["fp32"] == 30
    assert spec["family"] == "950dt" and spec["peak_source"] and spec["nominal"]
    for alias in ("Ascend950DT_9591", "ascend950DT_9591.INI"):
        sku = hw.get_device(alias)
        assert sku["device"] == DEVICE and sku["aic_cores"] == 36 and sku["aiv_cores"] == 72
        assert sku["raw_config"]["SoCInfo"]["cube_core_cnt"] == "36"
        assert sku["memory_bandwidth_gbps"] == 4000
    for key, bw in (("Ascend950PR_957b", 1400), ("ascend950pr-28", 1600), ("Ascend950PR_9579", 1600)):
        assert hw.get_device(key)["memory_bandwidth_gbps"] == bw
    assert hw.get_device("Ascend950DT_950x")["cube_peaks_tflops"] == {}
    with pytest.raises(ValueError, match="unknown"):
        hw.get_device("Ascend950DT_9999")


def test_verified_sku_bandwidth(plugin, tmp_path):
    directory = tmp_path / "custom"
    directory.mkdir()
    (directory / "peaks.json").write_bytes((PACK / "hardware/peaks.json").read_bytes())
    catalog = json.loads((PACK / "hardware/hardware.json").read_bytes())
    variant = next(v for v in catalog["variants"] if v["config_file"] == "Ascend950PR_957b.ini")
    variant["verified_main_memory_bandwidth_gbps"] = 1234.5
    (directory / "hardware.json").write_text(json.dumps(catalog))
    hardware = type(plugin.hardware)(replace(plugin.manifest, root=tmp_path, hardware_catalog="custom"))
    r = hardware.compute_roofline(device="Ascend950PR_957b", ops=1, bytes_moved=1, duration_ms=1)
    assert r["memory_bandwidth_gbps"] == 1234.5 and r["nominal"] is False


@pytest.mark.parametrize("dtype,engine,selected,peak,traffic,bound", [
    ("fp16", "default", "cube", 486000, 100, "compute"),
    ("BF16", "CUBE", "cube", 486000, 1_000_000, "memory"),
    ("fp32", "default", "vector", 30000, 100, "compute"),
    ("fp16", "vector", "vector", 60000, 1_000_000, "memory"),
])
def test_roofline(plugin, dtype, engine, selected, peak, traffic, bound):
    r = plugin.hardware.compute_roofline(device="Ascend950DT_9591", ops=2_000_000, bytes_moved=traffic,
                                         duration_ms=2, dtype=dtype, engine=engine)
    assert r == {"device": DEVICE, "dtype": dtype.lower(), "engine": selected, "peak_gflops": peak,
                 "memory_bandwidth_gbps": 4000, "arithmetic_intensity": 2_000_000 / traffic,
                 "achieved_gflops": 1, "achieved_gbps": traffic / 2_000_000,
                 "mfu_percent": 100 / peak, "bwu_percent": 100 * (traffic / 2_000_000) / 4000,
                 "bottleneck": bound, "nominal": True}


def test_roofline_boundaries(plugin):
    roofline = plugin.hardware.compute_roofline
    args = dict(device=DEVICE, ops=0, bytes_moved=0, duration_ms=1)
    assert roofline(**args)["arithmetic_intensity"] == 0
    assert roofline(**{**args, "ops": 1})["arithmetic_intensity"] == math.inf
    for key in ("ops", "bytes_moved", "duration_ms"):
        for value in (-1, True, "3", math.inf, math.nan):
            with pytest.raises(ValueError):
                roofline(**{**args, key: value})
    for patch in ({"duration_ms": 0}, {"engine": "warp"}, {"engine": "cube", "dtype": "fp32"},
                  {"dtype": "fp64"}, {"device": "Ascend950DT_950x"}):
        with pytest.raises(ValueError):
            roofline(**{**args, **patch})


def event(name, pipe, ts, dur=0, *, core="core0", **args):
    return dict(ph="X", pid=core, tid=pipe, ts=ts, dur=dur, name=name, args=args)


def test_msprof_tables_and_directory(plugin, tmp_path):
    run = tmp_path / "OPPROF_0"
    run.mkdir()
    tables = {"OpBasicInfo": ("Op Name", "Task Duration(us)", "matmul,packed", "2.0"),
              "PipeUtilization": ("block_id", "aic_cube_ratio", "0", "0.80"),
              "L2Cache": ("block_id", "aic_read_hit_rate(%)", "1", "90"),
              "ArithmeticUtilization": ("block_id", "aiv_vec_ratio", "1", "NA")}
    expected = {}
    for name, (col1, col2, value1, value2) in tables.items():
        path = run / f"{name}.csv"
        # The vendor exporter writes a BOM and may leave a trailing delimiter.
        end = "," if name != "L2Cache" else ""
        path.write_text(f'{col1},{col2}{end}\n"{value1}",{value2}{end}\n', encoding="utf-8-sig")
        row = plugin.parser.parse_trace(path)
        assert row == {"backend": "ascend", "source": str(path), "kind": "msprof_csv", "table": name,
                       "rows": [{col1: value1, col2: value2}]}
        expected[path.name] = row
    trace = run / "trace.json"
    trace.write_text(json.dumps([event("Region1", "VECTOR", 0, 1)]))
    expected[trace.name] = plugin.parser.parse_trace(trace)
    for directory in (tmp_path, run):
        assert plugin.parser.parse_trace(directory) == {
            "backend": "ascend", "kind": "msprof_directory", "source": str(directory), "files": expected}
    (tmp_path / "OPPROF_1").mkdir()
    with pytest.raises(ValueError, match="multiple"):
        plugin.parser.parse_trace(tmp_path)


@pytest.mark.parametrize("compressed", [False, True])
def test_mark_stamp(plugin, tmp_path, compressed):
    events = [event("CUBE", "CUBE", 1, 3), event("CUBE", "CUBE", 2, 4),
              event("CUBE", "CUBE", 2, 1, core="core1"),
              event("Region3", "SCALAR", 0, 1), event("Region3", "CUBE", 1, 3),
              event("Region3", "SCALAR", 10, 1), event("Region3", "CUBE", 13, 5),
              event("MarkStamp7", "SCALAR", 8), event("MarkStamp7", "SCALAR", 5),
              event("MarkStamp7", "SCALAR", 60, core="core1"),
              event("MarkStamp1027", "MTE2", 0), event("MarkStamp3075", "MTE2", 2, core="core1")]
    raw = json.dumps(events if compressed else {"traceEvents": events}).encode()
    path = tmp_path / ("trace.json.gz" if compressed else "trace.json")
    path.write_bytes(gzip.compress(raw) if compressed else raw)
    r = plugin.parser.parse_trace(path)
    assert r["kind"] == "mark_stamp" and r["backend"] == "ascend" and r["source"] == str(path)
    assert r["pipe_busy_summary"]["CUBE"] == {"cores_seen": 2, "mean_busy_us": 3, "min_busy_us": 1,
                                              "max_busy_us": 5}
    assert r["regions"] == [{"tag": 3, "name": "Region3", "exec_pipe": "CUBE", "count": 2,
                              "total_us": 8, "mean_us": 4, "issue_to_exec_lag_mean_us": 2}]
    assert r["point_markers"] == [{"name": "MarkStamp7", "tag": 7, "pipe": "SCALAR", "count": 3,
                                    "mean_stride_us": 3}]
    assert any("MTE pipe barrier" in w for w in r["warnings"])
    assert any("Unbalanced start/stop" in w for w in r["warnings"])


def test_instr_timeline(plugin, tmp_path):
    trace = tmp_path / "trace.json"
    header = "include/sync.h:4"
    events = [event("WAIT_FLAG", "MTE2", 0, 1, code=f"{header}\nkernel.asc:8"),
              event("WAIT_FLAG", "MTE2", 2, 3, core="core1", code=f"kernel.asc:8\n{header}"),
              event("WAIT_FLAG", "MTE2", 7, 1, code="kernel.asc:9"),
              event("BARRIER", "SCALAR", 1, 1), event("SYNC_ALL", "SCALAR", 3, 2),
              event("MMAD", "CUBE", 2, 7, code="matmul.asc:13"), event("SET_FLAG", "CUBE", 9, 1)]
    trace.write_text(json.dumps(events))
    r = plugin.parser.parse_trace(trace)
    assert r["kind"] == "instr_timeline" and r["total_wait_us"] == 8
    assert len(r["top_waits"]) == 4 and r["top_waits"][0] == {
        "name": "WAIT_FLAG", "pipe": "MTE2", "source_loc": "kernel.asc:8", "count": 2,
        "total_us": 4, "mean_us": 2, "share_of_total_wait_pct": 50}
    assert [row["source_loc"] for row in r["top_execs"]] == ["matmul.asc:13"]
    trace.write_text(json.dumps([*events, event("Region4", "CUBE", "2", "7")]))
    mixed = plugin.parser.parse_trace(trace)
    assert mixed["kind"] == "mixed_timeline" and mixed["top_waits"] == r["top_waits"]
    assert mixed["regions"][0]["total_us"] == 7 and mixed["top_execs"] == r["top_execs"]


def test_bad_profiles(plugin, tmp_path):
    parse = plugin.parser.parse_trace
    with pytest.raises(FileNotFoundError):
        parse(tmp_path / "missing.json")
    with pytest.raises(ValueError):
        parse(tmp_path)
    for name, data in (("bad.txt", b"text"), ("trace.json.gz", b"not gzip"),
                       ("trace.json", b"{"), ("trace.json", b"{}"), ("trace.json", b"[null]"),
                       ("trace.json", b'[{"ph":"X","name":"MMAD","dur":1}]'),
                       ("PipeUtilization.csv", b""), ("PipeUtilization.csv", b"a,b\n1,2,3"),
                       ("L2Cache.csv", b'a,b\n"unclosed,0')):
        path = tmp_path / name
        path.write_bytes(data)
        with pytest.raises(ValueError):
            parse(path)


def test_offline_pages(plugin, tmp_path):
    path = tmp_path / "L2Cache.csv"
    path.write_text("index\n" + "\n".join(str(i) for i in range(25)))
    assert plugin.parser.list_views(path) == ["summary", "L2Cache"]
    assert plugin.parser.parse(path, view="L2Cache", offset=20, limit=2)["rows"] == [
        {"index": "20"}, {"index": "21"}]


def test_bench_capture_directory(plugin, tmp_path):
    capture = tmp_path / "profile" / ("a" * 32) / "0"
    capture.mkdir(parents=True)
    (capture / "trace.json").write_text(json.dumps([event("MMAD", "CUBE", 0, 7, code="k.asc:1")]))
    page = plugin.parser.parse(tmp_path / "profile", view="instr_timeline")
    assert page["rows"][0]["value"]["name"] == "MMAD"
    assert page["rows"][0]["file"].endswith("0/trace.json")


def test_measurement_hooks(plugin):
    calls, ticks = [], iter([0, .125, 1, 1.25])
    sync = lambda: calls.append("sync")
    backend = type(plugin.runtime)(sync_fn=sync)
    backend.synchronize()
    report = backend.measure(lambda: calls.append("fn"), warmup=1, repeats=2, timer_fn=ticks.__next__)
    assert calls == ["sync", "fn", "sync", "fn", "sync", "fn", "sync"]
    assert report == {"backend": "ascend", "unit": "ms", "warmup": 1, "repeats": 2,
                      "samples_ms": [125, 250], "median_ms": 187.5, "mean_ms": 187.5,
                      "min_ms": 125, "max_ms": 250}
    assert plugin.runtime.measure(lambda: 4, warmup=0, repeats=1,
                                      measure_fn=lambda fn: fn())["samples_ms"] == [4]
    for opts in ({"warmup": True}, {"repeats": False}, {"warmup": -1}, {"repeats": 0}, {"repeats": 1.5}):
        with pytest.raises(ValueError):
            plugin.runtime.measure(lambda: None, **opts)


def test_no_runtime(plugin, monkeypatch):
    monkeypatch.setitem(sys.modules, "torch_npu", None)
    env = plugin.runtime.check_environment()
    assert env["torch_npu"] is env["npu_available"] is env["ok"] is False
    assert env["device_count"] == 0 and env["reason"] and env["platform"] and env["python"]
    assert "cann_home" in env and isinstance(env["msprof_available"], bool)
    for run in (plugin.runtime.synchronize, lambda: plugin.runtime.measure(lambda: None),
                lambda: plugin.runtime.capture_profile(lambda: None, None)):
        with pytest.raises(RuntimeError, match="torch_npu unavailable"):
            run()


def test_runtime_capture(plugin, monkeypatch, tmp_path):
    calls = []

    def export(path):
        calls.append("export")
        Path(path).write_text(json.dumps([event("MatMul", 1, "0", "5")]))

    @contextmanager
    def profile(*, activities):
        assert activities == ["NPU"]
        calls.append("start")
        yield SimpleNamespace(export_chrome_trace=export)
        calls.append("stop")

    runtime = SimpleNamespace(
        npu=SimpleNamespace(is_available=lambda: True, synchronize=lambda: calls.append("sync")),
        profiler=SimpleNamespace(profile=profile, ProfilerActivity=SimpleNamespace(NPU="NPU")),
    )
    monkeypatch.setitem(sys.modules, "torch_npu", runtime)
    report = plugin.parser.parse_trace(plugin.runtime.capture_profile(lambda: calls.append("fn"), tmp_path))
    assert calls == ["start", "fn", "sync", "stop", "export"]
    assert report["kind"] == "chrome_trace" and Path(report["source"]).is_file()
    calls.clear()
    measured = plugin.runtime.measure(lambda: calls.append("fn"), warmup=1, repeats=2)
    assert calls == ["fn", "sync", "fn", "sync", "fn", "sync"] and measured["min_ms"] >= 0


def test_output_verification(plugin):
    verify = plugin.runtime.verify_output
    tensor = SimpleNamespace(cpu=lambda: SimpleNamespace(tolist=lambda: [1, 1.5]))
    assert verify({"x": tensor}, {"x": (1, 2)}, atol=0.5) == {
        "ok": True, "checked_elements": 2, "max_abs_err": 0.5, "max_rel_err": 0.25,
        "rtol": 1e-3, "atol": 0.5, "reason": None}
    for a, b in [(tensor, [1, 2]), (math.nan, 1), (math.inf, math.inf), (True, 1),
                 ([[1], 2], [1, 2]), ([1], [1, 2]), ({"x": 1}, {"y": 1})]:
        r = verify(a, b)
        assert r["ok"] is False and r["reason"]
    assert verify(2, 0)["max_rel_err"] == math.inf
    with pytest.raises(ValueError):
        verify(1, 1, rtol=math.nan)


def test_fallback_detection(plugin, tmp_path):
    check = plugin.runtime.check_no_aicpu_fallback
    assert check(["MMAD", {"engine": "AICORE"}]) == {
        "ok": True, "aicpu_status": "not_used", "matches": [], "reason": None}
    text = "AICPU ai_cpu libaicpu_kernels.so AICPU_tf_kernels AICPU_CUST_KERNELS"
    path = tmp_path / "kernels.txt"
    path.write_text(text)
    for payload in (path, str(path), text, [{"tasks": [text]}]):
        r = check(payload)
        assert r["ok"] is False and r["aicpu_status"] == "detected" and r["reason"]
        assert [m.lower() for m in r["matches"]] == [
            "aicpu", "ai_cpu", "aicpu_kernels", "aicpu_tf_kernels", "aicpu_cust_kernels"]


def test_baselines():
    catalog = (PACK / "baselines.yaml").read_text()
    assert catalog.startswith("schema: tilelang-harness/baselines@1\ntarget: ascend\nrepositories:\n")
    entries = re.findall(r"  - name: (\S+)\n    url: (\S+)\n    category: (\S+)\n    scope: (.+)\n", catalog)
    expected = {"cann/ops-transformer", "cann/ops-nn", "cann/ops-math", "cann/ops-cv",
                "cann/ascend-transformer-boost", "cann/catlass", "sgl-project/sgl-kernel-npu",
                "vllm-project/vllm-ascend", "cann/cann-samples", "cann/asc-devkit"}
    assert len(entries) == len(expected) and {e[0] for e in entries} == expected
    for name, url, _, _ in entries:
        host = "gitcode.com" if name.startswith("cann/") else "github.com"
        assert url == f"https://{host}/{name}"


def test_knowledge_cards():
    root = PACK / "knowledge"
    cards = list(root.rglob("*.md"))
    assert {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_dir()} == {
        "patterns", "patterns/falsified"}
    assert {p.parent for p in cards} == {root / "patterns", root / "patterns/falsified"}
    for card in cards:
        layer = "falsified" if card.parent.name == "falsified" else "pattern"
        text = card.read_text(encoding="utf-8")
        assert "/home/" not in text and "/Users/" not in text and card.name != "INDEX.md"
        front = re.match(r"^---\n((?:[a-z_]+: [^\n]+\n)+)---\n", text)
        assert front, card
        fields = dict(line.split(": ", 1) for line in front[1].splitlines())
        assert fields["id"] == f"{layer}/{card.stem}" and fields["layer"] == layer
        assert fields["arch"] == "[Ascend950]" and fields["status"] == "active"
        for link in re.findall(r"\]\((?!https?://)([^)#]+)(?:#[^)]*)?\)", text):
            assert (card.parent / link).is_file(), (card, link)


def test_runtime_event_flush_and_clocks(plugin, monkeypatch):
    calls = []

    class Event:
        def __init__(self, *, enable_timing):
            assert enable_timing

        def record(self):
            calls.append("record")

        def synchronize(self):
            calls.append("end sync")

        def elapsed_time(self, end):
            return 0.125

    npu = SimpleNamespace(is_available=lambda: True, current_device=lambda: 0,
                          get_device_properties=lambda i: SimpleNamespace(l2_cache_size=32),
                          Event=Event, synchronize=lambda: calls.append("sync"))
    buffer = SimpleNamespace(device=SimpleNamespace(index=0), fill_=lambda _: calls.append("fill"))

    def allocate(size, **kwargs):
        assert size == 64 and kwargs == {"device": "npu", "dtype": "uint8"}
        calls.append("allocate")
        return buffer

    monkeypatch.setitem(sys.modules, "torch_npu", SimpleNamespace(npu=npu))
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(empty=allocate, uint8="uint8"))
    runtime = type(plugin.runtime)()
    assert runtime.flush_cache() and runtime.flush_cache()
    assert runtime.read_clocks_mhz() is None
    assert runtime.time_callable(lambda: calls.append("kernel")) == .125
    assert calls == ["allocate", "fill", "sync", "fill", "sync", "record", "kernel", "record", "end sync"]


@pytest.mark.parametrize("events,allowed", [
    ([], False), ([{"ph": "X", "cat": "kernel", "name": "MMAD"}], True),
    ([{"ph": "X", "cat": "kernel", "name": "AICPU"}], False)])
def test_fallback_requires_device_events(plugin, monkeypatch, events, allowed):
    def capture(fn, directory):
        path = directory / "trace.json"
        path.write_text(json.dumps({"traceEvents": events}))
        return path

    monkeypatch.setattr(plugin.runtime, "capture_profile", capture)
    assert plugin.runtime.check_fallback(lambda: None)["ok"] is allowed


def test_unknown_cache_and_override(plugin, monkeypatch):
    allocations = []
    buffer = SimpleNamespace(fill_=lambda value: None)
    npu = SimpleNamespace(is_available=lambda: True, current_device=lambda: 0,
                          get_device_name=lambda _: "other", synchronize=lambda: None)
    def allocate(size, **kwargs):
        allocations.append(size)
        if size == 1024:
            raise RuntimeError("NPU out of memory")
        return buffer
    monkeypatch.setitem(sys.modules, "torch_npu", SimpleNamespace(npu=npu))
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(empty=allocate, uint8="uint8"))
    runtime = type(plugin.runtime)(catalog=plugin.hardware)
    monkeypatch.delenv("TILELANG_HARNESS_FLUSH_BYTES", raising=False)
    assert runtime.flush_cache() is False and allocations == [128 * 1024**2]
    monkeypatch.setenv("TILELANG_HARNESS_FLUSH_BYTES", "512")
    assert runtime.flush_cache() and allocations[-1] == 512
    monkeypatch.setenv("TILELANG_HARNESS_FLUSH_BYTES", "1024")
    assert not runtime.flush_cache() and not runtime.flush_cache() and allocations.count(1024) == 1
    monkeypatch.setenv("TILELANG_HARNESS_FLUSH_BYTES", "-1")
    with pytest.raises(ValueError, match="positive"):
        runtime.flush_cache()


def test_profile_handler_and_fallback_categories(plugin, monkeypatch, tmp_path):
    events = [{"ph": "X", "cat": "AI_VECTOR_CORE", "name": "Mul"}]
    launches = []
    def handler(directory):
        def write(_prof):
            path = Path(directory) / "worker" / "ASCEND_PROFILER_OUTPUT"
            path.mkdir(parents=True)
            (path / "trace_view.json").write_text(json.dumps({"traceEvents": events}))
        return write
    @contextmanager
    def profile(*, activities, on_trace_ready):
        yield object()
        on_trace_ready(None)
    npu = SimpleNamespace(is_available=lambda: True, synchronize=lambda: None)
    profiler = SimpleNamespace(profile=profile, tensorboard_trace_handler=handler,
                               ProfilerActivity=SimpleNamespace(NPU="NPU"))
    monkeypatch.setitem(sys.modules, "torch_npu", SimpleNamespace(npu=npu, profiler=profiler))
    assert plugin.runtime.check_fallback(lambda: launches.append(1))["ok"]
    events[0]["cat"] = "ascend_hardware"
    events[0]["args"] = {"Task Type": "AI Core"}
    assert plugin.runtime.check_fallback(lambda: launches.append(1))["ok"]
    events[0]["args"] = {"Task Type": "DMA"}
    assert not plugin.runtime.check_fallback(lambda: launches.append(1))["ok"]
    events[0]["name"] = "aicpu"
    assert plugin.runtime.check_fallback(lambda: launches.append(1))["aicpu_status"] == "detected"
    assert launches == [1] * 4


def test_ascend_hardware_process_trace_without_cat_and_failure_preservation(plugin, monkeypatch, tmp_path):
    hw_pid, freq_pid, overlap_pid, cpu_pid = 153353664, 153353696, 153354208, 153353471
    metas = [
        {"ph": "M", "pid": hw_pid, "tid": 0, "name": "process_name", "args": {"name": "Ascend Hardware"}},
        {"ph": "M", "pid": hw_pid, "tid": 61, "name": "thread_name", "args": {"name": "Stream 61"}},
        {"ph": "M", "pid": freq_pid, "tid": 0, "name": "process_name", "args": {"name": "AI Core Freq"}},
        {"ph": "M", "pid": overlap_pid, "tid": 0, "name": "process_name", "args": {"name": "Overlap Analysis"}},
        {"ph": "M", "pid": cpu_pid, "tid": 1, "name": "thread_name", "args": {"name": "Thread 1"}},
    ]
    trace_events = [
        *metas,
        {"ph": "C", "pid": freq_pid, "tid": 0, "ts": "1796191613691367.615", "name": "AI Core Freq Die 0", "args": {"MHz": 1650}},
        {"ph": "X", "pid": hw_pid, "tid": 61, "ts": "1796191613733246.687", "dur": 50.557,
         "name": "kda_recurrence_kernel", "args": {"Task Type": "KERNEL_AIVEC"}},
        {"ph": "X", "pid": hw_pid, "tid": 61, "ts": "1796191613733300.000", "dur": 1.25,
         "name": "sdma_copy", "args": {"Task Type": "SDMA_SQE"}},
        {"ph": "X", "pid": overlap_pid, "tid": 0, "ts": "1796191613733246.687", "dur": 50.557,
         "name": "Computing", "args": {}},
    ]

    trace_path = tmp_path / "trace.json"
    trace_path.write_text(json.dumps(trace_events))
    assert plugin.parser.list_views(trace_path) == ["summary", "hardware_kernels"]
    summary = plugin.parser.parse(trace_path, view="summary")["rows"][0]
    assert summary["device_kernel_count"] == 1
    assert summary["device_kernel_sum_us"] == pytest.approx(50.557)
    assert summary["device_kernel_busy_us"] == pytest.approx(50.557)
    assert summary["recognized_tasks"] == {"KERNEL_AIVEC": 1}
    assert summary["unrecognized_tasks"] == {"SDMA_SQE": 1}
    assert summary["clock_mhz"]["median"] == 1650.0
    hw_rows = plugin.parser.parse(trace_path, view="hardware_kernels")["rows"]
    assert hw_rows[0] == {
        "section": "recognized",
        "value": {"name": "kda_recurrence_kernel", "task_type": "KERNEL_AIVEC", "count": 1,
                  "total_us": pytest.approx(50.557), "mean_us": pytest.approx(50.557)},
        "file": "trace.json",
    }
    assert hw_rows[1] == {"section": "unrecognized", "value": {"task_type": "SDMA_SQE", "count": 1}, "file": "trace.json"}

    current = [trace_events]

    def fake_capture(fn, directory):
        fn()
        path = Path(directory) / "trace.json"
        path.write_text(json.dumps(current[0]))
        return path

    monkeypatch.setattr(plugin.runtime, "capture_profile", fake_capture)
    ok_dir = tmp_path / "ok_fail_dir"
    passed = plugin.runtime.check_fallback(lambda: None, failure_dir=ok_dir)
    assert passed["ok"] and passed["recognized_tasks"] == {"KERNEL_AIVEC": 1}
    assert passed["unrecognized_tasks"] == {"SDMA_SQE": 1}
    assert not ok_dir.exists()
    assert plugin.runtime.time_device_kernel(lambda: None) == pytest.approx(0.050557)

    # Overlapping concurrent kernels use merged busy union, not double-counted sum.
    current[0] = [
        *metas,
        {"ph": "X", "pid": hw_pid, "tid": 61, "ts": "1796191613733246.000", "dur": 10.0,
         "name": "k1", "args": {"Task Type": "KERNEL_AIVEC"}},
        {"ph": "X", "pid": hw_pid, "tid": 62, "ts": "1796191613733250.000", "dur": 10.0,
         "name": "k2", "args": {"Task Type": "KERNEL_AICORE"}},
    ]
    assert plugin.runtime.time_device_kernel(lambda: None) == pytest.approx(0.014)

    # Failure cases: empty, CPU-only, SDMA-only, and AICPU all fail and preserve the raw trace.
    for slug, bad_events, expected_reason in [
        ("empty", [], "missing device kernel events"),
        ("cpu_only", [*metas, {"ph": "X", "pid": cpu_pid, "tid": 1, "ts": 1, "dur": 2, "name": "aten::mul", "args": {}}],
         "missing device kernel events"),
        ("sdma_only", [*metas, {"ph": "X", "pid": hw_pid, "tid": 61, "ts": 1, "dur": 2, "name": "sdma",
                                "args": {"Task Type": "SDMA_SQE"}}], "missing device kernel events"),
        ("aicpu", [*metas, {"ph": "X", "pid": hw_pid, "tid": 61, "ts": 1, "dur": 2, "name": "AICPU_op",
                            "args": {"Task Type": "AI_CPU"}}], "AICPU fallback marker detected"),
    ]:
        current[0] = bad_events
        fail_dir = tmp_path / f"fail_{slug}"
        res = plugin.runtime.check_fallback(lambda: None, failure_dir=fail_dir)
        assert res["ok"] is False and res["reason"] == expected_reason
        assert Path(res["trace"]).is_file() and Path(res["trace"]).parent == fail_dir
        if slug == "sdma_only":
            assert res["unrecognized_tasks"] == {"SDMA_SQE": 1}
        if slug != "aicpu":
            with pytest.raises(ValueError, match="no positive-duration"):
                plugin.runtime.time_device_kernel(lambda: None)


def test_capture_preserves_kernel_details_csv_and_multi_case_views(plugin, monkeypatch, tmp_path):
    csv_body = "Name,Type,Duration(us)\nkda_dma_state_kernel,AI_VECTOR_CORE,25.27\n"

    def handler(directory):
        def write(_prof):
            out = Path(directory) / "worker" / "ASCEND_PROFILER_OUTPUT"
            out.mkdir(parents=True)
            (out / "trace_view.json").write_text(json.dumps([
                {"ph": "M", "pid": 1, "tid": 0, "name": "process_name", "args": {"name": "Ascend Hardware"}},
                {"ph": "X", "pid": 1, "tid": 1, "ts": 0, "dur": 25.27, "name": "kda_dma_state_kernel",
                 "args": {"Task Type": "AI_VECTOR_CORE"}},
            ]))
            (out / "kernel_details.csv").write_text(csv_body)
        return write

    @contextmanager
    def profile(*, activities, on_trace_ready):
        yield object()
        on_trace_ready(None)

    npu = SimpleNamespace(is_available=lambda: True, synchronize=lambda: None)
    profiler = SimpleNamespace(profile=profile, tensorboard_trace_handler=handler,
                               ProfilerActivity=SimpleNamespace(NPU="NPU"))
    monkeypatch.setitem(sys.modules, "torch_npu", SimpleNamespace(npu=npu, profiler=profiler))

    batch = tmp_path / "profile" / ("b" * 32)
    for idx in ("0", "1"):
        trace = plugin.runtime.capture_profile(lambda: None, batch / idx)
        assert trace.is_file() and (batch / idx / "kernel_details.csv").is_file()

    views = plugin.parser.list_views(tmp_path / "profile")
    assert set(views) == {"summary", "hardware_kernels", "0/kernel_details", "1/kernel_details"}
    row = plugin.parser.parse(tmp_path / "profile", view="0/kernel_details")["rows"][0]
    assert row["Name"] == "kda_dma_state_kernel" and row["Duration(us)"] == "25.27"


def test_three_bucket_unknown_hardware_tasks_and_deferred_batch_analyse(plugin, monkeypatch, tmp_path):
    hw_pid, freq_pid = 100, 101
    mixed_events = [
        {"ph": "M", "pid": hw_pid, "tid": 0, "name": "process_name", "args": {"name": "Ascend Hardware"}},
        {"ph": "M", "pid": freq_pid, "tid": 0, "name": "process_name", "args": {"name": "AI Core Freq"}},
        {"ph": "C", "pid": freq_pid, "tid": 0, "ts": "10", "name": "AI Core Freq Die 0", "args": {"MHz": 1650}},
        {"ph": "X", "pid": hw_pid, "tid": 1, "ts": "100.0", "dur": 50.557,
         "name": "kda_kernel", "args": {"Task Type": "KERNEL_AIVEC"}},
        {"ph": "X", "pid": hw_pid, "tid": 1, "ts": "160.0", "dur": 2.5,
         "name": "sdma", "args": {"Task Type": "SDMA_SQE"}},
        {"ph": "X", "pid": hw_pid, "tid": 1, "ts": "200.0", "dur": 100.0,
         "name": "future_op", "args": {"Task Type": "UNKNOWN_ENGINE_FOR_TEST"}},
    ]
    trace_file = tmp_path / "mixed.json"
    trace_file.write_text(json.dumps(mixed_events))
    summary = plugin.parser.parse(trace_file, view="summary")["rows"][0]
    assert summary["recognized_tasks"] == {"KERNEL_AIVEC": 1}
    assert summary["known_non_compute_tasks"] == {"SDMA_SQE": 1}
    assert summary["unknown_hardware_tasks"] == {"UNKNOWN_ENGINE_FOR_TEST": 1}
    assert summary["unknown_hardware_us"] == pytest.approx(100.0)

    # Verify deferred batch capture decouples fast NPU execution from offline analyse().
    timeline = []

    def handler(directory, analyse_flag=True):
        def write(_prof):
            timeline.append(("capture_raw", Path(directory).name, analyse_flag))
            raw_dir = Path(directory) / "raw_ascend_pt"
            raw_dir.mkdir(parents=True, exist_ok=True)
            (raw_dir / "pending.flag").write_text("raw")
        return write

    def analyse(directory):
        timeline.append(("analyse", Path(directory).name))
        out = Path(directory) / "ASCEND_PROFILER_OUTPUT"
        out.mkdir(parents=True, exist_ok=True)
        (out / "trace_view.json").write_text(json.dumps(mixed_events))
        (out / "kernel_details.csv").write_text("Name,Duration(us)\nkda_kernel,50.557\n")

    class ProfCtx:
        def __init__(self, *, activities, on_trace_ready, schedule=None, experimental_config=None):
            assert activities == ["NPU"] and schedule == ("sched", 0, 0, 1, 1)
            assert experimental_config == {"profiler_level": "L0", "aic_metrics": "NONE",
                                           "export_type": ["TEXT"], "data_simplification": True}
            self._ready = on_trace_ready

        def step(self):
            timeline.append(("step",))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self._ready(self)

    profiler = SimpleNamespace(
        profile=ProfCtx,
        tensorboard_trace_handler=handler,
        analyse=analyse,
        schedule=lambda *, wait, warmup, active, repeat: ("sched", wait, warmup, active, repeat),
        _ExperimentalConfig=lambda **kw: kw,
        ProfilerActivity=SimpleNamespace(NPU="NPU"),
        ProfilerLevel=SimpleNamespace(Level0="L0"),
        AiCMetrics=SimpleNamespace(AiCoreNone="NONE"),
        ExportType=SimpleNamespace(Text="TEXT"),
    )
    npu = SimpleNamespace(is_available=lambda: True, synchronize=lambda: None)
    monkeypatch.setitem(sys.modules, "torch_npu", SimpleNamespace(npu=npu, profiler=profiler))

    rt = type(plugin.runtime)(catalog=plugin.hardware)
    saved_dir = tmp_path / "saved_profile"
    samples = rt.measure_device_kernel_batch([
        {"fn": lambda: timeline.append(("run", 0)), "before": lambda: timeline.append(("before", 0)), "save_dir": saved_dir},
        {"fn": lambda: timeline.append(("run", 1)), "before": lambda: timeline.append(("before", 1))},
    ])
    assert len(samples) == 2
    # All raw NPU captures must complete BEFORE any offline analyse() begins.
    capture_positions = [i for i, ev in enumerate(timeline) if ev[0] == "capture_raw"]
    analyse_positions = [i for i, ev in enumerate(timeline) if ev[0] == "analyse"]
    assert max(capture_positions) < min(analyse_positions)
    assert samples[0]["duration_ms"] == pytest.approx(0.050557)
    assert samples[0]["clock_mhz"] == 1650.0
    assert samples[0]["unknown_hardware_tasks"] == {"UNKNOWN_ENGINE_FOR_TEST": 1}
    assert samples[0]["unknown_hardware_us"] == pytest.approx(100.0)
    assert (saved_dir / "trace.json").is_file() and (saved_dir / "kernel_details.csv").is_file()

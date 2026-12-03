---
name: tilelang-optimize
description: Define, measure and optimize a TileLang kernel with a frozen exam and offline hardware analysis.
---

# TileLang Optimize

## Define

Before freezing `.tilelang-harness/<project>/spec.json`, inspect how input shapes change the workload's **execution regime** (see `core/foundations/shape-regimes.md`): dominant bottleneck (launch, memory-BW, or compute), outer parallelism relative to compute units, operand/state reuse lifetime, and tail alignment.

- **Regime organization (soft guidance)**: Keep one public API and independent oracle. If cases share a dispatch entry or closely related schedules, tag each case with a free-form `"group"` name in `spec.json` (any descriptive label, e.g. `"small_m"`, `"decode"`, `"prefill"`, `"tail"` — not restricted to fixed names). If 2+ regimes need fundamentally different algorithms or schedules, prefer **separate focused projects per regime** during exploration to avoid context switching and attention dilution, then assemble them behind a shape dispatcher in a unified integration exam.
- **Promotion metric**: Set `"promotion_metric"` in `spec.json` explicitly when needed:
  - `"event"` *(default)* for end-to-end eager invocation where host/launch overhead matters to the caller.
  - `"device_kernel"` when optimizing pure device execution (e.g. micro-kernels masked by host launch latency, graph-captured kernels, or C++ runtimes). Native `bench` automatically pairs `device_kernel` runs with lightweight unprofiled `event` samples, `kernel_count`, and per-kernel breakdowns (and supports optional `max_event_ms` / `max_event_ratio` guardrails) so multi-kernel launch regressions remain immediately visible.
- **External reservation guards**: When running inside an external device reservation whose validity receipt is finalized only after the job exits, set `TILELANG_HARNESS_DEFER_PROMOTION=1` (or `defer_promotion=True`) during `run_suite`, verify the receipt, and commit with `tilelang-harness promote --project NAME --run RUN`.
- Record shapes, dtypes, layouts, output initialization, required cases, weights, optional `group` tags, tolerances and timing boundaries in `spec.json`. Use the model's real initialization for partial or accumulating writes. A sentinel can expose missed writes in fully overwritten outputs.

## Freeze the baseline

Copy `templates/bench_template.py` and `templates/candidate.py` from this skill into the operator workspace. Adapt the exam's independent reference, case construction and comparator. Keep editable candidate code in separate files. For dynamic metadata, mutate the same buffer between launches and verify both results.

Use the operator's Python environment. Set `PYTHONDONTWRITEBYTECODE=1` and point `PYTHONPATH` to this installed skill's `runtime/python` directory (prepend it to any existing path). Run the copied script with `--project NAME --target TARGET --device DEVICE --freeze`. Freeze every source and configuration file that determines the exam, including imported helpers. The baseline records measured case times, `promotion_metric`, `clocks_verified` and SHA-256 digests.

## Iterate

Run the same script without `--freeze`. Each required accuracy check runs before timing. Use `--case NAME --profile` for a focused capture. A subset run supports timing and capture after all selected accuracy checks pass. Read `missing_cases`, `ineligible_reasons` and `clocks_verified` in the run record. AB/BA samples compare candidate and baseline in one batch. Cases can set `weight` (default 1), `group`, `max_ms` and `max_ratio`. Only a strictly faster weighted score with full coverage and passing constraints updates `best.json`; declared groups also track per-group winners in `group_best.json` so you can combine regime-specific winners behind one dispatcher.

Candidate fallback checks default to every selected case and preserve the raw trace on failure. For cheaper diagnostic runs set `check_fallback` in the spec to `once` or `off`. Formal comparisons need evidence for every case. The timed baseline uses the frozen benchmark's execution contract; set `check_baseline_fallback: true` to require the same device-only check when freezing it.

Change **one causal lever per round** (or explicitly flag coupled edits for later ablation). Before writing the first candidate or redesigning a kernel, consult installed target-specific authoring/generation skills and `tilelang-harness kb` hardware pattern cards so the implementation targets the hardware's primary compute and data-movement engines instead of defaulting to a generic thread-level fallback. Anchor each hypothesis in `tilelang-harness roofline` and query shared or target knowledge with `tilelang-harness kb`. Use the script's `--profile` flag for a separate capture and compare Event timing against `profile_summary` device kernel duration—divergence signals host/launch overhead rather than a kernel regression. Inspect saved captures with `tilelang-harness profile --target TARGET --path PATH --list-views`, then request the relevant view and page; when hardware pipe or source-line attribution is needed, use any installed target-specific profiling or simulation skills.

## Deliver

Report each required case (grouped by regime when applicable), including regressions, accuracy margins, `promotion_metric`, `clocks_verified`, device and toolchain, frozen baseline, candidate source identity and reproduction command. Link the run history. Use the distillation skill for reusable findings.

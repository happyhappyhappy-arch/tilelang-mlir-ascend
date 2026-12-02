---
name: tilelang-optimize
description: Define, measure and optimize a TileLang kernel with a frozen exam and offline hardware analysis.
---

# TileLang Optimize

## Define

Record shapes, dtypes, layouts, output initialization, required cases, weights, tolerances and timing boundaries in `.tilelang-harness/<project>/spec.json`. Use the model's real initialization for partial or accumulating writes. A sentinel can expose missed writes in fully overwritten outputs.

## Freeze the baseline

Copy `templates/bench_template.py` and `templates/candidate.py` from this skill into the operator workspace. Adapt the exam's independent reference, case construction and comparator. Keep editable candidate code in separate files. For dynamic metadata, mutate the same buffer between launches and verify both results.

Use the operator's Python environment. Set `PYTHONDONTWRITEBYTECODE=1` and point `PYTHONPATH` to this installed skill's `runtime/python` directory (prepend it to any existing path). Run the copied script with `--project NAME --target TARGET --device DEVICE --freeze`. Freeze every source and configuration file that determines the exam, including imported helpers. The baseline records measured case times and SHA-256 digests.

## Iterate

Run the same script without `--freeze`. Each required accuracy check runs before timing. Use `--case NAME --profile` for a focused capture. A subset run supports timing and capture after all selected accuracy checks pass. Read `missing_cases` and `ineligible_reasons` in the run record. AB/BA samples compare candidate and baseline in one batch. Cases can set `weight` (default 1), `max_ms` and `max_ratio`. Only a strictly faster weighted score with full coverage and passing constraints updates `best.json`.

Candidate fallback checks default to every selected case. For cheaper diagnostic runs set `check_fallback` in the spec to `once` or `off`. Formal comparisons need evidence for every case. The timed baseline uses the frozen benchmark's execution contract; set `check_baseline_fallback: true` to require the same device-only check when freezing it.

Anchor one hypothesis in `tilelang-harness roofline` and query shared or target knowledge with `tilelang-harness kb`. Use the script's `--profile` flag for a separate capture. Inspect it with `tilelang-harness profile --target TARGET --path PATH --list-views`, then request the relevant view and page.

## Deliver

Report each required case, including regressions, accuracy margins, device and toolchain, frozen baseline, candidate source identity and reproduction command. Link the run history. Use the distillation skill for reusable findings.

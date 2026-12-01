---
name: tilelang-optimize
description: Principle-driven TileLang kernel optimization loop backed by the five deterministic tl-harness CLI and MCP primitives (eval, profile, roofline, verify, kb).
---

# TileLang Optimize

Optimize kernels through falsifiable experiments, not guesswork. Keep changes small, verify correctness before timing, and let hardware measurements drive every edit. No upfront `project.json` or `.workspace/` ceremony is required—`tl-harness` automatically isolates logs under `.tilelang-harness/<project>/runs/<run-id>/history.jsonl`.

## Tool Primitives (CLI & Thin MCP)

Every command requires `--target <name>` and returns one JSON envelope `{"operation","target","ok","result","error"}`. Use either the CLI (`tl-harness` / `python -m tilelang_harness`) or the identical MCP tools (`tilelang_harness_*`):

| Goal | CLI (`tl-harness ...`) | MCP Tool |
| --- | --- | --- |
| Benchmark | `eval --target T --fn mod:fn [--warmup 3] [--repeats 10]` | `tilelang_harness_eval` |
| Profile | `profile --target T --fn mod:fn [--output-dir DIR]` | `tilelang_harness_profile` |
| Roofline | `roofline --target T --device ID --ops N --bytes-moved N --duration-ms MS [--dtype fp32] [--engine default]` | `tilelang_harness_roofline` |
| Verify | `verify --target T (--actual P --expected P [--rtol 1e-3] [--atol 1e-3] \| --env-only)` | `tilelang_harness_verify` |
| Knowledge | `kb --target T [--query TEXT] [--read CARD_ID] [--distill JSON_OR_@FILE] [--kb-backend SPEC] [--limit N]` | `tilelang_harness_kb` |

Scope runs with `--project SLUG` (`TILELANG_HARNESS_PROJECT`, default `_adhoc`) and `--run SLUG` (`TILELANG_HARNESS_RUN`, default per-process ID); override history with `--history PATH` (`TILELANG_HARNESS_HISTORY`) or disable it with `--no-history` (MCP `history: null`).

`kb` is a pluggable retrieval & distillation backend (`--kb-backend` or `TILELANG_HARNESS_KB_BACKEND`): `local` (default Markdown store), `pkg.mod:factory` / `path/to/plugin.py:factory` (custom RAG/vector DB/wiki), or `none` when using an external RAG/Wiki MCP server (see `docs/custom-kb.md`).

## Optimization Loop

1. **Ground first**: Run `verify --env-only`, query `kb` (or your attached external RAG/Wiki MCP if `kb` is `none`) for the operator family and target patterns/anti-patterns, and compute a baseline `roofline` to know whether you are compute- or memory-bound.
2. **Prove correctness before timing**: Compare against an independent FP32 reference via `verify`. Pre-fill output buffers with `NaN` sentinels to catch unwritten tiles, test non-aligned tails, and mutate dynamic mask/index tensors in place to catch stale metadata caches. Never benchmark a failing kernel.
3. **Measure & diagnose**: Benchmark baseline vs. candidate with `eval` (interleaved AB/BA in the same session, fixed warmup/repeats). Run `profile` and `roofline` to identify the dominant bottleneck (compute MFU, memory BWU, stalls, or synchronization).
4. **Iterate with one hypothesis at a time**: Make a single targeted edit (loop order, tiling, pipelining, memory staging, or fusion), re-verify, and re-measure. Drop changes that do not improve the real bottleneck; avoid micro-tweaks when MFU is far below roofline—rethink the schedule instead.
5. **Finish cleanly**: Report verified cases, tolerance margins, latency/MFU/BWU deltas, and reproduction commands. If you uncovered a reusable pattern or falsified a tempting dead end, optionally run `tilelang-distill` (or `tl-harness kb --distill`).

## Non-Negotiable Invariants

- Never skip `verify` or loosen tolerances to make a kernel pass.
- Never replace device execution with host/fallback shortcuts that change semantics or timing boundaries.
- Never extrapolate performance across different hardware SKUs, core counts, or unmeasured shapes.
- Never fabricate roofline ceilings or target capabilities—rely only on active target adapters (`tl-harness` rejects placeholder targets).

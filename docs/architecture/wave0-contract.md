# Wave 0 Contract

## 1. Three-Layer Architecture & One-Way Dependencies

| Layer | Responsibility | Allowed Dependencies |
| --- | --- | --- |
| 0 · Core toolkit | Deterministic `eval`, `profile`, `roofline`, `verify`, `kb` (CLI + Thin MCP) and isolated `.tilelang-harness/<project>/runs/<run-id>/history.jsonl` logging | Python >= 3.10 stdlib + public target SPI |
| 1 · Ultra-thin skill | 1–2 principle-driven skills (~40–60 lines) installed via `npx tilelang-harness` | Layer 0 CLI/MCP signatures & JSON schemas |
| 2 · Optional autopilot | Opt-in orchestration (`projectctl`, `search@2`, `scheduler`, `control`) under `python/tilelang_harness/autopilot/` sharing `.tilelang-harness/<project>/` | Layer 0 public operations |

**Hard boundaries:**
- Layer 0 MUST NEVER import Layer 2 or any vendor target (`ascend`, `cann`, `torch_npu`, `aicpu`, `msprof` = 0 hits in `python/tilelang_harness/`).
- No upfront `project.json`, `.workspace/` directory, or mandatory Markdown forms are required to use Layer 0; runtime outputs are auto-created lazily under `.tilelang-harness/<project>/` (Layer 2 keeps `--legacy` read support for `.workspace/`).
- Only `spi.load_target()` loads an explicitly selected adapter; filesystem discovery reads `target.json` without executing adapter code.
- Layer 2 is strictly opt-in; all 5 Layer 0 operations must run cleanly when `autopilot/` is absent or unused.

## 2. Frozen Wave 1 File Ownership

Each Wave 1 worker writes ONLY inside its exclusive scope (paths relative to repo root):

| Worker | Exclusive Write Scope | Deliverable |
| --- | --- | --- |
| `core-toolkit` | `python/tilelang_harness/core/`, `python/tilelang_harness/cli.py`, `python/tilelang_harness/__main__.py`, `python/tilelang_harness/mcp.py`, `pyproject.toml`, `tests/core/` | 5 primitives, `tl-harness` / `python -m tilelang_harness` CLI, thin MCP server, `history.jsonl` logger |
| `target-ascend` | `targets/ascend/`, `tests/targets/test_ascend*.py` | Ascend SPI adapter, `target.json`, hardware/peak catalogs, profiling parsers, knowledge cards, conformance tests |
| `layer2-autopilot` | `python/tilelang_harness/autopilot/`, `tests/autopilot/` | Isolated opt-in autopilot module migrated from legacy `projectctl`/`search@2`/`scheduler`/`control` |
| `dx-cli-docs` | `src/`, `bin/`, `package.json`, `assets/skills/tilelang-*/`, `docs/`, `README.md`, `tests/cli/` | 1–2 ultra-thin Layer 1 skills (~40–60 lines), `npx tilelang-harness` installer updates, user docs |
| `verifier` | Read-only (no edits) | Simplicity, zero-leakage, and contract audits; reports fixes directly to owning workers |

Wave 0 SPI (`python/tilelang_harness/spi/`), `targets/cpu/`, `targets/_template/`, and placeholder slots (`targets/cuda/`, `targets/rocm/`) are frozen for Wave 1. Do not delete legacy `assets/skills/` until Wave 1 integration explicitly retires them.

## 3. Frozen CLI & Thin MCP Signatures

Python Layer 0 CLI entry point is `tl-harness` (and `python -m tilelang_harness`), avoiding `$PATH` collision with the Node `npx tilelang-harness` installer. Each CLI flag maps to the same `snake_case` MCP argument (`-` -> `_`); file paths travel as strings.

Every command requires `--target NAME`, accepts optional `--project SLUG` (env `TILELANG_HARNESS_PROJECT`, default `_adhoc`) and `--run SLUG` (env `TILELANG_HARNESS_RUN`, default per-process ID e.g. `YYYYMMDDTHHMMSSZ-p<pid>`), and appends by default to `.tilelang-harness/<project>/runs/<run-id>/history.jsonl` (overridable via `--history PATH` or `TILELANG_HARNESS_HISTORY`; disable with `--no-history` / MCP `history: null`). `--fn` is an importable `module:callable` taking zero arguments.

| CLI Syntax (`tl-harness <verb> ...`) | MCP Tool | Canonical `result` Payload |
| --- | --- | --- |
| `eval --target NAME --fn REF [--warmup 3] [--repeats 10]` | `tilelang_harness_eval` | `{"backend":"cpu","unit":"ms","warmup":3,"repeats":10,"samples_ms":[...],"median_ms":...,"mean_ms":...,"min_ms":...,"max_ms":...}` |
| `profile --target NAME --fn REF [--output-dir DIR]` | `tilelang_harness_profile` | Backend profile report dict (e.g. `{"backend":"cpu","top_functions":[...]}`) |
| `roofline --target NAME --device ID --ops N --bytes-moved N --duration-ms MS [--dtype fp32] [--engine default]` | `tilelang_harness_roofline` | `{"device":...,"dtype":...,"engine":...,"arithmetic_intensity":...,"achieved_gflops":...,"achieved_gbps":...,"mfu_percent":...,"bwu_percent":...,"bottleneck":"compute"\|"memory","nominal":bool}` |
| `verify --target NAME (--actual PATH --expected PATH [--rtol 1e-3] [--atol 1e-3] \| --env-only)` | `tilelang_harness_verify` | Output check: `{"ok":bool,"max_abs_err":...,"max_rel_err":...,"checked_elements":N,"rtol":...,"atol":...,"reason":str\|null}` (or env check dict for `--env-only`) |
| `kb --target NAME [--query TEXT] [--read CARD_ID] [--distill JSON_OR_@FILE] [--kb-backend SPEC] [--limit N]` | `tilelang_harness_kb` | Retrieval: `{"backend":str,"paths":[...],"items":[...],"content":str\|null}` · Distill: `{"backend":str,"distilled":{...}}` (default `local` writes to `.tilelang-harness/<project>/kb-distilled/<target or core>/`) |

All 5 CLI commands and MCP tools emit the exact same single JSON envelope:

```json
{"operation":"kb","target":"cpu","ok":true,"result":{"paths":[],"content":null},"error":null}
```

- Execution/capability errors return `ok: false`, `result: null`, `error: "<message>"`, and non-zero CLI exit code.
- A completed `verify` comparison that fails tolerance keeps metrics in `result` with both `ok` flags `false` and `error: null`.
- Non-finite floats (`NaN`, `Inf`) serialize as JSON `null`.
- Thin MCP tools call the exact same Layer 0 functions and JSON encoder as the CLI (zero duplicate business logic).

## 4. Target Manifest (`tilelang-harness/target@1`)

`targets/<slug>/target.json` is a UTF-8 JSON object; unknown and duplicate keys are rejected.

| Field | Contract |
| --- | --- |
| `schema` | Required literal `"tilelang-harness/target@1"` |
| `name` | Required slug matching `^[a-z][a-z0-9_-]*$` |
| `display_name` | Required non-blank string |
| `status` | Required `"active"` or `"placeholder"` |
| `adapter` | Active: `"relative/file.py:factory"` (no `..`) or `"pkg.mod:factory"`. Placeholder: `null` or omitted. |
| `capabilities` | Optional array subset of `measure`, `profile`, `roofline`, `verify`, `knowledge` (deduped in order). |
| `hardware_catalog`, `knowledge_dir` | Optional relative path strings (resolved from manifest root) or `null`. |
| `description` | Optional string (default `""`). |

Directories starting with `_` (such as `targets/_template/`) are ignored by discovery. Filesystem targets take precedence over `tilelang_harness.targets` entry points. Loading a `placeholder` target raises `ValueError` without importing code.

## 5. Append-Only History (`tilelang-harness/history@1`)

UTF-8 JSON Lines written lazily to `.tilelang-harness/<project>/runs/<run-id>/history.jsonl` by default (preventing multi-operator and parallel-agent collisions without requiring upfront `init` or `project.json`). Append one record per completed invocation (including failures) unless disabled:

```json
{"schema":"tilelang-harness/history@1","timestamp":"2026-01-01T00:00:00Z","arguments":{"target":"cpu"},"response":{"operation":"kb","target":"cpu","ok":true,"result":{"paths":[],"content":null},"error":null}}
```

Required fields: `schema`, UTC RFC 3339 `timestamp`, canonical `arguments` (MCP snake_case names, excluding history path), and exact `response` envelope. Never rewrite prior lines; surface write failures to the caller.

## 6. Explicit Wave 1 Non-Goals (Anti-Bloat Guardrails)

- **No heavy dependencies in Layer 0**: Python >= 3.10 stdlib only; vendor SDKs live strictly inside `targets/<name>/`.
- **No abstraction bloat**: No custom exception trees, abstract base factory hierarchies, global singleton caches, thread locks, retry loops, or speculative state machines.
- **No fake GPU code**: Keep `targets/cuda/` and `targets/rocm/` strictly as `placeholder` slots; do NOT add unverified `ncu`/`rocprof` parsers or hallucinated peak tables.
- **No fat skills or MCP logic**: Layer 1 skills stay ~40–60 lines; MCP wrappers stay pure thin dispatchers over Layer 0.
- **No Layer 0 -> Layer 2 coupling**: Layer 0 never imports `autopilot/` and never requires `.workspace/` or Markdown task forms.
- **No uncoordinated breakage**: Preserve existing tests and workflows until explicitly retired after Wave 1 verification.

# TileLang Harness Architecture

This document defines the layered architecture, target SPI, pluggable knowledge backend, CLI/MCP protocol, and runtime layout of `tile-ai/tilelang-harness`.

See also: [Adding a Target](adding-a-target.md) · [Custom KB](custom-kb.md) · [Roadmap](ROADMAP.md)

---

## 1. Three-Layer Architecture & One-Way Dependencies

| Layer | Responsibility | Allowed Dependencies |
| --- | --- | --- |
| **0 · Core Toolkit** | Deterministic `eval`, `profile`, `roofline`, `verify`, `kb` (`tl-harness` CLI + Thin MCP) and isolated `.tilelang-harness/<project>/runs/<run-id>/history.jsonl` logging | Python >= 3.10 stdlib + Target SPI (`spi`) + Knowledge protocol (`kb`) |
| **1 · Ultra-Thin Skills** | Concise (~30–45 line) principle-driven skills (`tilelang-optimize`, `tilelang-distill`) installed via `npx` | Layer 0 CLI/MCP signatures & JSON envelopes |
| **2 · Optional Autopilot** | Opt-in multi-operator workflow orchestration (`projectctl`, `search@2`, `scheduler`, `control`) under `python/tilelang_harness/autopilot/` + `tilelang-autopilot` skill (`--with-autopilot`) | Layer 0 public operations & shared `.tilelang-harness/<project>/` runtime root |

**Hard boundaries:**
- **Zero vendor leakage in core**: `python/tilelang_harness/` and target-agnostic `knowledge/` MUST NEVER import vendor SDKs or hardcode hardware-specific assumptions. All device adapters, hardware catalogs, profilers, target skills, examples, and micro-architecture cards live inside `targets/<name>/`.
- **Zero ceremony by default**: Layer 0 requires no upfront `project.json` or mandatory Markdown forms; runtime outputs are created lazily under `.tilelang-harness/<project>/`.
- **Declarative discovery**: Target discovery reads `targets/<slug>/target.json` without executing adapter code. Only `spi.load_target(name)` imports an explicitly requested active adapter.
- **Strictly opt-in Layer 2**: Layer 0 MUST NEVER import `autopilot/`. All five Layer 0 primitives work identically when autopilot is unused.

---

## 2. Repository Layout

```text
python/tilelang_harness/
├── spi/           # TargetManifest, protocols, filesystem & entry-point discovery
├── core/          # Five deterministic operations + append-only history logger
├── kb/            # KnowledgeBackend protocol, LocalMarkdownKB, plugin registry
├── autopilot/     # Opt-in Layer 2 project/search/scheduler/control orchestration
├── cli.py         # `tl-harness` / `python -m tilelang_harness` entry point
└── mcp.py         # Thin stdio JSON-RPC 2.0 MCP server over Layer 0

targets/
├── cpu/           # Active zero-dependency reference & CI target
├── ascend/        # Active Huawei Ascend NPU target pack (adapter, hardware, knowledge, skills, examples)
├── cuda/          # Placeholder community slot
├── rocm/          # Placeholder community slot
└── _template/     # Starter scaffold (ignored by discovery)

knowledge/         # Target-agnostic foundations, operator-family playbooks, templates
assets/skills/     # Core Layer 1 skills (tilelang-optimize, tilelang-distill) + opt-in tilelang-autopilot
src/ & bin/        # Node.js `npx` multi-host skill installer & doctor CLI
docs/              # architecture.md, adding-a-target.md, custom-kb.md, ROADMAP.md
tests/             # Node CLI tests + Python core, kb, target conformance, and autopilot suites
```

---

## 3. Layer 0 CLI & Thin MCP Specification

The Python Layer 0 CLI entry point is `tl-harness` (also invocable as `python -m tilelang_harness`), avoiding `$PATH` collision with the Node `npx` installer (`tilelang-harness`). Start the stdio JSON-RPC 2.0 MCP server via `tl-harness mcp`.

Each CLI flag maps directly to its `snake_case` MCP argument (`-` -> `_`); file paths travel as strings. Every command requires `--target NAME`, accepts optional `--project SLUG` (`TILELANG_HARNESS_PROJECT`, default `_adhoc`) and `--run SLUG` (`TILELANG_HARNESS_RUN`, default per-process ID such as `YYYYMMDDTHHMMSSZ-p<pid>`), and appends by default to `.tilelang-harness/<project>/runs/<run-id>/history.jsonl` (overridable via `--history PATH` or `TILELANG_HARNESS_HISTORY`; disable with `--no-history` or MCP `history: null`). `--fn` is an importable `module:callable` taking zero arguments.

| CLI Syntax (`tl-harness <verb> ...`) | MCP Tool | Canonical `result` Payload |
| --- | --- | --- |
| `eval --target NAME --fn REF [--warmup 3] [--repeats 10]` | `tilelang_harness_eval` | `{"backend":"cpu","unit":"ms","warmup":3,"repeats":10,"samples_ms":[...],"median_ms":...,"mean_ms":...,"min_ms":...,"max_ms":...}` |
| `profile --target NAME --fn REF [--output-dir DIR]` | `tilelang_harness_profile` | Backend profile report dict (e.g. `{"backend":"cpu","top_functions":[...]}`) |
| `roofline --target NAME --device ID --ops N --bytes-moved N --duration-ms MS [--dtype fp32] [--engine default]` | `tilelang_harness_roofline` | `{"device":...,"dtype":...,"engine":...,"arithmetic_intensity":...,"achieved_gflops":...,"achieved_gbps":...,"mfu_percent":...,"bwu_percent":...,"bottleneck":"compute"\|"memory","nominal":bool}` |
| `verify --target NAME (--actual PATH --expected PATH [--rtol 1e-3] [--atol 1e-3] \| --env-only)` | `tilelang_harness_verify` | Output check: `{"ok":bool,"max_abs_err":...,"max_rel_err":...,"checked_elements":N,"rtol":...,"atol":...,"reason":str\|null}` (or env check dict for `--env-only`) |
| `kb --target NAME [--query TEXT] [--read CARD_ID] [--distill JSON_OR_@FILE] [--kb-backend SPEC] [--limit N]` | `tilelang_harness_kb` | Retrieval: `{"backend":str,"paths":[...],"items":[...],"content":str\|null}` · Distill: `{"backend":str,"distilled":{...}}` |

All five CLI commands and MCP tools emit the exact same single JSON envelope:

```json
{"operation":"kb","target":"cpu","ok":true,"result":{"backend":"local","paths":[],"items":[],"content":null},"error":null}
```

- Execution or capability errors return `ok: false`, `result: null`, `error: "<message>"`, and a non-zero CLI exit code.
- A completed `verify` comparison that fails tolerance preserves metrics in `result` with both `ok` flags set to `false` and `error: null`.
- Non-finite floats (`NaN`, `Inf`) serialize as JSON `null`.
- Thin MCP tools invoke the exact same Layer 0 functions and JSON encoder as the CLI (zero duplicated business logic).

---

## 4. Target Manifest & SPI (`tilelang-harness/target@1`)

Each backend is declared by `targets/<slug>/target.json` (UTF-8 JSON object; unknown and duplicate keys are rejected):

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

Discovery rules:
- Directories starting with `_` (such as `targets/_template/`) are ignored.
- Filesystem targets take precedence over `tilelang_harness.targets` Python entry points.
- Loading a `placeholder` target raises `ValueError` without importing code.
- Target packs may also bundle optional `skills/` (installed by `npx ... init --target <slug>`) and `examples/` directories alongside `adapter.py`, `hardware/`, and `knowledge/`. See [Adding a Target](adding-a-target.md) for the full SPI protocol table.

---

## 5. Pluggable Knowledge Backend (`tilelang_harness.kb`)

Knowledge retrieval and distillation are decoupled from storage behind the `KnowledgeBackend` protocol (`python/tilelang_harness/kb/protocol.py`), requiring only `search`, `read`, and `distill`:

- **Selection precedence**: `--kb-backend` (CLI) / `kb_backend` (MCP) → `TILELANG_HARNESS_KB_BACKEND` → `local`.
- **`local` (default)**: Scans target-agnostic `knowledge/` (`core/...`), the active target's `knowledge_dir` (`<target>/...`), and optional `TILELANG_HARNESS_KB_DIRS` (`extra/<idx>/...`) without executing adapter code. Distilled cards write lazily to `output_dir` / `TILELANG_HARNESS_KB_DISTILL_DIR` / `.tilelang-harness/<project>/kb-distilled/<target or core>/`.
- **Custom plugins**: Any `pkg.mod:factory`, `path/to/plugin.py:factory`, or `tilelang_harness.kb_backends` entry point returning a `KnowledgeBackend` (e.g., RAG, vector store, or team wiki).
- **`none`**: Cleanly disables the built-in KB when an external RAG or Wiki MCP server is attached.

See [Custom KB](custom-kb.md) for plugin examples and configuration.

---

## 6. Unified Runtime Root & Append-Only History (`tilelang-harness/history@1`)

All runtime artifacts default to a single project-scoped directory tree:

```text
.tilelang-harness/
└── <project>/                        # Defaults to `_adhoc`
    ├── runs/<run-id>/history.jsonl   # Append-only Layer 0 invocation log
    ├── kb-distilled/<scope>/         # Distilled local Markdown cards
    └── ...                           # Optional Layer 2 autopilot state
```

Every completed Layer 0 invocation (including failures) appends one UTF-8 JSON Line unless disabled:

```json
{"schema":"tilelang-harness/history@1","timestamp":"2026-01-01T00:00:00Z","arguments":{"target":"cpu"},"response":{"operation":"kb","target":"cpu","ok":true,"result":{"backend":"local","paths":[],"items":[],"content":null},"error":null}}
```

Required fields: `schema`, UTC RFC 3339 `timestamp`, canonical `arguments` (MCP `snake_case` names, excluding history path), and the exact `response` envelope. Prior lines are never rewritten, and write failures surface directly to the caller. Layer 2 retains `--legacy` read-only compatibility for pre-existing legacy workspace layouts without affecting Layer 0.

---

## 7. Design Guardrails

- **Stdlib-only Layer 0**: Zero third-party dependencies in `python/tilelang_harness/`; vendor SDKs stay strictly inside `targets/<name>/` behind lazy imports.
- **No abstraction bloat**: Avoid unnecessary exception hierarchies, abstract factory towers, global caches, or speculative state machines.
- **Honest hardware support**: Keep unverified targets (`cuda`, `rocm`) as `placeholder` slots until real hardware-verified adapters, peak tables, and conformance tests are contributed.
- **Ultra-thin skills & MCP dispatchers**: Keep skills concise and principle-driven (~30–45 lines); keep MCP wrappers thin over Layer 0 functions.

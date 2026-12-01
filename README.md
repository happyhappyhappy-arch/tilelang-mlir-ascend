<div align="center">

# TileLang Harness

**Lightweight, multi-backend kernel optimization toolkit and agent harness for [TileLang](https://github.com/tile-ai/tilelang).**

Five deterministic measurement primitives · Ultra-thin principle-driven agent skills · Pluggable hardware targets & KB · Optional autopilot.

[English](README.md) · [简体中文](README.zh-CN.md) · [Quick Start](#quick-start) · [Targets](#hardware-targets) · [Architecture](docs/architecture.md) · [Adding a Target](docs/adding-a-target.md) · [Custom KB](docs/custom-kb.md) · [Roadmap](docs/ROADMAP.md)

</div>

---

## Why TileLang Harness?

Strong coding agents do not need heavy state machines or bureaucratic checklists to optimize GPU/NPU kernels—they need **fast, honest hardware feedback** and **reusable micro-architecture knowledge**.

TileLang Harness separates kernel optimization into three cleanly layered pieces with strict one-way dependencies:

```text
Layer 2 · Optional Autopilot   python/tilelang_harness/autopilot/ + tilelang-autopilot skill (--with-autopilot)
          └─ Opt-in workflow orchestration for high-volume multi-operator pipelines.
Layer 1 · Ultra-Thin Skills    assets/skills/{tilelang-optimize,tilelang-distill} (installed via npx)
          └─ ~40-line principle-driven skills for Codex, Claude Code, Antigravity, and .agent.
Layer 0 · Core Toolkit         tl-harness CLI + Thin MCP (eval, profile, roofline, verify, kb)
          └─ Pure Python >= 3.10 stdlib, zero upfront project.json ceremony, isolated .tilelang-harness/<project>/runs/<run-id>/history.jsonl.
          └─ Pluggable Target SPI (targets/<name>/target.json) + Pluggable KB (tilelang_harness.kb)
```

- **Zero ceremony by default**: Run `tl-harness` in any repository with no upfront `project.json` or mandatory Markdown forms. Every invocation emits one canonical JSON envelope and lazily logs to `.tilelang-harness/<project>/runs/<run-id>/history.jsonl` so multiple operators and parallel agents never collide.
- **Hard physical invariants enforced by tools**: Correctness before timing, `NaN`-prefilled output checks, paired AB/BA benchmarking, roofline MFU/BWU grounding, and isolated target adapters.
- **Zero vendor leakage in Core**: Layer 0 (`python/tilelang_harness/`) contains zero vendor SDK imports or hardware assumptions. All device-specific adapters, peak catalogs, profilers, target skills (`targets/<name>/skills/`), examples (`targets/<name>/examples/`), and micro-architecture cards live strictly inside `targets/<name>/`.

---

## Hardware Targets

We keep the target matrix strictly honest—no speculative parsers or hallucinated peak tables:

| Target | Status | Capabilities | Notes |
| --- | --- | --- | --- |
| `cpu` | **Active** | `measure`, `profile`, `roofline`, `verify` | Zero-dependency reference & CI target (`targets/cpu/`) |
| `ascend` | **Active** | `measure`, `profile`, `roofline`, `verify`, `knowledge` | Huawei Ascend NPU target pack (`targets/ascend/`: adapter, hardware, knowledge, skills, examples) |
| `cuda` | **Placeholder** | — | Open community slot (`targets/cuda/`) — [contribute in 1 PR](docs/adding-a-target.md) |
| `rocm` | **Placeholder** | — | Open community slot (`targets/rocm/`) — [contribute in 1 PR](docs/adding-a-target.md) |

Run `npx github:tile-ai/tilelang-harness targets` to inspect discovered targets at any time. Selecting a placeholder target fails early with a clear message instead of silently returning fake numbers.

---

## Quick Start

### 1. Install Agent Skills (`npx`, Node.js >= 18)

Install the lean Layer 1 skills (`tilelang-optimize` and `tilelang-distill`) globally once—or locally into a single repository:

```bash
# Interactive installer (choose Global/Local and agent hosts)
npx github:tile-ai/tilelang-harness

# Lean global install (default --target cpu; zero Ascend files, zero Layer 2 ceremony)
npx github:tile-ai/tilelang-harness init --global --host codex,claude-code

# Include Huawei Ascend NPU target skills (loaded from targets/ascend/skills/)
npx github:tile-ai/tilelang-harness init --local --dir /path/to/repo --target ascend

# Opt in to Layer 2 Autopilot (adds tilelang-autopilot for bulk pipelines)
npx github:tile-ai/tilelang-harness init --local --dir /path/to/repo --target ascend --with-autopilot

# Verify installation and local Node / Python runtime
npx github:tile-ai/tilelang-harness doctor
```

Supported coding agent hosts:

| `--host` | Aliases | Global (`--global`) | Local (`--local`) |
| --- | --- | --- | --- |
| `codex` (default) | — | `~/.codex/skills/` + `~/.codex/AGENTS.md` | `.agents/skills/` + `AGENTS.md` |
| `antigravity` | `agy` | `~/.gemini/config/skills/` + `~/.gemini/GEMINI.md` | `.agents/skills/` + `AGENTS.md` |
| `claude-code` | `claude` | `~/.claude/skills/` + `~/.claude/CLAUDE.md` | `.claude/skills/` + `CLAUDE.md` |
| `agent` | `.agent`, `generic` | `~/.agent/skills/` + `~/.agent/AGENTS.md` | `.agent/skills/` + `AGENTS.md` |

The installer tracks every managed file in `manifest.json`, supports transactional `upgrade` / `resume` / `rollback` / `uninstall`, and never mutates `.gitignore` or user-owned files.

### 2. Use the Layer 0 Core Toolkit (`tl-harness` CLI & Thin MCP)

Requires Python >= 3.10 (zero third-party core dependencies):

```bash
pip install -e .
```

All five primitives share one canonical JSON envelope `{"operation","target","ok","result","error"}` and log automatically to `.tilelang-harness/<project>/runs/<run-id>/history.jsonl` (`--project` / `TILELANG_HARNESS_PROJECT` defaults to `_adhoc`; `--run` / `TILELANG_HARNESS_RUN` defaults to a per-process ID; override with `--history PATH` or disable with `--no-history`):

```bash
# 1. Check environment or verify kernel output against an independent reference
tl-harness verify --target cpu --env-only
tl-harness verify --target cpu --actual out.json --expected ref.json --rtol 1e-3 --atol 1e-3

# 2. Query, read, or distill via the pluggable knowledge backend (default: local)
tl-harness kb --target cpu --query "roofline" --limit 10
tl-harness kb --target cpu --read "core/foundations/eval-invariants.md"
tl-harness kb --target cpu --distill '{"title":"Align tile to cache line","kind":"pattern","summary":"Avoid split loads on tail tiles"}'
# Swap in your own RAG/vector DB or disable built-in KB when using an external MCP:
# TILELANG_HARNESS_KB_BACKEND="my_rag:create_kb" tl-harness kb --target cpu --query "tiling"
# TILELANG_HARNESS_KB_BACKEND=none tl-harness kb --target cpu --query "tiling"

# 3. Benchmark a zero-arg callable (module:callable)
tl-harness eval --target cpu --fn my_kernel:run --warmup 3 --repeats 10

# 4. Profile hot spots / trace
tl-harness profile --target cpu --fn my_kernel:run

# 5. Compute roofline MFU / BWU and bottleneck classification
tl-harness roofline --target cpu --device generic-cpu --ops 1000000000 --bytes-moved 40000000 --duration-ms 2.5
```

**Thin MCP Server**: Start the stdio JSON-RPC 2.0 MCP server to expose the exact same five tools (`tilelang_harness_eval`, `tilelang_harness_profile`, `tilelang_harness_roofline`, `tilelang_harness_verify`, `tilelang_harness_kb`) directly to your agent:

```bash
tl-harness mcp
# or: python3 -m tilelang_harness mcp
```

---

## Pluggable Knowledge Base (`tilelang_harness.kb`)

Knowledge retrieval and distillation are **swappable behind a minimal `KnowledgeBackend` protocol** (`python/tilelang_harness/kb/protocol.py`)—never a rigid Markdown lock-in. Select a backend via `--kb-backend`, MCP `kb_backend`, or `TILELANG_HARNESS_KB_BACKEND`:

- **`local` (default)**: Zero-dependency Markdown scanner over `knowledge/` (`core/...`), active target `targets/<target>/knowledge/` (`<target>/...`), and optional `TILELANG_HARNESS_KB_DIRS`. `kb --distill` writes frontmatter Markdown cards to `output_dir` / `TILELANG_HARNESS_KB_DISTILL_DIR` / `.tilelang-harness/<project>/kb-distilled/<target or core>/` without mutating repo-tracked files.
- **Custom RAG / vector DB / wiki**: Point to `pkg.mod:factory`, `path/to/plugin.py:factory`, or a `tilelang_harness.kb_backends` entry point implementing `search`, `read`, and `distill`.
- **`none`**: Cleanly disables the built-in KB when your agent already uses an external RAG or Wiki MCP server.

```text
knowledge/                       # Default local core KB (target-agnostic)
├── INDEX.md                     # Single entry routing table
├── foundations/                 # Eval invariants, roofline workflow, tiling & memory budgeting
├── families/                    # Algorithmic playbooks: attention, gemm, conv, reduction-norm
└── templates/                   # Templates for tilelang-distill (pattern, falsified, playbook)

targets/<target>/knowledge/      # Hardware-specific patterns & falsified anti-patterns
```

After a verified optimization session, invoke `$tilelang-distill` (or `tl-harness kb --distill`) to capture verified patterns or falsified dead ends into your active backend. See **[docs/custom-kb.md](docs/custom-kb.md)** for the 20-line custom RAG plugin guide and MCP configuration.

---

## Optional Layer 2 Autopilot

For large-scale, unattended multi-operator generation pipelines (e.g., coordinating many smaller models across structured projects, search trees, and budget controls), install the `tilelang-autopilot` skill with `--with-autopilot` or run `python -m tilelang_harness.autopilot`. Layer 2 shares the same `.tilelang-harness/<project>/` runtime root (retaining `--legacy` read support for older workspace layouts), while Layer 0 never imports Layer 2 and requires no upfront `project.json`.

---

## Contributing & Development

- **Architecture specification**: See [docs/architecture.md](docs/architecture.md) for the three-layer architecture, target SPI, CLI/MCP envelopes, and unified runtime layout.
- **Adding CUDA, ROCm, or another accelerator**: See [docs/adding-a-target.md](docs/adding-a-target.md) for the 1-PR target pack guide using `targets/_template/` and `tests/targets/test_target_conformance.py`.
- **Connecting your own RAG / vector DB / external MCP KB**: See [docs/custom-kb.md](docs/custom-kb.md).
- **Roadmap**: See [docs/ROADMAP.md](docs/ROADMAP.md) for upcoming targets, CAKE pre-compile verifiers, `TileSight` cost model integration, and standalone packaging plans.
- **Running tests**:

```bash
npm test && python3 -m pytest -q
```

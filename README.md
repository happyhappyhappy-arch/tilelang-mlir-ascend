<div align="center">

# TileLang Harness

**Lightweight, multi-backend kernel optimization toolkit and agent harness for [TileLang](https://github.com/tile-ai/tilelang).**

Five deterministic measurement primitives · Ultra-thin principle-driven agent skills · Pluggable hardware targets · Optional autopilot.

[English](README.md) · [简体中文](README.zh-CN.md) · [Quick Start](#quick-start) · [Targets](#hardware-targets) · [Adding a Target](docs/adding-a-target.md)

</div>

---

## Why TileLang Harness?

Strong coding agents do not need heavy state machines or bureaucratic checklists to optimize GPU/NPU kernels—they need **fast, honest hardware feedback** and **reusable micro-architecture knowledge**.

TileLang Harness separates kernel optimization into three cleanly layered pieces with strict one-way dependencies:

```text
Layer 2 · Optional Autopilot   python/tilelang_harness/autopilot/ + harness-* skills (--with-autopilot)
          └─ Opt-in workflow orchestration for high-volume multi-operator pipelines.
Layer 1 · Ultra-Thin Skills    tilelang-optimize + tilelang-distill (installed via npx)
          └─ ~40-line principle-driven skills for Codex, Claude Code, Antigravity, and .agent.
Layer 0 · Core Toolkit         tl-harness CLI + Thin MCP (eval, profile, roofline, verify, kb)
          └─ Pure Python >= 3.10 stdlib, zero .workspace/ ceremony, automatic history.jsonl logging.
          └─ Pluggable Target SPI (targets/<name>/target.json)
```

- **Zero ceremony by default**: Run `tl-harness` in any repository with no `.workspace/` folder and no mandatory Markdown forms. Every invocation emits one canonical JSON envelope and appends to `./history.jsonl`.
- **Hard physical invariants enforced by tools**: Correctness before timing, `NaN`-prefilled output checks, paired AB/BA benchmarking, roofline MFU/BWU grounding, and isolated target adapters.
- **Zero vendor leakage in Core**: Layer 0 (`python/tilelang_harness/`) contains zero vendor SDK imports or hardware assumptions. All device-specific code, peak catalogs, profilers, and micro-architecture cards live inside `targets/<name>/`.

---

## Hardware Targets

We keep the target matrix strictly honest—no speculative parsers or hallucinated peak tables:

| Target | Status | Capabilities | Notes |
| --- | --- | --- | --- |
| `cpu` | **Active** | `measure`, `profile`, `roofline`, `verify` | Zero-dependency reference & CI target (`targets/cpu/`) |
| `ascend` | **Active** | `measure`, `profile`, `roofline`, `verify`, `knowledge` | Huawei Ascend NPU deep-integration target pack (`targets/ascend/`) |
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

# Include Huawei Ascend NPU target skills
npx github:tile-ai/tilelang-harness init --local --dir /path/to/repo --target ascend

# Opt in to Layer 2 Autopilot (harness-* workflow skills for bulk pipelines)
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

All five primitives share one canonical JSON envelope `{"operation","target","ok","result","error"}` and log automatically to `./history.jsonl` (override with `--history PATH` or disable with `--no-history`):

```bash
# 1. Check environment or verify kernel output against an independent reference
tl-harness verify --target cpu --env-only
tl-harness verify --target cpu --actual out.json --expected ref.json --rtol 1e-3 --atol 1e-3

# 2. Query shared + target-specific knowledge cards
tl-harness kb --target cpu --query "roofline"
tl-harness kb --target cpu --read "core/foundations/eval-invariants.md"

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

## Knowledge Base (`knowledge/` + `targets/<target>/knowledge/`)

Knowledge is split cleanly between universal kernel engineering principles and target-specific micro-architecture evidence:

```text
knowledge/                       # Shared, target-agnostic core KB
├── INDEX.md                     # Single entry routing table
├── foundations/                 # Eval invariants, roofline workflow, tiling & memory budgeting
├── families/                    # Algorithmic playbooks: attention, gemm, conv, reduction-norm
└── templates/                   # Templates for tilelang-distill (pattern, falsified, playbook)

targets/<target>/knowledge/      # Hardware-specific patterns & falsified anti-patterns
```

After a verified optimization session, invoke `$tilelang-distill` (optional) to capture verified patterns or falsified dead ends with quantitative mechanisms and clear applicability boundaries.

---

## Optional Layer 2 Autopilot

For large-scale, unattended multi-operator generation pipelines (e.g., coordinating many smaller models across structured projects, search trees, and budget controls), install with `--with-autopilot` or use `python -m tilelang_harness.autopilot`. Layer 0 never imports Layer 2 and remains usable standalone.

---

## Contributing & Development

- **Adding CUDA, ROCm, or another accelerator**: See [docs/adding-a-target.md](docs/adding-a-target.md) for the 1-PR target pack guide using `targets/_template/` and `tests/targets/test_target_conformance.py`.
- **Architecture contract**: See [docs/architecture/wave0-contract.md](docs/architecture/wave0-contract.md) for the frozen SPI, CLI/MCP envelopes, and layer boundaries.
- **Running tests**:

```bash
npm test && python3 -m pytest -q
```

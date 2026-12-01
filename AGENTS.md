# TileLang Harness Contributor & Agent Guide

Rules for developing [`tile-ai/tilelang-harness`](https://github.com/tile-ai/tilelang-harness).

## Architecture Boundaries

TileLang Harness uses a strict three-layer architecture with one-way dependencies (see [docs/architecture.md](docs/architecture.md)):

- **Layer 0 · Core Toolkit (`python/tilelang_harness/{spi,core,kb}`, `cli.py`, `mcp.py`)**: Pure Python >= 3.10 stdlib only. Provides five deterministic primitives (`eval`, `profile`, `roofline`, `verify`, `kb`) over one canonical JSON envelope via `tl-harness` CLI and stdio MCP.
- **Layer 1 · Ultra-Thin Skills (`assets/skills/{tilelang-optimize,tilelang-distill}`)**: Concise (~30–45 line), English-first, backend-agnostic skills installed via `npx`. `.agents/skills/` mirrors `assets/skills/` via symlinks.
- **Layer 2 · Optional Autopilot (`python/tilelang_harness/autopilot/` + `assets/skills/tilelang-autopilot`)**: Strictly opt-in workflow orchestration (`--with-autopilot`). Layer 0 MUST NEVER import `autopilot/`.

## Zero-Vendor-Leakage & Target Isolation

- `python/tilelang_harness/` and shared `knowledge/` MUST contain **zero** vendor SDK imports, hardware peak tables, or vendor-specific assumptions.
- All backend adapters, hardware catalogs, profilers, target skills, examples, and micro-architecture cards live inside `targets/<name>/` and are discovered declaratively via `targets/<name>/target.json`.
- Target adapters MUST lazy-import vendor SDKs inside methods so discovery and CPU-only CI always succeed.
- Keep unverified targets as `"status": "placeholder"` (`targets/cuda/`, `targets/rocm/`)—never ship speculative parsers or unverified hardware peaks.

## Runtime Root & Repository Hygiene

- Runtime logs, distilled knowledge cards, and autopilot state live lazily under `.tilelang-harness/<project>/` (`--project` defaults to `_adhoc`; runs isolate under `runs/<run-id>/history.jsonl`). Never require upfront `project.json` ceremony for Layer 0.
- Never commit private machine paths, local workspace records, or hardcoded external repository commits. External dependency versions belong to user runtime environments.
- Keep `docs/` focused on four user-facing specs: [architecture.md](docs/architecture.md), [adding-a-target.md](docs/adding-a-target.md), [custom-kb.md](docs/custom-kb.md), and [ROADMAP.md](docs/ROADMAP.md).

## Verification Gate

Run the full Node + Python test suite before committing:

```bash
npm test && python3 -m pytest -q
```

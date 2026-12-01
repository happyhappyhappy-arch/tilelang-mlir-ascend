<!-- operator-harness -->
## TileLang Harness

Use `.agents/skills/tilelang-optimize/SKILL.md` for principle-driven TileLang kernel optimization backed by the deterministic `tl-harness` primitives (`eval`, `profile`, `roofline`, `verify`, `kb`), which log runs automatically to `./history.jsonl` with zero mandatory forms or `.workspace/` setup.

- Verify numerical correctness against an independent reference before benchmarking; never time a failing kernel or bypass device execution with host fallbacks.
- Query `tl-harness kb --target <target>` and compute a baseline `roofline` before tuning so edits target the true hardware bottleneck.
- After a verified optimization session, optionally distill reusable patterns or falsified dead ends using `.agents/skills/tilelang-distill/SKILL.md`.
- If Layer 2 autopilot skills (`harness-*`) are installed (`--with-autopilot`), use them only when running structured multi-operator `.workspace/` pipelines.
<!-- /operator-harness -->

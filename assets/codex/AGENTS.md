<!-- operator-harness -->
## TileLang Harness

Use `.agents/skills/tilelang-optimize/SKILL.md` to tune a kernel. When the `tilelang-harness` MCP server is attached (`tilelang-harness mcp`), prefer `harness_kb`, `harness_roofline`, and `harness_trace`; otherwise use the parity `tilelang-harness` CLI (`kb`, `roofline`, `promote`). Verify each case against an independent reference, then run the native bench for paired timings and explain results with roofline bounds and installed target profiling skills. Preserve the device execution and timing boundaries.

Run histories live under `.tilelang-harness/<project>/runs/<run-id>/`. Use `.agents/skills/tilelang-distill/SKILL.md` to record reusable findings. For opt-in multi-model or multi-operator pipelines, install with `--with-autopilot` and follow `.agents/skills/tilelang-autopilot/SKILL.md`.
<!-- /operator-harness -->

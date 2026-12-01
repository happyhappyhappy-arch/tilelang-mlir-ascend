<!-- operator-harness -->
## TileLang Harness

Use `.agents/skills/tilelang-optimize/SKILL.md` to tune a kernel. Query `tl-harness kb` for the selected target, verify each case against an independent reference, then use `eval`, `profile`, and `roofline` to measure the candidate and explain its performance. Preserve the device execution and timing boundaries.

Run histories live under `.tilelang-harness/<project>/runs/<run-id>/`. Use `.agents/skills/tilelang-distill/SKILL.md` to record reusable findings. For opt-in multi-model or multi-operator pipelines, install with `--with-autopilot` and follow `.agents/skills/tilelang-autopilot/SKILL.md`.
<!-- /operator-harness -->

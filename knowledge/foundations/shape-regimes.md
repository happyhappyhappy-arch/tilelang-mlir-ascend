---
id: foundation/shape-regimes
layer: foundation
target: [all]
kind: methodology
status: active
---

# Shape-Driven Execution Regimes & Timing Boundaries

Operator performance is rarely governed by a single bottleneck across all input shapes. Changing batch size, sequence length, reduction width, or head/channel dimensions often triggers a **regime phase transition** where the winning algorithm, parallelism mapping, and even the relevant timing boundary change.

## 1. Identify Execution Regimes Before Freezing the Exam

Before locking `spec.json`, group the required cases by four hardware-agnostic execution properties:

1. **Dominant bottleneck** — Run analytical roofline per shape to distinguish:
   - **Launch / latency-bound**: Tiny workloads (often `< 50–100 µs` device time) where host dispatch, argument marshaling, or kernel launch overhead rivals or exceeds device execution.
   - **Memory-bandwidth-bound**: Low arithmetic intensity (`ops / bytes` below hardware ridge point) or cold state/weight reads streamed once per call.
   - **Compute-bound**: High arithmetic intensity where matrix/vector unit throughput and pipeline overlap dominate.
2. **Outer parallelism vs. compute units** — Check whether natural independent dimensions (`B * H`, output tiles) saturate the device's physical compute units. Under-saturated shapes need extra split dimensions (e.g., Split-K, Split-KV, slicing output channels/value columns) that would add unnecessary reduction overhead on saturated shapes.
3. **Data & state reuse lifetime** — Distinguish single-pass cold state/cache traffic (read once, update once, write back) from multi-step reuse where operands or recurrent state stay resident in on-chip SRAM/registers across loop iterations.
4. **Boundary & wave-tail sensitivity** — Non-aligned tails, ragged sequence lengths, or tile counts that leave a partial trailing wave (`ceil(tiles / compute_units)`) often require dedicated tail handling or smaller tile geometries.

### Common Regime Splits Across Operator Families

| Operator Family | Typical Divergent Regimes | Why One Monolithic Kernel Loses |
| --- | --- | --- |
| **GEMM / BMM** | Small-M / skinny GEMV vs. large square GEMM vs. small-K / large-K | Skinny GEMV is bandwidth-bound and needs Split-K or vector-friendly loads; large GEMM is compute-bound and wants large tiles plus cache swizzling. |
| **Softmax Attention** | Single-step decode (small `seq_q`, long `seq_k`) vs. long prefill | Decode is KV-bandwidth-bound and parallelism-starved (needs Split-KV); prefill is matrix-compute-bound with Q-outer or KV-outer streaming. |
| **Linear Attention / SSM / Recurrent State** | Single-token step (`T = 1`, cold state read+write) vs. multi-token sequence (`T > 1`, state reuse across tokens) | Single-step is dominated by cold state IO and outer head parallelism; multi-token is dominated by on-chip state residency, sequential recurrence dependencies, or chunk-wise parallel formulations. |
| **Reduction / Norm / Softmax** | Small inner width (fits in one block/register pass) vs. huge inner width (multi-pass / cross-block reduction) | Single-pass fused kernels avoid extra memory passes; huge inner widths need multi-stage or split-block reductions to saturate compute units. |
| **Convolution** | Short/depthwise 1D vs. large-channel dense ND | Depthwise/small-channel favors direct register/SRAM sliding windows; dense large-channel favors implicit-GEMM lowering onto matrix units. |

## 2. Organize Multi-Regime Work: Free-Form Groups vs. Separate Projects

Keep **one public operator contract and independent oracle**, while avoiding the trap of optimizing opposing regimes blindly under a single equal-weight scalar:

- **Use free-form `"group"` tags in one project** when regimes share closely related code, represent a unified runtime dispatch entrypoint, or only diverge by tiling/dispatch heuristics.
  - Any descriptive string is valid (for example `"decode"`, `"prefill"`, `"small_m"`, `"skinny_k"`, `"tail_unaligned"`, `"path_c"`). Do not force unrelated operators into fixed names.
  - Native `bench` tracks both the full-suite winner (`best.json`) and per-group winners (`group_best.json`), surfacing cases where Candidate A wins one regime and Candidate B wins another so you can assemble them behind a shape dispatcher.
- **Split into separate focused projects per regime** when two or more regimes require fundamentally different algorithms, memory hierarchies, or loop schedules (especially with 3+ divergent paths).
  - Optimizing one regime per project keeps the agent's working context clean and avoids cross-regime regressions distracting each iteration.
  - Once each regime converges on its own kernel, combine them behind a zero-sync shape dispatcher and verify the complete contract in one unified integration project.

## 3. Choose the Promotion Metric Intentionally

Set `"promotion_metric"` in `spec.json` according to what the caller actually pays:

| `promotion_metric` | What It Measures | When to Use It |
| --- | --- | --- |
| `"event"` *(default)* | End-to-end device event elapsed time around the callable (includes host launch/wrapper scheduling on the stream). | Eager framework calls where Python/runtime dispatch and kernel launch latency are part of real production latency; medium/large kernels where launch overhead is negligible. |
| `"device_kernel"` | Pure device compute kernel busy span extracted from hardware profiler traces (excludes host/Python dispatch overhead). | Micro-kernels (`< ~50–100 µs`) where host launch jitter masks 2x kernel speedups; kernels destined for graph capture (CUDA/ACL Graph) or C++ runtimes; diagnosing pure kernel micro-architecture changes. |

**Diagnostic rule**: Whenever `--profile` is captured, compare `candidate_ms` (Event E2E) against `profile_summary.device_kernel_busy_us`. If device kernel time drops sharply while Event time rises or stays flat, the bottleneck is **host dispatch, argument/wrapper overhead, or launch serialization**—not the device kernel body.

## 4. Keep Hypotheses Attributable

- Change **one causal lever per round** (for example, memory staging *or* thread/lane reduction mapping—not both at once). If two edits are strictly coupled for legality, state the dependency explicitly and plan an ablation once a gain is observed.
- Never extrapolate a speedup measured on one shape group to an unmeasured regime.

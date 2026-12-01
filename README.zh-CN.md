<div align="center">

# TileLang Harness

**面向 [TileLang](https://github.com/tile-ai/tilelang) 的轻量级多后端算子优化工具链与 Agent Harness。**

五个确定性评测原语 · 极薄原则驱动技能 · 可插拔硬件 Target 与知识库 · 按需启用 Autopilot。

[English](README.md) · [简体中文](README.zh-CN.md) · [快速上手](#快速上手) · [硬件 Target](#硬件-target-支持矩阵) · [架构设计](docs/architecture.md) · [新增 Target 指南](docs/adding-a-target.md) · [自定义知识库](docs/custom-kb.md) · [路线图](docs/ROADMAP.md)

</div>

---

## 为什么做 TileLang Harness？

强模型优化 GPU/NPU 算子不需要繁琐的表单和状态机，真正需要的是**快速、诚实的硬件反馈**与**可复用的微架构经验**。

TileLang Harness 采用严格单向依赖的三层轻量架构：

```text
Layer 2 · 可选 Autopilot       python/tilelang_harness/autopilot/ + tilelang-autopilot 技能（--with-autopilot）
          └─ 面向批量多算子自动生成的重编排子模块，按需启用。
Layer 1 · 极薄技能             assets/skills/{tilelang-optimize,tilelang-distill}（通过 npx 安装）
          └─ ~40 行原则驱动技能，适配 Codex、Claude Code、Antigravity 与通用 .agent。
Layer 0 · 核心工具链           tl-harness CLI + Thin MCP（eval / profile / roofline / verify / kb）
          └─ 纯 Python >= 3.10 标准库，无需预建 project.json，按 .tilelang-harness/<project>/runs/<run-id>/history.jsonl 自动隔离日志。
          └─ 可插拔 Target SPI（targets/<name>/target.json）+ 可插拔知识库（tilelang_harness.kb）
```

- **默认零仪式感**：在任意算子仓库直接运行 `tl-harness`，无需预建 `project.json` 或 Markdown 表单；每次调用输出统一 JSON 信封并按需懒创建写入 `.tilelang-harness/<project>/runs/<run-id>/history.jsonl`，多算子与多 Agent 并行零冲突。
- **工具强制防呆铁律**：精度先于计时、`NaN` 哨兵输出校验、同批 AB/BA 配对测速、Roofline MFU/BWU 定界与独立适配器隔离。
- **核心层零厂商耦合**：Layer 0（`python/tilelang_harness/`）不含任何厂商 SDK 或硬件假设；所有硬件适配器、峰值表、profiler 解析器、专属技能（`targets/<name>/skills/`）、示例（`targets/<name>/examples/`）与微架构经验卡都收敛在 `targets/<name>/` 内。

---

## 硬件 Target 支持矩阵

我们坚持克制且诚实的支持声明——不编写未经验证的伪造适配器或凭空捏造的硬件峰值表：

| Target | 状态 | 能力 | 说明 |
| --- | --- | --- | --- |
| `cpu` | **Active** | `measure`, `profile`, `roofline`, `verify` | 零硬件依赖的参考与 CI 目标（`targets/cpu/`） |
| `ascend` | **Active** | `measure`, `profile`, `roofline`, `verify`, `knowledge` | 华为昇腾 NPU Target Pack（`targets/ascend/`：适配器、硬件表、知识卡、技能与示例） |
| `cuda` | **Placeholder** | — | 开放社区占位槽（`targets/cuda/`），欢迎 [1 个 PR 贡献](docs/adding-a-target.md) |
| `rocm` | **Placeholder** | — | 开放社区占位槽（`targets/rocm/`），欢迎 [1 个 PR 贡献](docs/adding-a-target.md) |

随时运行 `npx github:tile-ai/tilelang-harness targets` 查看当前发现的 Target；请求 `placeholder` 目标会明确报错并指引贡献，绝不静默返回假数据。

---

## 快速上手

### 1. 安装 Agent 技能（`npx`，需要 Node.js >= 18）

默认仅安装极薄的 Layer 1 技能（`tilelang-optimize` 与 `tilelang-distill`），不含昇腾专属文件，也不带重型编排技能：

```bash
# 启动交互式向导（选择 Global / Local 与宿主）
npx github:tile-ai/tilelang-harness

# 精简全局安装（默认 --target cpu，零昇腾文件、零 Layer 2 仪式）
npx github:tile-ai/tilelang-harness init --global --host codex,claude-code

# 按需叠加华为昇腾 NPU Target 技能（从 targets/ascend/skills/ 加载）
npx github:tile-ai/tilelang-harness init --local --dir /path/to/repo --target ascend

# 按需启用 Layer 2 Autopilot（安装 tilelang-autopilot 用于批量多算子流水线）
npx github:tile-ai/tilelang-harness init --local --dir /path/to/repo --target ascend --with-autopilot

# 检查安装完整性与本机 Node / Python 运行时
npx github:tile-ai/tilelang-harness doctor
```

支持四类宿主：`codex`（默认）、`antigravity`（`agy`）、`claude-code`（`claude`）与 `agent`（`.agent` / `generic`），均支持事务式 `upgrade` / `resume` / `rollback` / `uninstall`，且绝不静默修改 `.gitignore` 或用户自定义文件。

### 2. 使用 Layer 0 核心工具链（`tl-harness` CLI 与 Thin MCP）

需要 Python >= 3.10（核心零第三方依赖）：

```bash
pip install -e .
```

五个原语共享统一 JSON 信封 `{"operation","target","ok","result","error"}`，默认自动隔离写入 `.tilelang-harness/<project>/runs/<run-id>/history.jsonl`（`--project` / `TILELANG_HARNESS_PROJECT` 默认 `_adhoc`；`--run` / `TILELANG_HARNESS_RUN` 默认按进程生成唯一 ID；可用 `--history PATH` 覆盖，或 `--no-history` 关闭）：

```bash
# 1. 环境检查 / 精度核对
tl-harness verify --target cpu --env-only
tl-harness verify --target cpu --actual out.json --expected ref.json --rtol 1e-3 --atol 1e-3

# 2. 通过可插拔知识库后端检索、阅读或沉淀经验（默认 local）
tl-harness kb --target cpu --query "roofline" --limit 10
tl-harness kb --target cpu --read "core/foundations/eval-invariants.md"
tl-harness kb --target cpu --distill '{"title":"Align tile to cache line","kind":"pattern","summary":"Avoid split loads on tail tiles"}'
# 切换为自定义 RAG/向量库插件，或在使用外部 RAG/Wiki MCP 时关闭内置知识库：
# TILELANG_HARNESS_KB_BACKEND="my_rag:create_kb" tl-harness kb --target cpu --query "tiling"
# TILELANG_HARNESS_KB_BACKEND=none tl-harness kb --target cpu --query "tiling"

# 3. 测速（module:callable 零参入口）
tl-harness eval --target cpu --fn my_kernel:run --warmup 3 --repeats 10

# 4. 采集热点 / trace 分析
tl-harness profile --target cpu --fn my_kernel:run

# 5. 计算 Roofline MFU / BWU 与瓶颈定性
tl-harness roofline --target cpu --device generic-cpu --ops 1000000000 --bytes-moved 40000000 --duration-ms 2.5
```

**Thin MCP 服务**：通过 stdio JSON-RPC 2.0 暴露完全一致的 5 个 MCP 工具（`tilelang_harness_eval`、`tilelang_harness_profile`、`tilelang_harness_roofline`、`tilelang_harness_verify`、`tilelang_harness_kb`）：

```bash
tl-harness mcp
# 或: python3 -m tilelang_harness mcp
```

---

## 可插拔知识库（`tilelang_harness.kb`）

知识检索与经验沉淀通过极简 `KnowledgeBackend` 协议（`python/tilelang_harness/kb/protocol.py`）与存储解耦，不绑定内置 Markdown。可通过 `--kb-backend`、MCP `kb_backend` 或环境变量 `TILELANG_HARNESS_KB_BACKEND` 切换后端：

- **`local`（默认）**：零依赖扫描共享 `knowledge/`（`core/...`）、当前 Target 的 `targets/<target>/knowledge/`（`<target>/...`）及可选 `TILELANG_HARNESS_KB_DIRS`。`kb --distill` 将带 YAML frontmatter 的 Markdown 卡片写入 `output_dir` / `TILELANG_HARNESS_KB_DISTILL_DIR` / `.tilelang-harness/<project>/kb-distilled/<target or core>/`，默认不改动仓库内置知识目录。
- **自定义 RAG / 向量数据库 / Wiki**：指向 `pkg.mod:factory`、`path/to/plugin.py:factory` 或 `tilelang_harness.kb_backends` entry point，只需实现 `search` / `read` / `distill` 三个方法。
- **`none`**：当 Agent 已接入外部 RAG 或 Wiki MCP 服务时，优雅关闭内置知识库避免双源冲突。

默认 `local` 知识库按以下层次组织：

- **`knowledge/`**（跨后端共享）：通用物理评测铁律（`foundations/`）、算法级算子族 Playbook（`families/{attention,gemm,conv,reduction-norm}/`）与沉淀模板（`templates/`）。
- **`targets/<target>/knowledge/`**（硬件专属）：经实机验证的微架构模式卡与已证伪反例卡。

完成一次经验证的算子优化后，可按需运行 `$tilelang-distill`（或 `tl-harness kb --distill`）将带定量机理和适用边界的模式或反例沉淀至当前知识后端。完整接入示例见 **[docs/custom-kb.md](docs/custom-kb.md)**。

---

## 可选 Layer 2 Autopilot

如需面向大量算子运行无人值守的批量生成流水线（多项目隔离、`search@2` 搜索树、预算与调度控制），可在安装时加上 `--with-autopilot` 启用 `tilelang-autopilot` 技能，或调用 `python -m tilelang_harness.autopilot`。Layer 2 与 Layer 0 共享统一的 `.tilelang-harness/<project>/` 运行目录（保留 `--legacy` 读取旧工作区），而 Layer 0 永远不依赖 Layer 2 且无需预建 `project.json`。

---

## 参与贡献与本地测试

- **架构规范**：请参阅 [docs/architecture.md](docs/architecture.md)，了解三层架构、Target SPI、CLI/MCP 信封与统一运行目录。
- **新增 CUDA、ROCm 或其他硬件后端**：请参阅 [docs/adding-a-target.md](docs/adding-a-target.md)，基于 `targets/_template/` 与 `tests/targets/test_target_conformance.py` 在 1 个 PR 内完成接入。
- **接入自定义 RAG / 向量库或外部 MCP 知识库**：请参阅 [docs/custom-kb.md](docs/custom-kb.md)。
- **开发路线图**：请参阅 [docs/ROADMAP.md](docs/ROADMAP.md)，查看 `cuda`/`rocm` 后端接入、CAKE 编译前校验、`TileSight` 代价模型挂钩与单二进制引擎规划。
- **运行全部测试**：

```bash
npm test && python3 -m pytest -q
```

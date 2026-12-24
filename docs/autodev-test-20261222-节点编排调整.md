# 测试节点编排调整（2026-12-22）

本文记录本轮**看板工作流节点编排**的五项调整：产物归属、节点顺序、状态流转、
跳过规则、节点显示名。改的是插件侧的看板定义与编排脚本，不涉及被测工程。

## 一句话结论

节点链从「测试准备 → 定向测试 → 端到端验证 → 代码检视 → 测试验收与收口」
改成「**测试准备 → 端到端验证 → 代码检视 → 定向测试 → 测试验收与收口**」：

- **编译构建与服务托管挪到测试准备节点**（端到端验证紧跟其后，打的就是这里起好的服务）；
- **只有测试准备与测试验收与收口不可跳过**，定向测试改成可跳过；
- **节点显示名改直白**：`测试验证（验收与收口）` → `测试验收与收口`，
  `服务与定向测试` → `定向测试`（它已经不负责起服务了，旧名不副实）。

现在的五个节点名：**测试准备 / 端到端验证 / 代码检视 / 定向测试 / 测试验收与收口**。

## 五项调整与落点

| # | 调整 | 落点 |
|---|---|---|
| 1 | 「服务进程登记」`review/processes.json` 与「编译输出」`review/evidence/compile.txt` 挪到**测试准备**节点 | `board_core/board_config.json`（`test.prepare.artifacts.outputs`）、`board_core/review/testselection.py`（`NODE_REGISTRY` 证据清单） |
| 2 | **定向测试**节点挪到**代码检视**之后 | `board_core/board_config.json`（`workflow.nodes` 顺序与 `order` 字段：准备 70 / 端到端 71 / 检视 72 / 定向测试 73 / 验收收口 74） |
| 3 | 状态流转改成「测试准备跑完 → 直接进端到端验证」 | `board_core/board_config.json`（`checkpoints.transitions` 与各节点 `states[].nextAction`）：`test_prepare_done → test_e2e_in_progress`、`test_e2e_done → test_review_in_progress`、`test_review_done → test_runtime_in_progress`、`test_runtime_done → test_verify_in_progress` |
| 4 | **测试准备**与**测试验收与收口**不可跳过 | `board_core/board_config.json`（`workflow.skipPolicy.lockedNodes` 去掉 `test.runtime`）+ `board_core/review/testselection.py`（`test.runtime` 的 `policy` 由 `required` 改 `optional`） |
| 5 | 节点显示名更易读 | `board_core/board_config.json`、`board_core/review/testselection.py`、`skills/`、`docs/`：`测试验证（验收与收口）` → `测试验收与收口`；`服务与定向测试` → **`定向测试`**（它现在只跑定向单测与版本回归测试，不再管起服务，旧名已经不副实） |

> **节点 id 与技能名没动** —— `test.runtime` / `autodev-test-runtime` 保持原样，
> 改的只是**看板显示名**与文档措辞（历史 feature 记录、跳过记录照旧兼容）。
> `plugin.json` 里 1.2.0 / 1.4.0 的历史变更记录保留旧名 —— 那是当时的版本事实，不改。

### 为什么节点顺序要这样

端到端验证要打真实服务，服务得先起来；原来服务在「定向测试」节点起，
而那个节点排在端到端**之后**，于是端到端要么没服务可用、要么自己偷偷起一份
（登记又对不上）。现在：

```
测试准备（编译 + 起服务 + 登记）
   └─ 端到端验证（打这里起好的服务）
        └─ 代码检视（与定向测试互不依赖）
             └─ 定向测试（定向单测 + 版本回归测试，复用同一套服务）
                  └─ 测试验收与收口（验收判定 → 报告 → 停服务）
```

服务从头活到尾（`dev.test` 收工检查跑过之后才停），中间任何节点都不重复起服务。

## 配套的代码改动（不止看板）

看板顺序只是外壳，真正让「准备节点真编译真起服务」成立的是这几处：

| 文件 | 改动 |
|---|---|
| `hooks/run_test_pipeline.py` | 新增 `--phase`：`prepare`（只编译 + 起服务）、`test`（只探针 + 定向单测 + 版本回归测试，复用已起服务）、`all`（老口径，手动总控用）。同时：归档名单按阶段分开（**测试阶段不会把准备阶段的 `compile.txt` 搬走**）、准备阶段不发探针（探针是「正式测试前的授权」）、分段跑时前置检查用范围级口径 |
| `board_core/review/preflight.py` | `test.prepare` 收工口径加上「服务受管」检查（服务登记归它了）；`test.runtime` 收工口径去掉它 |
| `board_core/review/node_scope.py` | 「该怎么补」指引按新职责改写（准备节点怎么编译起服务、运行节点为什么不要重复起） |
| `hooks/prepare_test.py` | 节点选择缺口的文案按新职责改写（运行节点现在只跑定向单测与版本回归测试，且可跳过） |
| `board_core/summary.py` | 代码检视节点的位置注释（`test.e2e` 之后、`test.runtime` 之前） |
| `skills/autodev/autodev-test*/SKILL.md` | 五个节点技能的职责、命令、产出表、节点交接说明同步；准备节点新增「1.5 编译构建与服务托管」一节 |
| `docs/autodev-test-节点拆分方案.md` | 节点表按新顺序与新职责改写，并记了本次调整的原因 |

## 验证（真跑，不是只报单测绿）

| 验证 | 命令 | 结果 |
|---|---|---|
| 全量单测 | `python -m unittest discover -s tests` | **206 通过 / 0 失败**（含新增 `tests/test_pipeline_phases.py` 6 条） |
| 冒烟 | `python scripts/run_smoke.py` | **12 通过 / 0 失败** |
| 节点问题复现 | `python scripts/smoke_test_node_issues.py` | **129/129 符合预期** |
| **两段编排真跑** | `python diagnostics/repro_node_reorder.py` | **9/9 符合预期**（下面是真跑细节） |

### 两段编排真跑细节（`diagnostics/repro_node_reorder.py`）

临时工程 + 假后端（一个假编译脚本 + 一个常驻 HTTP 服务）上真跑：

| 检查 | 实测结果 |
|---|---|
| 准备阶段退出码 | `0` |
| 准备阶段产出 | `review/evidence/compile.txt`、`review/processes.json` 都在 |
| 准备阶段计划里的节点类型 | `build,service`（**没有** 单测 / 版本回归测试 / 探针） |
| 测试阶段计划里的节点类型 | `probe,test`（**没有** 编译 / 服务节点 —— 复用准备阶段起好的服务） |
| 测试阶段的探针 | 打到了准备阶段起好的服务（`review/evidence/integration.json` 落盘） |
| 准备阶段的 `compile.txt` | 测试阶段跑完**仍在原位**（没有被归档搬走） |

## 没有验证到的部分

- 本机**没有被测工程**（focusone 与前端仓库都不在这台机器上），因此
  **真实 Java 工程的编译、真实服务的起停、真实端到端回放都没跑过**；
  上面用的是假后端 + 真脚本。
- 浏览器端到端（`test.e2e`）本轮只改了顺序与产物归属，**没有真跑浏览器回放**。
- 版本回归测试在真跑里因为假后端只有健康检查接口，被插件按「没有可比较的业务行为」
  正确判为未完成（`blockedClasses.abCompare`）—— 这条拦截是原有行为，未改动。

## 兼容性

- `workflowSkippedNodes` 里已有的 `test.runtime` 跳过记录仍然有效；
- 老 feature 的 `depth` 档位仍只作历史兼容，不再决定节点组合；
- 不加 `--phase` 时编排行为与改前一致（老口径 `all`），手动总控入口不受影响。

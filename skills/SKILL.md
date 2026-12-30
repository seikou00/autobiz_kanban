---
name: autobizdevops
description: 完成项目研发的全流程，按 biz / dev / test / ops 四个可独立起步的阶段组织
version: v1.4.0
---

# 核心工作原则

- 根工作目录总入口，分为 `biz`、`dev`、`test`、`ops` 四个阶段。用户请求完整链路时，`biz -> dev -> test -> ops` 按状态自动续跑，不因内部阶段切换反复确认；仅在存在关键歧义、真实方案取舍、外部授权或不可逆操作时暂停。用户明确只请求某个阶段时，完成该阶段后直接汇报，不追问是否继续。
- Specs、Design、Plan 默认在主会话执行，局部问题定向查证；只有范围明确且有独立检索价值时才使用 `Explore-autodev`。Design 独立审查用于用户要求或高风险变更；Plan 保留一次聚焦的语义回检，修复后按影响范围复核；Code 按固定 Workflow 执行。
- 所有阶段启动 Python 脚本时统一使用 `python -X utf8 <script.py>`；它等效于设置 `PYTHONUTF8=1`，并兼容 Windows、macOS 与 Linux。不得裸运行 `python <script.py>`，也不得只依赖 `PYTHONIOENCODING`。
- **命令一条一条跑**：不要用 `cd <目录> && <命令>` 把多条命令拼成一条，也不要随手接管道或 `2>&1`。宿主会直接拒掉这种复合写法（`Command forbidden: unsupported or dynamic shell syntax`），被拒后改成单命令形态重跑，不要重试原命令。脚本路径写绝对路径（`"<插件根目录>/hooks/xxx.py"`）。详见 `<插件根目录>/skills/references/command-execution.md`。
- **节点完成必须交总结**：每个节点推进到"完成"checkpoint 后，把这一节写到 `<FEATURE_DIR>/summaries/<节点 id>.json`（形状与口径见 `SUMMARY-CONTRACT.md`）；`update_checkpoint.py --json` 的返回里带 `summaryRequired`，写着欠哪一节、文件在哪、写成什么样（不带 `--json` 时同一份清单会以文字形式打在输出后面）。收工时 `hooks/stop_summary_gate.py` 会拦下缺总结的一轮 —— 别把这当提示，它是门禁。创建特性时五个 Test 节点一个都不勾（`summaryRequired.testStage` 为 `absent`）时，本轮没有 Test 阶段：**一个节点总结都不用写**（含主干节点）、不入库、不出报告产物，Stop hook 的总结链路整体跳过。

## 目录结构与路径约定

路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

### 本仓库目录功能速览

| 目录 | 用途                                                                        |
|------|---------------------------------------------------------------------------|
| `autobiz/` | Biz 阶段技能集合。存放需求澄清、PRD 生成等                                                 |
| `autodev/` | Dev / Test 阶段技能集合。存放计划、编码、评审、单测、验证、E2E、测试验证等                             |  
| `autoops/` | Ops 阶段技能集合。当前含 CI/CD 流水线相关技能和归档技能。                                        |
| `templates/` | 标准产物模板。当前产物模板分布在各阶段 skill 内，供 Biz / Dev 阶段生成 `PRD.md`、`proposal.md`、`specs/**/*.md`、`design.md`、`PLAN.md` 时读取。 |


## 入口约定

### 用户交互协议

任何技能准备使用 `request_user_input` 前，必须先读取并遵循 `${pluginPath}/skills/references/ask-user-question.md`。业务技能中定义的问题和选项继续有效；阶段门只有在符合共享协议的必要提问条件时才生效。工具字段、问题数量、Other 处理、自动继续和文本降级方式以该共享协议为准。

以下为 `autobizdevops` 阶段流程的直接入口。所有 Biz / Dev / Test / Ops 阶段工作均应通过这些统一入口进入，各阶段内部子技能由对应入口按 checkpoint 路由，不允许跳过前置准入直接调用子技能。

横切回退使用独立技能 `/autobizdevops-rollback`，其全部状态、产物清理、Code 执行态重置和可选源码恢复逻辑集中在 `hooks/rollback_stage.py`；不要在其他 workflow stage 中复制回退逻辑。

产物同步使用独立技能 [`/autobizdevops-artifact-sync`](autobizdevops-artifact-sync/SKILL.md)，统一负责 `FEATURE_API_DETAIL.md` 生成、产物上传、增量同步与失败重试。同步脚本位于该技能的 `scripts/`，不作为 Board 节点，不推进 checkpoint；checkpoint 更新后不再自动上传。

已交付功能出现缺陷或行为需要调整时，使用 [`/autobizdevops-feature-fix`](autobizdevops-feature-fix/SKILL.md) 定位 Feature 和相关产物，发起标准流程多 Batch 或 Lite 多仓组件修复。

### 技能映射
| 阶段                  | 调用 Skill   | 本工程文件                               |
|---------------------|------------|-------------------------------------|
| autobiz             | `/autobiz` | `autobiz/SKILL.md`                  |
| autodev             | `/autodev` | `autodev/SKILL.md`                  |
| test（Test 节点链）   | 按节点：`/autodev-test-prepare` → `/autodev-test-runtime` → `/autodev-test-e2e`（可选）→ `/autodev-test-review`（可选）→ `/autodev-test-verify` | `autodev/autodev-test-prepare/SKILL.md`、`autodev-test-runtime/SKILL.md`、`autodev-test-e2e/SKILL.md`、`autodev-test-review/SKILL.md`、`autodev-test-verify/SKILL.md` |  
| autoops             | `/autoops` | `autoops/SKILL.md`                  |

> `/autodev-test` 已降级为**手动一次跑完整 Test** 的总控与文档索引（保留用于旧习惯/旧测试）；看板与托管流程按当前 Test 节点直接进入对应节点技能，不经过它。  


### Checkpoint 路由映射

完成前置准入后，根入口必须先读取 State 快照，再调用 `resolve_next_skill.py --json`。完整版由 `/autobiz`、`/autodev`、`/autoops` 继续路由。`lite-v1` 直接按 `nextAction.slashSkill` 调用两个 Lite 技能及原有 Ops 技能。

**Test 阶段**按 `resolve_next_skill.py --json` 的 `nextAction.slashSkill`（当前节点技能；节点完成态看 `recommendedNextSkill`）直接进入对应 Test 节点技能（`/autodev-test-prepare`、`/autodev-test-runtime`、`/autodev-test-e2e`、`/autodev-test-review`、`/autodev-test-verify`），不得直接跳入阶段内部子技能；`/autodev-test` 仅是手动整段总控，看板/托管流程不得再选它。

### State 快照读取

所有需要当前 FEATURE_ID checkpoint 的判断，第一步必须调用脚本读取 `.autobizdevops/state.json`：已知 Feature 时按 feature 读取当前 checkpoint；未知 Feature 时读取全量 JSON 并记为 `STATE`，仅用于从 `STATE.records` 选择 Feature。不得绕过脚本重新手工读取 `state.json`。

```bash
# 已知 Feature
python -X utf8 "${pluginPath}/read_state_json.py" --feature "${feature}"

# 未知 Feature：先读取全部 records，再选择或要求用户选择 Feature
python -X utf8 "${pluginPath}/read_state_json.py"
```

- 需要用户从候选 Feature 中选择时，按 `${pluginPath}/skills/references/ask-user-question.md` 提问。候选不超过 3 个时直接列成结构化选项；超过 3 个时先展示完整 slug 清单，再把最多 3 个最相关候选放入结构化选项，其他候选由客户端自动提供的 Other 自由输入承接。若当前模式不支持 `request_user_input`，必须列出完整候选 slug 并显式追问用户回复其一。未拿到明确选择前，不得推进任何 checkpoint。

每次需要当前 checkpoint 时，都重新运行 `read_state_json.py` 读取，不得沿用先前回合的旧值，也不得改从 `hooks.ndjson` 等日志或产物推断——当前 checkpoint 只以 `read_state_json.py` / `state.json` 的输出为准。

### 动态路由读取

所有根路由判断必须以 `${pluginPath}/board_core/board_config.json` 编译后的有效 workflow 为准：

```bash
python -X utf8 "${pluginPath}/hooks/resolve_next_skill.py" --json
```

- `workflowTemplate` 为 `lite-v1` 时，以 `nextAction.slashSkill` 为准。完成归档后只汇报状态。若提示归档待完成，调用 `/autoops-archive` 按原迭代继续移动产物。
- `workflowTemplate` 为 `custom-v1`（「自定义」）时，节点集合在创建特性那一刻已定死（主干 + `test.prepare` / `dev.test` 必选，Test 阶段的端到端验证 / 代码检视 / 定向测试按勾选结果）：没进流程的 Test 节点本轮不做，不要追问、也不要索取它们的总结与证据。
- 其他模板的 `currentNodeId` 所属 group 为 `Biz` 时，进入 `/autobiz`。
- `currentNodeId` 所属 group 为 `Dev`，或 `checkpoint` 为 `prd_done` 且脚本返回 Dev profile 选择时，进入 `/autodev`。
- `currentNodeId` 所属 group 为 `Test`，或 `checkpoint` 为 `code_done` 时，进入脚本给出的 Test 节点技能：节点内用 `nextAction.slashSkill`，节点完成态用 `recommendedNextSkill`（起点 `code_done` → `/autodev-test-prepare`，随后依次为 `/autodev-test-runtime`、`/autodev-test-e2e`（可选）、`/autodev-test-review`（可选）、`/autodev-test-verify`）；不要进入旧总控 `/autodev-test`。  
- `currentNodeId` 所属 group 为 `Ops`，或 `checkpoint` 为 `test_done` / `cicd_done` 时，进入 `/autoops`。  
- `ok: false`、checkpoint 为空/未知，或无法唯一确定当前 Feature 时，必须停止并提示用户选择或修复状态。

### Checkpoint 更新命令

所有阶段推进 checkpoint 时，必须使用统一脚本更新 `.autobizdevops/state.json`，不得手工修改 `state.json` 或生成视图 `STATE.md`。脚本会同步重生 `.autobizdevops/STATE.md`，并在写入前复用 checkpoint 流转和 Autodev 产物校验。

```bash
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint {checkpoint}
```

静态 checkpoint 表不得作为事实源；如本文与 `resolve_next_skill.py --json` 输出冲突，以脚本输出为准。

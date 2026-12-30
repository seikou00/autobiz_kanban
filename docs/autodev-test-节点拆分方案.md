# autodev-test 测试阶段拆分独立节点方案（设计稿 v2）

> **2026-12-24 变更（插件 1.5.2）**：新增「自定义」工作流模板（源项目为 `workflow.templates.custom`）。
> 创建特性时可直接逐节点勾选本轮跑哪些节点 —— 锁死的是主干 + `test.prepare` / `dev.test`，
> `test.e2e` / `test.review` / `test.runtime` 默认不勾、可勾。
> **本项目的落地口径**：该模板注册为 `workflow.templates.custom-v1`（独立 id）——
> 本项目的 `custom` 已被 feature-fix 的旧模板语义占用，不能复用；必选集与源项目一致。
> **口径与「准备阶段选节点」的关系**：自定义模板下节点集合在创建那一刻定死，
> `testselection._apply_workflow_scope` 据此把「没进流程的节点」落成**显式跳过**
> （原因：本轮流程未包含该节点）→ 门禁豁免它负责的证据类别、报告 0.7 呈现为「跳过」、
> `prepare_test` 不再追问 Test 节点选择；用户在 `review/test-context.json` 里写过的决定优先。

> **2026-12-24 变更（插件 1.5.1）**：**看板「跳过当前节点」入口已移除** —— 插件不再向宿主注册
> `inspectCommands.<平台>.skip_node`，宿主不再渲染节点卡片上的跳过按钮。下文凡提到「看板跳过按钮 /
> 运行时跳过当前节点」，均指**已下线**的旧路径；现在「节点不跑」只在准备阶段由 `testNodes` 决策一次定下来
> （`hooks/apply_test_selection.py` 写入 `workflowSkippedNodes` + `workflowSkipReasons`），运行时不再临时跳过。

> 目标：把 Test 阶段里**依赖闭合、可独立验收**的能力拆成看板上的独立节点（`group: "Test"` 下的多个子节点），
> 每个节点可单独启用 / 跳过 / 组合；`light / standard / deep` 不再统一控制执行与门禁，降级为「节点默认组合预设」。
>
> **v2.4 调整（按落地审计）**：把「谁被跳过 → 豁免什么」的判定收敛成**一条规则、一个入口**：
> 1. **豁免规则**：**被人明确决定不做**的节点 → 该节点负责的证据类别一律豁免
>    （不再挂在 `custom` 标志上）。以前 preflight 按节点跳过放行、gate 却仍要求同一类证据 ——
>    同一轮两个门禁结论相反。
>    注意区分两种「跳过」：**人在 testNodes 里点的跳过 / 看板跳过按钮**（人的决定 → 豁免）
>    与**预设自动判定「本次不适用」**（不是人的决定 → **不豁免**，门禁该查的还得查，
>    否则开了浏览器端到端却不校验 pageStep 这类检查会被整体绕开）；用户自己选「轻量」档
>    视为「这次端到端允许不做」的决定。
>    豁免分两层记：`presetWaivedClasses`（档位语义，与旧 `testdepth` 逐条等价）+
>    `waivedClasses`（档位之上叠加「人决定的节点跳过」与「版本回归测试选项跳过」）。
> 2. **跳过的两个来源合并成一个查询** `testselection.is_node_skipped(feature_dir, node_id)`：
>    选择（`testNodes` 决策）与运行时跳过（看板「跳过当前节点」按钮写的 `workflowSkippedNodes`）**同权**。
>    以前 summary 看两个来源、preflight 与 gate 只看一个 → 看板跳过后收工仍报「缺 E2E 产物」。
> 3. **跳过必须说清原因**：看板跳过按钮新增 `hooks/skip_node.py --reason`，原因落进 feature 记录的
>    `workflowSkipReasons`；报告第 6 章据此写「本轮按节点决策未做代码检视（原因…）」，
>    与「压根没扫到文件」区分开。
> 4. **跳过 `test.review` 仍然要交交付总结**（`dev.delivery`）—— 总结里写明未做检视及原因；
>    只有「检视该做却没做」才不要求。
> 5. **门禁认识节点选项**：`gate.required_classes` 现在按 `selection.requiredEvidence` 追加
>    `differentialTest` / `coverage` / `testEffectiveness`；`allows_skip` 比对的是**门禁类别名**
>    （`gateClass`）而不是规范键 —— 两个命名空间混用会让「必需证据不许豁免」这条保护形同虚设。
>
> **v2.3 调整（按反馈）**：版本回归测试与代码覆盖不拆独立节点（依赖运行时服务/测试执行上下文，违背依赖完整性），
> 但在 `test-nodes` 缺口的 `options` 里直接暴露节点内开关，不再只藏在 `customOption.schema`：
> `skip-ab`（`test.runtime.ab=skipped` + `abReason`）、`extra-coverage`
> （`dev.test.extraEvidence=["changed-line-coverage"]`）、`extra-effectiveness`
> （`dev.test.extraEvidence=["test-effectiveness"]`，并自动要求 `test.runtime.ab=required`）。
> 同时修正 `testselection` 解析显式 `test.runtime.ab="required"` 被误判为无效的问题。
>
> **v2.2 调整（按反馈）**：把代码检视（`run_review.py`）从 `dev.code` 后的隐式收尾环节
> 独立为 Test 阶段的可选节点 `test.review`，位于 `test.e2e` 之后、`dev.test` 之前：
> `test_review_in_progress → test_review_done`，`policy=optional`（可跳过并写原因），
> `summary:false`；新增技能 `autodev-test-review`。选择入口为 `testNodes["test.review"]`
> （默认启用；跳过须写 reason）。`summary.require_review`/`require_summary` 改为在进入或越过
> `test.review` 且未被跳过的条件下要求检视结果；跳过时不再强制检视，报告如实呈现未做代码检视。
>
> **v2.1 调整（按反馈）**：用户不再选择 `light / standard / deep` 档位——`prepare-gaps.json` 改为
> `test-nodes` 缺口，直接询问要运行哪些 Test 节点（`testNodes`）；旧 `depth` 仅保留为历史数据兼容回退。
> 每个 Test 节点完成并推进 checkpoint 后按 `skills/references/ui-continuation-guide.md` 处理阶段完成：
> 输出结果并提醒用户回到项目 UI 新建对话进入下一个已启用节点，不在当前对话直接调用下一节点技能。
> Test 节点**不使用 Human Gate**（原试行的 `human_gate_test_done.py` 已移除）；`design_done` 的原有
> Human Gate 保持不变。
>
> **v2 修订说明**：v1 稿把 Test 沿现有阶段/脚本切成 7 个节点（含独立的 `test.data`、`test.ab`、`test.browser`、
> `test.effectiveness`）。按**依赖完整性原则**复核后，该切法把需要共享过程上下文、反复往返的协同环节
> （典型如 E2E 的用例设计 ↔ 数据探索/造数 ↔ 脚本编写/验证）切到了不同节点，属于过度拆分。本稿改为
> **4 个依赖闭合节点** + **节点内可配置的协同子选项**（`options`），其余分析结论沿用。
>
> 约束：不破坏现有核心行为 —— `test_done` 证据门禁、Test 不可整体跳过、`dev.test` 五块总结、最终版报告与
> 停服务时序、在途 feature 的 checkpoint 落点、门禁豁免口径保持等价。
>
> **2026-12-30 变更**：上面「Test 不可整体跳过」这条约束**已按用户决定放开** ——
> 创建特性时（模板 `custom-v1`）五个 Test 节点一个都不勾即本轮没有 Test 阶段
> （任何节点总结都不要求，含主干节点；不入库、不出报告产物，Stop hook 总结链路整体跳过）。
> 其余约束仍然有效。文中提到「只有 `test.prepare` 与 `dev.test` 不可跳过」的地方，
> 现语义是**勾选后必需、存在即锁定**（不勾就不在本轮流程里）。

---

## 一、结论速览

1. **现状里 `light/standard/deep` 不调度执行**：只影响提问/盖章（`prepare_test.py`）、门禁豁免与加码
   （`gate.required_classes`、`preflight.check_targets_scope / check_ab_compare / check_test_depth`）、
   展示（`overview.py`、`plan_gen.py`）与技能提示词。`run_test_pipeline.py`、`testpipeline.py` 与各执行 hooks
   完全不读 depth。拆节点的本质 = 把「一套全局档位策略」换成「按节点 + 节点选项声明的策略」。
2. **拆分依据是依赖闭合，不是脚本清单**。一个节点 = 一个能独立交付并验收的能力单元：输入是上游节点的磁盘产物
   （或运行中服务这种稳定外部状态），内部步骤之间可以反复往返、共享上下文；**需要共享过程上下文的环节一律留在
   同一节点内**，作为节点内部顺序步骤或节点选项（`options`）。
3. **最终 4 个 Test 节点**（`group:"Test"`，宿主按 `group` 分组即渲染成 Test 下多张子节点卡，**无需改宿主**）：
   - `test.prepare` 测试准备（范围 / 影响分析 / 测试方案 / 缺口与用户信息 / 共享环境资源只读探测）
   - `test.runtime` 定向测试（编译构建 / 服务托管 / 早期探针 / 定向单测；**版本回归测试作为节点选项**，共享同一套 DAG、服务与资源调度）
   - `test.e2e` 端到端验证（**整体能力**：场景与用例设计 / 数据探索与造数清理 / 模式探测 / E2E 脚本编写与回放验证 / 截图与结果对账；**不拆出独立的「数据」或「浏览器」节点**）
   - `dev.test` 验收与收口（接口到库验证 / 验收判定 / 证据自检 / 收口流程 / 五块总结；**deep 质量加码作为节点选项**）
4. **兼容锚点不变**：`test.prepare` 入口 checkpoint 复用 `test_in_progress`；收口节点保留 id `dev.test`、终点
   仍是 `test_done`，两项 validator 与 `lockedNodes` 保留。五块总结、最终版报告、`require_summary`、停服务判定
   全部沿用原语义。
5. **选择机制**：新增 `board_core/review/testselection.py` 作为单一事实源（注册表 + 预设 + 解析/盖章），记录在
   `review/test-scope.json.testNodes`；启用/跳过复用 `workflowSkippedNodes` 引擎，新增「取消跳过未开始节点」；
   节点内选项（如 `test.runtime.ab`、`dev.test.extraEvidence`）一并记录，门禁按同一份选择判定。

---

## 二、现状梳理

### 2.1 看板里的 Test：单节点

`board_core/board_config.json` → `workflow.nodes` 中与 Test 相关的只有：

| 字段 | 值 |
|---|---|
| id / label / group / order | `dev.test` / 测试验证 / `Test` / 70 |
| skill | `autodev-test`（总控技能） |
| checkpoints | `["test_in_progress", "test_done"]` |
| runtimePolicy | `agentMode: "multi"`、`task.enabled: true`、`customSubagentFiles: agents/test-prepare-readonly.md, test-phase-runner.md` |
| validators | `test_verification_json`、`test_evidence_commands`（实现在 `skills/autodev/hooks/artifact_check.py::VALIDATORS`） |
| artifacts | 输入：`evidence/EVIDENCE.jsonl`、`plan.json`、`specs/**/*.md`、`design.md`(可选)、`PRD.md`(可选)；输出：`review/evidence/verification.json`(必需)、`review.html`(可选) |
| 跳过策略 | `workflow.skipPolicy.lockedNodes = ["dev.test"]` |
| 总结 | `board_core/summary.py` 的 `TEST_NODE_ID="dev.test"` 与 `NODE_FOCUS["dev.test"]` 五块 |

`code_done → test_in_progress → test_done → cicd_in_progress` 由 `workflow_compiler.py` 从节点链自动派生；
`dev.test` 的 `done` 态 `nextAction` 指向 `ops.cicd` 的技能。

### 2.2 单节点内实际执行流程（阶段 → 脚本 → 产物）

总控 `skills/autodev/autodev-test/SKILL.md` 把流程拆成五个平级阶段技能，每阶段派一个 `task` 子代理
严格串行（阶段 1 内部最多 3 个只读子代理并行准备）：

| # | 阶段技能 | 入口脚本 | 主要产物 |
|---|---|---|---|
| 1 | `autodev-test-prepare` | `update_checkpoint --checkpoint test_in_progress` → `prepare_test.py`（含共享资源只读探测、E2E 用例骨架、脚本计划/草稿、测试方案骨架、缺口） → `preflight_check.py` | `test-scope.json`、`test-plan.md`、`prepare-gaps.json`、`evidence/impact-analysis.json`、`parallel-preparation.json`、`evidence/env-probe.json`、`browser-cases.json`(骨架)、`browser-script-plan.json`、`browser-script-draft.spec.ts` |
| 2 | `autodev-test-data` | `env_probe.py`（补/重探）、声明式造数引擎（`dataexec`）、`pageprobe` | `env-probe.json`、`test-data.json`、`evidence/data-probe.json` |
| 3 | `autodev-test-runtime` | `run_test_pipeline.py`（DAG：`build → start-backend/frontend → early-probe → unit-tests → ab-compare`）；回退 `start_service.py / run_tests.py / ab_compare.py` | `review/processes.json`、`evidence/compile.txt`、`unit-test.json(+junit.xml)`、`differential-test.json`、`skipped-tests.json` |
| 4 | `autodev-test-browser` | 宿主内置浏览器 + `record_e2e.py / save_browser_script.py / finalize_browser_evidence.py` | `browser-cases.json` 定稿、`browser-test.json`、`browser-script.spec.ts/json`、`evidence/browser-mode.json`、`evidence/screenshots/`、`evidence/explore/` |
| 5 | `autodev-test-verify` | `temporary_config.py restore` → `post_verify.py --stage test` → `acceptance_facts.py` → `evidence_check.py` → `preflight_check --finish` → `update_checkpoint --checkpoint test_done` → `refresh_report.py`，最后停服务 | `verification.json`、`acceptance.json`、`selfcheck.json`、`traceability.json`、`test-effectiveness.json`、`runtime-check.json`、`changed-line-coverage.json`（按需）、`dev.test` 五块总结 |

两个调度器：

- **内层 DAG 调度器** `board_core/review/testpipeline.py`（`validate_plan / run_plan`）：通用依赖 + 资源容量 + 预算 +
  状态机（`succeeded/failed/blocked/skipped`），只认 `run_test_pipeline.py::build_plan` 产出的
  `build / service / probe / test / ab` 五类节点，**不读 depth**。
- **外层**是看板节点链：一次只在一个节点上，靠 checkpoint 推进、靠节点 skill 切换。

### 2.3 `light / standard / deep` 的全部依赖点

| 位置 | 依赖方式 | 说明 |
|---|---|---|
| `board_core/review/testdepth.py` | 唯一定义源 | `LEVELS`：`skippable_classes`（light：e2eTest/browserTest/abCompare/testEffectiveness/performanceBaseline；standard：abCompare/browserTest；deep：无）；`extra_evidence`（deep 三样：`changed-line-coverage.json`、`test-effectiveness.json`、`differential-test.json`）；`read` 优先级 context → scope → 默认 standard；`stamp` 进 `test-scope.json.depth` |
| `hooks/prepare_test.py` | 提问与盖章 | 未选/写错/默认盖章 → `test-depth` 缺口（三个 option，含做/不做描述）；`testdepth.stamp(scope)`；控制台打印档位 |
| `board_core/review/gate.py::required_classes`（178-190） | 豁免必需证据类别 | `[name for name in _detected_classes(...) if not testdepth.allows_skip(depth, name)]` |
| `board_core/review/preflight.py::check_targets_scope`（~634） | 浏览器放宽 | `light` 时前端改动但 `browser.enabled=false` 只报 NOTE，不要求 delivery 状态 |
| `board_core/review/preflight.py::check_ab_compare`（3298 起） | 版本回归测试口径 | light 缺产物只 NOTE；standard 缺产物 ERROR（可写 `skipped-tests.json` / `not-applicable.json` 豁免）；deep 不接受任何豁免，必须真产物 |
| `board_core/review/preflight.py::check_test_depth`（3539 起） | 深档加码/非法值 | 认不出的档位 ERROR；deep 要求三样额外产物存在且 `test-effectiveness.json.required === true` |
| `board_core/review/overview.py`（~930）、`plan_gen.py` | 展示 | 报告/方案中的「测试深度」、允许不做类别、额外证据 |
| `skills/autodev/autodev-test/SKILL.md`、`autodev-test-prepare/SKILL.md`、`references/workflow.md` | 提示词 | 深度问一次、写入 `test-context.json.depth`、改口重跑 prepare |
| 其余阶段技能、`hooks/run_test_pipeline.py`、`testpipeline.py`、`testexec/testscope/test_*.py` | **无引用** | 执行不按档位分支 |

**要点**：真正决定“缺了算不算错”的只有 `gate` / `preflight` 两处，其余是提问与展示；拆节点时只要把这两处的
策略输入换成新的「节点选择解析器」（读不到选择数据时回退 `testdepth` 预设），行为即与现状等价。

### 2.4 拆分时必须守住的不变量

1. **Test 不能被整体跳过、`test_done` 必须有真证据**：`dev.test` 留在 `lockedNodes`，两项 validator 原样保留。
2. **`test_done` 终点语义不变**：最终版报告、五块总结、`require_summary` 的「总结写了但没推进 test_done」拦截、
   `gate` 新鲜验证判定都以 `test_done` 为准。
3. **停服务时序不变**：`finishgate.stop_allowed` 依赖 `preflight_check --finish` 标记；`services.test_stage_done /
   test_stage_state` 必须在**整个 Test 阶段（任意子节点进行中）**返回 `in_progress`，否则 TTL 会提前收掉服务。
4. **每个节点 skill 名唯一**（`board_core/contracts.py:319-321` 禁止同一 skill 绑定多个节点）。
5. **被跳过节点的流转必须能桥接**：`_active_nodes` + `_drop_broken_inputs` 已支持，但节点 `artifacts.inputs`
   必须如实声明生产方，否则跳过后的落地 precheck 会误报。
6. **旧 feature 的 checkpoint 必须仍可解析**：`test_in_progress` / `test_done` 两个名字保留。

---

## 三、边界识别：依赖完整性原则

### 3.1 原则：节点 = 依赖闭合的能力单元

一个节点成立的最低条件（全部满足才拆，任一不满足就留在同一节点内）：

1. **独立输入**：只依赖上游节点的磁盘产物或稳定外部状态（如运行中的服务、端口），不依赖另一个节点的
   「过程上下文 / 尚未落盘的决定 / 反复往返的问答」；
2. **独立产出**：有明确的产物集合，下游只读产物即可继续；
3. **独立验收**：有可判定的完成标准与重试上限，失败不回滚上游语义；
4. **内部协同留在节点内**：存在强往返的步骤（探索 → 设计 → 造数 → 试跑 → 修正）作为一个整体交给同一个会话，
   不按脚本或阶段名切开。

**被禁止的拆法**：把一条能力链里共享上下文、需要根据对方结果反复调整的环节拆到不同节点，仅靠文件交接；
或把“可选开关”等同于“必须独立节点”。

### 3.2 E2E 依赖图：为什么它是**一个整体能力**

现网 E2E 实际跨越「场景与用例设计 → 数据 → 脚本 → 证据」四个环节，依赖是双向/往返的，不是单向流水线：

```
PRD 验收标准 ─┐
前端改动/页面 ─┼→ 测试场景与用例设计（browser-cases：menu/page/actions/expected/assertion/focus/data/criteria）
后端可见输出 ─┘        │
                       ├─→ 数据场景枚举（每条依赖数据的用例、被动波及页面）─→ 数据探索
                       │        ├─ 页面实际请求 pageRequest / 可见筛选项 filterOptions（读前端 + 实登页面）
                       │        ├─ 后端接口/表结构分析（读后端代码）→ 只读查库/接口确认有没有数
                       │        ├─ 未命中 → 声明式造数（批准在用户 TTY）→ 带筛选条件复查
                       │        └─ 回写 test-data.json 的 frontendFilters[].pageStep / param
                       │               ↑↓ 用例 actions 必须与 pageStep 对齐（否则页面默认条件查不到 → 误判）
                       ├─→ 服务运行中（runtime 节点产物/状态）→ 页面可访问、可手动登录
                       └─→ 模式探测（回放能力）→ 脚本编写（browser-script.spec.ts）→ 注册 → 回放验证
                                └─ 修 1 次 / 重跑 1 次；结果、截图、shotReview、四态判定
                                     └─→ browser-test.json 与 browser-cases 双向对账
                                          └─→ criteria 覆盖率 → 下游验收判定（verify）
```

强耦合证据（拆开就会割裂上下文或漏环节）：

- **数据探索依赖页面与后端代码**：`filterOptions`（登录人可见筛选项）来自页面真实请求，`pageRequest.params`
  是真枚举码；造出来的数据必须能被页面筛选项查到。`preflight` 有「用例 ↔ 数据 ↔ 页面筛选 ↔ 结果」四环错误级门禁
  （`check_scenario_data_coverage`、`check_data_source_alignment`、`check_page_probe_alignment`、
  `check_request_enum_values`），断在哪一环都要靠同一上下文里反复核对来修。
- **用例设计依赖数据探索结果**：`actions` 必须写「哪组筛选条件有数据」（来自 `pageStep`）；只读骨架无法定稿。
- **脚本编写依赖用例定稿 + 数据定稿 + 真实页面/登录态**：脚本里的等待、定位、断言文本取自用例与实测筛选项；
  修复轮次与数据/用例的调整交织。
- **验收关联依赖 E2E 结果**：`acceptance.json` 的 `criteria` 关联、`acceptance_facts.py` 读 `browser-cases.json`；
  用例改动会影响验收判定。
- **被迫中断的后果**：若把 `test.data` 做成独立节点、`test.browser` 做成另一节点，数据节点不知道脚本阶段
  发现的页面真实筛选项/遮挡/接口差异，脚本节点也不能回到数据节点补造数（节点是线性链，只能靠人工改产物再
  回头重跑），极易出现「造了数但页面筛不出」「多条用例共用 data id」「被动波及页面漏造数」。

**结论**：E2E 必须作为**一个节点 `test.e2e`** 整体交付，节点内部包含：
前端/后端影响落地 → 场景与用例设计（定稿）→ 数据探索与造数/清理 → 页面筛选对账 → 服务与登录态确认 →
模式探测 → 脚本编写/注册/回放验证（含合法回退）→ 截图与 shotReview → 结果四态与双向对账 → E2E 证据收编。
`autodev-test-data`（业务数据部分）与 `autodev-test-browser` 两个技能合并为 `test.e2e` 的内部步骤/参考文档，
**不再单独成节点**。

### 3.3 运行时集群：版本回归测试为什么不单独成节点

`test.runtime` 内部 DAG 的依赖与资源共享关系：

- `env-probe`（共享资源只读探测）→ `build`（可复用构建产物 `buildcache`）→ `start-backend/frontend`（服务登记、
  端口、临时配置）→ `early-probe`（一次性探针授权）→ `unit-tests` ↔ `ab-compare`；
- 版本回归测试与单测共享：同一批构建产物、同一套运行中服务、同一 probe 授权、同一片数据库（写接口用例需与单测串行，
  只读用例 + 产物启动才允许并行 `_ab_parallel_reason`）、同一预算/租约（`execution_lease`）、同一资源容量表；
- 版本回归测试的端口分配（Java 8080~8099）、服务起停与诊断、`runtime-state.json` 断点续跑都依赖 runtime 的编排状态；
- 拆成独立节点会丢失版本回归测试与单测并行的调度优化、需要跨节点传递「服务还活着 + 哪个端口 + 哪个 worktree」的隐式状态，
  并把「起服务失败 / 探针失败」的归因拆散到两个节点。

**结论**：版本回归测试留在 `test.runtime` 内，作为**节点选项** `options.ab = enabled | skipped | required`（跳过需原因，
deep 预设下 required 不可跳）。同理 `env-probe` 留在 `test.prepare`（只读、只依赖 `test-targets.json` 的
`envResources`，是运行时与 E2E 共同的前置探测）。

### 3.4 收口集群：deep 加码为什么留在 `dev.test`

- 接口到库验证（TestBase 自建数据、Schema/SQL 对账）与验收判定、证据自检、五块总结共享同一批 `review/evidence/`
  产物与 `verification.json` 生命周期（改码即失效由 `verified_digest_guard` 控制）；
- deep 的「变更行覆盖率」「测试有效性 RED→GREEN 抽查」需要**在真实测试环境里临时改测试/代码再恢复**，
  与收口阶段的“改码后重跑受影响验证”同属一个验证闭环，拆成独立节点会把「改码—作废—重验」拆到两个节点；
- 报告刷新（`refresh_report.py`）与停服务（`finishgate`）必须排在 `test_done` 之后，是收口节点的一部分。

**结论**：deep 加码作为 `dev.test` 的**节点选项** `options.extraEvidence = [] | ["changed-line-coverage",
"test-effectiveness"]`（启用时 `test-effectiveness.json.required` 必须为 true，版本回归测试选项相应为 required），
不单独设节点。

### 3.5 被否定的拆法（v1 七节点稿的问题）

| v1 拆法 | 问题 |
|---|---|
| `test.data` 独立节点（业务数据） | 数据场景来自 E2E 用例/被动波及页面；页面筛选口径来自前端/实登页面；造数要按用例 actions 反复对账。拆出后 E2E 节点无法回补数据，数据节点也无法知道脚本阶段的真实页面约束 |
| `test.browser` 独立节点（浏览器自动化） | 只承接“脚本执行”，把场景/用例设计、数据前提、验收 criteria 关联留在其他节点 → 变成只做自动化的碎片，遗漏后端可见输出、被动波及页面、数据驱动用例等必要环节 |
| `test.ab` 独立节点 | 与单测共享运行中服务/构建产物/数据库争用/probe 授权；拆出丢失并行调度、引入跨节点隐式运行状态依赖 |
| `test.effectiveness` 独立节点 | RED→GREEN 需改测试/代码并恢复，与收口验证的“改码作废、重验、取证”耦合；单独节点会割裂验证闭环 |
| 把 E2E 场景/用例设计放在 `test.prepare` | 用例 actions/expected/assertion 必须结合数据探索与真实页面才能定稿；prepare 只能给骨架，定稿与数据/脚本必须同属 E2E 节点 |

---

## 四、目标模型

### 4.1 四个 Test 节点

全部 `group: "Test"`，顺序 70~74。

> **2026-12-22 调整**：编译构建与服务托管挪到 `test.prepare`，`test.runtime` 挪到 `test.review` 之后，
> 于是节点链变成 **测试准备 → 端到端验证 → 代码检视 → 定向测试 → 测试验收与收口**。
> 原因：端到端验证紧接测试准备，打的就是准备节点起好的服务；定向单测与代码检视互不依赖，放后面。
> 只有 `test.prepare` 与 `dev.test` 不可跳过，`test.runtime` 改成可跳过（跳过须写原因）。
> （2026-12-30 起：这条已改为「勾选后必需、存在即锁定」——创建特性时（模板 `custom-v1`）
> 五个 Test 节点都可以不勾；不勾就不在本轮流程里，见本文开头的变更说明。）

| 顺序 | 节点 id | 看板标题 | skill（唯一） | checkpoints | 职责（整体描述） | 默认策略 |
|---:|---|---|---|---|---|---|
| 70 | `test.prepare` | 测试准备 | `autodev-test-prepare`（改造） | `test_in_progress` → `test_prepare_done` | 测试范围（只覆盖本次改动）、前后端影响分析、测试方案、缺口一次问完与用户信息确认（含测试节点组合选择）、共享环境资源只读探测（`env-probe.json`）、**编译构建与前后端服务托管**（`run_test_pipeline.py --phase prepare`）。输出 `test-scope.json`、`test-plan.md`、`prepare-gaps.json`、`impact-analysis.json`、`env-probe.json`、**`compile.txt`**、**`processes.json`**。**不生成 E2E 用例定稿/脚本/数据** | 必需（锁定） |
| 71 | `test.e2e` | 端到端验证 | `autodev-test-e2e`（新，整合 data + browser 与 E2E 准备） | `test_e2e_in_progress` → `test_e2e_done` | **E2E 整体能力**：前端/后端影响落地 → 场景与用例设计（PRD 验收标准派生、被动波及页面）→ 数据探索与造数/清理（页面请求、筛选项、先查后造、对账）→ 模式探测 → 脚本编写/注册/回放验证 → 截图与 shotReview → 结果四态与双向对账 → E2E 证据收编（`browser-cases.json`、`test-data.json`、`data-probe.json`、`browser-mode.json`、`browser-test.json`、`browser-script.*`、`screenshots/`） | 可选/按适用性：本次有前端改动或后端用户可见输出 → 启用；否则跳过并写理由；启用后可单独跳过（须原因） |
| 72 | `test.review` | 代码检视 | `autodev-test-review` | `test_review_in_progress` → `test_review_done` | 运行 `hooks/run_review.py` 扫描本次未提交改动，生成检视结果、总结与中间版报告 | 可选；跳过须写原因 |
| 73 | `test.runtime` | 定向测试 | `autodev-test-runtime`（改造） | `test_runtime_in_progress` → `test_runtime_done` | **只跑定向单测与版本回归测试**（`run_test_pipeline.py --phase test`），**复用测试准备节点已起好的服务**（不重复编译、不重复起服务）；**内置可选子步版本回归测试**（`options.ab`）。输出 `unit-test.json`、`differential-test.json`（ab 启用时）、`skipped-tests.json` | 可选（跳过须写原因）；`ab` 默认随预设 |
| 74 | `dev.test` | 测试验收与收口 | `autodev-test-verify`（改造） | `test_verify_in_progress` → `test_done` | 接口到数据库验证（TestBase 自建数据）、验收逐条判定、可信验证与证据自检、**可选 deep 质量加码**（`options.extraEvidence`：变更行覆盖率、RED→GREEN 有效性抽查）、临时配置还原、`preflight --finish` → `test_done` 校验 → 最终版报告 → 五块总结 → 最后停服务 | 必需（锁定） |

`summary: false` 放在 `test.prepare` / `test.e2e` / `test.review` / `test.runtime` 上；`dev.test` 保留五块总结。
`runtimePolicy` 按节点实际需要配置：`test.prepare` 可保留 `multi + task.enabled`（并行只读准备）；
`test.runtime` 保留 `multi + task`（DAG 并行）；`test.e2e` 需要内置浏览器能力（沿用现状：`multi` 下 task 子代理
保留浏览器工具，或按实际运行方式直接主会话执行）；`dev.test` 保持现状即可。

### 4.2 节点定义方式（`board_core/board_config.json`）

常规工作流节点，不需要新 DSL；节点策略元数据（`policy` / `waives` / `evidence` / `preset_defaults` / `options`
定义）放 `testselection.py` 注册表，配置只保留看板字段。

```json
{
  "id": "test.e2e",
  "label": "端到端验证",
  "group": "Test",
  "order": 72,
  "skill": "autodev-test-e2e",
  "summary": false,
  "runtimePolicy": {
    "agentMode": "multi",
    "toolCustomConfig": { "task": { "enabled": true } },
    "subagentConfig": { "customSubagentFiles": ["agents/test-phase-runner.md"] }
  },
  "states": [],
  "checkpoints": ["test_e2e_in_progress", "test_e2e_done"],
  "artifacts": {
    "inputs": [
      { "id": "context", "label": "用户上下文", "artifactType": "json", "path": "review/test-context.json", "required": false },
      { "id": "targets", "label": "测试目标", "artifactType": "json", "path": "review/test-targets.json", "required": true },
      { "id": "scope", "label": "测试范围", "artifactType": "json", "path": "review/test-scope.json", "required": true },
      { "id": "impact", "label": "影响分析", "artifactType": "json", "path": "review/evidence/impact-analysis.json", "required": true },
      { "id": "env_probe", "label": "环境资源探测", "artifactType": "json", "path": "review/evidence/env-probe.json", "required": false }
    ],
    "outputs": [
      { "id": "browser_cases", "label": "端到端用例清单", "artifactType": "json", "path": "review/browser-cases.json", "required": true },
      { "id": "test_data", "label": "数据前提清单", "artifactType": "json", "path": "review/test-data.json", "required": true },
      { "id": "data_probe", "label": "数据探测记录", "artifactType": "json", "path": "review/evidence/data-probe.json", "required": true },
      { "id": "browser_mode", "label": "浏览器模式探测", "artifactType": "json", "path": "review/evidence/browser-mode.json", "required": true },
      { "id": "browser_test", "label": "端到端结果", "artifactType": "json", "path": "review/evidence/browser-test.json", "required": true }
    ]
  },
  "validators": []
}
```

收口节点保持原定义，仅起点 checkpoint 改为 `test_verify_in_progress`（终点仍 `test_done`）；validators 不变。

配套配置：

- `skipPolicy.lockedNodes`：`["test.prepare", "test.runtime", "dev.test"]`（`test.e2e` 按适用性可跳过；
  预设把 `test.e2e` 标为 required 时由动态 required 校验拦截跳过）。
- `stageLabels`：`test_in_progress` 改为「Test / 测试准备」；其余新 checkpoint 由 `_derive_stage_labels` 自动生成。
- `initial` 不变（`test_in_progress` 仍是首节点入口）；`needs_fix` 目标列表保留 `test_in_progress` 即可
  （派生逻辑会与已知起点求交）。
- 编译后自动得到流转：`code_done → test_in_progress → test_prepare_done → test_runtime_in_progress →
  test_runtime_done → test_e2e_in_progress → test_e2e_done → test_verify_in_progress → test_done → cicd_in_progress`；
  跳过 `test.e2e` 时由 `_mark_skipped_nodes` 桥接为 `test_runtime_done → test_verify_in_progress`。

### 4.3 「Test 下呈现多个子节点」的呈现机制

- 宿主 `HarnessBoardView.tsx::groupStageNodes()` 按 `node.group` 分组；Test 组卡片显示「4 个节点」与进度，
  `Selected Stage` 面板逐张渲染子节点卡（标题、状态、产物数/事件数、可选「跳过当前节点」按钮）。
  **只改插件 `board_config.json` 即可生效，不改宿主**。
- `inspect_state.py::build_run_context` 逐节点算 `derive_node_status` 输出 `run.nodes`；
  `build_workflow_shell` 保留 `group`，剥离 `checkpoints/order/skill/artifacts/validators/guards`。
- 宿主 `skippableNodes` 来自 `route_checkpoint.py::skippable_node_ids`（受 `lockedNodes` + 新增动态 required 约束）；
  被跳过的节点仍以 `skipped` 状态出现在节点数组里（看板显示「已跳过」）。
- 真正的树形折叠需要宿主改类型与渲染；本方案不依赖（可选在节点配置里加 `parentId: "test"` 供未来透传）。

### 4.4 产物所有权调整（保持旧入口兼容）

当前 `prepare_test.py` 同时做了「范围/影响/方案/缺口」和「共享资源探测 + E2E 用例骨架 + 脚本计划/草稿」。
按 3.2 的边界：

- `test.prepare` 阶段只做范围级：`prepare_test.py --stage scope`（范围、影响分析、测试方案、缺口、env-probe、
  `testNodes` 盖章与预跳过），**不生成** `browser-cases.json` / `browser-script-plan.json` / `browser-script-draft.spec.ts`；
- `test.e2e` 节点入口调用抽出的 `hooks/prepare_e2e.py`（或 `prepare_test.py --stage e2e`）：基于 prepare 的
  scope/impact/PRD 生成用例骨架/脚本草稿并补齐 E2E 缺口（`browser-cases.*` / `test-data`）；
- **兼容**：`prepare_test.py` 默认仍是 `--stage all`（等价现状，供旧总控/旧测试/手动流程）；仅节点拆分链路显式传
  `--stage scope` / `--stage e2e`。`preflight_check.py` 增加 `--stage scope`（或按 `testNodes` 跳过尚未轮到的
  E2E 产物检查），避免 prepare 节点收口时因 E2E 产物尚未生成误报；`--finish` 仍跑全量 `check_all`。

---

## 五、选择与调度逻辑

### 5.1 单一事实源：`testNodes` 选择

新增 `board_core/review/testselection.py`：

- `NODE_REGISTRY`：4 个节点的元数据（id、label、skill、checkpoints、`policy: required|optional`、
  `waives: (...)` 可豁免证据类别、`evidence`、预设默认、`options` 定义：
  `test.runtime.ab`、`dev.test.extraEvidence`、`test.e2e.required` 等）。
- `read(feature_dir)`：优先级 **显式 `testNodes`（context）→ 显式 `depth` 预设（context）→ scope 快照
  （testNodes / depth）→ 默认预设 standard**；scope 里 `source: "default"` 的盖章不算用户显式选择；
  未知节点 id / 未知选项 / 非法取值返回 `problem`，不静默。
- `stamp(scope, feature_dir)`：写 `test-scope.json.testNodes`，并继续写 `depth` 兼容旧读方。
- 查询函数（替代 `testdepth.allows_skip / extra_evidence`）：`allows_skip(selection, class)`、
  `extra_evidence(selection)`、`required_nodes(selection)`、`enabled_nodes(selection)`、`option(selection, node, key)`。
- `testdepth.py` 保留不动，作为「depth → preset」解析器与旧功能兜底；无 `testNodes` 的旧产物走它，结果逐条等价。

`review/test-context.json`（用户口径入口）：

```json
{
  "depth": "standard",
  "testNodes": {
    "test.e2e": "enabled",
    "options": {
      "test.runtime": { "ab": "skipped", "abReason": "纯文档改动，无接口变更" },
      "dev.test": { "extraEvidence": ["changed-line-coverage"] }
    }
  }
}
```

`test-scope.json.testNodes` 盖章形状（机器消费）：

```json
{
  "preset": "standard",
  "source": "context",
  "decisions": {
    "test.prepare": { "state": "enabled", "policy": "required" },
    "test.runtime": { "state": "enabled", "policy": "required" },
    "test.e2e": { "state": "skipped", "policy": "optional", "reason": "本次无前端改动且无用户可见输出" },
    "dev.test": { "state": "enabled", "policy": "required" }
  },
  "options": {
    "test.runtime": { "ab": "skipped", "abReason": "纯文档改动，无接口变更" },
    "dev.test": { "extraEvidence": [] }
  },
  "required": ["test.prepare", "test.runtime", "dev.test"],
  "waivedClasses": ["e2eTest", "browserTest", "abCompare"],
  "requiredEvidence": []
}
```

### 5.2 启用 / 跳过 / 组合实现

| 诉求 | 落点 | 机制 |
|---|---|---|
| 不跑某个可选**节点**（`test.e2e`） | `state.json.features.<f>.workflowSkippedNodes` | 复用 `prepare_skip_update`（`skip_node.py` / 看板按钮）：跳过当前节点并落到下一活跃节点起点、校验落地 precheck；或预跳过尚未开始的节点（不动 checkpoint）。编译时 `_mark_skipped_nodes` 标记、`_drop_broken_inputs` 摘输入、`_derive_*` 自动桥接 |
| 重新启用（之前跳过、尚未开始的可选节点） | 同上 | 新增 `skip_node.py --enable-node <id>`（或 `update_checkpoint.py --enable-node`）：仅允许对**位于当前节点之后**的节点；从 `workflowSkippedNodes` 移除并重编译校验；已越过/已完成的拒绝 |
| 预跳过（预设/自动判定） | `test-scope.testNodes.decisions` + `workflowSkippedNodes` | `prepare_test.py` 解析后由 `hooks/apply_test_selection.py` 幂等写入（未来节点跳过，不动 checkpoint） |
| 节点内子步开关（版本回归测试 / deep 加码） | `test-scope.testNodes.options` | **不切节点**：`test.runtime` 的 skill 按 `options.ab` 决定 `run_test_pipeline.py` 是否带 `--no-ab` / 是否调 `ab_compare.py`；`dev.test` 按 `options.extraEvidence` 决定是否做覆盖率与 RED→GREEN 抽查；门禁按同一份 options 判定 |
| 不可跳（必跑） | 静态 `skipPolicy.lockedNodes` + 动态 `selection.required` | `validate_skip_request / skippable_node_ids` 增加 `required_nodes` 入参：`prepare_skip_update` 与 `route_checkpoint` 都合并传入；看板 `skippableNodes` 与脚本跳过同一规则拒绝 |

说明：

- 外层仅支持线性链上的子集组合（`_derive_checkpoint_transitions` 按数组相邻连接），不支持跨节点并行/任意 DAG；
  节点内部并发由 `test.runtime` 的内层 DAG 承担。
- 失败不自动跳过：节点失败/阻塞时 checkpoint 不推进，停在本节点；仅显式跳过或预跳过才进入下一节点。
- **选项的合法性由 `testselection` 校验**：`test.runtime` 被跳过时 `ab` 选项无意义（忽略）；`dev.test` 设
  `extraEvidence` 含 `test-effectiveness` 时自动联动要求版本回归测试为 `required` 并在收口时校验产物与 `required: true`；
  `ab=skipped` 但 `extraEvidence` 要求版本回归测试 → 报冲突 `problem`（不静默）。

### 5.3 节点间交接与执行流

```
code_done
 └→ test.prepare（test_in_progress → test_prepare_done）
      # prepare_test --stage scope：范围/影响/方案/缺口/env-probe；解析并盖章 testNodes；应用预跳过
      └→ test.runtime（test_runtime_in_progress → test_runtime_done）
           # 起服务、探针、单测；options.ab=enabled 时同 DAG 跑版本回归测试（保留并行与共享资源调度）
           └→ test.e2e?（test_e2e_in_progress → test_e2e_done）
                # E2E 整体：用例设计 → 数据探索/造数/对账 → 模式探测 → 脚本/回放/验证 → 截图与证据
                │   （内部顺序步骤 + 既有重试上限，全部在同一个节点/会话内往返）
                └→ dev.test（test_verify_in_progress → test_done）
                     # 接口到库验证 → 验收判定 → 证据自检 → deep 加码(按 options)
                     # → temporary_config restore → preflight --finish → update_checkpoint test_done
                     # → refresh_report → 五块总结 → stop_services
                          └→ cicd_in_progress
```

跨节点依赖只有两类，都是稳定契约：**磁盘产物**（见各节点 artifacts）与 **运行中服务**（`test.runtime` 起完服务
保留到收口，`test.e2e` 与 `dev.test` 复用；`stop_services.py` 只在 `preflight --finish` 通过且 `test_done` 后停）。
节点 skill 自带起止 checkpoint 命令（沿用 `autodev-design/autodev-plan` 写法）：进入时 `update_checkpoint
--checkpoint <start>`（幂等，或由上一节点 done 态自动进入），完成时 `update_checkpoint --checkpoint <done>`；
`dev.test` 的 done 仍是 `test_done`，两项 validator 在此时由 `state_checkpoint.check_stage_outputs` 执行。

总控 `autodev-test` 保留但降级为「手动一次跑完整 Test」的编排入口与文档索引（兼容旧习惯/旧测试），托管与看板
流程不再经过它；其中深度章节改为「节点与节点选项」说明，指向各节点技能。

---

## 六、与 light / standard / deep 的兼容映射与默认行为

### 6.1 预设 → 节点决策 / 选项（与现状逐条等价）

| 预设 | 节点决策 | 节点选项 | 门禁口径（`gate` / `preflight`） | 对应现状 |
|---|---|---|---|---|
| `light` | 启用 prepare / runtime / dev.test；`test.e2e` = **skipped**（理由：档位允许不做端到端） | `test.runtime.ab = skipped`（理由：档位允许）；`dev.test.extraEvidence = []` | `waivedClasses = e2eTest, browserTest, abCompare, testEffectiveness, performanceBaseline`；browser 关闭/版本回归测试缺失只 NOTE；`required_classes` 过滤同类 | 旧 light：`skippable_classes` 相同；`check_targets_scope` light NOTE；`check_ab_compare` light NOTE |
| `standard`（默认） | 启用 prepare / runtime / dev.test；`test.e2e`：本次有前端改动或后端用户可见输出 → **enabled**，否则 skipped（自动判定 + 原因） | `test.runtime.ab = enabled`（optional，可跳过并写原因）；`extraEvidence = []` | `test.e2e` 跳过/关闭：沿用现状 `check_targets_scope`（有 delivery 状态可放行，否则 ERROR）；版本回归测试跳过必须写原因（WARN，不静默）；其它缺证据照常 ERROR | 旧 standard：版本回归测试/browser 允许记原因不做，其它缺了要补 |
| `deep` | 启用 prepare / runtime / dev.test；`test.e2e` 规则同 standard（适用时启用） | `test.runtime.ab = **required**`（不可跳）；`dev.test.extraEvidence = ["changed-line-coverage", "test-effectiveness"]`（`test-effectiveness.required=true`） | 版本回归测试不接受任何豁免（缺产物/写原因/整类不适用都 ERROR）；三样硬证据必须存在（`differential-test.json` 由 ab=required 保证）；`allows_skip` 对被标 required 的类别不放行；**注意**：旧 deep 的“完全不豁免”实际只落在版本回归测试与三样硬证据上（`check_ab_compare` / `check_test_depth`），browser 仍按 `check_targets_scope` 的适用性+delivery 状态口径，本映射保持同一严格度，不额外收紧 | 旧 deep：`extra_evidence` 三样 + 版本回归测试不可豁免 + `required=true` |
| 自定义（显式 `testNodes`） | 按用户逐节点 enabled/skipped，未提及的取 `depth` 预设或默认 standard 预设 | 按用户逐项覆盖；冲突/非法值报 `problem` | 按节点决策 + 选项 + 动态 required 计算，**depth 不再覆盖显式选择** | 新增能力 |

### 6.2 默认行为

- 新 feature、用户未指定 depth 也未指定节点：`prepare` 节点按共享 `ask-user-question` 问一次
  （标准(Recommended) / 轻量 / 深度 / 自定义节点），**不静默跑**（保留 v1.3.1 的“必须问一次”）；用户拒绝或说按默认 →
  standard 预设。
- 用户只说深度 → 与现状执行、门禁结果完全一致（上表展开）。
- 用户未回答直接跑：缺口未消，`scope.testNodes.source = "default"`、standard 预设，报告与收口检查照常点名。
- 默认锁定：`test.prepare`、`test.runtime`、`dev.test`；`test.e2e` 可按适用性跳过，standard 下启用后可
  单独跳过（须原因），`options.ab` 默认随预设。
- 自动判定：`test.prepare` 根据 `scope`（前端改动文件）与 `uservisible.detect`（后端用户可见输出迹象）
  决定 `test.e2e` 默认启用或跳过并写原因，依据写进 `test-scope.json.testNodes.decisions[*].reason`。

### 6.3 旧数据 / 在途 feature 兼容

| 场景 | 结果 |
|---|---|
| 旧 feature 停在 `code_done` | 派生下一节点 = `test.prepare`（`test_in_progress`），与现状进入 Test 等价 |
| 旧 feature 停在 `test_in_progress` | `test_in_progress` 仍是 `test.prepare` 入口 → 落在 `test.prepare` 进行中；已有产物不被覆盖（除非 `--refresh`）；scope 无 `testNodes` → 按旧 `depth` 推导预设，门禁口径不变 |
| 旧 feature 停在 `test_done` | `test_done` 仍是 `dev.test` 终点 → 完成态不变；`cicd_in_progress` 流转不变 |
| 旧产物无 `testNodes` | 所有消费方回退 `testdepth.read()`，行为同现状 |
| 旧 `test-context.json` 只有 `depth` | 预设展开；补写 `testNodes` 后重跑 `prepare_test.py` 重新盖章（同现在改 depth 重跑规则） |
| 旧总控/手动流程仍调 `prepare_test.py` | 默认 `--stage all` 行为不变（仍生成 E2E 骨架/草稿），测试与手动流程不受影响 |
| 旧测试/工具断言节点列表或阶段标签 | Test 节点数从 1 变 4；`dev.test` 仍在末尾、`test_done` 流转不变；`tests/` 中现有 `dev.test` 引用仅 1 处，需同步更新节点清单断言 |

### 6.4 未知输入处理

- `testNodes` 出现未知节点 id / 非法状态 / 未知选项或选项冲突 → `prepare_test.py` 缺口点名 +
  `preflight.check_test_selection` ERROR，不静默回落。
- 尝试跳过 locked/required 节点 → `validate_skip_request` 返回明确错误，看板 `skippableNodes` 不列出。

---

## 七、需要修改的模块清单

### 7.1 新增

| 文件 | 作用 |
|---|---|
| `board_core/review/testselection.py` | 节点注册表（4 节点 + options 定义 + waives/evidence/preset）、`read/stamp/resolve`、`allows_skip / extra_evidence / required_nodes / enabled_nodes / option`、旧 `testdepth` 兜底 |
| `skills/autodev/autodev-test-e2e/SKILL.md` + references | E2E 整体节点技能：整合原 `autodev-test-data`（业务数据探索/造数/对账）与 `autodev-test-browser`（用例/模式探测/脚本/回放/截图/证据）的正文与引用 |
| `hooks/prepare_e2e.py`（或 `prepare_test.py --stage e2e`） | 从 `prepare_test.py` 抽出的 E2E 准备：用例骨架/脚本计划草稿/E2E 缺口（由 E2E 节点入口调用） |
| `hooks/apply_test_selection.py` | 把 `testselection` 解析结果幂等落成 `workflowSkippedNodes`（跳过未来可选节点），打印节点选择摘要 |

### 7.2 修改

| 文件 | 改动 |
|---|---|
| `board_core/board_config.json` | `dev.test` 拆为 4 个 Test 节点（3 节点 + 收口）；`summary:false` 中间节点；`skipPolicy.lockedNodes = ["test.prepare","test.runtime","dev.test"]`；`stageLabels` 更新 `test_in_progress`；`validators` 仅 `dev.test` 保留；按节点声明 artifacts 与 runtimePolicy |
| `board_core/workflow.py` | `validate_skip_request / skippable_node_ids` 增加 `required_nodes` 参数（静态 locked ∪ 动态 required） |
| `hooks/update_checkpoint.py`、`hooks/skip_node.py`、`hooks/route_checkpoint.py` | 传动态 required；新增 `--enable-node`（仅当前节点之后的可选节点可取消跳过）；路由输出不变 |
| `hooks/prepare_test.py` | 新增 `--stage scope|e2e|all`；`scope` 阶段去掉 E2E 用例/脚本/数据骨架与对应缺口（挪到 `prepare_e2e.py`）；盖章 `scope.testNodes`（保留 `scope.depth`）；调用 `apply_test_selection` 应用预跳过；缺口改为 `test-nodes` 直接选节点（`nodes` / `options` / `customOption`；不再询问 light/standard/deep 档位） |
| `board_core/review/gate.py` | `required_classes` 改读 `testselection.allows_skip`，无选择数据回退 `testdepth` |
| `board_core/review/preflight.py` | `check_targets_scope / check_ab_compare / check_test_depth` 改读 `testselection`（保留旧函数名）；新增 `check_test_selection`（未知值/冲突/required 节点产物/`test-effectiveness.required`）并挂进 `check_all`；`preflight_check.py` 增加 `--stage scope`（按 `testNodes` 跳过尚未轮到的 E2E 产物检查）；E2E 类检查（browser-cases/test-data/场景-数据-页面四环）仅在 `test.e2e` 启用时要求，跳过时按 waived 口径处理并如实记录原因 |
| `board_core/review/overview.py`、`plan_gen.py` | 展示节点决策/选项（启用/跳过/理由/必需证据）；保留旧「测试深度」行（有 depth 时） |
| `board_core/review/services.py` | **`test_stage_done / test_stage_state` 改为按 Test 组节点判定**：任意 Test 子节点 checkpoint 属进行中，`test_done` 才完成（否则中间节点期间 TTL 误停服务） |
| `hooks/verified_digest_guard.py` | `VERIFIED_CHECKPOINTS` 增加全部新 Test checkpoint（`test_prepare_done`、`test_runtime_*`、`test_e2e_*`、`test_verify_in_progress`；`test_in_progress`/`test_done` 已有） |
| `skills/autodev/autodev-test-prepare/SKILL.md` | 范围级准备：只做范围/影响/方案/缺口/env-probe/节点选择确认；去掉“生成 E2E 用例/脚本/数据骨架”的步骤说明（指向 E2E 节点）；进入/完成 checkpoint 命令按节点 |
| `skills/autodev/autodev-test-runtime/SKILL.md` | 按 `testNodes.options.test.runtime.ab` 决定 pipeline 是否带 `--no-ab` / 是否调 `ab_compare.py`；其余不变；起止 checkpoint 命令 |
| `skills/autodev/autodev-test-verify/SKILL.md` | 按 `options.dev.test.extraEvidence` 决定覆盖率 / RED→GREEN 抽查；保留 `test_done` + 收口顺序 + 五块总结；起止 checkpoint 命令 |
| `skills/autodev/autodev-test/SKILL.md` | 深度章节改为节点/选项说明；保留总控作为手动整段入口；派发表改为 4 节点技能路径 |
| `skills/SUMMARY-CONTRACT.md` | 说明中间 Test 节点不交总结，`dev.test` 五块不变 |
| `agents/test-phase-runner.md` 等 | 如 E2E 节点继续用子代理执行内部步骤，更新提示词中的技能路径（`autodev-test-e2e`）与数据/浏览器引用 |
| `tests/test_review_gates.py` 等 | `TestDepthTests` 迁移/扩充到 `testselection`；新增配置/跳过/预设等价/选项联动断言 |

### 7.3 明确不改

- **宿主 `CmbCoworkAgent`**：不改（分组渲染、跳过按钮、checkpoint 路由由插件输出驱动）。
- `hooks/run_test_pipeline.py` 与 `board_core/review/testpipeline.py` 内核：DAG 调度、预算、资源容量、状态机、
  版本回归测试与单测并行判定 `_ab_parallel_reason`、Java 端口区间等全部保留；仅 `test.runtime` skill 按选项决定 `--no-ab`。
- `board_core/summary.py` 五块契约与 `NODE_FOCUS["dev.test"]`、`hooks/require_summary.py`、
  `hooks/collect_summary.py`、`board_core/review/lint.py`、`artifact_check.py` 两项 validator。
- `hooks/hooks.json`：PostSkillUse matcher `autodev-test.*` 覆盖 `autodev-test-e2e`（新技能名保持此前缀）。
- `board_core/review/page.py` 报告页（数据驱动 `view["stages"]`）。
- 数据/浏览器相关脚本本体（`dataexec.py`、`pageprobe.py`、`browserplan.py`、`finalize_browser_evidence.py`、
  `save_browser_script.py`、`record_e2e.py` 等）：不拆，只是由 `test.e2e` 节点统一调度。

---

## 八、分批落地顺序（每步可独立验证/回滚）

1. **地基（不改行为）**：新增 `testselection.py`（4 节点注册表 + 预设解析 + options 模型）；`gate`/`preflight`
   改调它，读不到选择数据回退 `testdepth`。配置仍只有 `dev.test`，现有测试全绿（等价性测试）。
2. **拆配置与技能**：`board_config.json` 写 4 节点；新增 `autodev-test-e2e`（合并 data/browser 正文与引用）；
   `prepare_test.py --stage scope|e2e|all` 与 `prepare_e2e.py`；各节点 skill 补起止 checkpoint；旧总控保留。
3. **选择/跳过闭环**：动态 required；`apply_test_selection`；`skip_node --enable-node`；节点 options 校验与联动；
   看板跳过按钮对可选节点生效。
4. **收尾加固**：`services.test_stage_*` 按 Test 组判定；`verified_digest_guard` 补 checkpoint；`overview/plan_gen`
   展示；`preflight_check --stage scope`；文档与断言迁移。

---

## 九、验证要点

### 9.1 配置与编译器

- `compile_board_config`（默认 profile）：Test 组节点 = 4（`test.prepare/test.runtime/test.e2e/dev.test`）、
  checkpoint 全局唯一、无重复 skill；`checkpoints.transitions` 形成
  `code_done → test_in_progress → test_prepare_done → test_runtime_in_progress → test_runtime_done →
  test_e2e_in_progress → test_e2e_done → test_verify_in_progress → test_done → cicd_in_progress`；
  `initial` 仍含 `test_in_progress`；`needs_fix` 目标含 `test_in_progress`。
- `inspect_state.py --mode run`（fixture 工作区）：`group=="Test"` 的 4 个节点均输出；`run.nodes` 状态随
  checkpoint 正确变化（`test.runtime` 进行中 → prepare done、e2e/verify not_started）。
- `python -m compileall board_core hooks skills/autodev/hooks` 通过。

### 9.2 单测（重点）

- `testselection` 优先级：显式 `testNodes` > `depth` 预设 > scope 快照 > 默认；`source=default` 不算显式；
  未知节点/选项/冲突带 `problem`；仅 depth 的旧 scope 与 `testdepth` 逐档等价（把现有 `TestDepthTests` 作基准）。
- 预设等价：light/standard/deep 三档的 `allows_skip` / `extra_evidence` / `required_nodes` / options 与旧
  `testdepth` 对照断言一致；deep 的 `ab=required` 与 `extraEvidence` 联动、`test-effectiveness.required=true` 校验保留。
- 跳过校验：跳过 `dev.test/test.prepare/test.runtime` 被拒；deep 下 `ab` 不可 skip、冲突选项报错；
  standard 下跳过 `test.e2e` 允许并记录；`skippableNodes` 与脚本一致；`--enable-node` 仅允许未来节点。
- 兼容：旧记录 `checkpoint=test_in_progress` → `test.prepare` 进行中；`test_done` → `dev.test` 完成；
  `code_done` → 正确流转；旧 scope 无 `testNodes` 时 gate/preflight 结果与改动前逐条一致。
- 服务与收口：任一中间 Test checkpoint（`test_prepare_done`、`test_runtime_*`、`test_e2e_*`、
  `test_verify_in_progress`）时 `services.test_stage_state == in_progress`、`test_stage_done == False`；
  `test_done` 后 `completed`。

### 9.3 场景实测（最小 Maven + Node 示例工程）

| 场景 | 操作 | 预期 |
|---|---|---|
| 标准预设全跑 | `test-context` 只写 `depth: standard` → 逐节点推进 | 4 节点按序完成；有用户可见输出时 `test.e2e` 真实走完「用例定稿 → 数据探索/造数 → 模式探测 → 脚本/回放 → 截图」；`ab` 真产出 `differential-test.json`；`test_done` 通过 validator、出最终版报告、五块总结入库 |
| 轻量预设 | `depth: light` | `test.e2e` 显示「已跳过」并桥接流转；`ab` 为 skipped；`preflight` 对版本回归测试/浏览器只 NOTE；`required_classes` 不含被豁免类 |
| 深度预设 | `depth: deep`，故意缺 `changed-line-coverage.json` | `preflight.check_test_selection` 报错点名；`ab` 不可跳过、缺版本回归测试产物 ERROR；补齐三样 + `required=true` 后通过 |
| 自定义组合 | `depth: standard` + `testNodes: {"test.e2e":"enabled","options":{"test.runtime":{"ab":"skipped"},"dev.test":{"extraEvidence":["test-effectiveness"]}}}` | 节点/选项按显式决策执行；e2e 整体走完数据+脚本；版本回归测试跳过并留原因；effectiveness 生效并校验 required；报告写「自定义」 |
| E2E 被跳过 | 无前端改动且无用户可见输出，或用户显式跳过 `test.e2e` | 不生成/不要求 `browser-cases/test-data` 等 E2E 产物；`preflight` 对应检查按 waived 口径（记录原因，不静默）；`dev.test` 验收仍要求 PRD 验收标准逐条判定（待人工确认/未执行须写原因） |
| 运行时跳过当前节点 | `test.e2e` 进行中通过看板/`skip_node.py --skip-node test.e2e` | `workflowSkippedNodes` 记录；checkpoint 落到 `test_verify_in_progress`；落地 precheck 通过（E2E 下游输入已被 `_drop_broken_inputs` 摘除） |
| 预跳过 + 重新启用 | `test.prepare` 预跳过 `test.e2e`，随后 `--enable-node test.e2e` | 跳过生效并桥接；启用仅对当前之后节点生效；执行顺序恢复 |
| 底线不破 | 不交 `verification.json` 直接 `update_checkpoint --checkpoint test_done`；或跳过 `dev.test` | 前者被 `test_verification_json` 拦；后者被 locked/required 拒绝 |
| E2E 内环未漏 | 启用 `test.e2e` 但只做脚本不做数据 | `preflight` 场景-数据-页面四环 / 用例-数据对账门禁拦截（与现状一致）；说明 E2E 内部步骤仍被既有门禁整体约束 |
| 临时改档重跑 | 第一次 `prepare_test.py` 后改 `test-context.json` 的 `testNodes`/`depth` 再跑 | scope 重新盖章；未执行的跳过决策同步到 `workflowSkippedNodes`；已执行节点不回滚 |
| 看板呈现 | 打开宿主项目模式看板 | Test 卡片显示「4 个节点」与进度；Selected Stage 列 4 张子节点卡；仅可选节点出现「跳过当前节点」；状态实时刷新 |
| 服务生命周期 | 在 `test.runtime`/`test.e2e`/`dev.test` 停留超过 TTL | 服务不被 TTL 停掉；`stop_services.py` 在 `preflight --finish` 未过前不停；`test_done` 后正常停 |
| 改码作废 | 在任一中间 Test checkpoint 改业务代码 | `verified_digest_guard` 使已生成验证证据失效 |

### 9.4 回归命令

- `python -m unittest discover -s tests`（`test_review_gates.py` + 新增 `testselection` 用例；`test_hook_rules.py`
  若含节点清单需同步）。
- `python -m compileall board_core hooks skills/autodev/hooks`。
- `hooks/require_evidence.py` / `hooks/require_summary.py` 在 observe/enforce 下手工确认一次
  （matcher `autodev-test.*` 覆盖 `autodev-test-e2e`；缺证据仍 block）。
- 真实工程：`prepare_test.py --stage scope` → 逐节点推进（runtime → e2e → verify）→ `refresh_report.py` →
  `stop_services.py`，核对 `state.json.workflowSkippedNodes`、`test-scope.json.testNodes`、报告阶段/节点与产物清单。

---

## 十、风险与取舍

1. **E2E 单节点内步骤多、会话长**：这是依赖完整性的必然代价 —— 数据/用例/脚本必须共享上下文反复对账；
   节点内部仍按既有顺序与重试上限执行（探测先行、探索与执行两段式、造数批准由用户 TTY、脚本修 1 次重跑 1 次）。
   上下文隔离靠「相对于其它节点独立成会话」，而不是把 E2E 自身切碎。
2. **版本回归测试作为 runtime 选项而非独立节点**：满足「可单独启用/跳过」的策略诉求，同时保留内层 DAG 的并行调度
   （版本回归测试与单测并行、共享服务/探针/预算）与单一归因；代价是它不能作为看板上一张独立卡片被单独重跑
   —— 若必须单独重跑，可在同一节点内用 `ab_compare.py` 单独执行。
3. **deep 加码作为收口选项**：保持「改码—作废—重验」闭环在同一节点；代价是 `test-effectiveness` 不能脱离收口单独成卡。
4. **E2E 准备从 prepare 迁出**：`prepare_test.py` 需拆 `--stage`；旧总控/手动流程用默认 `--stage all` 保持兼容，
   但新节点链路下 `browser-cases/test-data` 由 `test.e2e` 产出，`preflight_check --stage scope` 必须跳过尚未轮到的
   E2E 检查，避免误报（列入回归必测）。
5. **`services.test_stage_state` 是隐性单点**：不改会在中间节点期间让 TTL 误停服务（历史同类问题），必测。
6. **节点 = 线性链**：不支持跨节点并行与条件跳转；条件跳过（无前端改动/无可见输出 → 跳 E2E）必须由
   `test.prepare` 落成显式 skipped 决策与理由，不隐藏状态。
7. **动态 required 必须接两端**：`skipPolicy.lockedNodes` 表达不了「deep 这轮才锁版本回归测试」，需把 feature 级
   `selection.required` 同时接进 `prepare_skip_update` 与 `route_checkpoint.skippable_node_ids`，否则看板与脚本不一致。
8. **在途 feature 重入**：旧 feature 停在 `test_in_progress` 会从 `test.prepare` 重新进入；脚本默认不覆盖已有产物，
   但会重走已做阶段（幂等、多花会话）。若不可接受可提供一次性迁移脚本按已有产物写入 `workflowSkippedNodes`。
9. **技能合并与发现**：`autodev-test-data` / `autodev-test-browser` 并入 `autodev-test-e2e` 后，需避免技能目录被
   重复发现（含 SKILL.md 的目录即注册）与引用断链；保留为 `autodev-test-e2e/references/` 或平级参考文档。
   `hooks.json` matcher、`check_skill_artifact_drift.py::SKILL_GROUP_DIRS`（`Test → autodev`）同步核对。

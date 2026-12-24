# autodev-test 技能拆分方案

> 目的：把 `skills/autodev-test` 这个 10 万字符的单体技能，按**单一职责**拆成若干平级技能，
> 并让**每个阶段跑在自己的上下文里**，使后续阶段不再看见前一阶段的探查明细。
>
> 约束：本插件是宿主「agent 项目模式」插件；`dev.test` 保持为**一个看板节点**，
> checkpoint 链、总结契约、报告页、证据门禁**一行都不改**。

---

## 一、先分清两个问题

用户提出的诉求里混着两件事，它们的解法不同，必须分开：

| 问题 | 表现 | 解法 |
|---|---|---|
| **文档体积** | `autodev-test` 主文件 15,573 字符 + 10 个 references 共 85,313 字符 = **100,886 字符**，一次全读就是十万级 token | 拆技能：每阶段一个平级技能，按需读 |
| **上下文互相干扰** | 同一阶段串起来的 8 个步骤里，前面步骤的探查明细、命令输出、草稿全留在**同一个对话上下文**里，后面阶段照样看得见 | 派**task 子代理**执行阶段：子代理有自己的上下文，只回一条结论 |

**拆技能本身不解决第二件事。** 拆完还是同一个 agent 在同一个对话里按顺序读 5 个技能，
上下文照样串着。真正换上下文的机制只有两个：

1. **看板节点 = 新会话** —— 但节点内不隔离；
2. **task 子代理 = 独立上下文** —— 子代理一次性跑完，只把一条结果交回主线程。

所以本方案是「拆技能（省文档）+ 派子代理（换上下文）」两件事一起做。

---

## 二、宿主机制核查结论

以下均为宿主代码实测位置，不是推测。

| 结论 | 依据 |
|---|---|
| 技能正文**不预载**：宿主注入 skill-use 块，要求模型 `read_file` 读 SKILL.md | `CmbCoworkAgent/src/shared/skill-use-block.ts:118-139` |
| 插件技能**按目录发现**：`skills/` 下每个含 `SKILL.md` 的目录 = 一个技能，深度上限 3 | `src/main/skills/discovery.ts:47-81` |
| `${pluginPath}` 只在**读技能自己的 SKILL.md** 时被替换成真实绝对路径 | `src/main/agent/local-sandbox.ts:4266-4273` + `src/main/agent/markdown-placeholders.ts:44-61` |
| 技能目录里的**普通 references 文件不替换占位符** —— 所以每个技能自己声明一次「`${pluginPath}` 为插件根目录」的约定 | 同上（`isSameMarkdownDocumentPath` 判定） |
| task 子代理是**一次性叶运行**，独立上下文，只回一条结果 | `src/main/agent/runtime.ts:1517-1544` |
| task 并发上限 **3**（单轮最多 3 次 task 调用） | `src/main/agent/runtime.ts:541` `MAX_PARALLEL_TASK_SUBAGENTS = 3` |
| 子代理**继承技能中间件**，能读插件技能文件；读过的技能会**向上归因**给父线程 | `runtime.ts:2718`（技能中间件）、`src/main/agent/turn-attribution.ts` |
| task 子代理**不是受限 coordinator worker**，因此**保留内置浏览器工具** | `runtime.ts:5513-5521`（`!isConstrainedCoordinatorWorker` 才注入浏览器工具） |
| PostSkillUse 的 matcher 命中 `skillName`；**含正则元字符时按正则处理**，否则精确匹配 | `src/main/hooks/runner.ts:240-246`、`src/main/hooks/types.ts:141` |
| 托管运行时**每推进一个节点新建会话**；但交互模式下用户可能**在同一会话继续** | `src/main/harness-board/auto-mode-action-executor.ts:327-350`、`src/renderer/src/components/chat/ChatContainer.tsx:4961-4994` |

最后一行很重要：**不能指望「节点 = 上下文边界」**。托管模式成立，交互模式不成立。

---

## 三、执行方式选型：保持 `multi`

`dev.test` 现有 `runtimePolicy` 已经是 `agentMode: "multi"` + `task.enabled: true`，
**建议保持不动**。三种方式的取舍如下。

### 保持 `multi`（推荐）

- 主 agent 读一个薄的总控技能，然后按阶段派 task 子代理；每个子代理读自己那个阶段技能、跑完、回一条结论。
- 主线程只留「阶段 → 产物路径 → 结论」，不留探查明细 → **这就是上下文隔离**。
- 阶段技能由子代理读取，触发技能生命周期 hook 与向上归因，插件侧统计照常工作。
- 子代理保留内置浏览器工具 → 浏览器端到端阶段可以下沉到子代理。
- 并发上限 3 恰好够用：现有「宿主并行准备」已经在用 3 个只读并行任务。

### 不选 `agent_team`（coordinator）

- 宿主注入的 skill-use 块在 coordinator 模式下会被 `adaptCoordinatorSkillUseForWorkerDelegation`
  改写：明令「**协调线程不得读 SKILL.md**，必须把技能整体派给一个 worker」，
  并要求 worker 原样带上「先 read_file 读这个 SKILL.md 再严格执行」。
  → **整个技能被塞进一个 worker**，阶段拆分直接失效。
- coordinator worker 是叶运行（`mainSubagentsEnabled = !isCoordinatorMode`，`runtime.ts:4663`），
  **worker 不能再派 worker** → 也无法在 worker 内部再按阶段拆。
- `read_only` / `verify` 这类 worker 属于「受限 coordinator worker」，**会被剥掉内置浏览器工具**
  （`runtime.ts:5395-5400` 与 `5513`）→ 浏览器阶段被迫用 write worker，与「验证不该写」冲突。

### 不选 `workflow`

- workflow 是**模型现场写 JS 编排脚本**、后台分离执行、可断点续跑；插件无法稳定交付固定脚本
  （脚本落在应用托管的每线程目录里，每次运行由模型重写）。
- 形态与本流程不匹配：测试阶段是**严格串行 + 中途有人工门禁**（造数批准必须用户在 TTY 终端执行、
  浏览器手动登录只等一次）。后台分离的 workflow run 无法在当前轮次里「等用户登录完再继续」。
- workflow 模式会改写整轮语义（启动后必须立即结束本轮），与插件现有「一轮内推进 checkpoint」的节奏冲突。

**结论：`dev.test` 的 `runtimePolicy` 保持 `multi` + `task.enabled: true`，不改。**
隔离靠「阶段技能 + task 子代理」，不靠换执行模式。

---

## 四、目标结构

### 目录树

```
skills/
  autodev-test/                 总控（router）：目标边界 / 阶段总览 / 硬约束 / 重试上限 / Done When
    SKILL.md
  autodev-test-prepare/         准备与测试目标确认
    SKILL.md
    references/workflow.md
    references/setup.md         ← 由原总控 setup.md 下沉：依赖安装 / 目录骨架 / 各栈映射表
  autodev-test-data/            环境资源与数据前提（含造数）
    SKILL.md
    references/data-execution.md
    references/data-factories.md ← 由原总控 data-factories.md 下沉
  autodev-test-runtime/         服务托管 / 定向单测 / 版本回归测试
    SKILL.md
    references/runtime.md
  autodev-test-browser/         浏览器端到端
    SKILL.md
    references/browser-e2e.md
    references/browser-script.md
  autodev-test-verify/          接口到数据库验证 / 验收判定 / 收口 / 写 dev.test 五块总结
    SKILL.md
    references/api-patterns.md
    references/db-assertions.md
    references/evidence.md
    references/test-base.md     ← 原 setup.md 里的 TestBase 代码段拆出（api()/jdbc()/cleanDatabase）
```

**关于 `setup.md` 的连带事实（实施前已核对全仓引用）**：原 `skills/autodev-test/references/setup.md`
被三处引用 —— 总控 `SKILL.md:26`（能力表）、`references/api-patterns.md:3`、
`references/db-assertions.md:3`，后两者都属于**阶段 5**。因此整份下沉到 `autodev-test-prepare/`
会让阶段 5 的引用断链。按「职责归属」把它**拆成两份**：

| 原 setup.md 的内容 | 去向 | 理由 |
|---|---|---|
| pom.xml 依赖、测试目录骨架、各技术栈映射表、依赖安装 | `autodev-test-prepare/references/setup.md` | 只在准备阶段执行一次 |
| `TestBase.java` 代码、`api()` / `jdbc()` 句柄说明、`cleanDatabase()` | `autodev-test-verify/references/test-base.md` | 造数、接口、查库三层共用；但**只有阶段 5 会真的写/读它**，阶段 2 只按 prepare 那份装依赖 |

`data-factories.md` 只有 `data-execution.md`（同属阶段 2）引用，可整份下沉，无连带改动。
总控 `SKILL.md:26` 的能力表行需改写为指向新位置。

**必须平级，不能嵌套在 `skills/autodev-test/` 下面。** 两个原因：

1. 嵌套后 `SkillLifecycleRegistry.resolveRead` 会先命中父技能目录（根目录前缀匹配），
   `isSameMarkdownDocumentPath` 判定失败 → 嵌套技能的 `${pluginPath}` **不渲染**。
2. 嵌套目录深度 2 ≤ 3，同样会被 `discoverSkills` 当成独立技能发现 → 名字重复、目录混乱。

平级后 `skills/autodev-test-prepare/SKILL.md` 与父目录 `skills/autodev-test/` 不构成前缀关系
（`…/autodev-test/` 不匹配 `…/autodev-test-prepare/…`），占位符渲染正常。

### 职责与阶段契约

每个阶段技能必须写清三件事：**只读哪些输入产物 / 产出哪些输出产物 / 判定标准**。
阶段之间**只通过磁盘产物交接**，不依赖对话记忆。

| 阶段 | 技能 | 输入产物（只读） | 输出产物 | 判定 |
|---|---|---|---|---|
| 1 准备与目标确认 | `autodev-test-prepare` | `review/test-targets.json`（已存在时） | `review/test-scope.json`、`review/test-plan.md`、`review/prepare-gaps.json`、`review/evidence/impact-analysis.json`、`review/evidence/parallel-preparation.json` | 范围只覆盖本次改动；`test-plan.md` 五块齐全；缺口一次问完 |
| 2 环境资源与数据前提 | `autodev-test-data` | `review/test-scope.json`、`review/test-targets.json` | `review/evidence/env-probe.json`、`review/test-data.json`、`review/data-probe.json` | 共享资源只认只读探测结果；数据先查后造；造数批准由用户在 TTY 执行 |
| 3 定向测试 + 版本回归测试 | `autodev-test-runtime` | `review/test-scope.json`、`review/test-targets.json` | `review/processes.json`、`review/unit-test.*`、`review/evidence/differential-test.json`、`review/skipped-tests.json` | 只收本次新 JUnit 报告；退出码 0 且 `total>0`；版本回归测试有 `diffs` 证据 |
| 4 浏览器端到端 | `autodev-test-browser` | `review/test-targets.json`、`review/browser-cases.json`、`review/test-data.json` | `review/browser-test.json`、`review/browser-script.spec.ts`、`review/browser-script.json`、`review/evidence/browser-mode.json`、`review/evidence/explore/` | 探测先行；脚本模式必有脚本产物；清单与结果双向对账；四态判定 |
| 5 接口到库验证 + 验收收口 | `autodev-test-verify` | 上述全部 evidence 产物 | `review/evidence/verification.json`、`review/evidence/acceptance.json`、`review/evidence/selfcheck.json`、`review/evidence/traceability.json`、`review/evidence/test-effectiveness.json`、`review/evidence/runtime-check.json`、**`dev.test` 五块总结** | 关联显式；机器判定需全部候选通过；高风险改动做 RED→GREEN 抽查 |

阶段 5 会读到前面阶段的产物，**但只读文件，不读对话** —— 这正是要的效果。

### 派发规则（写进总控技能）

- 阶段 1 内部的「宿主并行准备」维持现状：最多 3 个只读子代理并行，回退串行准备。
- 阶段 2 → 5 **严格串行**：每阶段一个 task 子代理，前一阶段的结论由产物文件传递。
- 子代理提示词必须自包含：绝对路径 + 该阶段只读/只写哪些产物 + 期望回传的结论形状。
- 主线程**不得**自己读阶段技能正文后再执行 —— 那样等于没拆。
- 子代理不可用时回退到主线程串行执行，并在 `review/evidence/` 里记明「未走子代理」。
- 子代理回传的结论只保留「结论 + 产物路径 + 真实缺口」，不保留过程明细。
- **`dev.test` 五块总结由 `autodev-test-verify` 写**（它已持有全部证据产物，无需回读前序上下文）；
  总控只负责派发与收口转发，**不自己拼总结** —— 拼总结就等于把各阶段结论搬回主线程，隔离失效。

---

## 五、插件侧改动清单

### 1. `hooks/hooks.json` —— matcher 必须改（否则门禁失效）

当前 PostSkillUse 的 matcher 是 `"autodev-test"`，**精确匹配**，不匹配 `autodev-test-prepare`。
改完技能拆分后，`require_evidence.py` 将**不再被触发** → 缺证据也能收工。

**实际落地值是 `"autodev-test.*"`，不是原方案写的 `"autodev-test-.*"`** ——
原因见下：宿主对含正则元字符的 matcher 按正则处理（`hooks/runner.ts:218-248`），
语义是 `re.test(skillName)`（**部分匹配**）。

| matcher | `autodev-test`（总控） | `autodev-test-prepare` | `autodev-test-verify` |
|---|---|---|---|
| `autodev-test`（原值，精确匹配） | 命中 | **不命中** | **不命中** |
| `autodev-test-.*`（原方案写的） | **不命中** | 命中 | 命中 |
| `autodev-test.*`（**实际采用**） | 命中 | 命中 | 命中 |

`autodev-test-.*` 里的 `-` 是硬要求，总控技能名 `autodev-test` 后面没有 `-` → **总控不会触发门禁**。
去掉连字符后总控与五个阶段技能全覆盖，`autodev-code`（另一条 matcher）不受影响。

> 现有断言 `test_test_stage.py` 原来断言的是**字符串完全相等**（`assertIn("autodev-test", matchers)`），
> 改成正则后该断言**不再通过**（列表里是 `"autodev-test.*"` 而不是 `"autodev-test"`）。
> → 已改为「用正则去匹配技能名」+ 新增一条断言，逐个校验总控与五个阶段技能名都能被 matcher 命中。
> 这是「改了行为要同步断言」，不是为了让断言通过而放松契约。

### 2. `board_core/board_config.json` —— 不改节点，只补 subagent 目录

- `dev.test` 节点：id / skill / checkpoints / transitions / stageLabels **全部不动**。
- `runtimePolicy`：`agentMode: "multi"`、`task.enabled: true` **不动**。
- 可选：给 `dev.test` 的 `subagentConfig.customSubagentFiles` 补插件内相对路径，
  指向新增的 `agents/` 目录下的阶段角色文件。
  **绝对化由插件自己完成**，不是宿主：宿主只接受绝对路径
  （`agent-registry.ts:713-717` 非绝对即 warn 跳过），
  而 `hooks/render_session_context.py:397-408` 的 `_prepend_plugin_root_path`
  已经把 `board_config.json` 里的插件内相对路径拼成绝对路径再交给宿主。

### 3. `agents/` 目录 —— 当前缺失（既有缺口）

`board_core/board_config.json` 里 `dev.plan` 的 `runtimePolicy.subagentConfig.customSubagentFiles`
指向 `agents/explore.md`、`agents/critic_autodev_plan_zh.md`，但**插件仓库里没有 `agents/` 目录**
（`git ls-files` 无匹配）→ 宿主只会 warn 后跳过，`dev.plan` 的自定义子代理**当前是空配置**。

拆阶段技能时顺手补 `agents/`：

- `agents/test-prepare-readonly.md` —— 只读范围/影响分析（workload: read_only）
- `agents/test-phase-runner.md` —— 执行类阶段默认角色（全工具）

### 4. `references` 路径改写（不被断言覆盖，但必须同步）

拆分技能时，以下文档内的相对引用会失效，**逐条改路径**：

| 文件 | 原文引用 | 改成 |
|---|---|---|
| `skills/autodev-test/SKILL.md:26` | `references/setup.md`、`references/data-factories.md` | 指向新位置：底座安装 → `autodev-test-prepare/references/setup.md`；数据工厂 → `autodev-test-data/references/data-factories.md` |
| `skills/autodev-test/references/api-patterns.md:3` | `见 setup.md` | `见 ../autodev-test-verify/references/test-base.md`（同技能内则写 `test-base.md`） |
| `skills/autodev-test/references/db-assertions.md:3` | `见 setup.md` | 同上，指向 `test-base.md` |
| `skills/autodev-test/references/data-factories.md:95` | `见 setup.md 的 cleanDatabase()` | 指向 `test-base.md` 的 `cleanDatabase()` |
| `skills/autodev-test/references/data-execution.md:247` | `[造数纪律](data-factories.md#...)` | 同技能内相对路径，随文件一起移动即可，锚点需保留 |

`test_skill_references.py` 的 `PLUGIN_PATH_REF` 扫描会校验文档里 `${pluginPath}/...` 指向真实文件，
新技能里的路径必须真实存在。

### 5. `extended_tests` 断言迁移（28 处 + 2 份清单）

| 文件 | 断言处 | 被检文本要点 | 迁移到 |
|---|---|---|---|
| `test_browser_script_mode.py` | 1056 | 两种模式怎么选 / 脚本模式 / 逐步模式（回退 / `save_browser_script.py` / `finalize_browser_evidence.py` / `record_e2e.py` / `browser-script.spec.ts` / `inAppBrowser_execute_recording` | `autodev-test-browser/SKILL.md` |
| | 1067 | 修 1 次、重跑 1 次 | `autodev-test-browser/SKILL.md` |
| | 1072 | 探测是硬性第一步 / `inAppBrowser_list_recordings` / 没探测过就没资格选模式 / 探测结果决定模式（+ reference 的「先探测」） | `autodev-test-browser/SKILL.md`（reference 路径同步） |
| | 1087 | `browser-mode.json` + `mode/recordingTools/probe/probeResult` | `autodev-test-browser/SKILL.md`（reference 同步） |
| | 1100 | 「能长期在 CI 里反复跑的回归测试工程」/ 不含「能在 CI 里反复跑的浏览器 UI 自动化脚本」 | **总控** `autodev-test/SKILL.md`（「不覆盖的事」留在总控） |
| | 1117-1192 | 探索/执行两段式、合法回退两条、脚本产物强制、antd 控件、三文件多断言、`browser_run_code_unsafe handler(page)`、回放参数、四态判定 | `autodev-test-browser/SKILL.md` + 其两个 references（路径列表整体改） |
| `test_browser_test_stage.py` | 291 | `启动方式/权限控制/认证信息` | `autodev-test-prepare/SKILL.md` |
| | 291 | `内置浏览器/手动` | `autodev-test-browser/SKILL.md` → **该文件的 `_skill_text()` 需拆成两个 helper** |
| `test_env_resources.py` | 292 | `envResources/流水线/只读探测/未执行/不 mock` | `autodev-test-data/SKILL.md` |
| | 306 | `env-probe.json` | `autodev-test-data/SKILL.md` |
| `test_services.py` | 1244 | `start_service.py` / `stop_services.py` | `autodev-test-runtime/SKILL.md` |
| `test_shot_hint_and_occlusion.py` | 420/425/432 | `要完成的页面` / `page` / `遮挡` 清单 / 不含 `clearNote`、不含「宿主未声明遮挡情况」 | `autodev-test-browser/SKILL.md` |
| `test_skill_references.py` | 36-42 | `LOCAL_SKILLS` 清单恰好 5 个 | **追加 5 个新技能名**（共 10 个） |
| | 63-73 | `CHECKED_FILES` 路径表 | 全部改为新路径（并把 5 个新技能的 SKILL.md 加进检查表） |
| | 112/118 | frontmatter 无 `Related:`、含「本技能不覆盖」与 `Not for:` | 总控 `autodev-test/SKILL.md`（各新技能也应自带边界声明） |
| `test_test_plan_and_skips.py` | 401 | `env-probe.json` | `autodev-test-data/SKILL.md` |
| | 405 | `skipped-tests.json` | `autodev-test-runtime/SKILL.md` |
| | 409 | `test-plan.md` | `autodev-test-prepare/SKILL.md` |
| `test_test_stage.py` | 113/118 | `并行只读子代理`（frontmatter）/ 宿主并行准备 / 最多 3 个 / 不启动服务 / `parallel-preparation.json` / 回退串行准备 | `autodev-test-prepare/SKILL.md`（+ frontmatter 描述改写） |
| | 133 | `run_test_pipeline.py` / 优先使用统一运行时编排 / 回退步骤 / 不再重复调用 / `runtime-plan.json` | `autodev-test-runtime/SKILL.md` |

**迁法要求**：逐条改**被检文件路径**，不改断言文本本身 —— 断言文本就是契约，不能为了迁就而删改。
`test_skill_references.py` 的 `PLUGIN_PATH_REF` 扫描会校验文档里 `${pluginPath}/...` 指向真实文件，
新技能里的路径必须真实存在。

### 6. 不动的部分（明确边界）

- `board_core/summary.py`：`TEST_NODE_ID`、`NODE_FOCUS["dev.test"]` 五块、`test_done()`、`review_requirement()` —— **不动**。
- `board_core/review/evcheck.py`：`node_id="dev.test"` 默认值 —— **不动**。
- `board_core/review/services.py`：`test_stage_done()` / `test_stage_state()` —— **不动**。
- `skills/SUMMARY-CONTRACT.md`：`dev.test` 五块总结契约 —— **不动**。
- `hooks/require_evidence.py` / `require_summary.py` / `collect_summary.py` —— **不动**。
- 报告页渲染与 `board.json` 导出 —— **不动**。

---

## 六、风险与坑

1. **占位符渲染**（已核实的宿主行为）：只读技能自己的 SKILL.md 时 `${pluginPath}` 才被替换。
   → 每个阶段技能**必须自带**一句「`${pluginPath}` 为插件根目录」，否则其 references 里的
   `${pluginPath}` 路径对模型是字面量。
2. **嵌套目录会双重失效**：占位符不渲染 + 被当成独立技能重复发现。→ 必须平级。
3. **hooks matcher 必须同步改**：不改 → 证据门禁对所有新技能**完全不触发** → 假绿。
   这是本次拆分里最容易漏、后果最严重的一条。
4. **子代理 ≠ 天然隔离**：子代理提示词若把前一阶段的结论**口头**带进去，隔离同样失效。
   → 提示词里只给**产物绝对路径**，结论必须由子代理自己从产物读。
5. **子代理读不到插件文件**：子代理与主线程共用文件系统后端，但技能必须**处于启用状态**
   （项目模式下只对绑定插件可见）→ 新技能必须随插件一起安装，不能只落在工作区。
6. **并行上限 3**：阶段 2→5 必须串行；只有阶段 1 内部的只读准备可并行。
7. **既有缺口**：`agents/` 目录缺失导致 `dev.plan` 自定义子代理空配置 —— 本次顺手补齐。
8. **`setup.md` 拆分漏改引用**：`api-patterns.md`、`db-assertions.md`、`data-factories.md` 都引用了它。
   只移动文件不改引用 → 阶段 5 的子代理读到字面量路径 → 写不出 `api()`/`jdbc()` 调用。
   → 改完必须**通读全部新 references 检查 `setup.md` 字样**，确认都指向 `test-base.md` 或新 `setup.md`。

---

## 七、验证方式

1. **全量单测**：`py -3 -m unittest discover -s extended_tests -v`
   —— 重点看 `test_skill_references.py`（技能清单）、`test_browser_script_mode.py`（浏览器契约）、
   `test_test_stage.py`（节点与 hook matcher）。
2. **插件自检**：`py -3 hooks/export_board.py --check`（board.json 与配置源一致）。
3. **真实场景**（不能只靠单测）：
   - `python hooks/prepare_test.py --feature <F> --backend <绝对路径> --frontend <绝对路径>`
   - `python hooks/prepare_test.py --feature <F> --backend <绝对路径> --frontend <绝对路径> --refresh`
   - 检查 `review/test-scope.json`、`review/test-plan.md`、`review/prepare-gaps.json` 是否齐全；
   - `python hooks/run_test_pipeline.py --feature <F> --dry-run` 看
     `review/evidence/runtime-plan.json` 的依赖与资源形状**是否与拆分前一致**（拆分不应改变依赖）。
4. **门禁实测**：故意不放证据跑一次 `require_evidence.py`，确认它**仍会拦**
   （验证 matcher 正则真的覆盖了新技能名）—— 这条最容易被单测漏掉。

---

## 八、已定稿的决策（本轮评审确认）

| # | 问题 | 决策 |
|---|---|---|
| 1 | 阶段 5 要不要再拆一层？ | **不拆**。保持 5 个阶段技能，阶段 5 = `autodev-test-verify`（接口到库验证 + 验收判定 + 写五块总结）。理由：这两件事共用同一批 evidence 产物，拆开会多一次子代理调度与交接，收益小于成本；若实测阶段 5 仍偏大，再按同一原则拆。 |
| 2 | `setup.md` / `data-factories.md` 归属？ | **下沉到各自阶段技能**。`data-factories.md` 整份进 `autodev-test-data/references/`；`setup.md` **按职责拆两份** —— 依赖安装/目录骨架进 `autodev-test-prepare/references/setup.md`，`TestBase` 代码段进 `autodev-test-verify/references/test-base.md`（原因见第四节：原文件被阶段 5 的 `api-patterns.md`、`db-assertions.md` 引用，整份下沉会断链）。 |
| 3 | 五块总结谁写？ | **由 `autodev-test-verify` 写**。总控只派发与转发，不拼总结。 |

### 实施范围（本轮不执行，待授权）

改技能正文与 references → 改 `hooks/hooks.json` matcher 为正则 → 迁移 28 处断言与 2 份清单 →
补 `agents/` 目录 → `py -3 -m unittest discover -s extended_tests` → 真实场景与门禁实测。

---

## 九、是否需要修改宿主 agent（`D:/workspace/CmbCoworkAgent`）

**结论：不需要。方案 100% 是插件侧改动。**

逐条核对方案对宿主的每一处依赖，确认宿主**已有能力、不需改动**：

| 方案依赖的能力 | 宿主现状 | 需改宿主？ |
|---|---|---|
| 多技能并存（6 个平级技能） | 技能按目录发现，`skills/` 下每个含 `SKILL.md` 的目录即一个技能（`discovery.ts:47-81`） | 否 |
| 每个技能读自己的 references | 技能正文不预载，模型按需 `read_file`（`skill-use-block.ts:118-139`） | 否 |
| 技能内 `${pluginPath}` 渲染 | 读技能自己的 SKILL.md 时渲染（`local-sandbox.ts:4266-4273`） | 否 |
| 每阶段独立上下文 | task 子代理一次性叶运行、独立上下文（`runtime.ts:1517-1544`） | 否 |
| 并行准备 | task 并发上限 3（`runtime.ts:541`），阶段 1 用满 3 个 | 否 |
| 阶段子代理能读插件技能 | 子代理继承技能中间件（`runtime.ts:2718`）+ 技能向上归因（`turn-attribution.ts`） | 否 |
| 阶段子代理能用浏览器 | 非受限 coordinator worker 保留内置浏览器工具（`runtime.ts:5513-5521`） | 否 |
| 门禁覆盖所有新技能名 | PostSkillUse matcher 含正则元字符时按正则处理（`hooks/runner.ts:240-246`） | 否（改插件 `hooks/hooks.json` 即可） |
| 节点策略 `multi` + task 开启 | 宿主支持 `multi`（`service.ts:2782-2787`）；`toolConfig.task.enabled` 由插件 hook 产出 | 否 |
| 自定义子代理文件 | 宿主要求绝对路径（`agent-registry.ts:713-717`），插件 hook 已做绝对化（`render_session_context.py:397-408`） | 否 |

### 需要注意的三点（是「规避」，不是「改宿主」）

1. **`${pluginPath}` 只在技能自己的 SKILL.md 渲染** → 每个新技能自带一句
   「`${pluginPath}` 为插件根目录」的声明。宿主行为无法配置，只能这样绕开。
2. **技能目录嵌套会被重复发现** → 阶段技能一律平级（`skills/autodev-test-xxx/`），
   不放 `skills/autodev-test/` 里。宿主深度上限 3，嵌套必然踩雷。
3. **宿主没有「技能级子代理」原生概念**：没有「某技能只能被派给子代理、不能自己读」的强制开关。
   → 「主线程不得自己读阶段技能正文」这条只能写进总控 SKILL.md，**属于提示词纪律，不是宿主硬约束**。
   这是本方案唯一的软肋：隔离效果依赖模型遵守总控指令，无法从机制上根绝。
   兜底是阶段 2→5 的**产物契约**——即使模型偷懒自己跑了阶段，产物文件仍然齐全，
   证据门禁仍然拦得住（`require_evidence.py` 不看过程，只看产物）。

### 如果以后真要改宿主，能改什么（不属于本方案）

- 给技能加「禁止主线程直接执行」的强制标记（把第 3 点的软约束变成硬约束）；
- 让 task 子代理支持**继承上一阶段的指定产物**（省掉写绝对路径的提示词）；
- 托管模式与交互模式统一会话边界（让「节点 = 上下文边界」在交互模式也成立）。

这三条都要宿主发版才能生效，本方案不依赖其中任何一条。

---

## 十、实施结果（已落地）

插件侧改动全部完成，**宿主 agent 一行未改**。插件仓库改动：

| 类别 | 内容 |
|---|---|
| 新增技能 | `skills/autodev-test-prepare`、`-data`、`-runtime`、`-browser`、`-verify` 五个平级技能（各带 SKILL.md） |
| 重写技能 | `skills/autodev-test/SKILL.md` 瘦身为总控（15,573 → 3,413 字符） |
| 迁移文档 | 原 10 个 references 全部 `git mv` 到阶段技能下；`workflow.md` 拆成 `prepare/workflow.md` + `data/env-resources.md`；`setup.md` 拆成 `prepare/setup.md` + `verify/test-base.md` |
| 引用改写 | `api-patterns.md` / `db-assertions.md` / `data-factories.md` / `browser-e2e.md` / `browser-script.md` / `SUMMARY-CONTRACT.md` / `README.md` / `hooks/prepare_test.py` / `board_core/summary.py` |
| 门禁 | `hooks/hooks.json` 的 PostSkillUse matcher：`autodev-test` → `autodev-test.*` |
| 新增 agents | `agents/test-prepare-readonly.md`（workload: read_only）、`agents/test-phase-runner.md`；并挂到 `dev.test` 的 `runtimePolicy.subagentConfig.customSubagentFiles` |
| 看板 | `dev.test` 仍是**一个节点**，id / skill / checkpoints / transitions / `agentMode` / `task.enabled` 全部未动；`board.json` 重新导出且 `--check` 通过 |
| 断言 | 28 处断言按「改被检文件路径、不改断言文本」迁移；`LOCAL_SKILLS` 5 → 10；`CHECKED_FILES` 补全新文件；新增 3 条拆分不变量断言 |

### 文档体量（拆分后）

| 技能 | SKILL.md | 该阶段全量（含 references） |
|---|---|---|
| 总控 `autodev-test` | 3,413 | 3,413 |
| `autodev-test-prepare` | 3,415 | 11,254 |
| `autodev-test-data` | 2,415 | 24,563 |
| `autodev-test-runtime` | 5,407 | 15,089 |
| `autodev-test-browser` | 4,249 | 29,619 |
| `autodev-test-verify` | 3,558 | 25,194 |

拆分前单体是 15,573 + 85,313 = 100,886 字符；现在模型每个阶段只读 2.4k–5.4k 的技能正文，
references 按需再读。**文档 token 降下来了，剩下的是上下文隔离 —— 靠总控派子代理 + 产物契约保证。**

### 验收

- `py -3 -m unittest discover -s extended_tests` —— 943 项全绿。
- `py -3 hooks/export_board.py --check` —— 通过。
- 真实场景：搭最小 Maven + Node 项目真跑 `prepare_test.py`，产出 `test-scope.json` / `test-plan.md` /
  `prepare-gaps.json` / `impact-analysis.json` / `test-targets.json`；再真跑
  `run_test_pipeline.py --dry-run --compile`，得到 `runtime-plan.json`，
  节点链 `build → start-backend → early-probe → unit-tests`、资源 `build-maven/service/probe/test` 与拆分前一致。
- 门禁实测：`require_evidence.py` 在 observe 模式报「缺 编译、单元测试、验收判定」，
  切 enforce 后返回 `{"decision": "block"}` —— 门禁仍拦得住。
- matcher 覆盖实测：按宿主同一套正则语义跑过 —— `autodev-test` 与五个阶段技能名**全部命中**，
  `autodev-plan` 不命中（不误伤）。

### 仍未闭合（不在本次范围）

- `dev.plan` 的 `customSubagentFiles` 指向 `agents/explore.md`、`agents/critic_autodev_plan_zh.md`，
  这两个文件**仍然不存在** → `dev.plan` 的自定义子代理还是空配置。
  本次只补了 test 阶段用的两个 agent 文件；补 plan 的两个属于 `autodev-plan` 的职责范围，需要单独做。
- 「主线程不得自己读阶段技能正文」仍是提示词纪律，不是宿主硬约束（见第九节第 3 点）。

---

## 十一、附：早期探针与版本回归测试的清单契约矛盾（已修复）

### 现象

`post_verify.py --http-only`（早期探针）要求 POST 用例**不能**带 `mutating`，
`ab_compare.py`（版本回归测试）要求 POST 用例**必须**带 `mutating:true` ——
同一份 `review/ab-cases.json` 无法同时满足。

实测四种写法**没有一种两边都可用**：

| 写法 | 版本回归测试 | 早期探针 |
|---|---|---|
| POST，不带 `mutating` | 整份作废 | 选不中 |
| POST + `mutating:true` | 可用 | 选不中 |
| POST + `probe:true` + `readOnly:true` | **整份作废** | 选中 |
| POST + `mutating:true` + `probe:true` | 可用 | 选不中 |

连锁反应：探针选不中 → `outcome != pass` → `post_verify.py --http-only` 退出码 1 →
pipeline 的 `early-probe` 节点 failed → `testpipeline.py:141-148` 把依赖它的
`unit-tests` / `ab` 节点全部标 `blocked`。

**放大点**：旧口径是「一条不合规 → 整份清单作废」，一条写错的用例会连累同文件里
本来合法的 GET 用例。

### 根因

`ab-cases.json` 一个文件承载了两种语义，`mutating` 字段被两边读成相反的意思：
版本回归测试要「已批准的写」，探针要「明确的只读」。

### 修法（按评审决定）

1. **写方法有两种合法声明**，同一份清单两边都认：

   | 声明 | 含义 | 版本回归测试 | 早期探针 |
   |---|---|---|---|
   | `mutating:true` | 已批准的写接口 | 会真的打出去 | 跳过 |
   | `probe:true` + `readOnly:true` | 显式声明为只读查询 | 会执行并做新旧对比 | **可选为探针端点** |
   | 都不写 | 身份不明 | 跳过 | 跳过 |

   查询接口就是 POST（分页/条件查询）时标第二种，矛盾即消失。
2. **一条不合规只跳那一条**，原因写进 `differential-test.json` 的 `skippedCases`
   （`name` + `reason`），其余用例照跑；清单里一条都没剩才算失败。
   收工门禁 `preflight.check_ab_compare` 会就「被跳过的用例」点名提醒 ——
   少跑的接口要在总结里写「未执行 + 原因」，不许静默降级。

### 改动位置

| 文件 | 改动 |
|---|---|
| `board_core/review/abcompare.py` | 写方法两种声明；`read_cases_full` 逐条跳过；`compare_case` 放行显式只读；产物加 `skippedCases` |
| `hooks/ab_compare.py` | 用 `read_cases_full`，跳过原因进产物与 stdout |
| `hooks/run_test_pipeline.py` | `_ab_parallel_reason` 用 `read_cases_full`（跳过的用例不再强制串行） |
| `board_core/review/preflight.py` | 收工门禁点名被跳过的用例 |
| `skills/autodev-test-runtime/SKILL.md`、`references/runtime.md`、`skills/autodev-test-verify/references/evidence.md` | 写清两种声明与「清单里至少留一条能被探针选中的端点」 |

### 验证

- 复现脚本（改动前）证明四种写法无解；改动后：显式只读 POST **版本回归测试可执行 + 探针可选中**，
  一条写错只跳那一条、其余照跑。
- 真实场景：用插件的 `start_service.py` 起两个真实 HTTP 实例，
  真跑 `post_verify.py --http-only` → `outcome=pass`、**退出码 0**、服务只收到 **1 条** POST 探针请求；
  真跑 `compare_case` → 旧/新各 2 次 POST（repeat=2）、body 一致、产物 `outcome=完成`。
  服务已用 `stop_services.py --force` 停掉。
- 断言新增：写方法两种声明、逐条跳过、显式只读可执行、
  **同一份清单同时喂版本回归测试与探针**（跨模块，防复发）、被跳过用例在产物与收工门禁留痕。

## 十二、附：插件内的写法冲突（已修复）

### 现象

**同一份产物 / 同一个字段，两处各写一套要求** —— 这类冲突单看两边都「对」，
凑一起就失效：插件自己写的产物过不了插件自己的自检、技能模板和解析器认的不是
一套形状、文档教的一种写法代码根本不认。

审计了两个集群（`autodev-test` 链 4 处 + `prd / plan / sepc / code` 5 处），共 **9 处**。

### 清单与修法

| # | 冲突 | 表现 | 修法 |
|---|---|---|---|
| 1 | 「依赖节点失败」没有合法引用类型 | `blockedBy` 只认 `env:<类型>:<资源名>` / `code:missing-writer` / `code:missing-data-template` —— 编排原因（依赖节点失败、超预算）**没地方写** | 新增 `code:dependency-failed` / `code:budget-exceeded`，集中在 `review/skipped.py` |
| 2 | `blockedClasses` 类别名三套 | 门禁 9 类 / pipeline 写 5 类（`runtime`、`integration` 门禁不认）/ preflight 只认 `abCompare` | 单一事实源 `review/skipped.py`；别名（`runtime`/`integration`）**自动归一**成 `runtimeCheck`；未知类别名自检点名 |
| 3 | 脚本写的产物过不了自己的自检 | `run_test_pipeline.py` / `ab_compare.py` 写的 `blockedClasses` 只有 `reason`，过不了 evcheck 的整类豁免校验 | pipeline 按节点状态写合法 `blockedBy`；**门禁类别要依据、`abCompare`/`browserTest` 只要原因**（它们不是门禁必需类） |
| 4 | 验证技能的示例自己违规 | `evidence.md` 里 `"blockedBy": []` —— 空数组等于没写，自检直接报 ERROR | 示例改成只写 `reason`；并加断言：**文档里的示例必须能过自检** |
| 5 | PRD 表格验收标准抽错列 | 表头被当一条验收标准（编号整体错位一格），且只取最后一列（`FR1-1="说明"`） | 按「表头后面跟分隔行」认出表头，按表头里的「验收标准」列取值；无表头的表不丢首行 |
| 6 | `plan.md` 两套模板 | 技能最终模板用 `### Phase` + `- [ ] Task N:`，解析器只认 `Files likely touched` + `#{2,6} Task N` → `parse_planned_files` 返回 `[]`，**变更范围判定整块失效** | 模板收敛成解析器认的形状（`### Task N:` + `**Files likely touched:**`）；解析器同时认列表项写法 |
| 7 | 交付总结四块对不上 | 技能模板写「结论 / 交付结论 / 风险与遗留 / 下一步」—— 少「待用户确认」（**报告 13.1 恒为空**）、多一个代码不认的「交付结论」 | 以 `DELIVERY_BLOCK_ALIASES` 为准，模板改成四块固定块名，并补一张「落到报告哪一节」的对照表 |
| 8 | 「未执行」被当成「证据已提供」 | `delivery.json` 写 `{"status":"未执行"}` → 门禁 `present=True`，后续动作也不再提「补齐证据」 | 新增 `delivery.status_provided()`：**明确写着没做的状态不算已提供**；门禁放行行为不变（如实说明不逼人编证据），但报告与后续动作照实说它还缺 |
| 9 | PRD 一级标题两套 | 技能要求「需求摘要【核心】」，模板写「# 需求摘要」，代码两样都不完全认 → 需求名称退化成占位标题 | 文档统一成「# 需求摘要」；代码**容忍注记**（标题匹配 + 空标题判定都去掉「【…】」） |

### 关键取舍

- **修代码优于改文档**（1 / 3 / 5 / 8 / 9 属纯代码缺陷）；但**文档是模型的输入**，
  模板与解析器谁都不认谁时以**代码为准**收敛文档（6 / 7）。
- **豁免不能糊过去**：新增的 `code:` 引用是**编排原因**，与「环境资源未就绪」
  分开说；`env:` 引用照样要核对资源确实未就绪。
- **节点超时不算「未执行」**：超时是**失败**，写进整类豁免会把失败盖住 ——
  失败的原因在编译/测试产物与时间线里。
- **「整类不适用」与「已如实说明未执行」分开**：前者不用补（`not-applicable.json`、
  `hiddenEvidence`），后者仍进后续动作（那是交付缺口）。

### 改动位置

| 文件 | 改动 |
|---|---|
| `board_core/review/skipped.py` | **新增**：类别名、`blockedBy` 引用类型、别名归一、豁免前缀的单一事实源 |
| `board_core/review/gate.py` | 认新引用类型；类别名归一；`status_provided` 判「证据已提供」；新增 `inapplicable_classes()` |
| `board_core/review/evcheck.py` | 按类别区分 `blockedBy` 必填；未知类别名报错 |
| `board_core/review/preflight.py` | `AB_COMPARE_CLASS` 接到单一事实源 |
| `board_core/review/postverify_actions.py` | 「补齐证据」不再把「整类不适用 / 正当豁免」算进去 |
| `board_core/review/delivery.py` | PRD 表格验收标准抽取；`status_provided()`；PRD 标题注记容错 |
| `board_core/review/plan.py` | 认列表项任务标题 |
| `board_core/review/evidence.py` | 口径注释同步 |
| `hooks/run_test_pipeline.py` | 写规范类别名 + 合法 `blockedBy`；超时不再写整类豁免 |
| `hooks/ab_compare.py` | `abCompare` 只写原因（口径注释同步） |
| `hooks/run_review.py` | 给 agent 的提示补齐类别名与引用类型 |
| 技能与文档 | `autodev-test-verify/references/evidence.md`、`autodev-test-runtime/{SKILL.md,references/runtime.md}`、`autodev-code/SKILL.md`、`autodev-plan/SKILL.md`、`autobiz-prd/SKILL.md`、`board_core/review/delivery.template.json`、`README.md` |

### 验证

- **真实场景**（编译命令固定失败 → 下游节点全部 blocked）：
  `run_test_pipeline.py` 退出码 1 → 写出 `blockedClasses`
  `{"runtimeCheck"/"unitTest": {"reason": "依赖节点未成功：…", "blockedBy": ["code:dependency-failed"]}}`
  → 跑插件自己的 `evidence_check.py`：**「未执行用例」相关问题 0 条**
  （改动前这里必然报错：脚本写的产物过不了自己的自检）；
  门禁豁免文案「因依赖节点失败未执行：…」，**`compile` 仍然缺证据** —— 真实失败没被盖住。
- **回归**：`tests` 703 项全绿；`extended_tests` 950 项全绿；新增
  `extended_tests/test_write_conflicts.py` **26 条断言**（九处冲突逐条钉住，
  含「文档示例必须能过自检」「脚本写的产物必须过自己的自检」两条跨模块断言）。

---

## 十三、Java 项目的版本回归测试端口必须落在 8080~8099（已修复）

### 现象

Java / Spring Boot 的服务**只在 `8080~8099` 区间能起得来**，端口落在区间外时
服务起不来。而版本回归测试原先用 `bind(0)` 让系统分配端口 —— 拿到的是
`49152~65535` 段的临时端口，**必然在区间外**，于是旧/新两个实例都起不来，
版本回归测试节点失败。

### 修法

| 场景 | 行为 |
|---|---|
| 没给 `--old-port` / `--new-port` | **只在 `8080~8099` 内**分配两个空闲端口（逐个 `bind` 探测，跳过已占用） |
| 显式给了区间外的端口 | **直接失败**并提示改用区间内的端口（不静默改写 —— 静默改写会掩盖「端口非法 / 新旧同端口 / 端口被占用」这些前置检查） |
| 区间内没有空闲端口 | 失败并说明，不越界借用别的端口 |
| Node / 其它启动方式 | 不受约束，仍按系统端口分配 |

判定「是不是 Java 启动」用**启动方式**（`mvn spring-boot:run` / `java -jar` /
`java -cp`）+ 仓库探到的端口覆盖能力，不看项目名。

### 改动位置

| 文件 | 改动 |
|---|---|
| `board_core/review/abcompare.py` | 新增 `JAVA_PORT_RANGE = (8080, 8099)`、`free_port_in_range()`、`in_port_range()` |
| `hooks/ab_compare.py` | 端口策略前移到启动方式判定之后；新增 `_is_java_start()` / `_java_ports()`；区间外端口前置失败；产物记 `portRange` / `portNotes` |
| `skills/autodev-test-runtime/SKILL.md`、`references/runtime.md` | 写清「Java 的版本回归测试端口必须落在 8080~8099」与三种行为 |
| `extended_tests/test_ab_port_range.py` | **新增 10 条断言**：区间、自动分配、越界失败、区间内保留、Java/Node 判定 |

### 验证

- **既有版本回归测试的端口输入改成区间内的空闲端口**（断言文本不动）——
  `extended_tests/test_ab_compare.py` 62 项全绿。
- **新增** `extended_tests/test_ab_port_range.py` 10 项全绿。


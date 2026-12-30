---
name: autodev-test
description: "Test 阶段手动一次跑完整的编排入口与文档索引：看板已拆成 test.prepare / test.runtime / test.e2e / test.review / dev.test 五个独立节点，本技能保留为手动执行整段 Test 的总控与兼容入口。Use when 需要手工按顺序跑完准备、定向测试、端到端验证、代码检视、验收收口，或查阅各节点技能与节点选项说明。Not for: 长期 CI 回归工程、纯契约测试、脱敏、迁移或查询性能测试。"
license: MIT
---

# autodev-test

## 目标与边界

验证**本轮改动**，不是搭建长期回归工程：造确定性数据 → 真实 HTTP 调用 → JSON Schema 验契约 → 原始 SQL 验落库 → 受影响页面做浏览器验证 → 收证据并逐条判定验收。

不 mock 自己的应用和数据库；只 mock 不拥有的第三方。共享环境缺表、索引、topic 时不得造假资源或假绿。证据必须对应当前工作区；代码改过就重跑受影响验证。

**本技能是手动总控与文档索引，不执行具体阶段。** 看板流程已把 Test 拆成 5 个独立节点，按节点链逐个执行，不再经过本总控；手工一次跑完整 Test 时仍可按本文件按顺序派发。具体怎么做在 5 个节点技能里。

路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

## 命令写法与流程记录（先读）

**一条命令一件事。** 宿主会先校验命令形态，带 `&&`、`||`、`;`、管道、`2>&1`、重定向的复合语法
会被直接拒掉（`Command forbidden: unsupported or dynamic shell syntax`）。脚本一律用绝对路径调用，
换目录用执行工具的 `cwd` 参数，输出太长就读产物 JSON —— 不要接管道。

**流程记录用脚本读。** `flow.json` 的 `sections` 是**数组**；想知道写了哪几节、还差哪几节，跑
`python -X utf8 "<插件根目录>/hooks/flow_sections.py" --feature "<特性名>"`，不要手写 `python -c` 猜结构。

完整规则与正确写法见 `<插件根目录>/skills/references/command-execution.md`。

## 五个 Test 节点

下表列出手动执行整段测试的节点与职责。看板标准流程不含 Test 阶段，只有 `custom-v1` 在创建时提供这五个节点供勾选，默认全不勾。

| 顺序 | 看板节点 | 技能 | checkpoints | 职责 / 产物 |
|---|---|---|---|---|
| 70 | `test.prepare` 测试准备（必需） | `<插件根目录>/skills/autodev/autodev-test-prepare/SKILL.md` | `test_in_progress` → `test_prepare_done` | 范围/影响分析/测试方案/缺口/共享资源只读探测/节点选择；**编译构建与服务托管**（`run_test_pipeline.py --phase prepare`）；`review/test-scope.json`、`test-plan.md`、`prepare-gaps.json`、`impact-analysis.json`、`env-probe.json`、`processes.json`、`compile.txt` |
| 71 | `test.e2e` 端到端验证（可选） | `<插件根目录>/skills/autodev/autodev-test-e2e/SKILL.md` | `test_e2e_in_progress` → `test_e2e_done` | E2E 整体：用例设计、数据探索与先查后造/清理、模式探测、脚本/回放验证、截图与结果对账；`browser-cases.json`、`test-data.json`、`data-probe.json`、`browser-mode.json`、`browser-test.json`、`browser-script.*`、`screenshots/` |
| 72 | `test.review` 代码检视（可选） | `<插件根目录>/skills/autodev/autodev-test-review/SKILL.md` | `test_review_in_progress` → `test_review_done` | 代码检视：运行 `hooks/run_review.py` 扫描本次改动，生成检视结果与中间版报告；`review/review.json`、`review/summary.json`、`CODE_REVIEW.md`、`review.html`（中间版，最终版由 `dev.test` 刷新） |
| 73 | `test.runtime` 定向测试（可选） | `<插件根目录>/skills/autodev/autodev-test-runtime/SKILL.md` | `test_runtime_in_progress` → `test_runtime_done` | **只跑定向单测与版本回归测试**，复用测试准备节点已起好的服务（`run_test_pipeline.py --phase test`）；版本回归测试是节点选项 `options.test.runtime.ab`；`unit-test.json`、`differential-test.json`（按选项） |
| 74 | `dev.test` 测试验收与收口（必需） | `<插件根目录>/skills/autodev/autodev-test-verify/SKILL.md` | `test_verify_in_progress` → `test_done` | 接口到库验证、验收逐条判定、可信验证/证据自检、节点选项 `options.dev.test.extraEvidence` 质量加码、`test_done` → 最终版报告 → 五块总结 → 停服务；`verification.json`、`acceptance.json`、**`e2e-data.json`**（接口 / E2E 用例的输入 / 预期 / 实际 —— 报告 2.2 的三格）、`selfcheck.json`、`traceability.json`、`runtime-check.json`、按选项的覆盖率/有效性证据 |

节点之间只通过**磁盘产物**与**运行中服务**交接（`test.prepare` 起好的服务保留到 `dev.test` 收口后停）。
每个节点技能自带进入/完成 checkpoint 命令；中间节点 `summary:false`，**只有 `dev.test` 交五块总结**。

**临时查数 / 造数脚本一律写 `<特性目录>/review/script/`** —— 不要落进代码仓库。
仓库里的新文件会改掉工作区指纹，让已生成的 `verification.json` 每次都被判
「验证之后代码又变了」（`VERIFIED_DIGEST_STALE`），逼你反复重跑验证。
落盘命令见 `<插件根目录>/skills/autodev/autodev-test-e2e/references/data-execution.md`
的「临时查数 / 造数脚本放哪」。

**顺序为什么是这样**：编译与服务托管放在测试准备节点，端到端验证紧跟其后 —— 端到端要打的就是这里起好的服务；
代码检视与定向单测互不依赖，放在后面，两者都可按用户决定跳过。

原 `autodev-test-data` 与 `autodev-test-browser` 已合并为 `test.e2e` 节点的内部步骤/参考文档
（`<插件根目录>/skills/autodev/autodev-test-e2e/references/`），不再单独注册为技能。E2E 作为
依赖闭合的整体能力在同一节点内往返完成，不拆出独立数据/浏览器节点。

代码检视由 `test.review` 节点独立承载（可选，可跳过并写原因）；它与 `dev.test` 的
独立代码评审证据不是同一环节。

### 用户上下文与手动落盘

## 节点选择（用户直接决定）

看板仅按顺序执行创建时勾选的节点（`test.prepare` → `test.e2e` → `test.review` → `test.runtime` → `dev.test`），不重复询问节点组合。
每个节点完成并推进 checkpoint 后按 `<插件根目录>/skills/references/ui-continuation-guide.md` 处理阶段完成：
输出结果并提醒用户回到项目 UI、打开当前 Feature，按看板下一步提示新建对话进入下一个已启用节点，
不在当前对话直接调用下一节点技能。`test.e2e`、`test.review` 与 `test.runtime` 可按用户决定启用或跳过（须写原因）；
`test.prepare` 与 `dev.test` 是**勾选后必需**的节点（模板 `custom-v1` 中可不勾，勾了就必需、存在即锁定）。
手动总控入口将用户的节点选择和选项写入 `review/test-context.json.testNodes`。

```json
{
  "testNodes": {
    "test.e2e": {"state": "enabled"},
    "test.review": {"state": "enabled"},
    "test.runtime": {"state": "enabled"},
    "options": {
      "test.runtime": {"ab": "enabled"},
      "dev.test": {"extraEvidence": []}
    }
  }
}
```

- **不再需要选择 `light / standard / deep` 模式**（旧字段仅用于历史数据兼容）。
- `test.runtime` 的版本回归测试是节点选项 `options.test.runtime.ab`（`enabled | skipped | required`；
  `skipped` 须写 `abReason`）；`dev.test` 的额外硬证据是 `options.dev.test.extraEvidence`
  （`changed-line-coverage` / `test-effectiveness`）。
- 跳过 `test.e2e`、`test.review` 或 `test.runtime` 写 `{"state": "skipped", "reason": "..."}`。
- 仅手动总控缺少节点选择且 `prepare-gaps.json` 出现 `test-nodes` 缺口时，按 `ask-user-question.md` 问用户要运行哪些
  Test 节点（不要再问档位）；写盘后重跑 `prepare_test.py --stage scope`。
- 取值认不出来/选项冲突不会静默：缺口与 `preflight.check_test_selection` 会点名报错。

## 派发规则（手动总控入口）

> 看板节点链（推荐）由每个节点自己的技能直接执行，不派发本总控；下面的派发规则仅用于手动一次跑完整 Test。

**每个阶段一个 task 子代理**，阶段 2 → 5 严格串行；阶段 1 内部维持「宿主并行准备」（最多 3 个只读子代理并行，回退串行准备）。

子代理提示词必须自包含，只给四样东西：

1. 该阶段技能的**绝对路径**（读它，然后严格执行）；
2. 该阶段**只读哪些产物、只写哪些产物**；
3. **用户上下文产物的绝对路径**（`review/test-context.json`）—— 用户在主 agent 会话里说的东西全在这里，子代理自己读；
4. 期望回传的**结论形状**：结论 + 产物路径 + 真实缺口。

### 用户上下文必须先落盘，再派发

**子代理在独立上下文里作业，拿不到主 agent 的对话。** 用户在主 agent 里输入的
信息（前后端地址、token 或其环境变量、**签名的获取方式与密钥来源**、启动方式、
环境、数据库、造数要求……）如果不落盘，子代理就等于没收到 —— 它会自己猜，
或者按「未提供」处理，两种都是错。

所以顺序是**先落盘、后派发**：

1. 主 agent 在派发**任何**阶段子代理之前，把本轮用户给的信息写进
   `<FEATURE_DIR>/review/test-context.json`；
2. 派发提示词里给出这个文件的**绝对路径**（不是相对路径，不是内容摘抄）；
3. 子代理读不到这个文件时，**如实写「未提供 + 要谁补」**，不许按猜测补齐。

落盘写法见 `<插件根目录>/skills/autodev/autodev-test-prepare/references/workflow.md`
的「用户上下文落盘」一节。

**口头转述不算落盘。** 把签名方式「顺便说」在派发提示词里，只有这一次跑有效：
阶段之间靠产物交接，下一轮换人、换会话就断了 —— 而签名口径恰恰是
「401 分三类」判定的依据，断在这里整条链都会误判。

硬约束：

- **主线程不得自己读阶段技能正文后再执行** —— 那样等于没拆，上一阶段的探查明细会污染下一阶段。
- **不得口头传递前序阶段的结论**。前序结论只允许通过磁盘产物传递，子代理自己从产物读。
- 子代理回传的结论只保留「结论 + 产物路径 + 真实缺口」，不保留过程明细。
- 子代理不可用或某阶段失败时，回退到主线程串行执行，并在 `review/evidence/` 里记明「未走子代理」。
- 任一阶段缺证据，都按实际写「未执行 / 无法判定 + 原因」，不得用推测补齐，也不得让其他阶段的通过掩盖它。
- **子代理的结论必须复核一次再进产物** —— 子代理在独立上下文里作业，结论未经交叉检验就进产物，
  会把错的结论一路带到交付报告。**尤其「环境缺陷 / 不是本次改动的问题」这类免责性结论
  必须亲自验证一次**；已验证的写进产物，没验证的标注「未验证」。
- **阶段之间靠产物传递发现，所以产物必须写「可执行的动作」，不能只写字段名** ——
  「某筛选项有数据」这条发现要一路传到端到端，靠的是下面四环，**缺一环就断**：

  | 环 | 谁写 | 写什么 |
  |---|---|---|
  | ① 页面怎么点出这组条件 | 阶段 2 | 数据项 `frontendFilters[].pageStep`（+ `param` / `label` / `pageValue`：库层、页面显示层、页面请求层各写各的） |
  | ② 这组条件真查得到 | 阶段 2 | 查数证据 `filterQuery` + `filterRows > 0`；探索到的写 `anchor`，造出来的写 `seed` / `marker` / `cleanup` |
  | ③ 用例点了同一组条件 | 阶段 1 / 4 | 用例 `actions` 要与 ① 的 `pageStep` 对得上 |
  | ④ 页面真查到了数据 | 阶段 4 | 结果 `dataRows >= 1` |

  断了会怎样：② 断（`filterRows = 0`）→ 这条数据在页面上根本筛不出来；
  ③ 断 → 浏览器阶段拿页面默认条件去查，「暂无数据」→ 被误判成接口或签名问题；
  ④ 断 → 空页面截图充数。三处都有**错误级**门禁兜着（`preflight`），断在哪一环
  都会被点名。

## 收工顺序（**停服务必须放最后**）

```
启动服务 → 跑探针 → 跑测试/版本回归测试 → 刷新探针
→ preflight_check --finish（0 处要改）→ 刷新报告 → 最后才停服务
```

**服务必须活到收工检查结束之后。** 收工检查（`--finish`）会实时复核服务是否还活着
（早期探针门禁要发请求），先停服务 → 收工检查失败 → Stop hook 反过来报
「服务登记状态为 stopped，不是可用的 running」→ 被拦两次。
插件已把这个顺序做成机器门禁：**收工检查没跑过（或还有错）时，
`stop_services.py` 不停服务**（`--force` 是显式逃生门）。

```bash
python "<插件根目录>/hooks/preflight_check.py" --feature "<特性名>" --finish
python "<插件根目录>/hooks/refresh_report.py" --feature "<特性名>"
python "<插件根目录>/hooks/stop_services.py" --feature "<特性名>"
```

阶段 5 的子代理**同时负责写 `dev.test` 的五块总结**（按 `<插件根目录>/skills/SUMMARY-CONTRACT.md`）：
测了什么、结果、没测到什么、环境与前置、结论。主线程只负责派发与收口转发，**不自己拼总结** —— 拼总结等于把各阶段结论搬回主线程，隔离就白做了。

## 节点收口门禁（`test_done` 之前）

把 `dev.test` 推到 `test_done` 时，产物契约会先跑两项校验 —— **测试节点不能被"跳过"，
也不能被一张空壳证据"通过"**：

| 校验 | 拦什么 | 怎么过 |
|---|---|---|
| `test_verification_json` | `review/evidence/verification.json` 缺失、不是合法 JSON、`outcome` 不在约定取值内、或结论不是 `pass`（`incomplete` / `blocked` / `pending` 都不算通过） | 重跑受影响验证并刷新产物；被环境、认证或路由阻塞时先解决阻塞 |
| `test_evidence_commands` | `commands` 为空（空壳 `{"outcome":"pass"}`），命令缺文本或退出码，或 `outcome=pass` 与某个非 0 退出码自相矛盾 | 逐条记录真正执行过的命令（`phase` / `command` / `exitCode`）；确实整类不适用时用 `review/evidence/not-applicable.json` 声明并写原因 |

`dev.test` 一旦被勾选就已在 `skipPolicy.lockedNodes` 里**锁定**：看板与脚本都不提供跳过入口。
不做测试的唯一合法路径是把本轮缺口如实写进产物与总结，而不是跳过节点。

**整个 Test 阶段不启用**是另一回事：创建特性时（模板 `custom-v1`）五个 Test 节点一个都不勾，
即本轮没有 Test 阶段 —— 不要求任何节点总结、不入库、不生成任何报告产物
（`review.html` / `CODE_REVIEW.md` / `AI_DELIVERY_REPORT.*`），Stop hook 的总结链路整体跳过。

## 重试与收口上限

没有新信息就不重复尝试：

| 卡点 | 上限 | 超限处理 |
|---|---|---|
| 环境资源探测 | 2 次 | 记未就绪与受影响用例 |
| 等用户手动登录 | 1 次 | 记 `manualSteps` 与无法判定 |
| 同一启动命令 | 2 次 | 看日志，换方案或记服务未起 |
| 同一测试命令重跑 | 1 次 | 第二次仍失败按失败记录 |
| 浏览器脚本 | 修 1 次、重跑 1 次 | 按真实失败/无法判定收口 |
| 每份数据造数 | 2 次 | 写实际缺口与 `blockedBy` |
| 前置产物补全 | 2 次 | 缺什么写什么，未执行收口 |
| 总结被门禁拒收后改写 | 2 次 | 如实写未提供与原因 |
| 本轮总预算 | 统一编排（`run_test_pipeline.py`）默认 5400 秒（`--budget`，重跑继承已耗时，`--reset-budget` 才清零）；回退直跑 `run_tests.py` 默认 5400 秒 | 已跑证据保留，未跑写入 skipped |
| 浏览器 E2E 阶段预算 | 默认 3600 秒（`--stage-budget` / `AUTOBIZ_E2E_BUDGET_SECONDS`），单条用例默认超时 300 秒 | 预算耗尽即停，未跑用例写入 `skipped-tests.json` |
| 等用户手动登录 / 造数审批 | 10 分钟 | 记入 `manualSteps` 与无法判定，不无限等 |

各阶段内部还有自己的上限（宿主回放能力探测 1 次、前置检查缺口一次问完等），以阶段技能为准。

## Done When

- 范围只覆盖本次改动；`untested`、未执行和无法判定项均有真实原因。
- 单测有本次新报告、退出码与 `total>0`，没有把 0 条当通过。
- 接口有 Schema、错误路径和原始 SQL 约束/对账断言，数据确定且隔离。
- 浏览器按验收标准覆盖，模式探测、脚本/注册记录、结果与截图齐全。
- 版本回归测试、验收、可信验证、运行时检查和自检均按适用性完成；没有假绿。
- **版本回归测试的「0 差异」已核对响应体里有真实业务数据** —— 新旧两侧都返回空数据时，
  一致性没有任何验证价值，插件会判「未完成」并写清原因。
- **401 的成因已分清**（令牌过期 / 签名错误 / 普通未授权），没有混判；
  「200 + 数据为空」按「查询条件命不中」处理，没有当成认证问题。
- **每个数据场景都有独立的 `data` id、探测/造数记录与页面筛选项证据** —— 没有「只探测/造数一种场景就停」，也没有多条用例共用同一份数据；被动波及页面（`impactKind=collateral` / `collateral=true`）同样有用例、造数与真实数据断言，不是随手一张空页面图。
- **每张截图都经过 `shotReview` 核对**（`case` / `shot` / `scenario` / `observed` / `matchesScenario`），页面、改动点、截图身份一致；不符合要求的截图已用 `hooks/prune_shots.py` 清理，没有孤儿截图或 explore 截图混进证据。
- 临时配置已用 `temporary_config.py restore` 还原到改动前的快照（`restoredSha256` 校验通过，未提交的白名单没被覆盖），**收工检查跑过之后才停服务**，最终报告与 `dev.test` 总结已交回。

## 本技能不覆盖的事

只做接口契约不关心落库、完整脱敏/合成数据、数据库迁移与查询性能、跨团队契约、能长期在 CI 里反复跑的回归测试工程。需要时按普通方式完成，或在总结中明确写「本轮未覆盖 + 原因」。

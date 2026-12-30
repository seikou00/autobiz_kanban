---
name: autodev-test-prepare
description: "Test 阶段测试准备节点（test.prepare）：推进状态、范围级一次探索准备、确认测试目标与启动方式/权限控制/认证信息、确认测试节点组合（testNodes）并补齐测试方案与回归范围，编译构建并托管前后端服务，可用宿主并行只读子代理分析后端影响与环境/数据线索。Use when 需要为后续 test.e2e / test.review / test.runtime / dev.test 节点确定测什么、不测什么、怎么起服务以及哪些信息必须问用户。Not for: 生成 E2E 用例定稿/脚本/数据、探测共享环境资源创建、造数、跑定向单测与版本回归测试、浏览器验证与验收判定。"
license: MIT
---

# autodev-test-prepare

## 职责

**做范围级准备 + 编译构建与服务托管**：把「测什么、怎么测、还缺什么信息」定下来，
再把服务**起好**（编译 → 起服务 → 登记），产出后面几个节点可以各自独立读取的底稿与运行环境。
本节点是看板节点 `test.prepare`（`test_in_progress` → `test_prepare_done`），必需锁定。

**为什么服务在本节点起**：端到端验证紧接在测试准备之后（看板顺序：测试准备 → 端到端验证 →
代码检视 → 定向测试 → 测试验收与收口），端到端要打的就是这里起好的服务；
服务一旦起好就一直保留到 `dev.test` 收口后才停，后面的节点只复用、不重复起。

**不做**：不生成 E2E 用例定稿 / 脚本 / 数据（那是 `test.e2e` 节点的事，用例骨架与脚本草稿由
`prepare_e2e.py` 在该节点入口生成）；不探测共享环境资源创建、不造数、不跑定向单测与版本回归测试、
不操作浏览器、不做验收判定。

路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

**命令一条一条跑**（Test 节点命令不写 `cd … && …`、管道、`2>&1`；宿主会直接拒掉这种复合写法，实测报错：`Command forbidden: unsupported or dynamic shell syntax`）；流程记录 `flow.json` 用
`python -X utf8 "<插件根目录>/hooks/flow_sections.py" --feature "<特性名>"` 读，不要手写 `python -c` 猜结构。
完整规则见 `<插件根目录>/skills/references/command-execution.md`。

| 参考文档 | 内容 |
|---|---|
| `<插件根目录>/skills/autodev/autodev-test-prepare/references/workflow.md` | 一次探索准备、缺口一次问完、宿主并行准备、测试目标、构建产物复用、测试方案与范围 |
| `<插件根目录>/skills/autodev/autodev-test-prepare/references/setup.md` | 测试底座依赖与目录骨架 |

## 输入与产出

| | 产物 |
|---|---|
| 只读输入 | `review/test-context.json`（已存在时）、`review/test-targets.json`（已存在时）、PRD、本次 diff |
| 产出 | `review/test-targets.json`、`review/test-scope.json`、`review/test-plan.md`、`review/prepare-gaps.json`、`review/impact-analysis.json`、`review/evidence/env-probe.json`（只读探测）、`review/evidence/parallel-preparation.json`、`review/processes.json`（服务进程登记）、`review/evidence/compile.txt`（编译输出） |

判定：范围只覆盖本次改动；`test-plan.md` 五块齐全（测什么 / 判定标准 / 明确不测 / 回归范围 / 阻塞项）；缺口一次问完。

## 0. 先读用户上下文

**用户的主 agent 会话内容，本技能读不到。** 用户在主 agent 里说的前后端地址、
token 获取方式、**签名的获取方式与密钥来源**、启动方式、环境、数据库、造数要求，
由主 agent 落进 `<FEATURE_DIR>/review/test-context.json`，本技能与后面的阶段子代理
都从那里读。

- 文件不存在，或签名口径（`auth.signature`）为空 → **当作「未提供」**，
  写进 `prepare-gaps.json`（要谁补：主 agent / 用户），**不许按猜测补齐**；
- `prepare_test.py` **会自动把上下文合并进 `test-targets.json`**（上下文覆盖 targets），
  所以用户已经说过的信息**不会进缺口清单**，**不要重复问**；
- 控制台会打印「用户上下文已确认的口径（不要再问）」—— 逐条看一眼再决定还缺什么。

文件形状见 `<插件根目录>/skills/autodev/autodev-test-prepare/references/workflow.md`
的「用户上下文落盘」一节。

## 1. 开始与一次准备

先推进状态，再运行 **scope 阶段**准备脚本与 scope 前置检查：

```bash
python "<插件根目录>/hooks/update_checkpoint.py" --feature "<特性名>" --checkpoint test_in_progress
python "<插件根目录>/hooks/prepare_test.py" --feature "<特性名>" --stage scope \
    --backend "<后端项目绝对路径>" --frontend "<前端项目绝对路径>"
python "<插件根目录>/hooks/preflight_check.py" --feature "<特性名>" --stage scope
```

- `--stage scope` 只做范围/影响分析/测试方案/缺口/共享资源只读探测（`env-probe.json`）/
  `testNodes` 盖章与未来可选节点预跳过；**不生成** `browser-cases.json`、
  `browser-script-plan.json`、`browser-script-draft.spec.ts`（它们属于 `test.e2e` 节点，
  由 `prepare_e2e.py` 或 `prepare_test.py --stage e2e` 生成）。
- 默认 `--stage all` 仍保持旧总控/手动流程的完整准备行为（兼容旧测试与手动入口）。
- `preflight_check.py --stage scope` 只查范围级前置，不要求尚未生成的 E2E 产物；
  缺 E2E 产物不会在 prepare 节点误报。

- 不传 `--frontend` 或本次不涉及前端时可省略；路径已在 `test-targets.json` 时也可省略。
- `prepare_test.py` 只做静态探索、范围/影响分析、资源探测和骨架生成，**不编译、不测试、不起服务** ——
  编译与起服务由下面的「阶段 1.5」用运行时编排做。
- 自动探测值标为 `source: "detected"`，是候选，不覆盖人工字段，也不等于已确认。
- 前置检查退出码 `0` 表示就绪，`1` 表示有缺口；结果写 `review/preflight-check.json`，按 `prepare-gaps.json` 一次问完并补齐。
- 已有产物默认不覆盖；确需重算才用 `--refresh` / `--force`。
- 要整体替换骨架时用 `<插件根目录>/hooks/write_artifact.py --feature "<特性名>" --path <feature 内相对路径> --from <文件>`，不要先删再写。
- 本节点不产出 E2E 脚本；`test.e2e` 节点入口会运行 `prepare_e2e.py` 生成用例骨架与脚本草稿
  （草稿不是可执行脚本，不能注册；补全后写入 `browser-script.spec.ts`）。

## 1.5 编译构建与服务托管

**测试目标确认之后**（`test-targets.json` 里已有 `path` / `launch` / `baseUrl` / 编译命令），
本节点把服务起好 —— 端到端验证紧接在本节点之后，用的就是这里起好的服务。

```bash
python "<插件根目录>/hooks/run_test_pipeline.py" --feature "<特性名>" \
    --phase prepare --budget 5400 --segment-seconds 1800
```

- `--phase prepare` 只做两件事：**编译**（产物 `review/evidence/compile.txt`）与
  **起服务**（登记 `review/processes.json`），不跑单测、不跑版本回归测试。
- 退出码 `2` 表示本段完成但还有节点，用同一命令加 `--resume` 继续，直到退出码 `0` 或 `1`。
- 编译命令取自 `test-targets.json` 的 `buildCommands` / `backend.build` / `frontend.build`；
  **没有编译命令**时把这条写进 `prepare-gaps.json`（要谁补），不要伪造编译结论。
- 服务必须用插件脚本起（`hooks/start_service.py`），否则 `Stop` 停不掉它；
  起不来先看 `review/logs/service-<name>.log` 与 `processes.json` 的 `spawnNotes`，同一命令最多尝试 2 次。
- **本节点不要停服务** —— 服务要留给端到端验证、代码检视与定向单测复用，
  一直到 `dev.test` 收工检查跑过之后才停。
- 后端 `ready` 后插件会落 `review/evidence/runtime-config.json`（运行时 profile、实际端口、生效数据源）。

节点完成时推进到 `test_prepare_done`：
  `python "<插件根目录>/hooks/update_checkpoint.py" --feature "<特性名>" --checkpoint test_prepare_done`。
  推进成功后按 `${pluginPath}/skills/references/ui-continuation-guide.md` 处理阶段完成：
  输出准备结果与产物，并提醒用户回到项目 UI、打开当前 Feature，按看板下一步提示新建对话进入下一个
  已启用的 Test 节点（下一个是**端到端验证**）；**不得在当前对话中直接调用下一节点技能**。

## 2. 确认测试目标与方案

能探测的不要问；必须由用户决定的，结合探测结果一次确认：

- 后端路径、**启动方式**、`baseUrl`（含 context-path）、**权限控制**与**认证信息**；
- 前端路径与访问地址（仅本次涉及前端时）；
- 分支 / commit / tag、环境名；
- DDL、ES 索引、Kafka topic 等共享环境资源由谁创建、如何只读确认；
- 是否做浏览器端到端；
- **Test 要运行哪些节点（直接选节点，不再选 light / standard / deep 模式）**：
  `test.prepare` 与 `dev.test` 是**勾选后必需**的节点（创建特性时（模板 `custom-v1`）可不勾，
  勾了就必需、存在即锁定）；`test.runtime` 跑定向单测与版本回归测试（含版本回归测试选项）；
  `test.e2e`（端到端验证）、`test.review`（代码检视）与 `test.runtime` 由用户决定启用或跳过（跳过时写明原因）。
  默认三者均启用；如需跳过在 `testNodes` 中写 `skipped` 与原因。
  **注意**：本节点（`test.prepare`）自身若没被勾选，就不会执行到这一节 —— 整个 Test 阶段
  都不启用时不要求任何节点总结、不入库、不生成任何报告产物（口径见 `board_core/review/teststage`）。
  **用户没指定时不能静默按默认组合跑** —— 把 `prepare-gaps.json` 里的 `test-nodes` 缺口
  （`nodes` 给出节点说明，`options` 给出直接节点组合，`customOption.schema` 给出逐节点写法）
  回传主 agent，由主 agent 按共享 `ask-user-question.md` 直接问用户要运行哪些节点；
  `options` 里已把节点内开关直接列出：跳过版本回归测试（`skip-ab`）、加做变更行覆盖率
  （`extra-coverage`）、加做测试有效性抽查（`extra-effectiveness`，自动要求版本回归测试为 `required`）。
  把答案写入 `review/test-context.json.testNodes`（逐节点 `enabled | skipped` 与
  `options.test.runtime.ab` / `options.dev.test.extraEvidence`），再重跑
  `prepare_test.py --stage scope`。**不要再问档位**；旧 `depth` 仅用于历史数据兼容。
  **例外 —— 创建特性时用了「自定义」模板**：节点集合在创建那一刻就定死了，
  `prepare-gaps.json` 里不会再有 `test-nodes` 缺口，也**不要**再问用户要跑哪些节点；
  没进流程的节点这轮就是不做（门禁已豁免它负责的证据，报告按「跳过」呈现）。

只写已确认的字段到 `review/test-targets.json`，不编路径、命令、账号或 token。认证 token 由 Factory 造的用户动态登录获取，不硬编码；同时确认签名、timestamp / nonce、密钥与网关鉴权链路。

`prepare_test.py` 会保守识别 proxy target、请求体签名、SM3/HMAC、timestamp/nonce 与密钥来源线索，并写入 `impact-analysis.json` / `test-targets.json.detected`。这些是候选不是结论；`auth={}`、只写 `enabled=true`、或缺签名算法/密钥来源都会进 `prepare-gaps.json`，必须一次确认。

**浏览器范围看用户可见输出，不只看前端 diff**：改前端，或后端话术、错误提示、返回字段/状态会展示给用户，都必须端到端；声明 `browser.userVisibleOutput=true`。只有既无前端变化也无可见输出变化时才设 `browser.enabled=false`，并清理无关前端路径。

首次启动前对齐 `launch`、程序参数、配置、前端代理和 `baseUrl` 的端口/context-path。Windows 上 Spring Boot 依赖多时优先 `java -jar`，避免 classpath 超长。

`review/test-plan.md` 必须包含五块：**测什么 / 判定标准 / 明确不测 / 回归范围 / 阻塞项**，没有的写「无」。范围以本次 diff 的 `test-scope.json` 为准：

- 只跑改动模块和对应测试；没有对应测试的改动写入 `untested` 与 `commandGap`，补测或明确声明未测。
- 公共代码命中 `regressionHints` 时确认依赖模块是否扩大回归，并写明理由。
- 不默认跑全量测试，不让无关失败淹没本次问题。

## 3. 宿主并行准备

`prepare_test.py --stage scope` 完成后，主 agent 在一轮内并行发起最多 3 个 `Explore` / 只读子任务：后端影响与回归范围、前端页面/用户可见输出线索、环境资源与可复用数据线索。子任务只读取现有产物和源码，不重复静态扫描，**不启动服务**、不操作浏览器、不造数、不写正式产物。

主 agent 核对后统一更新 `test-scope.json`、`test-plan.md`、`impact-analysis.json`，并把子任务状态与采信结论写入 `review/evidence/parallel-preparation.json`。**E2E 用例定稿不在这里做**（`test.e2e` 节点内结合数据探索与真实页面定稿）。子代理不可用或某任务失败时，**回退串行准备**；不得把子代理结论直接当作通过证据。详见 `<插件根目录>/skills/autodev/autodev-test-prepare/references/workflow.md`。

## 本技能不覆盖的事

不生成 E2E 用例定稿/脚本/数据、不探测共享环境资源创建、不造数、不跑定向单测与版本回归测试、不做浏览器端到端、不做代码检视、不做验收判定与总结。需要时交给 `test.e2e` / `test.review` / `test.runtime` / `dev.test` 节点技能，或在总结中明确写「本轮未覆盖 + 原因」。

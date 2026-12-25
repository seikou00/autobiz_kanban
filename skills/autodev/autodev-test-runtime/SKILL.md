---
name: autodev-test-runtime
description: "Test 阶段定向测试节点（test.runtime）：复用测试准备节点已起好的服务，跑定向单测，并按节点选项 test.runtime.ab 执行新旧版本版本回归测试，收运行期证据。Use when 需要跑本轮改动对应的测试命令、收集 JUnit 报告或做新旧版本差分验证。Not for: 确认测试范围与测试方案、编译构建与起服务、生成 E2E 用例/数据、浏览器端到端、接口到库断言与验收判定。"
license: MIT
---

# autodev-test-runtime

## 职责

**只管测试执行**：跑本轮改动对应的定向单测、按节点选项做版本回归测试、收运行期证据。
本节点是看板节点 `test.runtime`（`test_runtime_in_progress` → `test_runtime_done`），**可跳过**（跳过须写原因）。

**服务与编译不在本节点做** —— 编译构建与服务托管在 `test.prepare`（测试准备）节点已经完成，
产物是 `review/evidence/compile.txt` 与 `review/processes.json`；本节点**直接复用**那些服务，
不重复编译、不重复起服务（重复起会撞端口）。

**不做**：不确定测试范围、不生成 E2E 用例/数据、不造数、不做浏览器验证、不写接口断言、不做验收判定。

## 0. 节点入口与版本回归测试节点选项

**命令一条一条跑**（Test 节点命令不写 `cd … && …`、管道、`2>&1`；宿主会直接拒掉这种复合写法，实测报错：`Command forbidden: unsupported or dynamic shell syntax`）；流程记录 `flow.json` 用
`python -X utf8 "<插件根目录>/hooks/flow_sections.py" --feature "<特性名>"` 读，不要手写 `python -c` 猜结构。
完整规则见 `<插件根目录>/skills/references/command-execution.md`。

进入节点先推进起点 checkpoint（幂等）：

```bash
python "<插件根目录>/hooks/update_checkpoint.py" --feature "<特性名>" --checkpoint test_runtime_in_progress
```

**先读 `review/test-scope.json` 的 `testNodes.options.test.runtime`**（缺失时按预设默认）：

- `ab: "enabled"` / `"required"` → 按下面流程正常执行版本回归测试（同 DAG 或回退 `ab_compare.py`）；
- `ab: "skipped"` → 明确跳过版本回归测试：`run_test_pipeline.py` 必须带 `--no-ab`，回退流程不调用
  `ab_compare.py`，并在 `skipped-tests.json` 或报告口径中保留 `abReason`（不得静默跳过）；
- `ab: "required"`（deep 预设 / dev.test.extraEvidence 联动）→ 版本回归测试必须真跑出
  `review/evidence/differential-test.json`，不接受「记原因不做」或「整类不适用」。
- 选项冲突（例如 `ab=skipped` 但 `extraEvidence` 要求版本回归测试）由 `prepare_test.py` /
  `preflight.check_test_selection` 报错，先回 `test.prepare` 修正。

**节点完成时**：证据收齐后推进

```bash
python "<插件根目录>/hooks/update_checkpoint.py" --feature "<特性名>" --checkpoint test_runtime_done
```

服务是**测试准备节点**起好的，继续保留给后续节点复用，**本节点不要停服务**。
推进成功后按 `${pluginPath}/skills/references/ui-continuation-guide.md` 处理阶段完成：
输出结果与产物，提醒用户回到项目 UI、打开当前 Feature，按看板下一步提示新建对话进入下一个已启用节点
（下一个是**测试验收与收口**）；**不得在当前对话中直接调用下一节点技能**。

路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

| 参考文档 | 内容 |
|---|---|
| `<插件根目录>/skills/autodev/autodev-test-runtime/references/runtime.md` | 服务诊断、JUnit 收集、版本回归测试、预算与耗时细则 |

## 输入与产出

| | 产物 |
|---|---|
| 只读输入 | `review/test-context.json`、`review/test-scope.json`、`review/test-targets.json`、`review/evidence/compile.txt`（测试准备节点产出） |
| 产出 | `review/evidence/unit-test.json`（同目录 `unit-test.junit.xml`）、`review/evidence/differential-test.json`、`review/evidence/skipped-tests.json` |

判定：只收本次新生成的 JUnit 报告；退出码 `0` 且 `total>0`；版本回归测试有 `diffs` 证据；超预算未跑项写入 `skipped-tests.json`。

**服务不在了怎么办**：本节点开始前先确认 `review/processes.json` 里的服务还在（用
`<插件根目录>/hooks/check_service.py --feature "<特性名>"`）；服务没了就回 `test.prepare`
节点重新起服务，**不要在本节点重新起**（服务登记归准备节点，重新起会让两份登记对不上）。

**先读 `review/test-context.json`** —— **签名的获取方式与密钥来源在用户上下文里**，
不在子代理的对话里。401 出现时先按这里的口径判断是令牌过期、签名不匹配还是普通未授权；
读不到上下文就写「签名口径未提供 + 需主 agent 补」，**不许猜是哪一类**。

## 1. 优先使用统一运行时编排

**优先使用统一运行时编排**：它按依赖执行一次早期探针、跑定向测试和版本回归测试，并记录实际并发与耗时。

```bash
# ab=enabled / required（默认）
python "<插件根目录>/hooks/run_test_pipeline.py" --feature "<特性名>" \
    --phase test --budget 5400 --test-budget 1800 --segment-seconds 1800
# ab=skipped（按节点选项明确跳过版本回归测试）
python "<插件根目录>/hooks/run_test_pipeline.py" --feature "<特性名>" \
    --phase test --no-ab --budget 5400 --test-budget 1800 --segment-seconds 1800
```

- **`--phase test` 只跑探针 + 定向单测 + 版本回归测试** —— 编译与起服务在 `test.prepare` 节点做完了，
  这里**不再编译、不再起服务**，直接复用 `review/processes.json` 里登记的服务。
  不加 `--phase`（老口径）会连编译和起服务一起跑，**只在手动总控入口用**。
- pipeline 按不超过 30 分钟的段执行；退出码 `2` 表示本段完成但还有节点，必须用同一命令加 `--resume` 继续，直到退出码 `0` 或 `1`。每段保存 `runtime-state.json`，已完成节点不会重复执行；不要改宿主的后台执行设置。
- 默认服务启动等待 600 秒、普通测试单条 1800 秒、单测节点总预算 1800 秒、编译 1200 秒、版本回归测试 900 秒、自动执行总预算 5400 秒（前置检查耗时也计入预算）。`--test-timeout` 与 `--test-budget` 分别控制单条与节点总预算；其余用 `--service-timeout`、`--compile-timeout`、`--ab-budget` 覆盖。**`test-scope.json` 里给某条命令单独写的 `timeout` 优先于全局 1800 秒**（没写才用全局值）。
- 同一 feature 不带 `--resume` 重跑会继承上一轮已耗的 `elapsedSeconds`（避免重跑把预算反复归零）；确实要清零重算才传 `--reset-budget`。
- 编译默认按构建系统分组并行：Maven 与 Node 可重叠，同一构建系统仍串行；`--serial-compile` 可关闭。**编译发生在测试准备节点**，本节点只是不重复编译。
- 单测节点按**仓库**并行：后端与前端是两个仓库时同时跑；**同一个仓库里的单测节点一律串行**（并发跑在同一个仓库里，两边会把对方刚写的 JUnit 报告认成自己的）。`--serial-tests` 全部串行。每个节点写自己的证据文件（`unit-test-<节点>.json`），编排再合并回收编器认的 `unit-test.json`。
- 版本回归测试默认与单测并行，但仅限全部只读用例且后端使用 `buildArtifacts + launchFromArtifact` 产物启动；写接口或 Maven 直接启动会自动回退串行并在 runtime-plan 记录原因。`--no-ab-parallel` 强制串行。
- 版本回归测试新旧实例默认并行启动；`--serial-ab-start` 可关闭。前后端服务在端口与配置无冲突时并行，`--serial-services` 可强制串行。
- **Java / Spring Boot 的版本回归测试端口必须落在 `8080~8099`** —— 区间外的端口服务起不来。不传 `--old-port` / `--new-port` 时脚本只在区间内分配；显式给了区间外的端口会直接失败并提示改用区间内的端口。
- 配置 `buildArtifacts` 与 `launchFromArtifact` 后，构建产物默认按仓库级共享缓存复用，命中后先恢复再跳过编译；元数据仍写 feature 的 `build-artifacts.json`。`AUTOBIZ_BUILD_CACHE=local` 可回退旧 feature 缓存。
- 早期探针只发一条请求；随后 `preflight_check.py` 复查，正式测试由 `run_tests.py` 只消费一次授权。
- 浏览器 E2E 不在 DAG 内；统一编排结束后服务继续保留，E2E 完成后必须执行 `stop_services.py`。**E2E 有独立阶段预算**（默认 3600 秒，跨用例累计在 `review/evidence/e2e-budget.json`；单条用例默认超时 300 秒，可用 `--timeout` 覆盖、`--stage-budget` 或 `AUTOBIZ_E2E_BUDGET_SECONDS` 调整）；预算耗尽时后续用例报 `E2E_STAGE_BUDGET_EXHAUSTED`，必须停止执行并把未跑用例写入 `skipped-tests.json`。
- 生成计划但不执行用 `--dry-run`；明确不做版本回归测试用 `--no-ab`（仅当 `testNodes.options.test.runtime.ab=skipped` 时）。同一 feature 的执行租约会拒绝重复 pipeline/回退并发。
- 进入阶段先读 `runtime-run.json` / `runtime-state.json` / `runtime-result.json`：状态 completed 且确属本 feature 本轮时，直接核对证据并收口；状态 paused 时继续执行 `--resume`；状态 interrupted 时先执行 `cleanup_test_pipeline.py` 再重跑。

## 2. 回退步骤

统一编排不可用或需要精确控制时，使用以下回退步骤。**服务是测试准备节点起好的** ——
下面两条只在「服务确实没起来」时用，且要用插件的脚本，不要自己 `bash &`、`java -jar`、`npm run dev` 或保活循环：

```bash
python "<插件根目录>/hooks/start_service.py" --feature "<特性名>" \
    --name backend --cwd "<后端项目绝对路径>" --wait-url "<baseUrl>" -- <launch 命令>
python "<插件根目录>/hooks/start_service.py" --feature "<特性名>" \
    --name frontend --cwd "<前端项目绝对路径>" --wait-url "<baseUrl>" -- <launch 命令>
```

- 临时覆盖用 `--set key=value`，不要直接给 Maven 挂 `-D`；端口必须与 `--wait-url` 一致。
- 命令里写了 `-Dspring-boot.run.fork=false` 时，插件自动把覆盖改走 `spring-boot.run.arguments`（fork=false 下 `jvmArguments` 会被 Spring Boot 整段忽略，端口和 profile 一起丢）。
- 后端 `ready` 后插件会落 `review/evidence/runtime-config.json`（运行时 profile、实际端口、生效数据源）—— **造数连哪个库、后续步骤打哪个端口都以它为准**，别按仓库配置文件猜；版本回归测试实例不落这份产物。
- 起不来先看 `review/logs/service-<name>.log` 与 `processes.json` 的 `spawnNotes`；同一命令最多尝试 2 次。
- 结果 `ready` 才继续；`unstable` 先重启或修外部依赖超时，`timeout` 核对 URL，`dead` 查崩溃日志。
- 后端 `ready` 后、正式测试前，先从影响分析/真实接口补一条只读 `ab-cases.json`，再跑单条早期探针并重跑前置检查：

```bash
python "<插件根目录>/hooks/post_verify.py" --feature "<特性名>" --http-only
python "<插件根目录>/hooks/preflight_check.py" --feature "<特性名>"
```

- `--http-only` 只发**一条**同源 GET/HEAD，或显式 `probe:true` + `readOnly:true` 的 POST 查询；优先复用 `ab-cases.json`，结果写 `integration.json`。不执行 mutating、未标记的写方法或自动重试；POST 请求体只记录 hash/字节数，不落原文。
- **401 分三类，不许混判**：令牌过期（`env:auth:token-expired`，令牌 JWT 的 `exp` 已过或响应体是登录态失效）、
  签名校验失败（`env:auth:signature`，响应体是 signature/签名不匹配）、
  普通未授权（`env:auth:unauthorized`，认不出来就如实写「未授权 + 真实响应体」，**不许猜**）。
  三类要改的东西完全不同：过期是重新登录，签名是核对算法与密钥。
- **200 但业务数据为空 → 分类 `empty-result`** —— 这按「**查询条件命不中**」处理
  （HTTP 成功、业务成功、结果为空），**不是**认证问题、**不是**「业务验证通过」。
  要去数据库确认那组筛选条件是否存在，别拿它当签名问题的证据。
- 非本次改动导致或归因不明的 401 必须输出 `requiresUserFeedback=true`，附接口、状态、错误、影响范围、阻塞数和明确动作；未获用户授权不得继续正式测试或修改认证/代理/签名配置。`run_tests.py` 与 `post_verify.py --run` 会在执行前直接检查同一门禁，授权一次性消费。
- 凭据只由宿主环境变量注入（`auth.headersFromEnv` 只写 header→环境变量名），值不进入 `test-targets.json`、日志、`integration.json` 或报告。
- 测到一半全超时先跑 `<插件根目录>/hooks/check_service.py --feature "<特性名>"`；`hung` 时不要继续重试请求，直接处理服务。
- 长浏览器操作前后运行 `<插件根目录>/hooks/touch_services.py --feature "<特性名>"` 续命。
- 提前停止：`<插件根目录>/hooks/stop_services.py --feature "<特性名>" --name <name> --force`。**收工检查（`preflight_check.py --finish`）跑过之后才停** —— 收工检查要实时复核服务是否还活着，先停服务会被 Stop hook 反过来拦（实测拦了两次）；`--force` 是显式逃生门。Testcontainers 由测试进程自行回收。
- 临时改认证/签名/代理配置必须先获用户授权：用 `<插件根目录>/hooks/temporary_config.py apply --feature "<特性名>" --file <配置> --new-content-file <临时内容> --approved-by <真实用户> --reason <原因>` 登记（快照取**改动前的工作区文件**，备份放仓库外）；收尾用同脚本 `restore` 还原。**禁止 `git checkout HEAD -- <配置>`，也禁止把 HEAD 的哈希写成 `beforeSha256`** —— HEAD 里通常没有你未提交的白名单，覆盖后服务会一直 401。文件在临时改动之后又被改过时脚本拒绝覆盖，先合并再用 `--reconciled` 交回；凭据只走环境变量，不能把放宽留进交付。未获授权不得改配置或继续正式测试。

## 3. 定向执行与收集证据

```bash
python "<插件根目录>/hooks/run_tests.py" --feature "<特性名>" --budget 5400
python "<插件根目录>/hooks/run_tests.py" --feature "<特性名>" --only-failed
```

- **编译不在这一步做**（编译在测试准备节点已经做完，结论在 `review/evidence/compile.txt`）；
  只有需要临时补一次编译时才加 `--compile`。

- 命令默认取 `test-scope.json`；多条命令分别执行，**不写 `&&`、`;`、重定向等 shell 操作符**。
  宿主会直接拒掉复合语法（`Command forbidden: unsupported or dynamic shell syntax`），
  被拒后改成单命令形态重跑，不要重试原命令。完整规则见
  `<插件根目录>/skills/references/command-execution.md`。
- 同一构建系统串行，不同构建系统可并行；默认总预算 5400 秒，超预算未跑项写入 `skipped-tests.json`。
- 只收本次新生成的 JUnit 报告；旧报告不能凑数。退出码 0 但 `total=0` 是**未验证**，不是通过。
- 准备阶段静态识别 JUnit 4/5、provider、Surefire 与 Maven reactor 结构；JUnit 4 缺 Vintage 会被静默跳过。
- 失败先看完整日志，不无意义重跑；人工等待、造数、探索等耗时用 `<插件根目录>/hooks/record_step.py` 记录。

## 4. 版本回归测试（按 `test.runtime.ab` 选项）

`test.runtime.ab=enabled/required` 时做新旧版本差分验证；`ab=skipped` 时跳过本节，
仅保留 `abReason` 并写入 `skipped-tests.json`（不调用 `ab_compare.py`）。启用时先从
`impact-analysis.json` 和真实接口写 `review/ab-cases.json`，不猜接口；默认只放只读 GET，
动态字段用 `ignoreFields` 剔除。

**写方法（POST/PUT/PATCH/DELETE）必须显式声明身份**，两种都合法：

- `mutating:true` —— 已批准的写接口，版本回归测试会真的打出去；探针跳过它。
- `probe:true` + `readOnly:true` —— 显式声明为只读查询；版本回归测试会执行它做新旧对比，**它同时是早期探针的端点**。

很多后端的查询接口就是 POST（分页/条件查询）。这类接口标 `probe:true` + `readOnly:true`，
否则探针选不中端点 → `early-probe` 节点 failed → 单测与版本回归测试全被依赖关系连带 blocked。
两种都不写就是身份不明：版本回归测试跳过、探针也跳过（并把原因写进 `skippedCases`）。

使用 `run_test_pipeline.py` 且 `ab` 为 `enabled/required` 时，版本回归测试已作为同 DAG 依赖节点执行，
**不再重复调用**。回退流程（或同节点内单独重跑版本回归测试）才直接运行：

```bash
python "<插件根目录>/hooks/ab_compare.py" --feature "<特性名>"
```

脚本以 HEAD 建仓库外 worktree，默认并行起旧/新实例（`--serial-ab-start` 可回退），仍串行打同一批请求并清理。基线 cwd 必须映射 backend 在仓库内的相对子目录；写接口标 `mutating:true` 并在方案写明清理。结果看 `evidence/differential-test.json` 的 `diffs` 与 `timing.slower`，它不是压测结论。工作区有未提交的配置改动时脚本会提示并写 `uncommittedConfigNotInBaseline` —— 新旧两侧配置不同，先核对这里再怀疑代码。

**「0 差异」不等于「新旧一致」** —— 新旧两侧都返回**空业务数据**时（比如用例参数
用了页面默认条件、命不中数据），比较结果自然一致，但**空对空的一致性没有任何
验证价值**，那是**假绿**。插件会判这条用例「未完成」并写清原因，**收工检查还会再核一遍
并按错误级拦下**（只看 `outcome` 的话，警告拦不住收工）。
所以版本回归测试用例的参数要取**页面实测筛选项**（数据阶段查到的那组有数据的条件），
**不要用页面默认值**；跑完还要核对响应体里确实有真实业务内容。
**开跑前就会核一遍** —— 用例参数与数据阶段实测记录（`pageRequest` / `filterOptions` /
`frontendFilters`）对不上的，直接错误级拦下，不用等跑完判假绿。

上一轮版本回归测试崩溃留下的临时 worktree（未登记但非空）现在会被自动清理，
不必再手工 `git worktree prune` + `rm -rf`；不是插件落点的目录一律不动。

**版本回归测试跑完不要立刻停服务** —— 后面还有收工检查（它要实时复核服务是否还活着）。
正确顺序：`跑探针 → 跑测试/版本回归测试 → 刷新探针 → preflight_check --finish
（0 处要改）→ 刷新报告 → 最后才停服务`。

缺证据时，在 `skipped-tests.json` 的 `blockedClasses.abCompare` 写原因（`abCompare` 不是门禁必需类，写清 `reason` 就行，不必写 `blockedBy`）；无后端服务时在 `not-applicable.json` 声明。门禁类别（`compile` / `unitTest` / `runtimeCheck` 等）被整类挡下时，`blockedClasses` 里必须写可核对的 `blockedBy`（`env:<类型>:<资源名>` 或 `code:dependency-failed` / `code:budget-exceeded`）。详见 `<插件根目录>/skills/autodev/autodev-test-runtime/references/runtime.md`。

## 本技能不覆盖的事

不确定测试范围与测试方案、不编译构建、不起服务（服务由 `test.prepare` 节点起好并登记）、
不生成 E2E 用例/数据、不做浏览器端到端、不写接口与数据库断言、不做验收判定与总结，
也不在这一节点停服务。需要时交给对应节点技能（`test.prepare` / `test.e2e` / `test.review` / `dev.test`），或在总结中明确写「本轮未覆盖 + 原因」。

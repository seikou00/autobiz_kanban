# 准备、测试目标与范围

仅在 `test.prepare` 节点（`test_in_progress` → `test_prepare_done`）的范围级准备阶段阅读。

路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

## 一次探索准备

```bash
python "<插件根目录>/hooks/prepare_test.py" --feature "<特性名>" --stage scope \
    --backend "<后端绝对路径>" --frontend "<前端绝对路径>"
python "<插件根目录>/hooks/preflight_check.py" --feature "<特性名>" --stage scope
```

**上面三条是三条独立命令**：一条一条跑，不要用 `cd <插件目录> &&`、不要接管道、不要 `2>&1 | tail` ——
宿主会直接拒掉这种复合语法（`Command forbidden: unsupported or dynamic shell syntax`），
被拒后不要重试同一条，改成上面的单命令形态即可。完整规则见
`<插件根目录>/skills/references/command-execution.md`。

`--stage scope` 只做范围级准备：识别技术栈、启动候选、端口、context-path、测试范围、
影响页面、环境资源只读探测（`env-probe.json`）、测试方案、节点选择（`testNodes`）与原缺口；
**不生成** `browser-cases.json` / `browser-script-plan.json` / `browser-script-draft.spec.ts`
（它们由 `test.e2e` 节点入口的 `prepare_e2e.py` 或 `prepare_test.py --stage e2e` 生成）。
默认 `--stage all` 保持旧手动/总控流程的完整行为。**不编译、不测试、不起服务。**

| 产物 | 用途 |
|---|---|
| `review/test-targets.json` | 人工确认后的目标；探测值在 `detected` 段，不覆盖人工字段 |
| `review/test-scope.json` | 改动模块、对应测试、建议命令、`untested`、`commandGap`、`regressionHints`、`junitDiscovery`、`depth` 与 `testNodes` 盖章 |
| `review/impact-analysis.json` | 受影响接口、页面、路由、菜单/按钮候选、角色线索 |
| `review/test-plan.md` | 五块测试方案骨架（抬头含节点选择） |
| `review/evidence/env-probe.json` | 共享环境资源只读探测结果（由 `test.runtime` / `test.e2e` 读取） |
| `review/prepare-gaps.json` | 范围级缺口与用户可见输出判定（含 `test-nodes` 直接选节点缺口） |
| `review/browser-cases.json` / `browser-script-*` | **不在本节点生成**；由 `prepare_e2e.py`（`test.e2e` 节点入口）生成骨架与草稿 |

已有产物默认保留；重算用 `--refresh`。单独重算可运行：

```bash
python "<插件根目录>/hooks/test_scope.py" --feature "<特性名>"
python "<插件根目录>/hooks/impact_analysis.py" --feature "<特性名>"
python "<插件根目录>/hooks/test_plan.py" --feature "<特性名>"
```

整体替换已存在骨架用 `write_artifact.py`：

```bash
python "<插件根目录>/hooks/write_artifact.py" --feature "<特性名>" \
    --path review/browser-cases.json --from /tmp/cases.json
```

`--path` 相对 feature 目录；JSON 自动格式化为 2 空格缩进并保留中文。也支持 `--stdin` / `--text`。不要先删再写，以免丢掉自动生成内容。

### 缺口一次问完

脚本无法可靠得知：仓库路径、实际启动方式、完整访问地址、认证方式、分支/commit/环境名、需手工创建的资源、菜单路径、按钮和业务数据口径。按 `prepare-gaps.json` 一次确认，不重复问已答问题。

`test-nodes` 缺口直接列出 Test 节点（`nodes` 字段带节点说明，含可选的 `test.e2e` 与 `test.review`；`options` 是直接节点组合，
`description` 写明运行哪些节点；`customOption.schema` 是逐节点写法）。`options` 同时直接暴露节点内开关：
跳过版本回归测试（`skip-ab`）、加做变更行覆盖率（`extra-coverage`）、加做测试有效性抽查
（`extra-effectiveness`，自动要求 `test.runtime.ab=required`）。按共享
`ask-user-question.md` 直接问用户**要运行哪些 Test 节点**（不再问 light / standard / deep
档位），用户答完把 `testNodes` 写进 `review/test-context.json`，再重跑准备脚本。

没有对应测试文件的改动不生成全量命令。补测，或在 `test-plan.md` 与总结中明确「这部分没测到」。

## 用户上下文落盘

**用户的主 agent 会话内容，子代理看不到。** 用户在主 agent 里说的前后端地址、
token 获取方式、签名算法与密钥来源、启动方式、环境、数据库、造数要求，
必须在派发阶段子代理**之前**落成磁盘产物。

产物：`review/test-context.json`（feature 目录内，相对路径）：

```json
{
  "schemaVersion": 1,
  "recordedAt": "2026-12-08T19:40:00",
  "backend": {
    "baseUrl": "http://localhost:8080",
    "auth": {
      "type": "gateway-hmac",
      "howToGet": "测试账号由宿主登录，凭据仅从环境变量注入",
      "signature": {
        "algorithm": "SM3-HMAC",
        "keySource": "env:SIGNING_KEY",
        "timestamp": "header:timestamp",
        "nonce": "header:nonce"
      },
      "headersFromEnv": {"Authorization": "TEST_AUTH_TOKEN"}
    }
  },
  "frontend": {"baseUrl": "http://localhost:5173"},
  "notes": [
    "签名密钥在网关侧配置，前端只带 timestamp/nonce，服务端不校验请求体签名"
  ]
}
```

示例里**故意不写节点选择** —— 它是问出来的用户选择，不是模板默认值。
**上一轮文件里留下的旧选择不算本轮已选**：本轮用户没说就重新问，答完覆盖。
**不再选择 `light / standard / deep` 档位**：由用户直接决定运行哪些 Test 节点并写入
`testNodes`（`test.prepare` / `dev.test` 必需；`test.e2e` 与 `test.review` 可 enabled / skipped 并写原因；
`test.runtime` 运行定向测试，`options.test.runtime.ab` 可选 enabled / skipped / required；
`options.dev.test.extraEvidence` 可选额外硬证据；准备缺口的 `options` 已直接列出
「跳过版本回归测试 / 加做变更行覆盖率 / 加做测试有效性抽查」三项开关，用户可直接点选）。**用户没说时先按共享
`<插件根目录>/skills/references/ask-user-question.md` 问一次**（直接问要运行哪些节点，
见 `prepare-gaps.json` 的 `test-nodes` 缺口），再把答案写进 `review/test-context.json`。
旧 `depth` 字段仅保留用于历史数据兼容，不需要再写。

`prepare_test.py` 会把它盖章进 `test-scope.json`（`testNodes` 快照；旧代码读 `depth` 时自动兼容）；
之后 context 里的显式值优先于 scope 快照，scope 里 `source=default` 的盖章不算用户选择。
**第一次准备之后再改节点组合，要重跑 `prepare_test.py --stage scope` 重新盖章** ——
否则后面节点仍按旧选择跑。`prepare-gaps.json` 出现 `test-nodes` 缺口时，说明还没选：
把缺口回传主 agent 直接问用户，答完写盘再重跑准备（逐节点写法见缺口的 `customOption.schema`）。

写它用 `write_artifact.py`（可覆盖，JSON 自动格式化）：

```bash
python "<插件根目录>/hooks/write_artifact.py" --feature "<特性名>" \
    --path review/test-context.json --stdin
```

（Windows 上管道给原生程序可能带 BOM，脚本已处理。）

规则：

- **只写用户说过的**。没说的不写、不猜、不用 `detected` 值冒充用户确认。
- **补写 `depth` 时保留已有字段**：在现有 `test-context.json` 上补，不要把已经
  确认的前后端地址、认证口径一起覆盖掉。
- **不写密钥值、密码、token 明文** —— 只写获取方式与来源
  （算法、字段位置、环境变量名）。
- **结构化字段用 `backend` / `frontend` / `browser` 分段**，与
  `review/test-targets.json` 保持同一套口径（`auth.signature.algorithm` 等），
  便于人工核对。
- **`notes` 放口头补充** —— 例如「签名密钥在网关侧配置，服务端不校验请求体签名」
  这种没法塞进字段的解释。**签名口径以 `auth.signature` 为准**，
  `notes` 只作补充，两者不一致时按 `auth.signature`。
- 这个文件是**用户上下文的唯一载体**：所有阶段子代理都读它，
  派发提示词里给它的**绝对路径**。

### 与 test-targets.json 的分工

| | `review/test-context.json` | `review/test-targets.json` |
|---|---|---|
| 是什么 | 用户在主 agent 会话里给的上下文 | 脚本探测 + 人工确认后的**测试目标** |
| 谁写 | 主 agent，在派发阶段子代理前 | 准备阶段脚本 + 人工补齐 |
| 作用 | 让阶段子代理拿到用户口径 | 让脚本有机器可读的路径、命令、认证结构 |
| 关系 | 上下文的原始出处 | 目标的口径化结果 |

**`prepare_test.py` 会自动把上下文合并进 `test-targets.json`** —— 合并方向是
**上下文覆盖 targets**（上下文是用户的原话，targets 是口径化结果；用户后来改了
说法就按新的来）。合并只动上下文里确实给了值的字段，``detected`` 段（脚本探测的候选）
不受影响。

`auth.signature` 与 `auth.headersFromEnv` 是**按 key 合并**：上下文里的同名 key 覆盖，
targets 里手工加的其它条目（额外 header、白名单）保留 —— 重跑 prepare 不会再把它们
冲掉；要删某个键就在 `test-context.json` 里显式写同名键的新值。

所以**用户已经说过的信息不会再进缺口清单**：
`backend.auth` / `backend.auth.signature` / `backend.baseUrl` 这些都算已确认，
主 agent 不用再问一遍。控制台会打印「用户上下文已确认的口径（不要再问）」并逐条列出。

命令行显式给的 `--backend` / `--frontend` 路径**优先于**上下文里的路径。

## 宿主并行准备

`test.prepare` 使用 `agentMode: "multi"`。主 agent 在 `prepare_test.py --stage scope` 完成后，一轮内并行发起最多 3 个 `Explore` / 只读子任务。已有会话若显式固定了其他 agent 模式，需新建会话后才会应用该策略。

| 子任务 | 读取输入 | 返回内容 |
|---|---|---|
| 后端影响与回归范围 | `test-scope.json`、`impact-analysis.json`、后端 diff | 风险模块、回归理由、建议补测点 |
| 前端影响与用户可见输出线索 | PRD、`impact-analysis.json`、前端 diff | 页面/角色/被动波及页面、待 E2E 节点确认的验收分支线索（不生成用例定稿/脚本） |
| 环境资源与可复用数据 | `test-targets.json`、`env-probe.json`、`data-probe.json` | 阻塞项、可复用 marker、需确认项 |

硬约束：

- 只读，不重复执行 `prepare_test.py` 的静态扫描或资源探测。
- 不启动服务、不操作浏览器、不造数、不清理、不修改正式产物。
- 不索要或记录密码、token；认证信息只引用已有环境变量口径。
- 子任务结论必须由主 agent 核对路径、文件和事实后再采信。
- 任一子任务失败或宿主不支持子代理时，主 agent 串行完成剩余准备，不阻断流程。

主 agent 统一写入正式产物，并记录 `review/evidence/parallel-preparation.json`：

```json
{
  "schemaVersion": 1,
  "fallback": false,
  "tasks": [
    {
      "id": "backend-impact",
      "status": "completed",
      "durationSeconds": 0,
      "summary": "",
      "adopted": true,
      "reason": ""
    }
  ]
}
```

耗时应取宿主可确认的真实值；无法取得时省略或写 `null`，不得编造。

## 测试目标

只写确认过的字段：

```json
{
  "backend": {
    "path": "D:\\work\\backend",
    "launch": "java -jar target/app.jar",
    "baseUrl": "http://localhost:8080",
    "auth": {
      "enabled": true,
      "type": "jwt",
      "howToGet": "Factory 造用户后动态登录；不硬编码 token"
    }
  },
  "frontend": {
    "path": "D:\\work\\frontend",
    "launch": "npm run dev",
    "baseUrl": "http://localhost:5173"
  },
  "browser": {
    "enabled": true,
    "userVisibleOutput": true,
    "manualLogin": true,
    "note": "后端返回的话术会展示，必须浏览器验证"
  },
  "codeRef": {"branch": "feature/staff-export", "commit": "abc1234"},
  "envName": "测试环境 A",
  "buildCommands": ["mvn -q -DskipTests package"],
  "coverageCommands": []
}
```

- `launch`、JVM/程序参数、配置、前端代理和 `baseUrl` 必须指向同一端口与 context-path；确认后再起服务。
- 认证信息只写获取方式，不写密码/token。除 token 外，还要确认签名、timestamp/nonce、密钥来源和网关鉴权。
- `auth={}` 不算确认；明确无需认证才写 `"enabled": false`。签名配置只写算法、字段位置与来源，不写密钥值：

```json
{
  "enabled": true,
  "type": "gateway-hmac",
  "howToGet": "测试账号由宿主登录，凭据仅从环境变量注入",
  "signature": {
    "algorithm": "SM3-HMAC",
    "keySource": "env:SIGNING_KEY",
    "timestamp": "header:timestamp",
    "nonce": "header:nonce"
  },
  "headersFromEnv": {"Authorization": "TEST_AUTH_TOKEN"}
}
```

- `headersFromEnv` 的值是**环境变量名**，不是 token。proxy target 识别为候选时，用 `frontend.proxy={"confirmed":true,"target":"...","prefix":"/api"}` 记录用户确认结果。
- `userVisibleOutput` 位于 `browser` 段内。后端中文话术、提示语、错误信息、状态或返回字段展示到页面时，即使前端零改动也要端到端。
- 用户填了前端路径不等于本次要测前端；无前端变化且无可见输出时才删除无关 `frontend`，设 `browser.enabled=false`。
- 不提供的信息不猜；报告会如实写「未提供」。

### 顶层口径也能写在 `test-context.json`

`codeRef`（分支/commit）、`envName`（环境名）、`envResources`（环境资源清单）
**写进 `review/test-context.json` 也会被合并进 `test-targets.json`** ——
用户在对话里说过的东西，不该因为落错文件又被问一遍。

- `codeRef` / `envName`：上下文里的值覆盖 `test-targets.json` 的同名值；
  `codeRef` 是对象，按字段合并。
- `envResources`：**按资源名合并** —— 上下文里点名的资源覆盖同名条目，
  上下文没提的条目保留（用户手工加的资源不会被冲掉）。
- 合并方向仍是**上下文覆盖 targets**（上下文是用户的原话）。

### 被测项目不在本机时

`--backend` / `--frontend` 给的是**本机绝对路径**。填了但这台机器上没有这个目录时：

- 准备阶段会报一条**硬阻塞**（`backend.repoUnavailable` / `frontend.repoUnavailable`），
  `prepare_test.py` 的**退出码为 1**，控制台明写「被测项目不在本机」；
- 运行阶段**不会**去跑构建、起服务、跑单测、版本回归测试 —— 这些节点会如实记成
  **未执行**，豁免依据写 `code:repo-unavailable`（编排原因，不是代码缺口）；
- 端到端会记成 `blockedClasses.browserTest` 的「未执行」，不会截一堆空态截图当「跑过了」；
- 报告与收工门禁里看到的是「未执行：被测项目不在本机」，**不是**「通过」。

本插件**不内置远端执行通道**。要在别的机器上跑，只能：
① 把仓库放到本机该路径；② 由宿主或用户在有仓库的机器上执行，
再把结果（命令 + 退出码 + 产物）贴回来，由本轮按「外部执行结果」如实登记。

### `affectedPages` 的最小必填键

`review/impact-analysis.json` 的 `frontend.affectedPages[]` 每条**至少**要有：

| 键 | 说明 |
|---|---|
| `page` | 页面标识（校验器只认这个键名，`name` 不认） |
| `menu` | 菜单路径（校验器只认这个键名，`menuPath` 不认） |
| `route` | 路由（用于回放脚本定位） |
| `apis` | 该页命中的接口（用于接口级核对） |

`name` / `menuPath` 这类别名**不被校验器接受** —— 以前手写这两个键，
前置检查会报「没写 page / 没写 menu」，白绕两轮。

### 构建产物复用

需要避免服务启动再次编译时，为后端或前端显式配置：

```json
{
  "backend": {
    "path": "D:\\work\\backend",
    "build": "mvn -q -DskipTests package",
    "buildArtifacts": ["target/app.jar"],
    "launch": "mvn spring-boot:run",
    "launchFromArtifact": "java -jar {artifact}",
    "baseUrl": "http://localhost:8080"
  }
}
```

- `buildArtifacts` 必须是相对 `path` 的产物路径；越界路径直接拒绝。
- `launchFromArtifact` 支持 `{artifact}`、`{artifact0}`、`{artifact1}` 等占位符。
- `launch` 里写 `mvn spring-boot:run -Dspring-boot.run.fork=false` 也行（Windows classpath 超长时的常用解法，**仅 Spring Boot 2.x 有效**）；插件会自动把 `--set` 的覆盖改走 `spring-boot.run.arguments`（fork=false 下 `jvmArguments` 会被忽略）。`baseUrl` 的端口必须与实际监听端口一致 —— 服务起来后插件会把实际端口写进 `review/evidence/runtime-config.json`，不一致会被前置检查拦下。
- 统一编排按代码指纹、构建命令和产物配置生成缓存键；产物哈希一致才复用，源码变化自动失效。
- 元数据写 `review/evidence/build-artifacts.json`，缓存副本放 `review/evidence/build-cache/`。
- 版本回归测试当前版本与基线使用不同缓存键；基线 worktree 只恢复哈希校验通过的产物，`--skip-build` 仍不豁免产物检查。

### 产物名：脚本推的只是候选，起服务前要核对

插件从 pom 推启动候选时，**先摘掉 `<parent>` 块**再取本工程的
`artifactId`，再按 `finalName` → `artifactId-version` → `artifactId` 拼 jar 名。
以前直接取**第一个** `<artifactId>`，父 POM（`bee-starter-parent`）在前时
就推成了 `target/bee-starter-parent.jar`，而真实产物是
`target/focusone-0.0.1-SNAPSHOT.jar` —— 服务起不来就是这么来的。

**起服务前对一下 `target/` 里真实的 jar 名**，不一致时把
`backend.buildArtifacts` / `backend.launchFromArtifact` 写对，
后续 `run_test_pipeline.py` 与 `ab_compare.py` 才不会再撞同一堵墙。

### 工程把测试关掉时（pom 的 skipTests）

pom 里写死 `<skipTests>true</skipTests>`（或 `<maven.test.skip>`、
surefire 的 `<skip>`）时，任何 `mvn test` 都是「BUILD SUCCESS + 0 条用例」。

- 插件现在**不生成**这种必然 0 用例的命令，改在 `review/test-scope.json`
  的 `testsDisabled` 与 `commandGap` 里写明「工程把测试执行关掉了」；
- `skipTests` 是**只读属性**，命令行覆盖不了（`-DskipTests=false` 无效）；
  要跑就得先改 pom，或走工程自己的测试入口；
- **零条不算通过** —— 报告里这类会记成「未执行」，不是「跑过了」。

## 测试方案与范围

```markdown
# 本次测试方案

## 测什么
- 模块、对应测试文件、建议命令
- 无对应测试的改动：补测或明确未测

## 判定标准
- 每个目标端点 happy/error path、Schema、写接口落库对账
- 本次业务改动的具体通过标准

## 明确不测（及原因）
- 无

## 回归范围
- 公共代码影响哪些依赖模块，为什么扩大或不扩大

## 阻塞项
- 资源、权限、数据或服务问题；谁来解决
```

`test_scope.py` 是范围的唯一机器底稿。`regressionHints` 只是提示：util/entity/common/dto/config 等公共改动需确认依赖模块；叶子业务模块通常只跑本模块。不要把提示当自动结论。

## 测试底座依赖

需要搭三层共用底座（造数 / 打接口 / 查库对账）时，先按
`<插件根目录>/skills/autodev/autodev-test-prepare/references/setup.md` 装依赖、建目录骨架。
底座里的 `TestBase` 代码、`api()` / `jdbc()` 句柄与 `cleanDatabase()` 属于验证阶段，
见 `<插件根目录>/skills/autodev/autodev-test-verify/references/test-base.md`。

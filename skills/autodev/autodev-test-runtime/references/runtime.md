# 服务、定向测试、版本回归测试与预算

> 路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

仅在起服务、跑单测、排查服务/测试发现、执行版本回归测试或记录耗时时阅读。

## 服务托管

只用 `<插件根目录>/hooks/start_service.py` 起后端/前端。不要自己 `bash &`、`java -jar`、`npm run dev`，不要套 `while true` 保活，也不要用未登记的外部进程。

```bash
python "<插件根目录>/hooks/start_service.py" --feature "<特性名>" \
    --name backend --cwd "<后端绝对路径>" --wait-url "http://localhost:8080" \
    -- java -jar target/app.jar

python "<插件根目录>/hooks/start_service.py" --feature "<特性名>" \
    --name frontend --cwd "<前端绝对路径>" --wait-url "http://localhost:5173" \
    -- npm run dev
```

启动前脚本会探端口。端口已听但未登记时，先确认进程来源；自己的进程停掉后由脚本重起，外部服务不要假装插件能停。

### 前端代理与后端端口对齐

起服务前的前置检查会核对 `launch` / `baseUrl` / 前端 proxy target 的端口是否一致。**proxy 只跟「指向本后端」的 target 比**：target 的 host 必须与 `backend.baseUrl` 同一个服务（`localhost` 与 `127.0.0.1` 视为同一个），路径前缀必须与 `baseUrl` 的 context-path 同一条路由 —— 网关域名与别的应用（`/wmlogproxyui` 之类）的代理**不参与比对**，它们的端口不同是正常的。

判定依据逐条落在 `review/evidence/proxy-port-alignment.json` 的 `scannerFacts`（扫到的是什么、为什么算相关、为什么不算），评审可自己核对，不用信结论。

确实该排除的（真冲突但本轮不打算改），在 `review/test-targets.json` 顶层声明：

```json
{
  "proxyExclusions": [
    {"target": "http://127.0.0.1:9999", "port": 9999,
     "reason": "这条代理指向本地另一个服务，与本后端无关"}
  ]
}
```

**每条必须有 `reason`** —— 没写理由的排除不认，免得一句空理由把真冲突消掉。

临时覆盖用可重复的 `--set`：

```bash
python "<插件根目录>/hooks/start_service.py" --feature "<特性名>" \
    --name backend --cwd "<后端绝对路径>" --wait-url "http://localhost:18091" \
    --set server.port=18091 --set spring.profiles.active=dev \
    -- mvn spring-boot:run -pl ruoyi-admin
```

脚本按启动方式把 `--set` 翻译成应用可接收的参数/环境变量，并回显实际命令。标准 Spring Boot 的 `mvn spring-boot:run` 使用 `spring-boot.run.jvmArguments`，标准 Spring Boot 可执行 jar 使用位于 `-jar` 前的 JVM `-Dserver.port=...`。不要直接写 `mvn spring-boot:run -Dserver.port=...`：该 `-D` 可能只进 Maven，fork 出的 JVM 仍使用 yml 端口。`--wait-url` 必须与覆盖后的端口一致。

**命令里已经写了 `-Dspring-boot.run.fork=false` 时，翻译通道反过来**：fork=false 时应用跑在 Maven 自己的 JVM 里，Spring Boot 会打印 `Fork mode disabled, ignoring JVM argument(s)` —— `spring-boot.run.jvmArguments` **整段失效**（端口和 profile 一起丢，profile 丢了应用就改用默认 profile、连另一个库）。脚本因此改用 `spring-boot.run.arguments`（应用参数 `--k=v`），并把命令里原有的 `jvmArguments` 内容转成应用参数保住；转不了的纯 JVM 参数（如 `-Xmx512m`）会在回显里说明「已失效」。不要在 fork=false 的命令里写 `jvmArguments` 指望它生效。

仓库探索只把有证据的标准 Spring Boot 端口覆盖标为 `supported`；普通 `java -jar`、自定义 web server 和自定义容器没有证据时标为 `unknown`。此时若仍传 `--set server.port`，脚本在 spawn 前直接拒绝并给出默认端口、已确认的程序参数/环境变量或 `-p 宿主机端口:容器端口` 建议；不要仅凭 `--set` 推断端口或盲等 `--wait-url`。

### 服务起来后的运行时生效配置

后端服务 `ready` 后，插件把**它实际用的那份配置**落到 `review/evidence/runtime-config.json`：运行时激活的 profile、实际监听的端口、生效的数据源（host/port/database，不含明文口令）。

**后续步骤一律以它为准**：造数连哪个库、后续步骤打哪个端口，都读这份产物，不要按仓库里的 `application.yml` 猜 —— 激活的 profile 可能来自启动参数，配置也可能在配置中心。产物缺失时（服务没起或没落盘）才回退读仓库配置，并在提示里写明「未按运行时配置核对」。版本回归测试实例不落这份产物 ——版本回归测试本来就要起两个实例、两个端口。

### 启动结果

| 结果 | 含义 | 处理 |
|---|---|---|
| `ready` | 地址有 HTTP 应答，连续探活稳定 | 继续；404/401 也算服务已监听 |
| `unstable` | 端口在听，但请求超时/不应答 | 先重启或修外部依赖超时，不在半死服务上测 |
| `timeout` | 进程仍活，但 URL 不通 | CLI 返回非 0；保留进程与看门狗，不自动杀。核对端口、context-path、代理和 `baseUrl`，确认不需要后用 `stop_services.py --name <名称> --force` 停止 |
| `dead` | 进程自行退出 | 看 `review/logs/service-<name>.log` 与 `spawnNotes` |

脚本最多等 600 秒并持续输出等待状态；`timeout` 对外只有一个「未就绪」主结论，并回显强制停止命令。Windows 默认开可见日志窗口，失败时弹根因窗口，可用 `--no-popup`。服务日志与窗口内容都是 **UTF-8**（runner 解码后统一写）；读取端 UTF-8 优先、解不动按 GB18030。

测到一半大量超时：

```bash
python "<插件根目录>/hooks/check_service.py" --feature "<特性名>"
```

`alive` 可继续；`hung` 表示端口在听但线程池/请求链失去响应，不要继续堆请求，直接重启；`refused` 查进程与端口。日志不再增长、请求全超时但端口仍 LISTENING 是典型 `hung`。

### Windows error 206

`CreateProcess error=206` 是命令行/classpath 超长，不是数据库或代码配置问题。优先打包后 `java -jar`；需要时先 `mvn -q -DskipTests package`。

启动器按 `pom.xml` 识别 Spring Boot：2.x 可加 `-Dspring-boot.run.fork=false` 重试一次；3.x 已移除该属性，不重试，改用 `java -jar`。fork 判定只看 Maven 层 argv 的精确属性；`jvmArguments` 或 `arguments` 值里的同名字符串不算已设置。同一启动命令失败满 2 次后脚本会拒绝再起；只有换命令/覆盖参数等新信息才继续。

重试切到 fork=false 时，覆盖会同步改成 `spring-boot.run.arguments`（`jvmArguments` 在 fork=false 下失效），命令里原有的 `jvmArguments` 内容也一并转成应用参数保住。

### 临时配置与认证

不得永久关闭签名或认证。确需临时修改时先取得用户明确授权，然后用脚本登记 —— **不要手工 `edit` 后再 `git checkout HEAD -- <配置>`**：

```bash
python "<插件根目录>/hooks/temporary_config.py" apply --feature "<特性名>" \
    --file <配置> --new-content-file <临时内容文件> \
    --approved-by "<真实用户>" --reason "<原因>"
python "<插件根目录>/hooks/temporary_config.py" restore --feature "<特性名>"
```

- `apply` 的快照是**改动前的工作区文件**（`beforeSha256`），备份放仓库外；`beforeDiffersFromHead=true` 表示快照含 HEAD 没有的未提交改动（白名单之类），还原不会丢。
- 文件已经手工改过就先补登记：`--file <配置> --before-file <改动前备份>`；不允许拿 HEAD 版本或 HEAD 的哈希当「改动前」。
- `restore` 只在文件仍是改后的样子时写回快照，并记 `restoredSha256`；文件之后又被改过会拒绝覆盖（`user-modified-after-temporary-change`），先把用户改动与备份合并，再用 `--reconciled <配置>=<合并后文件>` 交回。
- 记录仍写 `review/temporary-config.json`（`authorized/approvedBy/approvedAt/reason/status/changes`）；`evidence_check.py` 会逐文件重算 SHA256，`active/restore_failed/哈希不一致/restoredSha256==afterSha256/越界路径` 都会硬拦。
- **禁止** `git checkout HEAD -- <配置>`：HEAD 里通常没有你未提交的白名单，覆盖后服务一直 401，而且从记录上看不出来。凭据只走环境变量，原文备份放仓库外，不记录密钥。

### 停止与续命

```bash
python "<插件根目录>/hooks/touch_services.py" --feature "<特性名>" --note "浏览器第 2 组用例"
python "<插件根目录>/hooks/stop_services.py" --feature "<特性名>" --name backend --force
```

- 测试未完成时跨轮保留服务；`test_done` 后应停止，Stop hook 也会按阶段处理。
- **收工检查（`preflight_check.py --finish`）跑过之后才停服务** —— 收工检查要实时
  复核服务是否还活着（早期探针门禁会发请求）；先停服务，收工检查必然失败，
  Stop hook 又反过来报「服务登记状态为 stopped，不是可用的 running」，被拦两次。
  插件已把这个顺序做成机器门禁：**收工检查没跑过（或还有错）时
  `stop_services.py` 不停服务**，`--force` 是显式逃生门。
  正确顺序：`跑探针 → 跑测试/版本回归测试 → 刷新探针 → preflight_check --finish
  （0 处要改）→ 刷新报告 → 最后才停服务`。
- 用户中途打断且测试未完成时保留，尤其手动登录期间不能停服务。
- 看门狗按闲置时间处理，默认 60 分钟；测试阶段有绝对上限 240 分钟兜底。可用 `--ttl-minutes` 调整。
- **排查超过 4 小时会掉服务**（实测踩过：查签名查了 4 小时，服务在**第 240 分钟**
  被看门狗按绝对上限回收，收工检查当场报「服务登记状态为 stopped」，
  而 `check_service.py` 又说「没有可查的服务」—— 白跑一轮）。
  两种办法二选一：
  1. **起服务时就把上限调大**：`start_service.py --hard-ttl-minutes 480`
     （`--ttl-minutes` 是闲置上限，同样可调）；
  2. **排查期间续命**：每隔一会儿跑一次 `touch_services.py`（见上面「停止与续命」）。
- **早期探针证据过期不再硬拦** —— 过期时插件会**自动重跑一次探针**；
  拿不到新的也只留一条提醒，不会把整轮卡死。所以排查完直接跑
  `preflight_check.py` 即可，**不必**为了「探针过期」把起服务→探针→检查整套重跑。
- 浏览器回放期间插件无法自动续命，长用例开始前和中途调用 `touch_services.py`。
- 同名服务仍存活时不重复起；`unhealthy` 表示进程仍在但服务不可用，查重、端口预检、续命、停止、清扫和看门狗都按活跃服务处理。
- `--name` / `--force` / `--reason` 显式停止失败返回非 0；不带走显式停止参数的自动 Stop 保持 best-effort。停止前确认登录态和测试进度。
- 辅助文件按轮次隔离。Testcontainers 容器由测试进程自行回收，不登记、不手工停。
- `review/SERVICE_LOG.md` 记录起停方式、状态、谁停的与日志位置；`processes.json` 是进程登记来源。

### 管道被打断后，服务还活着（下一轮会复用）

**管道被打断（Ctrl-C、对话被切走、宿主异常退出）不会自动停 `backend` / `frontend`** ——
`hooks/cleanup_test_pipeline.py` **只清版本回归测试实例与 worktree**（外加打印未清理的造数残留），
**不碰这两个服务**。它们只靠 **60 分钟闲置 TTL** 或 **Stop hook 的停服务**回收。

- **下一轮 pipeline 会复用这些还活着的服务** —— 同名服务仍存活时 `start_service.py`
  不重复起（见上面「启动结果」）。所以下一轮看到的端口是上一轮的进程：
  **端口通 ≠ 跑的是当前代码**（重新编译后的产物已经变了，但进程还是老的那份）。
  要跑新代码就显式停掉重起。
- **先看现状**：

  ```bash
  python "<插件根目录>/hooks/check_service.py" --feature "<特性名>"
  ```

  `alive` 可继续；`hung`（端口在听但请求全超时）直接重启，别在半死服务上测。

- **强制回收（恢复正常）**：

  ```bash
  python "<插件根目录>/hooks/stop_services.py" --feature "<特性名>" --force
  ```

  `--force` 是显式逃生门（绕过「收工检查没跑过就不停服务」那道顺序门禁）；
  停掉之后下一轮 pipeline 会重新起服务。停不干净就按 `--name` 指定单个服务再停一次。

- **不要手工 `taskkill`** —— 进程登记在 `review/processes.json`，
  手工杀会让登记状态与实际对不上，下一轮起服务可能被当成「同名服务还活着」而继续复用。

## 统一运行时编排

```bash
python "<插件根目录>/hooks/run_test_pipeline.py" --feature "<特性名>" \
    --compile --budget 5400 --segment-seconds 1800
```

- 读取 `test-targets.json` 与 `test-scope.json`，生成 `review/evidence/runtime-plan.json`；执行结果写 `runtime-result.json`，分段进度写 `runtime-state.json`，运行状态与中断清单位于 `runtime-run.json`。
- `--segment-seconds` 默认 1800 秒。退出码 `2` 表示暂停，使用同一命令加 `--resume` 继续；`0` 表示全部完成，`1` 表示失败。已完成节点、服务、构建产物和测试证据跨段复用。**不带 `--resume` 重跑会继承上一轮已耗的 `elapsedSeconds`**（`budgetInheritedSeconds` 留痕），只有显式 `--reset-budget` 才把预算清零。前置检查耗时同样计入 `elapsedSeconds`。
- 构建节点默认按构建系统分组并行；前后端服务在端口与配置无冲突时并行，服务资源容量默认为 2。
- 单测节点按**仓库**并行（后端 / 前端两个仓库时同时跑），**同一个仓库里的单测节点一律串行** —— 并发跑在同一个仓库里时，两边都会把对方刚写的 JUnit 报告认成自己的。`--serial-tests` 全部串行。每个节点写自己的证据文件 `unit-test-<节点>.json`，编排合并回收编器认的 `unit-test.json`。
- 后端 ready 后只发一条早期只读探针，再跑一次前置检查；正式测试仍由 `run_tests.py` 消费一次性授权，不重复消费。
- 版本回归测试默认与单测并行，但仅限全部只读用例且后端使用构建产物启动；否则自动回退到单测后。版本回归测试新旧实例默认并行启动，请求仍按旧→新串行发送。
- 默认超时：编译 1200 秒、服务 600 秒、普通测试单条 1800 秒、单测节点总预算 1800 秒、版本回归测试 900 秒、自动执行总预算 5400 秒。`--test-timeout` 与 `--test-budget` 分别控制单条与节点总预算；人工等待不计入自动预算，但必须单独记入耗时账本。`test-scope.json` 里给某条命令单独写的 `timeout` 优先于全局 1800 秒（没写才用全局值）。前置检查耗时计入自动预算；同一 feature 重跑继承已耗时（`--reset-budget` 清零）。
- 配置 `buildArtifacts` / `launchFromArtifact` 后，构建节点按代码指纹与产物哈希复用仓库级共享缓存；命中先恢复产物，服务使用产物启动，版本回归测试主/链接 worktree 共享同一仓库身份。`AUTOBIZ_BUILD_CACHE=local` 回退 feature 缓存，缓存故障按未命中处理。
- `--dry-run` 只生成计划；`--serial-services` 强制串行起服务；`--serial-compile` 关闭编译分组并行；`--no-ab-parallel` 关闭版本回归测试/单测并行；`--serial-ab-start` 关闭版本回归测试双实例并行；`--no-ab` 明确跳过版本回归测试。
- **节点选项**：`test.runtime.ab=skipped`（写在 `test-scope.json.testNodes.options.test.runtime`）时 pipeline 必须带 `--no-ab` 且不调用 `ab_compare.py`；`ab=required`（deep 预设 / `dev.test.extraEvidence` 联动）时版本回归测试不可跳过且必须产出 `differential-test.json`。
- 宿主前台执行无需修改；pipeline 自行分段，每段低于 20 分钟。收到退出码 `2` 后必须继续 `--resume`，不得提前结束 Skill、推进 `dev.test` 或并发跑回退流程。
- 重新进入阶段时先读 `runtime-run.json` / `runtime-state.json` / `runtime-result.json`：completed 且确属本轮则复用证据收口；paused 继续 `--resume`；interrupted 先跑 `cleanup_test_pipeline.py` 再重跑，避免重复测试。
- 浏览器 E2E 不在 DAG 内。编排结束后保留服务供 E2E 使用，**E2E 与收工检查都结束后**才停止服务。

统一编排不可用时，才使用下面的单步回退流程。

## 定向单测与证据收集

准备阶段静态检查测试 import、注解、`pom.xml` 依赖/插件与 reactor 结构，不提前编译。

- 扫描 `src/test` 下所有 Java 文件，不按 `*Test.java` 文件名筛选。
- 只核对目标模块 POM 与可解析的本地 parent；XML 注释不算依赖，其他模块的 Vintage 不能冒充目标模块。
- JUnit 4 必须有 Vintage 或对应 provider；只有 `junit:junit` 时可能显示 `Tests run: 0` 且 BUILD SUCCESS。现代 `maven-surefire-plugin` 与显式 Platform provider 都会识别；传递依赖无法确认时写 `unknown`，不能判可跑。
- JUnit 5 核对 Jupiter 与兼容 Surefire。
- 单模块在根目录跑 `mvn ... test`；reactor 用 `-pl <module> -am`；根目录无 `pom.xml` 时用 `-f <子目录>/pom.xml`。
- 新建 scope 与已有 scope 都会主动重算并写入 `junitDiscovery`；provider/发现缺口写入 `test-plan.md`，不能把 0 条当通过。

执行：

```bash
# 默认取 test-scope.json 的建议命令；需要时先编译
python "<插件根目录>/hooks/run_tests.py" --feature "<特性名>" --compile --budget 5400

# 自定义命令，可重复
python "<插件根目录>/hooks/run_tests.py" --feature "<特性名>" \
    --test-cmd "mvn -q -pl app -am test -Dtest=StaffTest"

# 只重跑上次失败/出错的测试类
python "<插件根目录>/hooks/run_tests.py" --feature "<特性名>" --only-failed
```

脚本把本次新 JUnit XML 合并为 `review/evidence/unit-test.junit.xml`，统计写入 `unit-test.json`，编译输出写入 `compile.txt`，完整日志写入 `review/logs/`。旧报告不凑数。

硬规则：

- 命令不经 shell，不写 `&&`、`;`、管道、重定向；串行任务写成多条 command。
- 同一构建系统串行，避免抢 `target/` / `~/.m2`；后端与前端可并行。
- 同类 Maven 命令会合并，避免 `-am` 重复编译公共依赖。
- 总预算默认 5400 秒，可在 scope 的单条命令上设 `timeout`；超预算项写入 `skipped-tests.json`。
- 退出码、失败、错误、跳过、总数必须一起看；`total=0` 按未验证。
- `-Dtest=` 支持 FQCN、简单类名、`Class#method` 与通配符；按命令目标模块对账，不能跨命令/模块借用报告。解析不可靠时不猜。
- 点名的测试选择没出现在本次对应模块报告中，写入 `unit-test.json` 的 `silentSkips` / `silentSkipNote`，并按静默跳过/未验证处理。
- 命令失败、超时、零报告、零用例或点名缺失都会让 `run_tests.py` 非 0；`evidence_check.py` 会点名，不能写「通过」。
- 失败先读完整日志。UTF-8 优先，解不了按 GB18030；不无意义重跑同一命令。

## 耗时账本

脚本自动记录起服务、编译、测试等。人工等待、登录、造数、探索、写用例需显式记录：

```bash
python "<插件根目录>/hooks/record_step.py" --feature "<特性名>" \
    --step "等用户登录" --phase wait --seconds 180 --detail "用户手动完成登录"

python "<插件根目录>/hooks/record_step.py" --feature "<特性名>" \
    --step "造数：员工基础数据" --phase data --start
# 工作
python "<插件根目录>/hooks/record_step.py" --feature "<特性名>" \
    --step "造数：员工基础数据" --phase data --end --status ok
```

配对键为「步骤名 + 阶段」，可同时记多段。`--phase` 可用 `wait/data/e2e/service/code` 或自由值。原始记录在 `timeline.json`，人读汇总在 `review/TIMELINE.md`。没打 start 就 end 会如实记未执行/0 秒，不编耗时。

## 版本回归测试

test 节点默认必须做。先根据 `impact-analysis.json` 和真实接口写 `review/ab-cases.json`：

```json
{
  "baseUrl": "http://localhost:18090",
  "cases": [{
    "name": "人员分页第 2 页",
    "method": "GET",
    "path": "/api/staff/page?pageNo=2&size=10",
    "headers": {},
    "body": null,
    "expectStatus": 200,
    "repeat": 3,
    "mutating": false,
    "ignoreFields": ["timestamp", "traceId", "requestId"]
  }]
}
```

```bash
python "<插件根目录>/hooks/ab_compare.py" --feature "<特性名>"
```

脚本拉取仓库外 `HEAD` worktree，起 `backend-ab-old` / `backend-ab-new`，先旧后新串行请求，原子写 `review/evidence/differential-test.json`。统一运行时编排已包含版本回归测试时不再重复调用；版本回归测试节点失败会阻塞后续收口。

起实例前会一次性检查：端口在 `1–65535`（Java 项目还必须在 `8080~8099`，见下）、新旧端口不同且 TCP 未占用，两端 cwd 存在且不同，当前工程与基线 worktree 的启动入口/产物存在，剩余预算足够，以及端口覆盖机制明确。同名活跃版本回归测试服务、端口占用、目录或产物冲突都会立即失败；不自动停外部服务，也不复用同名残留实例。

**Java / Spring Boot 的版本回归测试端口必须落在 `8080~8099`** —— 区间外的端口服务起不来：

- 不传 `--old-port` / `--new-port` 时，脚本**只在 `8080~8099` 内**分配两个空闲端口；
- 显式给了区间外的端口 → **直接失败**并提示改用区间内的端口（不会静默改写，也就不会「改了端口却没告诉你」）；
- 区间内没有空闲端口 → 失败并说明，不越界借用别的端口；
- Node / 其它启动方式不受这条约束，仍按系统端口分配。

- 清单缺失/为空直接失败，不猜接口、不起服务。只有健康检查/存活/就绪接口，或与影响分析中明确的非空受影响接口清单完全不相交时，在起服务和建 worktree 前短路，合并写 `review/evidence/skipped-tests.json` 的 `blockedClasses.abCompare` 原因。
- **一条用例不合规不再作废整份清单**：不合规的那条被跳过，原因写进 `differential-test.json` 的 `skippedCases`（`name` + `reason`），同文件里其它合法用例照跑。清单里一条都没剩才算失败。
- **写方法的两种合法声明**（同一份清单要同时喂给早期探针和版本回归测试，写法必须两边都认）：

  | 声明 | 含义 | 版本回归测试 | 早期探针 |
  |---|---|---|---|
  | `mutating:true` | 已批准的写接口 | 会真的打出去 | 跳过（写接口不做探针） |
  | `probe:true` + `readOnly:true` | 显式声明为只读查询 | 会执行并做新旧对比 | **可被选为探针端点** |
  | 都不写 | 身份不明 | 跳过 | 跳过 |

  很多后端的查询接口就是 POST（分页/条件查询）。这类接口要标 `probe:true` + `readOnly:true`，
  这样它既能被版本回归测试比对，也能当早期探针的端点 —— 只标 `mutating:true` 的话探针选不中端点，
  `early-probe` 节点会 failed，后续单测与版本回归测试全被依赖关系连带 blocked。
- Spring/Java 用 `server.port`；Node 默认用 `port`（环境变量 `PORT`），启动命令或脚本已引用 `SERVER_PORT` 时沿用该变量。自定义容器端口机制未知时直接失败，建议改用 `java -jar ... --server.port=<端口>`，不凭 `--set` 盲等 600 秒。
- 基线不含未提交改动：工作区里的配置文件（`application*.yml` / `*.properties` 等）改了没提交时，脚本会提示并写进 `differential-test.json` 的 `uncommittedConfigNotInBaseline` —— 新旧两侧配置不同，遇到 401 或数据差异先核对这里，别当代码问题；需要两侧都生效就先提交或用启动覆盖参数。`backend.path` 可能只是 reactor 子模块；旧实例 cwd 会映射到 worktree 内相同相对目录，`--command` 不改变 cwd。`java -jar` 的 jar 必须在各自 cwd 内真实存在；`--skip-build` 只表示不重新构建，不豁免产物检查。
- `services.start` 返回后，只要有活 PID 就立即登记本轮清理，不等 `ready`；`timeout`/`unhealthy` 实例也会收尾。finally 只停本轮登记的进程，并检查 `services.stop` 返回结果；停止异常或确认失败会把产物改为 `outcome=未完成` 且退出码非 0。worktree 仍会继续清理。
- `expectStatus` 会参与逐次状态校验。请求错误、任一侧零成功请求或状态不符都写 `incompleteCases` 并判 `outcome=未完成`、退出码非 0；正常业务差异可以是 `outcome=完成`、退出码 0。
- **「0 差异」可能是假绿** —— 新旧两侧的响应体**都没有业务数据**时
  （用例参数用了页面默认条件、命不中数据），两侧返回的都是空 VO，
  比较结果自然一致，但**空对空的一致性没有任何验证价值**。
  这种情况插件会写进 `incompleteCases` 并判 `outcome=未完成`，
  提示「换用能查到数据的查询条件（参数取自页面实测筛选项，不要用页面默认值）后重跑」。
  **版本回归测试用例的参数要取数据阶段查到的那组有数据的筛选条件。**
  确实没有业务数据的只读端点，可以在用例里写 `"allowEmptyResult": true` 显式豁免
  （**豁免要自己写，不默认给**）。
- **跑之前就核版本回归测试参数**（`preflight.check_ab_cases_against_probe`，开跑前与收工都查）：
  用例的 `path` 与数据阶段实测记录的 `pageRequest.path` 归一化后相等时，拿用例实际会打出去的
  参数（`body` 顶层字段 + `path` 查询串）去对两件事实：
  1. **取值对齐数据阶段** —— 参数是某数据项 `frontendFilters` 声明的筛选参数（且该数据项状态是
     「已造 / 已定位」）时，用例传的值必须是数据阶段验证过查得到数据的那个取值；
  2. **枚举合法性** —— 参数在页面有 `filterOptions`（可选值是封闭集合）时，用例传的值必须是
     选项之一。**只看有 `filterOptions` 的参数** —— 日期、自由文本这类没有选项集合的不判。
  两条都是**错误级**。路径配不上的用例（另一个接口）**不判**，宁可不拦也不误报；
  没有 `data-probe.json` 也没有事实可比，同样不判。
  这条用例就是要查另一组条件（边界 / 反例）时，写
  `"allowUnverifiedFilterValues": true` + `"allowUnverifiedFilterValuesReason"`
  （**原因必填**，只写 true 不写原因同样被拦）。
- **假绿在收工是硬拦** —— `ab_compare.py` 跑到空对空时退出码已经非 0，但那只拦住
  「当场」；`preflight_check.py --finish` 现在会**再核一遍**产物里每条 comparison 的
  `bothEmpty`：有 `bothEmpty=true` 且没写 `allowEmptyResult:true` → **错误级**，
  收工检查不通过（收工标记 `passed` 只看错误数，警告拦不住它）。
  也就是说：忽略 `ab_compare.py` 的非零退出码继续往下走，收工照样会被拦下。
- 上一轮版本回归测试崩溃留下的临时 worktree（git 登记已被 prune、目录还在的非空残留）
  **会被自动清理**，不必再手工 `git worktree prune` + `rm -rf`；
  不是插件落点（目录名不以 `.autobiz-ab-` 开头）或认不出是 worktree 的目录一律不动。
- 默认只放只读接口；不得自动发现或补写接口。共享 dev 库上的写接口必须已有明确批准用例并标 `mutating:true`，在方案写明影响与清理；脚本不代替授权。
- 时间戳、traceId 等易变字段用 `ignoreFields` 递归剔除。
- `diffs` 是有效的状态/body 业务差异，`timing.slower` 是相对耗时回退超阈值；不是压测或生产性能结论。

确实不能做时，在 `review/evidence/skipped-tests.json` 的 `blockedClasses.abCompare` 写真实原因（这一类不是门禁必需类，`reason` 必填、`blockedBy` 可省）；项目无后端服务时在 `not-applicable.json` 写 `{"classes":["abCompare"],"reason":"..."}`。门禁会校验阻塞真实性。

**「整类没跑」的写法只有一套**（插件按证据类别名认，拼错了自检会点名）：

| 场景 | 写在哪 | `blockedBy` 怎么写 |
|---|---|---|
| 环境资源没建好 | `blockedClasses.<门禁类别>` | `env:<类型>:<资源名>`（指回 `envResources`，门禁会去核对就绪状态） |
| 应用侧没有写入口 / 缺数据模板 | 同上 | `code:missing-writer` / `code:missing-data-template` |
| 依赖节点失败，本节点跟着没跑 | 同上 | `code:dependency-failed` |
| 超出本轮自动执行预算 | 同上 | `code:budget-exceeded` |
| 本轮没做版本回归测试 | `blockedClasses.abCompare` | 只写 `reason` |

门禁类别（`compile` / `unitTest` / `e2eTest` / `runtimeCheck` 等）**必须**带 `blockedBy` 或 `absentInRepo` —— 门禁要拿它核对，只写一句原因不算正当未执行。`abCompare` / `browserTest` 不在门禁必需类里，写清原因即可。

# autodev-test 历史问题根因修复说明

## 1. 背景与目标

2026-11-23 至 2026-11-25 的多轮 `dev.test` 执行记录表明，部分问题虽然已在技能文档或脚本中出现过，但没有形成强制门禁，导致同类问题反复发生：

- 服务端口、容器、进程回收和半死状态判断不可靠；
- 认证/验签 401 被反复试探，甚至绕过用户确认；
- JUnit4 被静默跳过、旧测试报告污染本轮证据；
- 数据阻塞、代码阻塞和环境阻塞混用；
- 浏览器脚本模式、断言强度、回放脚本身份和证据对账不严；
- 计时、临时配置恢复、JSON 写入和失败退出码存在 fail-open。

本次修复只针对 `autodev-test` 插件、`board_core/review`、测试和技能文档，不修改业务仓库、数据库结构或 CI。目标是将“文档要求”尽可能转化为“执行前拦截、执行后对账、失败非零、证据不可伪造”的代码防线。

## 2. 核心实现

### 2.1 服务启动与生命周期

涉及：

- `hooks/start_service.py`
- `hooks/check_service.py`
- `hooks/stop_services.py`
- `hooks/_service_watchdog.py`
- `board_core/review/services.py`
- `board_core/review/repoexplore.py`

实现内容：

1. **端口能力识别**
   - 标准 Spring Boot Maven/Jar 才标记为支持 `server.port` 覆盖。
   - 自定义 Java Web Server、普通 Jar、Docker/Podman 在机制未确认时标记为 `unknown`。
   - 未知机制仍传 `--set server.port` 时，在 spawn 前拒绝启动，避免等待数十分钟后才发现端口未生效。

2. **启动参数一致性**
   - `--set` 覆盖端口必须与 `--wait-url` 一致。
   - Windows error 206 的 `fork=false` 救场会同步保留端口覆盖，将应用参数写入 `spring-boot.run.arguments`，避免静默回到 YAML 端口。
   - fork 判定按 Maven 层 argv 精确匹配，不再把 `jvmArguments` 或程序参数中的同名字符串误认为 Maven 层开关。

3. **cwd 与异常**
   - 显式 `--cwd` 必须是已存在目录，不存在时立即失败，不再继承宿主当前目录。
   - `start_service.py`、`check_service.py`、`preflight_check.py` 的未预期异常均返回非零。

4. **进程回收**
   - 保留 Windows Job 外 WMI 创建、独立控制台和看门狗机制。
   - `timeout` 仍保留进程现场，不自动杀，但返回非零并给出明确停止命令。
   - `unhealthy`、`stop-failed` 都支持再次停止和状态自愈。
   - 240 分钟 hard TTL 改为按 `startedAt` 计算真实存活时间，持续 touch 不能绕过绝对上限。

### 2.2 早期业务探针与 401 授权

涉及：

- `board_core/review/probe.py`
- `hooks/post_verify.py`
- `hooks/run_tests.py`
- `hooks/preflight_check.py`
- `board_core/review/envprobe.py`

实现内容：

1. 服务 ready 后、正式测试前执行一条同源业务探针：
   - GET/HEAD；
   - 或显式 `probe:true` + `readOnly:true` 的 POST 查询。
2. 默认不执行写接口、`mutating:true` 用例、负向鉴权用例或跨源请求。
3. 请求体只记录 SHA256 和字节数，不保存原文；凭据头只能使用 `${ENV}` 引用。
4. 拒绝 `X-HTTP-Method-Override` 等方法覆盖头，防止只读 POST 被框架转成写请求。
5. 执行前实时复核服务 PID、HTTP 健康和探针新鲜度；同一服务探针最长复用 5 分钟。
6. 401 分类为签名错误、普通未授权等阻塞；403/404/5xx/超时分别归类。
7. 非本次改动或归因不明的 401 输出 `requiresUserFeedback=true`，未获用户授权不得继续正式测试。
8. `run_tests.py` 与 `post_verify.py --run` 直接调用同一门禁，不依赖调用者自觉先跑 preflight。
9. 用户授权绑定探针 nonce、`checkedAt`、服务 PID/`startedAt` 和阻塞内容，由执行入口一次性消费；新探针或服务重启后旧授权失效。

### 2.3 数据、阻塞与测试证据

涉及：

- `hooks/prepare_test.py`
- `hooks/run_tests.py`
- `board_core/review/testscope.py`
- `board_core/review/testexec.py`
- `board_core/review/gate.py`
- `board_core/review/evcheck.py`
- `board_core/review/evidence.py`

实现内容：

1. **JUnit**
   - 扫描 `src/test` 下全部 Java 文件，不只依赖文件名。
   - 解析目标模块、本地 parent、依赖和插件，忽略注释。
   - 识别 JUnit4/JUnit5/mixed、Vintage、现代 Surefire 和 Platform provider。
   - 传递依赖无法静态确认时保持 `unknown`，要求 dependency tree 证据。
   - 支持 FQCN、简单类名、方法选择器、通配符和参数化方法。
   - Maven 合并命令保留原始“模块→选择器”映射，避免其他模块报告冒充。
   - 嵌套 reactor 递归解析；无法确定边界时不猜。
   - 点名缺失、零报告、零用例、超时、失败和静默跳过统一返回非零。
   - 非 JUnit 命令未配置报告时标记“计数不可核对”，不再误判为“零用例”。

2. **数据前提**
   - 全部浏览器用例显式 `dataIndependent:true` 且写了 `dataNote` 时，不再强制 `test-data.json`。
   - 混入依赖数据用例后恢复完整数据校验。
   - `data-probe.json` 的 query、rows、tried、blockedBy 严格校验。

3. **阻塞引用**
   - `blockedBy` 每个元素都必须是合法字符串引用，不能用一项合法引用掩盖其他非法项。
   - 支持 `code:missing-writer`、`code:missing-data-template`。
   - `absentInRepo` 路径必须在仓库内、必须不存在且必须有 reason；不能用单个不存在路径豁免仍存在测试的整类证据。

4. **旧证据隔离**
   - 仓库中的旧 Surefire/JUnit 不再作为本轮单测证据。
   - 约定目录 XML 必须存在有效本轮 `unit-test.json`，否则标记 stale。
   - `outcome=incomplete`、`silentSkips`、失败计数等会参与证据有效性判断。
   - 验收事实复用同一本轮证据门禁，旧 XML 不再单独进入验收关联。

### 2.4 影响分析与页面角色

涉及：

- `board_core/review/impact.py`
- `board_core/review/uservisible.py`
- `board_core/review/preflight.py`

实现内容：

1. 后端用户可见输出识别结果不再只是 gaps：
   - 识别到话术/文案等用户可见输出后，必须启用浏览器并显式确认 `browser.userVisibleOutput=true`。
2. service→controller 反查与直接 API 结果合并去重，混合改动不再只保留直接接口。
3. 动态/非法 proxy target 生成 blocking gap；preflight 不确认实际 target 就报错。
4. `launch`、`baseUrl`、proxy target 的显式端口或 HTTP/HTTPS 默认端口不一致时直接 ERROR。
5. `affectedPages` 存在 `roleHints` 时必须填写 `displayRole` 和角色确认；`source=auto` 不能作为最终执行依据。

### 2.5 浏览器脚本与回放证据

涉及：

- `hooks/save_browser_script.py`
- `hooks/finalize_browser_evidence.py`
- `board_core/review/browserplan.py`
- `board_core/review/preflight.py`

实现内容：

1. `browser-mode.json` 必须有 `mode/recordingTools/probe/probeResult`。
2. 有回放工具却走逐步模式时，`fallbackType` 只能是：
   - `script-retry-exhausted`
   - `index-corrupt`
   - `library-full`
3. 脚本模式产生执行产物后，必须同时有权威 spec 和有效注册记录；旧式最小 metadata 不再放行。
4. save 阶段增强静态检查：
   - 超时数字下划线、表达式、变量、跨行和 0 都不能绕过限制；
   - 长睡眠、更多无界循环形态；
   - 合成 `dispatchEvent('click')`；
   - 无有效 name 的按钮定位；
   - 弱业务断言。
5. 同内容注册幂等、历史清理、索引失败回滚、用户脚本保护继续保留。
6. finalize 对空 cases、非对象 payload、非法 cases 结构直接非零，不重算、不注入、不改证据。
7. 回放后校验“计划用例 ↔ 当前脚本 ↔ 执行结果”三方名称和 hash；缺、多、重复、旧脚本均拒绝。

### 2.6 验收标准与真实断言

涉及：

- `hooks/prepare_test.py`
- `board_core/review/browserplan.py`
- `board_core/review/preflight.py`
- `board_core/review/acceptance.py`
- `board_core/review/evcheck.py`

实现内容：

1. 有 PRD 验收标准时，浏览器用例按每条标准独立派生。
2. 每条用例必须且只能关联一条验收标准，禁止合并不同分支。
3. 用例总数超过 10 条直接 ERROR，需拆轮执行。
4. 验收用例必须写 `assertion`；“区域渲染/页面可打开/元素存在/可见”等弱断言被拒绝。
5. 只有全部关联候选通过，机器判定才为“通过”；一个通过不能掩盖失败、跳过或无法判定。
6. 人工 `delivery.json` 覆盖也不能把没有全部通过证据的条目写成“通过”。

### 2.7 JSON、计时、临时配置与加密

涉及：

- `hooks/write_artifact.py`
- `hooks/record_step.py`
- `board_core/review/timeline.py`
- `board_core/review/config_guard.py`
- `board_core/review/beecrypt.py`
- `board_core/review/scan.py`

实现内容：

1. JSON 写入前严格解析，拒绝空内容、裸换行、`NaN/Infinity`；非法时不覆盖旧文件。
2. 路径校验使用 `realpath + normcase + commonpath`，防止兄弟前缀和符号链接越界。
3. 证据读取区分 `missing/empty/invalid/ok`，自检 ERROR 和内部异常返回非零。
4. 多计时器按“步骤名+阶段”保存，读取和删除使用文件锁；timeline 追加也使用文件锁，避免并发丢记录。
5. 临时配置必须记录用户授权、`beforeSha256` 和 changes；收口状态必须为 `restored`，逐文件重算哈希，未还原或越界路径硬拦。
6. SM4 增加国密标准向量 import 自校验和加解密往返测试。
7. Git 改动判断比较工作区、index、HEAD 三方 blob，避免 CRLF/stat 缓存误报，同时不漏掉已暂存改动。

## 3. 新增或收紧的数据契约

### 3.1 早期探针

`review/ab-cases.json` 中可显式标记只读 POST：

```json
{
  "name": "客群查询",
  "method": "POST",
  "path": "/focusone/org_business/detail-query-group",
  "probe": true,
  "readOnly": true,
  "body": {"orgId": "755550"},
  "expectStatus": 200
}
```

经前端 proxy 验证时，可在 `test-targets.json` 的 backend 段增加：

```json
{
  "baseUrl": "http://127.0.0.1:8080/focusone",
  "probeBaseUrl": "http://127.0.0.1:8000/focusone"
}
```

### 3.2 浏览器模式

```json
{
  "mode": "stepwise",
  "recordingTools": true,
  "probe": "调用 inAppBrowser_list_recordings",
  "probeResult": "返回空列表",
  "fallbackType": "script-retry-exhausted",
  "fallbackReason": "脚本修复一次并重跑一次仍失败"
}
```

### 3.3 临时配置

```json
{
  "authorized": true,
  "approvedBy": "真实用户",
  "approvedAt": "2026-11-26T10:00:00",
  "reason": "本地验证签名白名单",
  "status": "restored",
  "changes": [
    {
      "file": "src/main/resources/application.yml",
      "beforeSha256": "64位sha256"
    }
  ]
}
```

原文备份放在仓库外，不记录密钥。

## 4. 使用方式

服务启动后先执行单条业务探针，再进入单测、版本回归测试或浏览器执行：

```bash
python "${pluginPath}/hooks/post_verify.py" --feature "${feature}" --http-only
python "${pluginPath}/hooks/preflight_check.py" --feature "${feature}"
python "${pluginPath}/hooks/run_tests.py" --feature "${feature}" --compile --budget 5400
```

收口：

```bash
python "${pluginPath}/hooks/finalize_browser_evidence.py" --feature "${feature}"
python "${pluginPath}/hooks/evidence_check.py" --feature "${feature}"
python "${pluginPath}/hooks/preflight_check.py" --feature "${feature}" --finish
```

## 5. 验证结果

- 新增和扩展的负向回归覆盖端口冲突、401 授权、方法覆盖头、JUnit 静默跳过、旧 XML、dataIndependent、blockedBy、角色确认、弱断言、非法回退、空证据、计时并发、临时配置恢复和 SM4。
- 最终全量：`1486` 项，`1479` 项通过。
- 剩余 `7` 项失败均在未修改的 HEAD 副本中复现，属于既有基线：
  - 报告隐藏文案 3 项；
  - 服务 popup mock 与稳定探活契约 2 项；
  - testexec 并行/预算旧用例 2 项。
- `git diff --check` 通过。

## 6. 不在本次修复范围内的边界

1. 真实 focusone、ClickHouse、前端 proxy 和宿主浏览器尚未重新端到端实跑。
2. 数仓缺数、Distributed 表分片路由、业务代码 `@Qualifier` 和动态统计日期属于业务代码或真实环境问题；插件只能探测、阻塞和如实记录，不能伪造数据。
3. 宿主未提供内置浏览器、Playwright 下载受限时只能记环境限制。
4. 人工绕过插件直接执行 `mvn`、`npm`、`bash &` 时，插件无法强制拦截；必须通过技能规定的入口执行。

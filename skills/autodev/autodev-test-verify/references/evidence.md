# 可信验证、验收、自检与交回

> 路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

仅在测试执行后、逐条验收判定、收工自检、刷新报告或写 `dev.test` 总结时阅读。

## 早期同源只读业务探针

后端服务 `ready` 后、正式测试前执行一次：

```bash
python "<插件根目录>/hooks/post_verify.py" --feature "<特性名>" --http-only
python "<插件根目录>/hooks/preflight_check.py" --feature "<特性名>"
```

- 只发一条同源 GET/HEAD，或显式 `probe:true` + `readOnly:true` 的 POST 查询；端点优先取 `review/ab-cases.json`，其次取既有 `integration.json` 或影响分析里的明确只读接口。没有明确端点就写缺口，不猜接口。
- `mutating:true`、未显式标记的 POST、其他写方法、查询串、可疑写路径或跨源地址一律跳过；不自动重试，不跟随重定向。POST 请求体只记录 SHA256/字节数，不保存原文；凭据头只能用 `${ENV}` 引用。
- **`review/ab-cases.json` 与版本回归测试共用一份清单**：查询接口是 POST 时，在版本回归测试用例里标 `probe:true` + `readOnly:true`，
  探针就能选中它（版本回归测试也认这个声明，会执行它做新旧对比）；标 `mutating:true` 的写接口探针会跳过。
  两种都不标 → 探针选不中 → `early-probe` failed → 后续单测与版本回归测试全被连带 blocked。
  所以清单里**至少要留一条能被探针选中的端点**（GET/HEAD，或显式只读 POST）。
- 结果复用 `review/evidence/integration.json`：`outcome=pass/fail/blocked/incomplete`，并记 `classification`、`blockedBy`、`affectedCases`、`impactScope`、`blockedCount`。
- **401 分三类，不许混判**（三类要改的东西完全不同）：
  - **令牌过期** → `env:auth:token-expired`（请求里的 JWT `exp` 已过，或响应体是
    `login_info` / 登录态失效 / `token expired`）。**要重新登录/刷新令牌**，
    不要改签名算法、不要改前后端密钥；
  - **签名校验失败** → `env:auth:signature`（响应体是 signature/签名不匹配）。
    要核对签名算法、参与签名的字段与密钥来源；
  - **认不出来** → `env:auth:unauthorized`。**如实写「未授权 + 真实响应体」，不许猜**
    —— 把过期混判成签名错误，会把一条错的结论写进交付报告。
- **HTTP 200 但业务数据为空** → `classification=empty-result`，
  按「**查询条件命不中**」处理（业务成功、结果为空），**不是认证问题**，
  **也不是「业务验证通过」**。要拿响应体核对、去数据库确认那组条件是否存在。
  判定顺序固定：**HTTP 状态码 → 业务数据是否为空 → 最后才怀疑认证**。
- **探针空结果 ↔ 数据阶段「验证过有数据」矛盾 → 错误级** ——
  数据阶段已经把「这组条件查得到数据」记进 `review/test-data.json` 的
  `frontendFilters`（状态为 `已造` / `已定位`），而探针这条请求用的**正是那组参数**
  却返回空 → 两个产物**不可能同时为真**。插件会把它升级成错误级并点名数据 id：
  **先查清再继续** —— 是数据阶段的 `filterQuery` / `filterRows` 记错了，
  还是探针这条链路查的库或口径与页面不同。
  参数本身对不上、路径配不上、没有事实可比时**只给警告**（那是「参数该改」，
  由开跑前的版本回归测试参数核验拦）。
- 403/404/5xx/超时分别使用 `env:auth:forbidden`、`env:route:not-found`、`env:server:5xx`、`env:network:timeout`。
- 401 无论是否疑似本次改动都先阻塞。归因不明时 `requiresUserFeedback=true`，`userFeedback` 必须含接口、状态、脱敏错误、影响范围、阻塞数和明确动作；未获用户授权不得继续正式测试、逐条重试或改认证/代理/签名配置。
- 用户明确授权继续后，才把 `probe-authorization.json` 写入 `review/evidence/`：`authorized:true`、真实 `approvedBy`、`approvedAt`、`reason`，以及 `integration.json` 的 `probeId/probeNonce/checkedAt/service/interface/blockedBy`。插件不会自动创建；`approvedBy=agent/plugin` 或字段不匹配一律无效。授权只允许继续，关联用例仍保持“无法判定”；改配置仍需单独授权。授权绑定本轮探针与服务进程，`run_tests.py` / `post_verify.py --run` 在真正执行前一次性消费；新探针或服务重启后旧授权失效。
- 凭据只用 `auth.headersFromEnv` 引用宿主环境变量；响应体、请求头与凭据值不写入日志/产物，错误文本必须脱敏。
- 临时配置必须先获用户授权，用 `<插件根目录>/hooks/temporary_config.py apply` 登记（快照 = 改动前的工作区文件，备份在仓库外，记 `beforeSha256/afterSha256`），收尾用同脚本 `restore` 还原并记 `restoredSha256`；**禁止 `git checkout HEAD -- <配置>`**，还原基准不是 HEAD —— 否则工作区里未提交的白名单会被一起覆盖。文件在临时改动之后又被改过时脚本拒绝覆盖，先合并再用 `--reconciled` 交回；不能把放宽留进交付。

## 新鲜验证

`test_done` 前必须运行：

```bash
python "<插件根目录>/hooks/post_verify.py" --feature "<特性名>" --stage test
```

按需显式开启：

```bash
# 按仓库入口自动跑编译/测试；覆盖率命令读 coverageCommands
python "<插件根目录>/hooks/post_verify.py" --feature "<特性名>" --stage test --run

# backend.baseUrl 同源 GET 冒烟，采集轻量 p50/p95 基线
python "<插件根目录>/hooks/post_verify.py" --feature "<特性名>" --stage test --http --repeat 3

# 运行本机已有的 npm/pip/cargo audit 与 gitleaks
python "<插件根目录>/hooks/post_verify.py" --feature "<特性名>" --stage test --security
```

`--http` 不是压测；`--security` 缺工具时写未执行，不能据此声称无漏洞。不要默认偷偷加 `--run`。

主要产物：

| 产物 | 含义 |
|---|---|
| `quality-floor.json` | 是否为了变绿删除测试/断言、加抑制、空实现或降阈值 |
| `verification.json` | 命令、日志、退出码与当前工作区指纹是否一致 |
| `changed-line-coverage.json` | 有覆盖率报告时计算变更行覆盖 |
| `traceability-candidates.json` | 需求→代码候选，不等于人工确认 |
| `boundary-test-plan.json` | 边界/幂等建议，不等于已执行 |
| `copy-files.json` | 复制候选，需人工确认 |
| `release-record.json` | 本地版本/tag/commit；CI/冻结状态未知就写 unknown |
| `observability-check.json` | 关联 ID、超时等静态检查，不是生产健康证明 |
| `next-actions.json` | 含版本回归测试差异与性能回退的结构化后续动作 |

代码在测试后又改过，`verification.json` 会变为 `incomplete`。重跑受影响验证并刷新报告，旧证据不能继续代表当前代码。

## 高风险测试有效性抽查

鉴权、金额、状态迁移、并发、事务、边界等改动，至少选一条关键行为：

1. 临时反转条件、去掉校验或改错副作用；
2. 跑对应测试，确认因预期原因 RED；
3. 恢复业务代码；
4. 重跑同一测试，确认 GREEN、退出码 0；
5. 写 `review/evidence/test-effectiveness.json`。

```json
{
  "required": true,
  "outcome": "pass",
  "cases": [{
    "name": "越权请求被拒",
    "file": "src/AuthService.java",
    "mutation": "临时去掉角色校验",
    "testCommand": "mvn -q -pl app -am -Dtest=AuthServiceTest test",
    "redObserved": true,
    "restored": true,
    "greenObserved": true,
    "greenExitCode": 0,
    "evidence": "review/logs/effectiveness-red.log、review/logs/effectiveness-green.log"
  }]
}
```

插件不会自动改业务代码做变异。没有高风险改动写 `required:false`，不要凑数。

## 条件性运行时检查

涉及前端、用户可见输出、鉴权/输入、外部调用或关键服务时，写 `review/evidence/runtime-check.json`：

```json
{
  "required": true,
  "outcome": "pass",
  "checks": [
    {"kind": "console", "status": "pass", "detail": "0 error / 0 warning"},
    {"kind": "network", "status": "pass", "detail": "关键请求状态码与字段正确"},
    {"kind": "a11y", "status": "not_applicable", "reason": "本次无可访问性影响"},
    {"kind": "security", "status": "pass", "detail": "越权与非法输入通过"}
  ]
}
```

`kind` 可为 `console/network/a11y/security/observability/performance`；`status` 只用 `pass/fail/not_applicable`。失败写真实差异，不适用写原因。

## 未执行用例

`review/evidence/skipped-tests.json` 逐条记录未跑项，整类受阻放 `blockedClasses`：

```json
{
  "cases": [{
    "name": "StaffExportApiTest#export",
    "reason": "t_staff_export 表未建",
    "blockedBy": ["env:ddl:t_staff_export 表"]
  }],
  "blockedClasses": {
    "unitTest": {
      "reason": "t_staff_export 表未建",
      "blockedBy": ["env:ddl:t_staff_export 表"]
    },
    "abCompare": {
      "reason": "当前环境无可用后端服务"
    }
  }
}
```

- `cases` 是**逐条**：写清用例名 + 为什么没跑。`blockedBy` 可省（写了就逐项核对）。
- `blockedClasses` 的键是**证据类别名**：`compile` / `unitTest` / `e2eTest` /
  `runtimeCheck` / `abCompare` 等（写法只有这一套，别自造）。
- **门禁类别**（`compile` / `unitTest` / `e2eTest` / `runtimeCheck` 这类）
  **必须**写 `blockedBy` 或 `absentInRepo` —— 门禁要拿它核对，不能只写一句原因。
  `abCompare` / `browserTest` 不是门禁必需类，写清 `reason` 就行。
- `env:<type>:<name>` 必须指回真实 `envResources` 且资源确实未就绪。
- 代码缺口只用 `code:missing-writer` / `code:missing-data-template`，不得伪装成环境资源。
- **编排原因**（本轮自动执行没跑成）用 `code:dependency-failed`（依赖节点失败）
  或 `code:budget-exceeded`（超出本轮预算）—— 这两个是新增的引用类型，
  别自己编名字（写了不认识的引用，自检会报错）。
- 超预算未跑命令也逐条写「未执行 + 原因：超出本轮预算」。
- 没有未执行项也要明确「无」，不要留空。
- 不适用可在 `not-applicable.json` 用 `{"classes":["unitTest"],"reason":"本项目没有测试基座"}` 声明；不要编证据。

## 逐条验收判定

先取机器事实底稿：

```bash
python "<插件根目录>/hooks/acceptance_facts.py" --feature "<特性名>"
```

它从 PRD 抽验收标准，按显式关联找用例与结果：全过=通过，有失败=未通过，无关联=无证据。只读，不代替人写结论。

写 `review/evidence/acceptance.json`：

```json
[
  {"id":"FR1-1","status":"通过","evidence":"unit-test.junit.xml · test_FR1_1_paging_ok","input":"pageNo=2&pageSize=10","expected":"返回第 2 页 10 条","actual":"返回第 2 页 10 条"},
  {"id":"FR1-3","status":"未通过","evidence":"unit-test.junit.xml · test_FR1_3_authz","reason":"越权请求返回 200 而不是 403"}
]
```

- 每条 PRD 验收标准都要有记录。
- `status` 只用 `通过 / 未通过 / 待人工确认`。
- `evidence` 必须真实存在；`input/expected/actual` 填了才进入报告 2.2。
- 显式关联只有两条路：浏览器用例的 `criteria`，或测试名/类名包含 `FR1-1` / `FR1_1`。不做关键词模糊匹配。
- 写通过但没有通过用例时会被降级为待人工确认；要么补证据，要么按事实改结论。

### 接口 / E2E 类的数据处理记录（报告 2.2 的三格）

**2.2「数据处理逻辑验证」逐条要「输入 → 预期 → 实际」** —— 这三格有两个来源，
**人工写的优先**：

1. `review/evidence/acceptance.json` 里对应条目的 `input` / `expected` / `actual`；
2. `review/evidence/e2e-data.json` —— **接口 / E2E 用例的入参、断言与实测结果**。

`e2e-data.json` 的形状：

```json
{
  "cases": [
    {"name": "E2E-01 人员分页查询",
     "criteria": ["FR1-1"],
     "input": "POST /system/person/list {\"pageNo\":2,\"pageSize\":10}",
     "expected": "HTTP 200，返回第 2 页 10 条",
     "actual": "HTTP 200，返回 10 条，total=23",
     "source": "E2E_REPORT.md · E2E-01"}
  ]
}
```

- `criteria` 写**验收标准编号**（显式关联，不做关键词模糊匹配）；一条用例关联多条标准时，
  同一份三格对每条都适用。
- 别名也认：`request` → `input`、`expect` → `expected`、`result` → `actual`。
- **接口 / E2E 类必填，UI 类不强制** —— 判据是这条验收标准**关联到的用例来源**
  （关联到 `e2e-results.json` 的用例 = 接口 / E2E 类；只关联浏览器用例 = UI 类）。
  UI 类的「输入 / 预期 / 实际」已经在浏览器用例清单与截图核对里，不重复要求。
- **接口 / E2E 类缺三格会被自检拦下**（错误级，收工前必须补齐）；
  `e2e-data.json` 里条目缺 `criteria` 或缺格只**点名**不拦。

需求到代码映射写 `review/evidence/traceability.json`：

```json
[{"requirement":"FR1-1","code":"src/main/java/com/demo/PersonController.java:42","evidence":"unit-test.junit.xml · test_FR1_1_paging_ok","note":""}]
```

`code` 必须实际存在；不存在会被剔除并点名。映射与改动清单用于自动识别未被需求覆盖的改动文件。

## 证据自检

```bash
python "<插件根目录>/hooks/evidence_check.py" --feature "<特性名>"
```

结果落 `review/selfcheck.json`。脚本只报事实，不修证据。检查范围包括：

- 测试目标、影响分析、用例清单、数据清单与数据探查；
- 浏览器模式探测、合法回退、脚本/注册产物、清单与结果对账；
- 截图文件、`page`、三档状态、计数与 `manualSteps`；
- 未执行原因、`blockedBy` 与资源真实性；
- 编译/单测/E2E/验收证据完整性，`total=0` 与超预算漏记；
- 验收覆盖、追溯路径、质量底线、工作区新鲜度；
- 高风险 RED/GREEN、运行时检查、扩展分析候选边界；
- 总结数字与收编产物是否一致。

先自检再刷新报告。前置项在 Stop 可硬拦；同一会话连续拦两次后可能放行，但缺口仍留在报告中。正确做法是补证据或如实写未执行，不是改口径掩盖。

## 完成与刷新报告

```bash
python "<插件根目录>/hooks/update_checkpoint.py" --feature "<特性名>" --checkpoint test_done
```

返回值可能带 `reviewRequired` 与下一步命令（通常 `<插件根目录>/hooks/refresh_report.py --feature "<特性名>"`）。**按返回值执行，生成最终版报告**，不要停在中间版。收工总结门禁由 `<插件根目录>/hooks/require_summary.py` 校验；被拦后按缺口改写，不伪造证据。

## dev.test 总结

按 `<插件根目录>/skills/SUMMARY-CONTRACT.md` 写五块，不把 `dev.delivery` 抄进来：

| 小节 | 内容 |
|---|---|
| `## 测了什么` | 模块、测试类、实际执行范围；依据 `test-scope.json` |
| `## 结果` | 单测通过/失败/跳过；浏览器通过/未通过/无法判定的真实数字 |
| `## 没测到什么` | `untested`、未执行/无法判定用例及逐条原因 |
| `## 环境与前置` | 分支/commit、环境名、资源就绪、人工步骤 |
| `## 结论` | 本轮能否收，剩余阻塞由谁处理 |

硬要求：

- 数字与 JUnit、browser 等证据一致；`0 失败 + 0 用例` 是未验证。
- 无法判定单列，不算通过也不算失败；未执行一条都不能省。
- 写明用户手动登录等人工步骤；脚本模式写明「浏览器脚本回放」及脚本留档。
- 阻塞项同时进入收尾总结的「待用户确认 / 下一步」，写清谁建资源、下一步做什么。
- 测试后代码有变化时，重验证、重自检、再刷新报告与总结。
- **免责性结论必须附一条可复现观测**（HTTP 状态码 / 命令退出码 / `review/evidence/...`
  产物路径）—— 证据要写观测，不是推导出的机制。口径见 `SUMMARY-CONTRACT.md`
  的「免责性结论必须附一条可复现观测」。

## 产物之间对不上时（矛盾事实）

**同一接口在两份产物里对不上 → 插件会点名**（收工检查，默认提醒级）：

| 两份产物 | 读什么 |
|---|---|
| `review/evidence/integration.json`（早期探针） | `cases[].path` / `status` / `businessState.hasData` |
| `review/evidence/differential-test.json`（版本回归测试） | `comparisons[].path` / `oldStatus` / `newStatus` / `oldBusinessState.hasData` / `newBusinessState.hasData` |

状态码或「有没有业务数据」不一致就是**两个观测不可能同时为真** ——
上一轮「直连拿到 200、页面报 401」正是这一类，却没人交叉验证，
于是在错误前提上继续深挖技术细节。

**矛盾事实优先于看起来自洽的解释**：先查清是不同轮次跑的、还是其中一处错了，
**别在错误前提上继续往下推**。两边确实是同一轮、同一条件时，
把真实状态如实写进总结，不要让报告里的两个数字打架。

# 声明式数据执行

> 路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

仅在需要引擎执行 SQL（MySQL 协议族 / ClickHouse）或 HTTP 造数时阅读。入口为 `<插件根目录>/hooks/test_data.py`；业务数据仍只用「已定位 / 已造 / 缺写入口 / 缺口径模板 / 不可造 / 环境无数据」六态，run 与清理状态单独记录。

## 调用顺序与批准边界

```bash
python "<插件根目录>/hooks/test_data.py" --feature "<特性名>" --project-dir "<项目绝对路径>" plan
python "<插件根目录>/hooks/test_data.py" --feature "<特性名>" --project-dir "<项目绝对路径>" status

# 以下两条必须由用户在终端 TTY 执行；agent 不得调用 approve 或代填批准文件
python "<插件根目录>/hooks/test_data.py" --feature "<特性名>" --project-dir "<项目绝对路径>" approve \
    --plan-id "<planId>" --operation seed --approved-by "<用户标识>" --reason "<批准原因>"
python "<插件根目录>/hooks/test_data.py" --feature "<特性名>" --project-dir "<项目绝对路径>" run \
    --plan-id "<planId>" --approval-id "<seed approvalId>"

# 成功、失败或 unknown 均可查看；unknown 只用 verify 只读恢复
python "<插件根目录>/hooks/test_data.py" --feature "<特性名>" --project-dir "<项目绝对路径>" status
python "<插件根目录>/hooks/test_data.py" --feature "<特性名>" --project-dir "<项目绝对路径>" verify --run-id "<runId>"

# 清理是另一轮批准，必须绑定原 run
python "<插件根目录>/hooks/test_data.py" --feature "<特性名>" --project-dir "<项目绝对路径>" approve \
    --plan-id "<planId>" --operation cleanup --run-id "<runId>" \
    --approved-by "<用户标识>" --reason "<清理原因>"
python "<插件根目录>/hooks/test_data.py" --feature "<特性名>" --project-dir "<项目绝对路径>" cleanup \
    --run-id "<runId>" --approval-id "<cleanup approvalId>"
python "<插件根目录>/hooks/test_data.py" --feature "<特性名>" --project-dir "<项目绝对路径>" status
```

- `plan` 离线校验并生成本地计划，不连接数据源；`run` / `cleanup` 才写外部。`verify` 只读核验外部，`status` 只读本地证据。
- **用户回执 ≠ 执行成功** —— 用户说「批准了 / 跑完了 / 造好了」只是**回执**，
  不是**执行证据**。批准是否被消费、写入是否真的发生、结果是否核验通过，
  一律以 `status`（必要时加 `verify`）读回的 `status` 为准。
  回执与 `status` 不一致时**以 `status` 为准**，并把不一致写进证据。
  典型踩坑：用户回了「已批准」，但 `approve` 从未在 TTY 里执行 ——
  批准文件不存在，`run` 直接失败；这时不是「造数没成功」，
  而是「**根本没执行**」，两者的收口方式完全不同。
- seed 与 cleanup 分别批准、分别一次性消费。重新 `plan` 会使未消费批准失效；过期、已消费或与计划/run 不匹配的批准均不能用。
- `approve` 要求用户终端 TTY，并输入 `APPROVE <planHash 前 12 位>` 确认。agent 只展示命令与计划摘要，不执行批准。
- 每项 `maxAttempts` 最多 2；引擎当前不自动重试写入。写意图已落盘但结果不确定时，不得再次 `run` 造数。

## 临时查数 / 造数脚本放哪（统一落点）

**一律放 `<特性目录>/review/script/`** —— 即
`…/.autobizdevops/features/<特性名>/review/script/`。
**不要落进代码仓库**（后端项目目录、git 仓库根）。

**为什么是硬要求** —— 插件用「工作区文件内容」算代码指纹：**git 跟踪的文件 +
未跟踪的新文件**都算进去。临时脚本落在仓库里 → 指纹变了 → 已经生成的
`review/evidence/verification.json` 被判「验证之后代码又变了」
（`VERIFIED_DIGEST_STALE`），证据被降级成 `incomplete`，逼你**重跑验证**；
重跑期间又写新脚本 → 变成无限循环。放在 `review/script/` 里就不在仓库里，
指纹不变，证据不会平白作废。

落盘用插件脚本（目录会自动建）：

```bash
python "<插件根目录>/hooks/write_artifact.py" --feature "<特性名>" \
    --path review/script/seed_probe.py --from /tmp/seed_probe.py
```

- `--path` 相对 feature 目录；`--from` 给文件，`--text` / `--stdin` 给内容。
- 脚本里**不许出现明文密码**：口令写 `BEE_ENC_COMMON_…` 密文或环境变量引用
  （见 [造数：marker 纪律、密文与数仓纪律](data-factories.md)）。
- 脚本是本轮过程的一部分，可以留在 `review/script/` 里当留档；
  **但它不是产品代码，不要提交进仓库**。

## 造数前先看前端有哪些筛选项

**不许随便造数** —— 前端列表页常有「状态 = A / 部门 = 10 / 日期区间」这类筛选项，
造出来的数据不命中这些条件，页面上就是空的：浏览器端到端只能拍到空列表，
读者以为功能坏了，其实只是数据没造对。

**顺序是硬的**：**先登录打开页面 → 记下页面真实发的那次请求与看得见的选项 →
分析后端代码 → 再造数**。不按这个顺序，造出来的值很可能页面根本不用。

所以每个数据项都要写清「这个页面要命中哪些筛选项」：

| 字段 | 位置 | 规则 |
|---|---|---|
| `frontendPage` | `test-data.json` 的数据项 | 这条数据要出现在哪个页面（前端路由） |
| `frontendFilters` | `test-data.json` 的数据项 | `[{"field": "status", "param": "status", "value": "01", "label": "在职", "pageStep": "状态=在职"}]`；`op` 默认 `eq`，可写 `eq` / `in` / `between` |
| `frontendFilterNote` | `test-data.json` 的数据项 | 这个页面确实没有筛选条件时的说明（与 `frontendFilters` 二选一） |
| `filterQuery` | `evidence/data-probe.json` 的记录 | **带筛选条件**的只读查询语句 |
| `filterRows` | `evidence/data-probe.json` 的记录 | 上面这条查询命中的行数（必须 > 0） |
| `pageRequest` | `evidence/data-probe.json` 的记录 | 页面实际发出的请求（`method` / `path` / `params`） |
| `filterOptions` | `evidence/data-probe.json` 的记录 | 登录人看得见的选项：`参数名 → [{value,label}]` |
| `appliedFilter` | `evidence/data-probe.json` 的记录 | **后端实际下发的过滤口径**：快照日期 / 机构范围 / 统计口径枚举（如 `dw_snsh_dt=2026-12-01, org_level=2, prop_type=monthDay`） |

`frontendFilters` 每一项的字段各管一段，别混（**三层命名空间**）：

| 字段 | 哪一层 | 是什么 | 对账规则 |
|---|---|---|---|
| `field` | 库层 | **后端列名** | 必须是写入的那一列；写不进去 plan 阶段报错 |
| `value` | 库层 | **库里存的值**（枚举码） | 必须出现在带筛选条件的 `filterQuery` 里 —— 那条查询根本没带这个条件就说明不了「页面上筛得到」 |
| `param` | 页面请求层 | **前端请求参数名** | 必须出现在 `pageRequest.params` 里 —— 否则页面上没有这个筛选项 |
| `pageValue` | 页面请求层（可选） | **页面实际提交的枚举码** | 必须出现在该参数实测取值里 —— 否则造的值页面筛不出来；页面提交的值与库里存的不同时写这里 |
| `label` | 页面显示层 | **页面显示的中文** | 必须与 `filterOptions` 里该值的标签一致 |
| `pageStep` | 页面显示层 | **页面上怎么点这个筛选项**（如「分行=深圳罗湖支行」） | 必须写 —— 阶段之间只靠磁盘产物传递，下一阶段拿不到「该点哪几个下拉框」就会用**页面默认条件**去查（默认条件往往命不中数据，页面全是「暂无数据」），然后被误判成接口或签名问题 |

**库里存的值与页面上的值本来就不相等** —— 库里存中文枚举、页面传英文枚举码是常态。
核对页面取值时：声明了 `pageValue` 就以它为准；没声明时 `value` 或 `label`
任一命中实测取值即算对（页面确实有直接把中文当参数值传的写法）。

**`pageStep` 缺失是错误级，不是警告** —— 前置检查（开跑前与收工都查）会直接拦下：
上一轮整轮最大的失误就出在这里（数据阶段查到了有数据的条件，浏览器阶段用页面默认值
查不到，于是被误判成「接口 401 / 前后端签名不一致」，错误结论一路写进交付报告）。
页面上确实点不到这组条件时，在数据项里写 `pageStepsNotApplicable: true` +
`pageStepsNotApplicableReason`（**原因必填**，只写 true 不写原因同样被拦）。

**引用这份数据的用例，操作里必须体现这些筛选项** —— 用例 `actions` 里要出现
`frontendFilters[].pageStep` 对应的 `value` 或 `label`（如「指标类型=客群 → 点查询」），
否则同样错误级拦下。这条用例确实不用这组筛选项时，在用例里写
`dataFiltersNotUsed: true` + `dataFiltersNotUsedReason`（**原因必填**）。

- **枚举码与中文要分开写** —— 库里存 `01`、页面上显示「在职」，
  按中文造数页面永远筛不出来；`value` 写 `01`、`label` 写「在职」。
  页面实际提交的是枚举码（与库里不同的那个）时，把它写进 `pageValue`。
- **字段名用页面请求参数对应的后端字段**（前端筛选项 → 请求参数 → 数据列），别自己另起名字。
- 声明了 `frontendFilters` 却在写入的行里找不到该字段，或取值不一致 →
  **引擎在 `plan` 阶段直接报错**，不会带着错口径的数据往下跑。
- `params` 里没有这个参数 → **plan 阶段报错**：页面上没有这个筛选项。
- `filterRows` 是 0 → 前置检查拦下：这条数据在页面上筛不出来，等于没造。
- 页面上的筛选项是**区间**（如近 7 天）时，写 `{"field": "created_at", "op": "between", "value": ["2026-11-01", "2026-11-30"]}`，
  造的数据的取值要落在区间里。

## 写「环境无数据」之前，先把**实际过滤口径**写下来

**接口 200 + `success=true` 但列表为空，有两种完全不同的原因**：

| 原因 | 含义 | 处置 |
|---|---|---|
| **口径没命中** | 用的日期/机构范围/口径枚举查不到那批数据 | 换个口径再查 —— **不是**「环境无数据」 |
| **表里确实没数据** | 口径对了，确实没有 | 才能记「环境无数据」 |

**分不清这两件事，结论就不可复核** —— 上一轮就是这么把「口径不命中」
写成了「环境无数据」，浏览器阶段拿到空列表，又被误判成接口问题。

所以：凡是要记「环境无数据 / 不可造 / 缺写入口 / 缺口径模板」，
**`evidence/data-probe.json` 的那条记录里必须写清后端实际下发的口径**：

- 字段 `appliedFilter`：`dw_snsh_dt=2026-12-01, org_level=2, prop_type=monthDay` 这种
  **具体条件**（快照日期 / 机构范围 / 口径枚举）；
- 或者把条件直接写进 `query` 文本（形如
  `where dw_snsh_dt='2026-12-01' and org_level='2'`）。

**两者都没有 → 前置检查点名提醒**（提醒级，不直接拦）：

> 「这条记录了『环境无数据』，但没写实际下发的过滤口径 ——
> 分不清『口径没命中』与『表里确实没数据』。」

另外要跟 `tried` 一起写：写入口、权限、口径模板**三类都排查过**才算排查完
（`tried` 写在 `review/test-data.json` 或 `review/evidence/data-probe.json`
任一处都认，但**只写在 `test-data.json` 里常被漏检**）。

## 造数的库必须与页面查的库一致

**「造 A 查 B」会造出完全不可用的截图** —— 数据写进去了、引擎 verify 也过了，
可页面查的是 B 库，页面必然是空的。

插件在 `plan` 阶段读**服务运行时真正生效的数据源**，与 `dataSources`
逐项比对主机/端口/库名：**对不上直接报错**，并把两边地址都列出来。
判不出来（配置不在仓库里、用变量取不到值）只提示不拦。

**基准是运行时产物** `review/evidence/runtime-config.json`（服务起好后插件落的，
含运行时 profile、实际端口、生效数据源）—— 后端实际连的就是它；
产物没有才回退读后端仓库配置。

所以 `dataSources` 的 `host` / `port` / `database` 写**后端实际连的那一份**。

**插件读得到哪些配置**（读不到就只提示不拦）：

| 配置 | 认不认 | 说明 |
|---|---|---|
| `application.yml` / `.yaml` / `.properties` | 认 | 基础配置 |
| `application-{激活profile}.*` | 认 | **数据源常写在这里**；profile 覆盖基础配置 |
| `bootstrap.yml` | 认 | Spring Cloud 的引导配置 |
| 没激活的 profile 里的库 | **不认** | 应用根本没连它，认了会把「造 A 查 B」放过去 |
| 动态多数据源（`dynamic.datasource.master.url`） | 认 | 每个数据源都比对 |
| 非 `jdbc:` 写法（如 `mysql://host/db`） | 不认 | 认不出来就只提示，不猜 |
| `${VAR}` 取不到值的 | 不认 | 判不了就只提示 |

**ClickHouse 的 8123 与 9000 算同一个库** —— 后端走 HTTP 口、造数走原生协议，
是同一台服务器的两个口，不算「连错库」。

## 输入与证据

在 `review/test-targets.json` 增加 `dataSources`；在 `review/test-data.json` 的数据项增加 `execution`，顶层增加 `executionBudget`。`execution` 只接受以下字段：
| 字段 | 规则 |
|---|---|
| `schemaVersion` / `managedBy` | 固定 `1` / `engine` |
| `target` | 引用 `dataSources[].id` |
| `marker` | `column` + `prefix`；引擎生成 `AUTODEV-<feature>-<id>-<prefix>-<nonce>` |
| `uniqueKey` | SQL 目标必填，列名数组且包含 marker 列 |
| `locate` | 先查；`minCount` 默认 1 |
| `write` | 未命中后写入 |
| `verify` | 写后核验；`expectCount` 默认 `maxRows` |
| `cleanup` | 精确清理 |
| `limits` | `maxRows`、`maxAttempts`（1–2）、`timeoutSeconds`（≤300） |

`executionBudget` 支持 `maxItems`、`maxTotalRows`、`totalSeconds`，默认分别为 10、100、300。SQL 目标的 `maxRows` 必须等于 insert 行数；HTTP 每项只允许 1 个资源。

执行证据落在 `review/evidence/data-plan.json`、`data-approval.json`、`data-execution.json` 与 `data-runs/<runId>.json`。引擎只把 `verified` / `located` / `cleaned` 回写为业务六态中的 `已造` / `已定位`；前置检查对 `managedBy=engine` 项强制核验当前计划对应的执行证据，旧手工数据项不要求引擎产物。

## SQL 封闭操作（MySQL 协议族 / ClickHouse）

`dataSources[].kind` 取三种值：

| kind | 含义 | 执行方式 |
|---|---|---|
| `mysql` | **MySQL 协议族** —— MySQL / TDSQL / MariaDB 等协议与语法兼容的库 | 项目依赖中的 JDBC 驱动 |
| `clickhouse` | ClickHouse | 项目依赖中的 JDBC 驱动 |
| `http` | 目标 HTTP 服务（见下节） | 内置 HTTP 请求 |

- 不查找或调用 `mysql`、`clickhouse-client` 等命令行客户端。`dataSource.projectDir` 指向被测项目，驱动版本和传递依赖取自该项目的 Maven/Gradle 运行时依赖；`jdbcUrl` 可选，省略时由方言生成地址。
- 机器没有 `java` 或 `javac` 时，数据库造数项直接标记为 `skipped`（不写入、不算残留）；HTTP 造数不受影响。Java 存在但驱动解析、连接或 SQL 执行失败仍算错误。
- 密码、用户名、JDBC 地址中的 `BEE_ENC_COMMON_...` 会在连接前自动解密，不必手工处理；空值或错误密文会在执行前报错。
- `kind: "mysql"` 指**协议族**，不是「只能用 MySQL」——TDSQL 这类库走同一条 JDBC 路径。
- `dialect` 可省略（按 `kind` 推导：`mysql` → mysql 方言，`clickhouse` → clickhouse 方言）。**显式写错直接报错**——不猜，猜错会把 SQL 打到错的库上。
- 旧配置中的 `clientPath` 会被忽略，不再检查或执行该文件。

### 操作名

- 通用 SQL 操作名：`sql.insert`、`sql.select`、`sql.delete` —— 对任意 SQL 方言目标都能用，**新配置优先用这三个**。
- 旧的 `mysql.insert` / `mysql.select` / `mysql.delete` 是**兼容别名**，与上面三个一一等价，既有 `test-data.json` 不用改。

### 各方言的差异

| 方面 | MySQL 协议族 | ClickHouse |
|---|---|---|
| 字符串值编码 | `CONVERT(0x.. USING utf8mb4)` 十六进制字面量 | 反斜杠转义的单引号字面量（`\'`、`\\`、`\n` …），**没有** `CONVERT(0x..)` |
| 字符串等值比较 | `BINARY col = BINARY val`（按字节，区分大小写） | `col = val`（ClickHouse 的 String 比较本就按字节，无 `BINARY` 语义） |
| select 输出 | `SELECT JSON_OBJECT(...)`，按 JSON 行解析 | 普通列投影 `SELECT col AS alias, ...`，客户端按 TabSeparated 输出，逐行按 tab 分列解析（`NULL` 记为 None） |
| insert | `INSERT INTO t (c1,c2) VALUES (...),(...)` | 同左 |
| delete | `DELETE FROM t WHERE ...` + `SELECT ROW_COUNT()` 取影响行数 | 轻量删除 `DELETE FROM t WHERE ...`；**没有 `ROW_COUNT()`**，影响行数 = 删除前 count − 删除后 count |
| 聚合 | 只允许 `COUNT` / `MIN` / `MAX` | 同左 |

- 表名与列名必须是标识符，表还必须在 `allowTables` 中。
- insert 只接受结构化 `columns` + `values`，每行值数量必须一致，且列中必须包含 marker 列。
- select 支持 `columns`、`aggregates`、`where`、`limit`、`assertions`；聚合只允许 `COUNT/MIN/MAX`，别名用 `as`。
- where 只接受 `{"eq": 标量}` 或 `{"eq":{"ref":"marker"}}`；delete 的 where 必须非空且只能含 marker 列，verify 必须只按 marker 列查询。
- 禁 DDL、UPDATE、UPSERT、任意 SQL、范围条件与 SQL 片段。`uniqueKey` 是校验字段，不会建索引或唯一约束。
- 密码、地址和用户名可以写密文或 env/BEE 引用，`BEE_ENC_COMMON_...` 在连接前自动解密；解密值只进 Java 执行器的标准输入，不进命令行或产物。

### MySQL 协议族示例

以下两份 JSON 可分别保存为 `review/test-targets.json` 与 `review/test-data.json`。marker 查询与清理条件使用 `{"eq":{"ref":"marker"}}`，执行时由引擎替换为本轮唯一值。

`review/test-targets.json`：

```json
{
  "dataSources": [
    {
      "id": "hr",
      "kind": "mysql",
      "envName": "test",
      "host": "db.example",
      "port": 3306,
      "user": "autodev",
      "database": "hr",
      "passwordRef": {"env": "AUTODEV_MYSQL_PWD"},
      "allowTables": ["staff"],
      "connectTimeoutSeconds": 10
    }
  ]
}
```

`review/test-data.json`：

```json
{
  "executionBudget": {"maxItems": 1, "maxTotalRows": 10, "totalSeconds": 60},
  "data": [
    {
      "id": "D1",
      "name": "一条在职员工",
      "how": "先按 marker 查询，未命中则插入并核验",
      "source": "hr",
      "status": "",
      "reason": "",
      "frontendPage": "/staff/list",
      "frontendFilters": [
        {"field": "dept_id", "param": "deptId", "value": 10, "label": "研发部"},
        {"field": "status", "param": "status", "value": "A", "label": "在职"}
      ],
      "execution": {
        "schemaVersion": 1,
        "managedBy": "engine",
        "target": "hr",
        "marker": {"column": "run_no", "prefix": "F1"},
        "uniqueKey": ["run_no"],
        "locate": {
          "kind": "sql.select",
          "table": "staff",
          "columns": ["id", "run_no"],
          "where": {"run_no": {"eq": {"ref": "marker"}}},
          "minCount": 1
        },
        "write": {
          "kind": "sql.insert",
          "table": "staff",
          "columns": ["run_no", "name", "dept_id", "status"],
          "values": [[{"ref": "marker"}, "AUTODEV 员工", 10, "A"]]
        },
        "verify": {
          "kind": "sql.select",
          "table": "staff",
          "columns": ["id", "run_no", "dept_id", "status"],
          "where": {"run_no": {"eq": {"ref": "marker"}}},
          "expectCount": 1,
          "assertions": [
            {"column": "dept_id", "equals": 10},
            {"column": "status", "equals": "A"}
          ]
        },
        "cleanup": {
          "kind": "sql.delete",
          "table": "staff",
          "where": {"run_no": {"eq": {"ref": "marker"}}}
        },
        "limits": {"maxRows": 1, "maxAttempts": 2, "timeoutSeconds": 10}
      }
    }
  ]
}
```

### ClickHouse 示例

`review/test-targets.json`（`kind: "clickhouse"`；`dialect` 省略即可，写成 `"clickhouse"` 也一样）：

```json
{
  "dataSources": [
    {
      "id": "dw",
      "kind": "clickhouse",
      "envName": "test",
      "host": "ch.example",
      "port": 9000,
      "user": "default",
      "database": "dw",
      "passwordRef": {"env": "AUTODEV_CLICKHOUSE_PASSWORD"},
      "allowTables": ["staff"],
      "connectTimeoutSeconds": 10
    }
  ]
}
```

`review/test-data.json`（操作名与 MySQL 协议族完全一样）：

```json
{
  "executionBudget": {"maxItems": 1, "maxTotalRows": 10, "totalSeconds": 60},
  "data": [
    {
      "id": "D1",
      "name": "一条员工快照",
      "how": "先按 marker 查询，未命中则插入并核验",
      "source": "dw",
      "status": "",
      "reason": "",
      "frontendPage": "/staff/list",
      "frontendFilters": [{"field": "dept_id", "value": 10}],
      "execution": {
        "schemaVersion": 1,
        "managedBy": "engine",
        "target": "dw",
        "marker": {"column": "run_no", "prefix": "F1"},
        "uniqueKey": ["run_no"],
        "locate": {
          "kind": "sql.select",
          "table": "staff",
          "columns": ["id", "run_no"],
          "where": {"run_no": {"eq": {"ref": "marker"}}},
          "minCount": 1
        },
        "write": {
          "kind": "sql.insert",
          "table": "staff",
          "columns": ["run_no", "name", "dept_id"],
          "values": [[{"ref": "marker"}, "AUTODEV 员工", 10]]
        },
        "verify": {
          "kind": "sql.select",
          "table": "staff",
          "columns": ["id", "run_no", "dept_id"],
          "where": {"run_no": {"eq": {"ref": "marker"}}},
          "expectCount": 1,
          "assertions": [{"column": "dept_id", "equals": 10}]
        },
        "cleanup": {
          "kind": "sql.delete",
          "table": "staff",
          "where": {"run_no": {"eq": {"ref": "marker"}}}
        },
        "limits": {"maxRows": 1, "maxAttempts": 2, "timeoutSeconds": 10}
      }
    }
  ]
}
```

ClickHouse 的坑（先读[造数纪律](data-factories.md#clickhousexxx_all-结尾的表与造数纪律)）：

- 引擎的 delete 用的是 **ClickHouse 轻量删除**（`DELETE FROM ... WHERE ...`，需要 23.3+）；`Distributed(...)` 引擎的 `_all` 表不支持删除 —— 那种表别交给引擎清理。
- 影响行数是**删除前后各查一次 count 取差值**，不是 `ROW_COUNT()`；引擎会等删除落定后再读一次 count。
- 字符串比较按字节，大小写敏感，marker 大小写必须与写入时完全一致。

## HTTP 造数

### 直接声明（只需地址和请求数据）

数据源只需 `kind: "http"` 与 `baseUrl`。数据项把原来的 `locate`/`write` 换成 `request`，在请求体或地址中用 `{{marker}}` 放置本轮 marker：

```json
"execution": {
  "schemaVersion": 1, "managedBy": "engine",
  "target": "api", "marker": {"column": "name", "prefix": "user"},
  "request": {"url": "/api/users", "body": {"name": "{{marker}}", "status": "ACTIVE"}},
  "verify": {"url": "/api/users?name={{marker}}", "countPath": "total"},
  "cleanup": {"url": "/api/users?name={{marker}}"}
}
```

POST 默认要求 2xx。`verify` 可选；`cleanup` 可选且声明时必须同时给 `verify`。没有 `cleanup` 的运行标为“保留数据”，仍算残留，不能当作已清理。请求地址必须与 `baseUrl` 同源，重定向和代理仍被禁用；请求头与请求体中的密文会自动解密。

### 旧四阶段声明（继续兼容）

- 只允许 POST 造数、GET 查/核验、DELETE 精确清理；`allowMethods` 必须三项齐全。
- `path` / `pathTemplate` 必须在 `allowPaths` 中；请求与 `baseUrl` 同源，不跟随重定向。
- 凭据头只接受 env / BEE 引用，不写明文；危险 header 由适配器拒绝。
- POST 必须给 `resourceIdPath`；cleanup 使用 `pathTemplate: "/items/{resourceId}"`，由返回 id 精确替换。
- GET 用 `countPath` 指定计数字段；`assertions` 用 JSON 路径逐项断言。HTTP 每项只造一个资源。

### HTTP 示例

`review/test-targets.json`：

```json
{
  "dataSources": [
    {
      "id": "api",
      "kind": "http",
      "envName": "test",
      "baseUrl": "http://127.0.0.1:18081",
      "allowPaths": ["/items", "/items/{resourceId}"],
      "allowMethods": ["POST", "GET", "DELETE"],
      "headersFromEnv": {"X-Test-Token": {"env": "AUTODEV_API_TOKEN"}}
    }
  ]
}
```

`review/test-data.json`：

```json
{
  "executionBudget": {"maxItems": 1, "maxTotalRows": 1, "totalSeconds": 60},
  "data": [
    {
      "id": "D1",
      "name": "一条接口测试数据",
      "how": "先按 marker 查询，未命中则 POST 并核验",
      "source": "api",
      "status": "",
      "reason": "",
      "frontendPage": "/staff/list",
      "frontendFilters": [{"field": "name", "value": "demo"}],
      "execution": {
        "schemaVersion": 1,
        "managedBy": "engine",
        "target": "api",
        "marker": {"column": "runNo", "prefix": "F1"},
        "locate": {
          "kind": "http.request",
          "method": "GET",
          "path": "/items",
          "query": {"runNo": {"ref": "marker"}, "name": "demo"},
          "countPath": "/total",
          "expectStatus": 200,
          "minCount": 1
        },
        "write": {
          "kind": "http.request",
          "method": "POST",
          "path": "/items",
          "body": {"runNo": {"ref": "marker"}, "name": "demo"},
          "expectStatus": 201,
          "resourceIdPath": "/data/id"
        },
        "verify": {
          "kind": "http.request",
          "method": "GET",
          "path": "/items",
          "query": {"runNo": {"ref": "marker"}, "name": "demo"},
          "countPath": "/total",
          "expectStatus": 200,
          "expectCount": 1,
          "assertions": [{"path": "/data/0/name", "equals": "demo"}]
        },
        "cleanup": {
          "kind": "http.request",
          "method": "DELETE",
          "pathTemplate": "/items/{resourceId}",
          "expectStatus": 204
        },
        "limits": {"maxRows": 1, "maxAttempts": 2, "timeoutSeconds": 5}
      }
    }
  ]
}
```

## 共享库纪律与失败恢复

- 先查后造；命中既有数据记 `已定位` 与 `anchor`，不重复写。
- 只新增带唯一 marker 的本轮数据，不修改/删除既有行，不动 DDL。写后必须核验数量与断言。
- 清理前核对 marker 数量未超批准范围，清理后必须 `remainingRows=0`；收工前引擎项不得留成未清理。
- `unknown` 表示写入结果不确定：先 `status`，再 `verify`。核验通过可恢复为 `succeeded`；仍失败就保留证据并停在此项，不得重写或手工把状态改成已造。
- `failed` 先看 run 中的真实错误；属于配置/口径问题则修正后重新 `plan`，旧批准不得复用。
- `cleanup_failed` 保留 run 与错误；排除原因后重新取得 cleanup 批准再执行，不跳过剩余量检查。
- 每项最多尝试 2 次；没有新信息不重复 `run` / `cleanup`。旧手工流程仍按 `workflow.md` 的六态证据执行。

## 非目标

不负责 DDL / 迁移 / 索引建设，不支持 UPDATE、UPSERT、任意 SQL、批量 HTTP 资源、脱敏合成、查询性能测试或长期 CI 回归工程；也不代替业务接口验证与数据库约束断言。

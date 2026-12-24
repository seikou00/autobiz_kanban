# 共享环境资源与业务数据

仅在环境与数据阶段（探测共享资源、准备页面业务数据、声明式造数）阅读。

路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

上游产物：`review/test-scope.json`、`review/test-targets.json`（准备阶段产出）。
本阶段产出：`review/evidence/env-probe.json`、`review/test-data.json`、`review/evidence/data-probe.json`。

## 共享环境资源

适用于应用账号无权创建、需流水线建设的 DDL、ES 索引、Kafka topic 等共享资源。Testcontainers 自建容器不在此流程内。

每条 `envResources` 写：

```json
{
  "type": "ddl",
  "name": "t_staff_export 表",
  "howToCreate": "用户执行 DB 流水线",
  "check": "只读查 information_schema.tables",
  "probe": {
    "kind": "cmd",
    "cmd": ["mysql", "-h", "db", "-uapp", "-N", "-e", "select count(*) from information_schema.tables where table_name='t_staff_export'"],
    "env": {"MYSQL_PWD": "BEE_ENC_COMMON_xxx"},
    "expect": "contains",
    "value": "1"
  }
}
```

- `probe.kind` 支持 `cmd` / `http`；ES 可用 `{"kind":"http","url":"http://es:9200/index","method":"HEAD"}`。HTTP 探测只允许 GET/HEAD，不跟随重定向，响应体只在内存中用于 `contains/equals` 判定，不写入产物。
- `expect` 支持 `contains`（默认）/ `notContains` / `equals` / `exit0`。
- 凭据只进 `probe.env`，带 `BEE_ENC_COMMON_` 前缀时由 `beecrypt.py` 解密注入；明文/密文都不进命令行、产物或报告。
- 清单不写 `ready`；唯一就绪来源是 `env-probe.json`。没探测、没 `probe` 或输出不符都按未就绪。
- 未就绪时请用户创建；最多重探 2 次，不第三次空转。仍不行则相关浏览器用例记无法判定、单测记未执行，并写入 `skipped-tests.json`。
- 不 mock 资源、不代建、不伪报通过。资源就绪后重新探测再继续。

## 业务数据：先查后造

页面空白不等于业务无数据。**先枚举全部场景（`browser-cases.json` 每条依赖用例 +
`impact-analysis.json` 的被动波及页面），每个场景各用独立 data id 与独立 probe 记录**；
按顺序把每个场景都走完，不得第一个场景查到/造到数据就停。需要声明式 MySQL / HTTP 造数时，直接按[数据执行详版](data-execution.md)配置 `dataSources` 与 `execution`，不要手写引擎执行证据。

以下六态是业务数据状态，人工准备与引擎回写共用；引擎的 run / cleanup 执行状态另记，不新增第七种业务状态。

1. **只读查**：按真实口径查对应 MySQL / ClickHouse / ES，记录 `query` 与 `rows`。
2. **已定位**：`rows>0`，把 `expected` 钉到具体维度/行，写 `anchor`。
3. **已造**：未命中时默认造。先查同仓库 Mapper、Repository、Service、XML、脚本或测试中的同表 insert 先例；按约束写入并记录 `seed/marker/cleanup`。
4. **缺写入口**：查过写先例仍无可用通道；写 `tried` 与 `blockedBy:["code:missing-writer"]`。
5. **缺口径模板**：字段组合无可信来源；不得猜拼，写 `blockedBy:["code:missing-data-template"]`。
6. **不可造 / 环境无数据**：写入口存在但权限/通道不通，或写入口、权限、口径模板均排查后仍无数据；写 `tried`，外部资源阻塞再指 `env:<type>:<name>`。**且必须写清后端实际下发的过滤口径**（`appliedFilter`，见下）。

`rows=0` 不能直接得到终态；「当前 Mapper 只读」「仓库无接口，本轮不写业务库」都不算排查尝试。

### 两份产物

**一条用例对应一条独立数据项**（多场景不得共用 `D1`）。两个文件的 `data` 数组按
场景分别列出，每条在 `data-probe.json` 里都有各自的查数/造数记录：

`review/test-data.json`：

```json
{
  "data": [{
    "id": "D1",
    "name": "50 条在职员工",
    "how": "先按条件查询，未命中则插入本轮数据",
    "source": "jdbc:mysql://localhost:3306/hr",
    "status": "",
    "reason": ""
  }]
}
```

`review/evidence/data-probe.json`：

```json
{
  "data": [{
    "id": "D1",
    "query": "select count(*) from staff where status='A' and dept_id=10",
    "rows": 0,
    "seed": "insert into staff (name, dept_id, status) values ('AUTODEV-D1-01', 10, 'A')",
    "marker": "name 前缀 AUTODEV-D1-",
    "cleanup": "delete from staff where name like 'AUTODEV-D1-%'",
    "anchor": "dept_id=10 / status=A",
    "tried": "",
    "blockedBy": []
  }]
}
```

| 状态 | 必要证据 |
|---|---|
| 已定位 | `query`、`rows>0`、`anchor` |
| 已造 | `query`、`rows`、`seed`、`marker`、`cleanup` |
| 缺写入口 | `query`、`rows:0`、`tried`、`code:missing-writer` |
| 缺口径模板 | `query`、`rows:0`、`tried`、`code:missing-data-template` |
| 不可造 | `query`、`tried`；真实资源阻塞再加 `env:*` |
| 环境无数据 | `query`、`rows:0`、`tried` 写明三类排查、`appliedFilter` 写明实际下发的口径 |

`status` 只用以上六种。`tried` 写实际动作与报错；代码缺口不得伪装成 `envResources` 或 `env:*`。

**`appliedFilter` —— 写「环境无数据」之前必须有的那一行**

接口 200 + `success=true` 但列表为空，**分不清**「口径没命中」与「表里确实没数据」。
前者换个快照日期/机构范围就能查到，后者才是「环境无数据」。
所以凡是记「环境无数据 / 不可造 / 缺写入口 / 缺口径模板」的记录，
都要在 `data-probe.json` 里写 `appliedFilter`：

```json
"appliedFilter": "dw_snsh_dt=2026-12-01, org_level=2, prop_type=monthDay"
```

也可以把具体条件直接写进 `query` 文本（`where ... = ...` 形式），
两者都没有时前置检查会点名提醒。

### 页面实测记录（`pageRequest` / `filterOptions`）

**这两个字段是「页面上到底有哪些筛选项、实际提交的是什么值」的凭据** ——
上一轮实测踩过的坑全出在这里：造了页面上没有的筛选项、造了页面在用之外的枚举码、
造了登录人看不见的机构。

```json
"pageRequest": {
  "method": "GET",
  "path": "/api/staff/list",
  "params": {"deptId": "10", "status": "01"}
},
"filterOptions": {
  "status": [{"value": "01", "label": "在职"}, {"value": "02", "label": "离职"}],
  "deptId": [{"value": "10", "label": "研发部"}]
}
```

| 字段 | 内容 | 谁核对 |
|---|---|---|
| `pageRequest.params` | 页面实际发出的请求参数与**参数值**（枚举码） | 造数引擎 plan 阶段 + 前置检查 |
| `filterOptions` | 登录人**看得见**的选项：`参数名 → [{value,label}]` | 造数引擎 plan 阶段 + 前置检查 |

- `params` 里没有的参数 → **页面上没有这个筛选项**，按它造数必然筛不出来；
- 参数值不在 `params` / `filterOptions` 的取值集合里 → **造的值页面筛不出来**；
- `label` 与 `filterOptions` 里该值的标签不一致 → **枚举码与中文对不上**。

**「看得见的选项」就是登录人的数据范围** —— 机构/租户下拉里只有登录人有权看到的值；
造一个下拉里没有的机构，页面查不到，而造数引擎自己 verify 是过得去的（它查的就是那一行）。

### 造数的库必须与页面查的库一致

插件拿**服务运行时真正生效的数据源**（`review/evidence/runtime-config.json`，
没有就回退读后端仓库配置里的 `jdbc:*://host:port/db`），
与 `test-targets.json` 的 `dataSources` 逐项比对（主机/端口/库名）：
**对不上 → plan 阶段报错**，判不出来（配置不在仓库里、用变量取不到值）只提示不拦。

### 执行状态与六态分离

手工数据项没有 `execution`，仍按上表由 agent 写 `test-data.json` 与 `data-probe.json`。`managedBy=engine` 项由引擎回写业务六态，执行事实只看：

| 产物 | 内容 |
|---|---|
| `review/evidence/data-plan.json` | 当前计划、目标、marker、预算与 `planHash` |
| `review/evidence/data-approval.json` | seed / cleanup 独立批准、消费与失效记录 |
| `review/evidence/data-execution.json` | 当前 run 的 `status` / `cleanupState` 摘要 |
| `review/evidence/data-runs/<runId>.json` | 逐项状态、尝试次数、核验行数与清理明细 |

`preflight` 对引擎项强制核对与当前计划匹配的执行、核验证据；旧手工流程不要求这些文件。造数与清理的批准边界、完整字段和失败恢复见[数据执行详版](data-execution.md)。

### 共享库与数仓纪律

- 只新增带唯一 marker 的行；不修改/删除既有行，不建表删表，不动 DDL。
- `cleanup` 必须可精确执行；完成后记录删除行数，引擎清理还要求 `remainingRows=0`。
- 数仓宽表先从同口径既有行或代码常量复制维度模板，确认快照日期、统计日期与机构维度自洽。
- ClickHouse `_all` 分布式表通常不能直接 mutation；清理作用于底表并覆盖所有分片。
- 后端动态推导日期时，先确认推导依据，不盲目试日期。

不依赖业务数据的用例可写 `data:""`、`dataIndependent:true`、`dataNote`，但仍需说明为什么无需数据。

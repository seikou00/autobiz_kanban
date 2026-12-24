# 造数：marker 纪律、密文与数仓纪律

> 路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

本篇只讲**声明式造数引擎**（`<插件根目录>/hooks/test_data.py`）相关的纪律：
marker 怎么生成与清理、密文怎么传、ClickHouse 数仓怎么对待。
命令与字段全表见[声明式数据执行](data-execution.md)。

## 应用内 API 测试的 Factory 不在本篇

**两套造数，别混用**：

| | 本节点（`test.e2e`） | 验收节点（`dev.test`） |
|---|---|---|
| 造在哪 | **共享环境**（页面真正查的那个库） | **测试容器**里的库（Testcontainers） |
| 怎么造 | 声明式引擎：`plan → 用户 approve(seed) → run → verify → 用户 approve(cleanup) → cleanup` | 测试代码里的静态工厂类（`UserFactory` 等）+ `@BeforeEach` TRUNCATE |
| 认得谁 | 页面筛选条件命中（`frontendFilters` / `pageStep`） | 唯一键与序列号 |

- **静态工厂类（Factory）、关联对象工厂、`@BeforeEach` TRUNCATE 清库、幂等 Seed 脚本、
  边界场景数据** → 在 `<插件根目录>/skills/autodev/autodev-test-verify/SKILL.md` 的
  「1.1 应用内 API 测试的数据工厂（Factory）」一节；底座与 `cleanDatabase()` 见
  `<插件根目录>/skills/autodev/autodev-test-verify/references/test-base.md`。
- **本节点不要写 Factory、不要 TRUNCATE 共享库** —— 共享库是别人的数据，
  只加带 marker 的行、只按 marker 删自己那几行。

## marker 纪律（共享库只加自己的行）

- **marker 从哪来**：`review/test-data.json` 的 `execution.marker` 写 `column` + `prefix`，
  引擎生成 `AUTODEV-<feature>-<id>-<prefix>-<nonce>`（`nonce` 保证同一列多轮也不撞）。
- **只新增，不改删**：共享库**只新增带 marker 的行** —— 不改既有行、不删既有行、
  **不动 DDL**（不建表、不加索引、不改字段）。
- **先查后造**：`locate` 先按 marker 列查（`minCount` 默认 1）；查到了就**复用**那几行
  （本轮不再写），没命中才 `write`。所以同一轮重跑不会写出两份。
- **写入必须带 marker 列**：`write.columns` 里必须包含 marker 列；
  `uniqueKey` 必填且必须包含 marker 列 —— 唯一键是校验字段，不会真的建索引或唯一约束。
- **verify 只按 marker 列查**；**cleanup 只按 marker 列删**（delete 的 where 必须非空，
  且只能含 marker 列）—— 不许带范围条件、不许带 SQL 片段。
- **清理要记数**：删除行数要落进执行证据（MySQL 走 `SELECT ROW_COUNT()`；
  ClickHouse 走删除前后 `count` 之差，因为 ClickHouse 没有 `ROW_COUNT()`）。
- **大小写必须一致**：marker 值在写入与查询时必须完全一致（ClickHouse 按字节比较，
  大小写不同就查不到、也删不掉）。
- **一条数据项一个 id**：不同场景、不同用例**不得共用同一个 `data` id**
  —— 共用就分不清「这条数据是为哪条用例造的」。

## 先看前端筛选项，再造数（速查）

**造出来的数据必须能被页面的筛选条件查到** —— 前端列表页常有
「状态 = A / 部门 = 10 / 日期区间」这类筛选项，造的数据不命中，
页面上就是一片空白，浏览器端到端只能拍到空列表。

**顺序是硬的**：**先登录打开页面 → 记下页面真实发的那次请求与看得见的选项 →
分析后端代码 → 再造数**。不按这个顺序，造出来的值很可能页面根本不用。

纪律（字段全表见[声明式数据执行](data-execution.md)）：

- **造数前先摸清这个页面有哪些筛选项**：搜索框、下拉、日期区间、状态、机构、角色；
  把它们和取值写进数据项的 `frontendFilters`（页面确实没有筛选条件就写 `frontendFilterNote`）。
- **把页面真实发的那次请求记下来**（`pageRequest`）与**登录人看得见的选项**
  （`filterOptions`）—— 前者是「页面在用哪个参数、传什么值」，
  后者是「登录人能选哪些值」。插件靠这两样核对造数声明。
- **字段名用页面请求参数对应的后端字段**，别自己另起名字 —— 名字对不上，前端一筛照样空。
- **`param` / `value` / `label` 三者分开写**：`param` 是前端请求参数名、
  `value` 是库里存的枚举码、`label` 是页面上显示的中文。
  库里存 `01`、页面显示「在职」时，按中文造数页面永远筛不出来。
- **取值要落在枚举/区间里**：下拉是「在职/离职」就造在职那档；日期区间是「近 7 天」
  就造区间内的日期；下拉值来自字典表就先确认字典里的 code。
- **取值要在登录人看得见的选项里** —— 机构下拉里只有登录人有权看到的机构；
  造一个下拉里没有的机构，页面查不到（而造数引擎自己 verify 是过得去的）。
- **造完按筛选条件再查一次**（`filterQuery` / `filterRows`，必须 > 0）——
  页面上真的查得到才算数。
- **覆盖到要验的档位**：一条用例验「离职人员不出现在列表里」，就再造一条离职的对照数据；
  只造命中筛选项的那一条，验不出筛选本身有没有生效。

## 配置里的值是加密的（`BEE_ENC_COMMON_`）

配置里有些值是**加密的**（前缀 `BEE_ENC_COMMON_`，对应 Java 的
`com.cmb.bee.encrytion.BeeSm4EcbEncryptorUtils`）—— 密码、连接串里的凭据、
自定义配置项都可能是。**不限密码，任何带这个前缀的值都能解**。

**先找出来**（只列位置与掩码，不解内容）：

```bash
python "<插件根目录>/hooks/beecrypt.py" --scan "<后端项目目录>"
```

**扫描只看「生效配置」** —— 注释掉的死配置（YAML 的 `# password:`、properties 的
`#`/`!`、shell 的 `#`、TS 的 `//` 与 `/* */`、XML 的 `<!-- -->`）不会进待解密
清单，摘要里会单独说明「另有 N 处出现在注释里（已跳过）」。

**怎么用**（三种，按推荐顺序）：

| 场景 | 写法 |
|---|---|
| 环境资源探测（`test-targets.json` 的 `probe`） | 写 `"env": {"MYSQL_PWD": "BEE_ENC_COMMON_xxx"}` —— **插件自动解密**再放进子进程环境 |
| 手工查库 / 造数 | `python "<插件根目录>/hooks/beecrypt.py" --run --env CLICKHOUSE_PASSWORD="BEE_ENC_COMMON_xxx" -- clickhouse-client --host … --query "…"` |
| **应用自己连不上库**（本机 JDK 缺国密实现：`No such algorithm: SM4/ECB/NoPadding`） | 起服务时覆盖：`start_service.py --set spring.datasource.password="BEE_ENC_COMMON_xxx"` —— 插件解密后**以环境变量**注入（`SPRING_DATASOURCE_PASSWORD`） |

**红线**：明文**不进** `review/` 产物、不进命令行（进程列表可见）、不进报告。
探测命令里直接写密文或明文密码，插件会**点名并拒绝执行** —— 按上面的
`probe.env` / `--run --env` 写就不会被拦。

**手工查数 / 造数要写脚本时，脚本落 `<特性目录>/review/script/`** ——
不要写进代码仓库：仓库里的新文件会改掉工作区指纹，让
`verification.json` 每次都被判「验证之后代码又变了」。
落盘方式与理由见[声明式数据执行](data-execution.md)的「临时查数 / 造数脚本放哪」。

**造数引擎里怎么写密码**：`dataSources[].passwordRef` 写 `{"env":"变量名"}` 或
`{"bee":"BEE_ENC_COMMON_xxx"}`。地址、用户名、密码中整项或内嵌的 `BEE_ENC_COMMON_...`
会在连接前自动解密；明文只进 Java 执行器的标准输入，不进命令行或产物（详见[声明式数据执行](data-execution.md)）。

## ClickHouse（`_all` 结尾的表）与造数纪律

声明式造数引擎支持两类 SQL 目标 —— **MySQL 协议族**（MySQL / **TDSQL** / MariaDB 等，
`kind: "mysql"`）与 **ClickHouse**（`kind: "clickhouse"`）。TDSQL 是 MySQL 协议与语法兼容的
分布式库，走的是同一套 MySQL 方言 SQL 与项目 JDBC 驱动，不需要另装客户端。
ClickHouse 走自己的方言，也由项目依赖中的 JDBC 驱动连接。
完整字段与示例见[声明式数据执行](data-execution.md)。

ClickHouse 的 `dataSources` 长这样（`dialect` 省略即可，按 `kind` 推导）：

```json
{
  "id": "dw",
  "kind": "clickhouse",
  "envName": "test",
  "host": "ch.example",
  "port": 9000,
  "user": "default",
  "database": "dw",
  "passwordRef": {"env": "AUTODEV_CLICKHOUSE_PASSWORD"},
  "allowTables": ["staff"]
}
```

纪律：

- **`xxx_all` 结尾的表通常是 `Distributed(...)`** → **不能 `alter … delete`**
  （报 `Table engine Distributed doesn't support mutations`），
  也不能用引擎的轻量删除（`DELETE FROM … WHERE …`）—— 要清理得作用于**底表**并**在所有分片执行**：
  ```sql
  alter table org_business_group_cust_info on cluster default_cluster
    delete where rtl_org_id like 'AUTODEV-D1-%'
  ```
- **写入与读取的分片路由不一致** → 造出来的行**组不成确定的同组**
  （同一机构多条 / 缺这行多那行）。造数前先想清楚「这次要几行、维度是什么」。
- **造数前先确认快照维度自洽**：需要的维度组合与「同组平均」行若不在同一个
  `(dw_snsh_dt, dw_stat_dt)`，**无论怎么造都组不出完整的一组**。
- **统计日期常常由后端动态推导**（取「表里最大日期」与「上游作业日期」里
  较早的那个）→ **前端传日期可能无效**。探数前先确认「时间维度实际由谁
  推导、依据什么」，别拿一串日期盲试（实测这样会白白试掉十几次调用）。

## Windows 上的命令行长上限

- `mvn spring-boot:run` 会把几百个依赖 jar 的路径拼进 `-cp` → 超过
  Windows 约 32767 字符上限 → `CreateProcess error=206`。
- 插件按 `pom.xml` 里的 Spring Boot 版本自动处理：2.x 加
  `-Dspring-boot.run.fork=false` 重试一次；**3.x 不重试**（该属性已被移除），
  改用 `java -jar`。
- 手工跑测试类时若也撞 206：把依赖 jar 复制到一个目录，用通配符 ——
  `java -cp "target/test-classes;target/classes;lib/*" org.junit.runner.JUnitCore …`。

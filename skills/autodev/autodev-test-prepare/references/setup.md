# 测试底座依赖与目录骨架

仅在准备阶段需要搭三层共用底座（造数 / 打接口 / 查库对账）时阅读。
以 Java/Spring Boot 为例，其他栈按文末映射表等价替换。

路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

底座里的 `TestBase` 代码、`api()` / `jdbc()` 句柄与 `cleanDatabase()` 属于验证阶段，
见 `<插件根目录>/skills/autodev/autodev-test-verify/references/test-base.md`。

## pom.xml 依赖

```xml
<!-- API 契约测试 + JSON Schema 断言 -->
<dependency>
    <groupId>io.rest-assured</groupId>
    <artifactId>rest-assured</artifactId>
    <version>5.5.0</version>
    <scope>test</scope>
</dependency>
<dependency>
    <groupId>io.restassured</groupId>
    <artifactId>json-schema-validator</artifactId>
    <version>5.5.0</version>
    <scope>test</scope>
</dependency>

<!-- 测试数据工厂 -->
<dependency>
    <groupId>net.datafaker</groupId>
    <artifactId>datafaker</artifactId>
    <version>2.4.0</version>
    <scope>test</scope>
</dependency>

<!-- 真数据库容器 -->
<dependency>
    <groupId>org.testcontainers</groupId>
    <artifactId>mysql</artifactId>
    <version>1.20.4</version>
    <scope>test</scope>
</dependency>
<dependency>
    <groupId>org.testcontainers</groupId>
    <artifactId>junit-jupiter</artifactId>
    <version>1.20.4</version>
    <scope>test</scope>
</dependency>

<!-- Spring Boot 测试支持 -->
<dependency>
    <groupId>org.springframework.boot</groupId>
    <artifactId>spring-boot-starter-test</artifactId>
    <scope>test</scope>
</dependency>
```

PostgreSQL 项目把 `mysql` artifact 换成 `postgresql`，容器镜像换 `postgres:16`。

## 目录骨架

三层共用一个底座类与一个数据工厂目录：

```
src/test/java/<包路径>/
  TestBase.java          真容器 + 数据源劫持 + 每测试清场（代码见 verify 的 test-base.md）
  factory/               数据工厂（可识别行、序列号防撞、marker 前缀）
```

- 底座类放在主启动类同包（或子包）下，`@SpringBootTest` 才能自动找到主类。
- 每个测试类自建数据，唯一字段来自序列号；**不要**用 `@Transactional` 回滚代替清场。
- 表多时把 TRUNCATE 列表提成 `TABLES_IN_FK_ORDER` 常量，按外键依赖逆序排列。

## 其他技术栈等价物

| 底座件 | Java | Python | Node |
|---|---|---|---|
| 起完整应用 | `@SpringBootTest(RANDOM_PORT)` | `httpx` + `uvicorn` 进程内/子进程 | Supertest（进程内）或 Playwright `APIRequestContext`（跨进程） |
| 数据源劫持 | `@DynamicPropertySource` | 环境变量注入 `DATABASE_URL` | 环境变量注入 `DATABASE_URL` |
| 真库容器 | Testcontainers `mysql`/`postgresql` | testcontainers-python `MySqlContainer`/`PostgresContainer` | testcontainers-node |
| 绕过 ORM 的 SQL 访问 | `JdbcTemplate` | `psycopg` / `pymysql` 裸连接 | `pg` / Prisma `$queryRaw` |
| 每测试清场 | `@BeforeEach` + `TRUNCATE` | pytest fixture + `TRUNCATE` | `beforeEach` + `TRUNCATE` |

模式不变：真容器 → 应用指向容器 → 每测试清场 → 序列号防撞。

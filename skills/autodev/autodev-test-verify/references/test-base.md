# TestBase 底座

仅在验证阶段写接口测试 / 数据库对账断言时阅读。

路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

依赖与目录骨架在准备阶段装好，见
`<插件根目录>/skills/autodev/autodev-test-prepare/references/setup.md`。

## TestBase.java

```java
package com.example.qa;

import io.restassured.builder.RequestSpecBuilder;
import io.restassured.filter.log.RequestLoggingFilter;
import io.restassured.filter.log.ResponseLoggingFilter;
import io.restassured.specification.RequestSpecification;
import org.junit.jupiter.api.BeforeEach;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.testcontainers.containers.MySQLContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;

@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
@Testcontainers
public abstract class TestBase {

    /** 版本对齐生产 MySQL；MySQL 8.4 是当前 LTS */
    @Container
    @SuppressWarnings("resource")
    static final MySQLContainer<?> MYSQL = new MySQLContainer<>("mysql:8.4");

    /** 把 Spring Boot 的数据源指向测试容器 */
    @DynamicPropertySource
    static void datasourceProps(DynamicPropertyRegistry registry) {
        registry.add("spring.datasource.url", MYSQL::getJdbcUrl);
        registry.add("spring.datasource.username", MYSQL::getUsername);
        registry.add("spring.datasource.password", MYSQL::getPassword);
    }

    @LocalServerPort
    int port;

    /** 数据库粒度断言用：刻意绕过 MyBatis/JPA，在 SQL 层验证 */
    @Autowired
    protected JdbcTemplate jdbc;

    /** 预置的 REST Assured 请求规格 */
    protected RequestSpecification api() {
        return new RequestSpecBuilder()
                .setPort(port)
                .setBasePath("/api")
                .setContentType("application/json")
                .addFilter(new RequestLoggingFilter())
                .addFilter(new ResponseLoggingFilter())
                .build();
    }

    /** 每测试前清库。TRUNCATE 顺序：先子表后父表 */
    @BeforeEach
    void cleanDatabase() {
        jdbc.execute("SET FOREIGN_KEY_CHECKS = 0");
        jdbc.execute("TRUNCATE TABLE orders");
        jdbc.execute("TRUNCATE TABLE users");
        jdbc.execute("SET FOREIGN_KEY_CHECKS = 1");
    }
}
```

接入注意：放在你的主启动类同包（或子包）下，`@SpringBootTest` 会自动找到主类；表名按你的 schema 改。
表多时把 TRUNCATE 列表提成 `TABLES_IN_FK_ORDER` 常量，按外键依赖逆序排列。

## 底座关键决策

1. **不要给 API 测试加 `@Transactional` 回滚**——应用用自己的连接池写库，测试侧事务盖不住，
   脏数据全留。用 TRUNCATE + Factory 序列号双保险。
2. **容器静态 + 套件共享**：`static final` 容器在 JVM 内只起一次（秒级开销）。
   不要每个测试类各起一个容器。
3. **MyBatis/JPA 的建表路径**：优先走项目真实的 migration 产物（Flyway/Liquibase 在测试 profile
   照常执行），保证测试库的表结构与生产一致；不要用 `schema.sql` 重建代替——那跳过了生产真正
   执行的路径，约束可能不一样。
4. **第三方外部依赖**（支付网关、外部 SaaS）用 WireMock 或等价物挡在容器外，不要真调。

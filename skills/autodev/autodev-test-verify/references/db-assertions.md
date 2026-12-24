# 落库断言完整实现（SQL 层，绕过 ORM）

> 路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

依赖 TestBase（见 `test-base.md`）：`jdbc` 直连 SQL 层，刻意绕过 MyBatis/JPA——
Mapper 层的拦截器和 `<if>` 判断可能替你挡住非法数据，掩盖库里根本没建约束的事实。

## DatabaseAssertionTest.java（约束拒绝 + 完整性）

```java
package com.example.qa;

import com.example.qa.factories.UserFactory;
import org.junit.jupiter.api.Test;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.dao.DuplicateKeyException;

import java.util.Map;

import static io.restassured.RestAssured.given;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

/**
 * 数据库粒度断言 —— API 返回 200 不代表数据落对了。
 * 全部走 JdbcTemplate 直连 SQL 层，绕过 MyBatis/JPA。
 */
class DatabaseAssertionTest extends TestBase {

    @Test
    void uniqueConstraintRejectsDuplicatesAtSqlLevel() {
        given().spec(api())
                .body(UserFactory.build(Map.of("username", "dup_user")))
                .when().post("/users")
                .then().statusCode(201);

        // 直接 SQL 层插重复唯一键，必须被数据库拒绝
        assertThrows(DuplicateKeyException.class, () ->
                jdbc.update("INSERT INTO users(username, email) VALUES (?, ?)",
                        "dup_user", "other@test.example.com"));
    }

    @Test
    void notNullConstraintRejectsMissingColumnAtSqlLevel() {
        assertThrows(DataIntegrityViolationException.class, () ->
                jdbc.update("INSERT INTO users(email) VALUES (?)", "noname@test.example.com"));
    }

    @Test
    void foreignKeyRejectsOrphanAtSqlLevel() {
        assertThrows(DataIntegrityViolationException.class, () ->
                jdbc.update("INSERT INTO orders(user_id, amount) VALUES (?, ?)", 999999, 100));
    }

    @Test
    void cascadeDeleteRemovesChildren() {
        int userId = given().spec(api())
                .body(UserFactory.build())
                .when().post("/users")
                .then().statusCode(201)
                .extract().path("id");

        jdbc.update("INSERT INTO orders(user_id, amount) VALUES (?, ?)", userId, 100);

        given().spec(api()).when().delete("/users/{id}", userId).then().statusCode(204);

        Integer remaining = jdbc.queryForObject(
                "SELECT COUNT(*) FROM orders WHERE user_id = ?", Integer.class, userId);
        assertEquals(0, remaining);
    }

    @Test
    void noOrphanOrders() {
        // 反连接查询：断言不存在指向已删用户的订单（数学证明，不是抽样）
        Integer orphans = jdbc.queryForObject(
                "SELECT COUNT(*) FROM orders o LEFT JOIN users u ON o.user_id = u.id WHERE u.id IS NULL",
                Integer.class);
        assertEquals(0, orphans);
    }
}
```

## 响应 ↔ 落库一致性对账（本工作流收尾动作）

POST/PUT 之后立刻用返回的 id 查库，逐字段对比。**对比以 SQL 查库为真相源**——
不要再用 GET 对账，GET 和写入可能共享同一条有 bug 的读路径。

```java
@Test
void createUserPersistsExactlyWhatWasReturned() {
    Map<String, Object> request = UserFactory.build(Map.of("displayName", "张三"));
    Map<String, Object> created = given().spec(api())
            .body(request)
            .when().post("/users")
            .then().statusCode(201)
            .extract().as(Map.class);

    Map<String, Object> row = jdbc.queryForMap(
            "SELECT username, email, display_name, role FROM users WHERE id = ?",
            created.get("id"));

    // 业务关键字段全量对比（金额、状态、外键这类必须全等）
    assertEquals(request.get("username"), row.get("username"));
    assertEquals(request.get("email"), row.get("email"));
    assertEquals("张三", row.get("display_name"));
    assertEquals("USER", row.get("role"));
}
```

取舍原则：

- **业务关键字段全量对比**：金额、状态、外键、唯一键——任何一个错都是事故
- **填充字段抽查**：displayName 这类随机值，断"存了且非空"即可，不值得逐字对比
- **服务端生成字段单列**：id、created_at 这类客户端没传的，断"存在且类型对"（与 schema 断言分工），
  不断具体值——具体值属于业务规则（如雪花 ID 格式），值得测但放专门的测试里

## 金额精度断言

schema 必须 `DECIMAL(19,4)`，禁止 float/double：

```java
@Test
void moneyIsStoredWithExactPrecision() {
    jdbc.update("INSERT INTO orders(user_id, amount) VALUES (?, ?)", userId, new BigDecimal("0.10"));
    jdbc.update("UPDATE orders SET amount = amount + ? WHERE id = ?", new BigDecimal("0.20"), orderId);

    BigDecimal amount = jdbc.queryForObject(
            "SELECT amount FROM orders WHERE id = ?", BigDecimal.class, orderId);
    assertEquals(0, new BigDecimal("0.30").compareTo(amount));  // 不能用 assertEquals(double)
}
```

## 时区断言

```java
@Test
void timestampsStoredAsUtc() {
    jdbc.update("INSERT INTO users(username, email, created_at) VALUES (?, ?, ?)",
            "tz_test", "tz@test.example.com",
            OffsetDateTime.of(2026, 1, 1, 12, 0, 0, 0, ZoneOffset.ofHours(2)));  // +02:00

    OffsetDateTime read = jdbc.queryForObject(
            "SELECT created_at FROM users WHERE username = 'tz_test'", OffsetDateTime.class);
    assertEquals(ZoneOffset.UTC, read.getOffset());               // 读回必须是 UTC
    assertEquals(10, read.getHour());                             // 12:00+02:00 == 10:00Z
}
```

## 逻辑删除的注意点

如果表用 `deleted_flag` 做逻辑删除：

- 唯一键断言加 `AND deleted_flag = 0`（或验证唯一索引是否包含该列）
- 反连接查询加 `AND o.deleted_flag = 0`
- 值得专门测一个场景：逻辑删除后再创建同唯一键记录，应该成功

## 有牙齿的验证

每个断言类测试都要证明它真的能红，否则只是心理安慰：

1. **约束断言**：临时删掉 `users.username` 的唯一索引，UNIQUE 拒绝测试必须变红；恢复后变绿。
2. **反连接查询**：手工插一条孤儿订单（`FOREIGN_KEY_CHECKS=0` 下），`noOrphanOrders` 必须变红；清掉后变绿。
3. **对账断言**：在 mapper/service 里临时改一个写入字段的映射（大小写、舍入、单位），对账测试必须变红。

## 连库时的密码：走环境变量，不走命令行

断言代码连的是**应用自己的数据源**（`application-dev.yml` 里那份），但
**只读探测 / 手工查库**是插件在跑命令 —— 那里的密码有两个坑：

- **写在命令行里** → 进**进程列表**（同机器上谁都看得见），而且要写进
  `review/test-targets.json`（**落盘**）；
- **配置里是加密的**（`BEE_ENC_COMMON_` 前缀）→ 客户端**连不上**；
  本机 JDK 缺国密实现时，**应用自己**也解不开
  （`No such algorithm: SM4/ECB/NoPadding`）。

**正解**（插件支持）：

```json
"probe": {
  "kind": "cmd",
  "cmd": ["mysql", "-h", "db", "-uroot", "-N", "-e", "select 1"],
  "env": {"MYSQL_PWD": "BEE_ENC_COMMON_xxx"},
  "expect": "exit0"
}
```

- `probe.env` 里的值带 `BEE_ENC_COMMON_` 前缀 → **插件自动解密**后放进
  子进程环境（**不进命令行、不落盘**）；
- 手工查库用
  `python "<插件根目录>/hooks/beecrypt.py" --run --env MYSQL_PWD="BEE_ENC_COMMON_xxx" -- mysql …`；
- 命令行里直接写密文或明文密码 → 插件**点名并拒绝执行**。

**红线**：明文密码不进 `review/` 产物、不进命令行、不进报告。

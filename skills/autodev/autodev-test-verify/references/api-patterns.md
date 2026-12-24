# 接口测试模式（完整可运行）

依赖 TestBase（见 `test-base.md`）：`api()` 是预置请求规格，`jdbc` 是 SQL 层句柄，
每个测试前库已清场。

## UserApiContractTest.java

```java
package com.example.qa;

import com.example.qa.factories.UserFactory;
import org.junit.jupiter.api.Test;

import java.util.Map;

import static io.restassured.RestAssured.given;
import static io.restassured.module.jsv.JsonSchemaValidator.matchesJsonSchema;
import static org.hamcrest.Matchers.containsString;
import static org.hamcrest.Matchers.is;
import static org.hamcrest.Matchers.notNullValue;

class UserApiContractTest extends TestBase {

    /** 从 OpenAPI spec 的 components.schemas.User 抽出来的。
     *  也可用 openapi-generator-maven-plugin 自动生成代替手写。 */
    static final String USER_SCHEMA = """
            {
              "type": "object",
              "required": ["id", "username", "email"],
              "properties": {
                "id":         { "type": "integer" },
                "username":   { "type": "string" },
                "email":      { "type": "string", "format": "email" },
                "displayName":{ "type": ["string", "null"] },
                "role":       { "type": "string", "enum": ["USER", "ADMIN"] }
              },
              "additionalProperties": false
            }
            """;

    @Test
    void crudLifecycle() {
        // CREATE —— happy path
        int id = given().spec(api())
                .body(UserFactory.build())
                .when().post("/users")
                .then()
                .statusCode(201)
                .header("Content-Type", containsString("application/json")) // 无条件断言 header
                .body("id", notNullValue())
                .extract().path("id");

        // READ —— schema 契约校验：响应悄悄加/删字段当场红
        given().spec(api())
                .when().get("/users/{id}", id)
                .then()
                .statusCode(200)
                .body(matchesJsonSchema(USER_SCHEMA));

        // UPDATE
        given().spec(api())
                .body(Map.of("displayName", "改名了"))
                .when().put("/users/{id}", id)
                .then()
                .statusCode(200)
                .body("displayName", is("改名了"));

        // DELETE 幂等：删两次都成功
        given().spec(api()).when().delete("/users/{id}", id).then().statusCode(204);
        given().spec(api()).when().delete("/users/{id}", id).then().statusCode(204);

        // 删后 404
        given().spec(api())
                .when().get("/users/{id}", id)
                .then()
                .statusCode(404);
    }

    @Test
    void malformedBodyReturns400WithFieldDetails() {
        given().spec(api())
                .body(Map.of("email", "not-an-email"))   // 缺 username，email 格式错
                .when().post("/users")
                .then()
                .statusCode(400)
                .body("errors", notNullValue());          // 按你的规范断言字段级详情（400 或 422）
    }

    @Test
    void unauthorizedIs401() {
        given().spec(api())
                .header("Authorization", "Bearer invalid-token")
                .when().get("/users/1")
                .then()
                .statusCode(401);
    }
}
```

## Schema 的三种来源（按投入从小到大）

1. **从 spec 抽 JSON Schema 常量**（推荐起点）：把 `components.schemas.User` 贴成测试常量。
   spec 更新时同步更新，形状漂移当场红。
2. **openapi-generator 生成模型**：前后端共用 spec，即 schema-as-contract。
3. **Schemathesis fuzz**（CI 可选）：`pipx run schemathesis run openapi.yaml --url http://localhost:8080`，
   抓文档外形状和边角 500。

## 认证 fixture 模式（JWT 场景）

不要硬编码 token。在测试类里用 Factory 造的用户登录拿 token：

```java
String token;

@BeforeEach
void login() {
    Map<String, Object> user = UserFactory.build();
    given().spec(api()).body(user).post("/users").then().statusCode(201);
    token = given().spec(api())
            .body(Map.of("username", user.get("username"), "password", "test-pass-123"))
            .when().post("/auth/login")
            .then().statusCode(200)
            .extract().path("token");
}

// 需要鉴权的请求：
given().spec(api()).header("Authorization", "Bearer " + token) ...
```

> 注意：登录方法若放在 `@BeforeEach`，会和 `cleanDatabase()` 的清场配合良好（每测试新用户）。
> 若认证状态重（如 OAuth 全流程），再考虑套件级一次登录 + 刷新策略。

## 分页断言模板

```java
@Test
void pagination() {
    UserFactory.buildList(25).forEach(u ->
            given().spec(api()).body(u).post("/users").then().statusCode(201));

    given().spec(api()).queryParam("page", 0).queryParam("size", 20)
            .when().get("/users")
            .then()
            .statusCode(200)
            .body("content.size()", is(20))
            .body("totalElements", is(25));

    given().spec(api()).queryParam("page", 5).queryParam("size", 20)   // 越界空页
            .when().get("/users")
            .then()
            .statusCode(200)
            .body("content.size()", is(0));

    given().spec(api()).queryParam("size", 99999)                       // 非法 size 拒绝
            .when().get("/users")
            .then()
            .statusCode(400);
}
```

## 性能断言（响应时间预算 + 并发突发）

```java
@Test
void hotEndpointRespondsWithinBudget() {
    given().spec(api())
            .when().get("/users")
            .then()
            .statusCode(200)
            .time(lessThan(500L), TimeUnit.MILLISECONDS);   // 热端点 500ms 预算
}

@Test
void burstOfConcurrentRequestsNo5xx() {
    List<Integer> statuses = IntStream.range(0, 20).parallel()
            .mapToObj(i -> given().spec(api()).when().get("/users").statusCode())
            .toList();
    assertTrue(statuses.stream().allMatch(s -> s < 500),
            "并发突发出现 5xx: " + statuses);
}
```

性能断言注意两点：阈值要跟着 CI 机器的实际性能校准（先用基线跑三次取中位数再定阈值）；
时间断言对环境抖动敏感，失败先怀疑环境再怀疑回归。

## header 断言要点

- header 名一律小写取值（HTTP/2 全小写），REST Assured 的 `header("Content-Type", ...)`
  不区分大小写但断言值时留意
- 断言 `Cache-Control`、`X-RateLimit-Remaining` 等直接断，**不要**藏在 `if (rateLimited)` 里
- CORS 场景加 `Origin` header 断言响应的 `Access-Control-Allow-Origin`

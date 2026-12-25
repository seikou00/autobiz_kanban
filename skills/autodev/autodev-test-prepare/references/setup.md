# Test foundation dependencies and directory skeleton

Read this only when the preparation stage must build the three shared foundations for data seeding, API calls, and database reconciliation. The examples use Java/Spring Boot. Map other stacks using the table at the end.

Path convention: `<plugin root>` and `<feature>` are placeholders and must be replaced with literal values before execution. `<plugin root>` is the plugin's literal absolute path with forward slashes, and the plugin root is two levels above this file. `<feature>` is the current feature name. **Do not use environment variables** such as `$PLUGIN_ROOT`, `$env:PLUGIN_ROOT`, or `$FEATURE_ID`. The host rejects commands containing environment expansion and reports `Command forbidden: unsupported or dynamic shell syntax`.

`TestBase`, the `api()` and `jdbc()` handles, and `cleanDatabase()` belong to the verification stage. See `<plugin root>/skills/autodev/autodev-test-verify/references/test-base.md`.

## pom.xml dependencies

```xml
<!-- API contract tests and JSON Schema assertions -->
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

<!-- Test data factory -->
<dependency>
    <groupId>net.datafaker</groupId>
    <artifactId>datafaker</artifactId>
    <version>2.4.0</version>
    <scope>test</scope>
</dependency>

<!-- Real database container -->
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

<!-- Spring Boot test support -->
<dependency>
    <groupId>org.springframework.boot</groupId>
    <artifactId>spring-boot-starter-test</artifactId>
    <scope>test</scope>
</dependency>
```

For PostgreSQL, replace the `mysql` artifact with `postgresql` and use the `postgres:16` container image.

## Directory skeleton

The three layers share one foundation class and one data-factory directory:

```
src/test/java/<package path>/
  TestBase.java          real container + data-source override + cleanup after each test (see verify/test-base.md)
  factory/               data factories (identifiable rows, collision-proof sequence, marker prefix)
```

- Put the foundation class in the same package as the main application class, or a child package, so `@SpringBootTest` can find the main class automatically.
- Each test class creates its own data. Unique fields come from a sequence. **Do not** use `@Transactional` rollback as a substitute for cleanup.
- When there are many tables, extract the TRUNCATE list as `TABLES_IN_FK_ORDER` and order it in reverse foreign-key dependency order.

## Equivalent implementations in other stacks

| Foundation piece | Java | Python | Node |
|---|---|---|---|
| Start the complete application | `@SpringBootTest(RANDOM_PORT)` | `httpx` plus an in-process/subprocess `uvicorn` | Supertest in-process or Playwright `APIRequestContext` across processes |
| Override the data source | `@DynamicPropertySource` | Inject `DATABASE_URL` through the environment | Inject `DATABASE_URL` through the environment |
| Real database container | Testcontainers `mysql`/`postgresql` | testcontainers-python `MySqlContainer`/`PostgresContainer` | testcontainers-node |
| SQL access without the ORM | `JdbcTemplate` | raw `psycopg` / `pymysql` connection | `pg` / Prisma `$queryRaw` |
| Cleanup after each test | `@BeforeEach` plus `TRUNCATE` | pytest fixture plus `TRUNCATE` | `beforeEach` plus `TRUNCATE` |

The pattern is unchanged: real container → point the application at the container → clean after each test → avoid collisions with sequences.

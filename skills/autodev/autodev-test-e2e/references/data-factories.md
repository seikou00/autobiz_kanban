# Data seeding: marker, ciphertext, and warehouse discipline

> Path convention: `<plugin root>` and `<feature>` are placeholders and must be replaced with literal values before execution. `<plugin root>` is the plugin's literal absolute path with forward slashes, and the plugin root is two levels above this file. `<feature>` is the current feature name. **Do not use environment variables** such as `$PLUGIN_ROOT`, `$env:PLUGIN_ROOT`, or `$FEATURE_ID`. The host rejects commands containing environment expansion and reports `Command forbidden: unsupported or dynamic shell syntax`.

This reference covers only the **declarative data-seeding engine** at `<plugin root>/hooks/test_data.py`, including marker generation and cleanup, ciphertext handling, and ClickHouse warehouse rules. See [Declarative data execution](data-execution.md) for the complete command and field tables.

## Application API-test factories are not covered here

**There are two separate seeding systems. Do not mix them.**

| | This node (`test.e2e`) | Acceptance node (`dev.test`) |
|---|---|---|
| Where data is seeded | **Shared environment**, the database the page actually queries | Database inside the **test container** using Testcontainers |
| How it is seeded | Declarative engine: `plan → user approve(seed) → run → verify → user approve(cleanup) → cleanup` | Static factory classes in test code, such as `UserFactory`, plus `@BeforeEach` TRUNCATE |
| What identifies it | Page filter match through `frontendFilters` / `pageStep` | Unique key and sequence |

- Static factory classes, related-object factories, `@BeforeEach` TRUNCATE cleanup, idempotent seed scripts, and boundary data belong in section “1.1 Application API-test data factories (Factory)” of `<plugin root>/skills/autodev/autodev-test-verify/SKILL.md`. The foundation and `cleanDatabase()` are in `<plugin root>/skills/autodev/autodev-test-verify/references/test-base.md`.
- **Do not write a Factory or TRUNCATE a shared database in this node.** The shared database contains other users' data. Add only rows carrying your marker and delete only your own marked rows.

## Marker discipline (add only your own rows to shared databases)

- **Marker source:** `review/test-data.json` `execution.marker` defines `column` and `prefix`. The engine generates `AUTODEV-<feature>-<id>-<prefix>-<nonce>`, where `nonce` prevents collisions across runs on the same column.
- **Add only, never modify or delete existing data:** shared databases receive only new marked rows. Do not modify existing rows, delete existing rows, or change DDL. Do not create tables, add indexes, or alter fields.
- **Locate before write:** `locate` searches the marker column first, with default `minCount` 1. Reuse matching rows without writing again. Write only when no match exists, so reruns do not create duplicates.
- **Writes must include the marker column:** `write.columns` must include the marker column. `uniqueKey` is required and must include the marker column. It validates fields only. It does not create an index or unique constraint.
- **Verify and cleanup use only the marker column:** `verify` queries only by the marker column. `cleanup` deletes only by the marker column. The delete `where` must be non-empty and may contain no range condition or SQL fragment.
- **Record cleanup counts:** record deleted rows in execution evidence. MySQL uses `SELECT ROW_COUNT()`. ClickHouse uses the difference between counts before and after deletion because ClickHouse has no `ROW_COUNT()`.
- **Match case exactly:** marker values must be identical on write and query. ClickHouse compares bytes, so a case difference prevents locating and deleting rows.
- **One data ID per item:** different scenarios and test cases must not share one `data` ID. Otherwise it is impossible to identify which case the row belongs to.

## Inspect page filters before seeding (quick reference)

**Seeded data must be discoverable through the page's filters.** List pages often filter by status, department, date range, or similar values. If seeded data does not match those filters, the browser test sees an empty list.

The order is mandatory: **log in and open the page → record the real request and visible options → analyze backend code → seed data**. Seeding first often produces values that the page never uses.

Discipline, with the complete field table in [Declarative data execution](data-execution.md):

- **Inspect every page filter before seeding:** search, dropdown, date range, status, organization, and role. Put the fields and values in the data item's `frontendFilters`. If the page truly has no filters, write `frontendFilterNote`.
- **Record the actual request** in `pageRequest` and the options visible to the logged-in user in `filterOptions`. The former says which parameter and value the page uses. The latter says which values the user can select. The plugin uses both to validate the seed declaration.
- **Use backend field names matching request parameters.** Do not invent a different name. A mismatch still yields an empty page.
- **Separate `param`, `value`, and `label`:** `param` is the frontend request name, `value` is the stored enum code, and `label` is the Chinese text shown on the page. If the database stores `01` and the page shows `在职`, seed the code, not the label.
- **Keep values inside the enum or range:** for `在职/离职`, seed the selected status. For a `近 7 天` date filter, use a date in that range. When values come from a dictionary table, confirm the dictionary code first.
- **Use values visible to the logged-in user:** an organization dropdown contains only organizations that account can see. A hidden organization produces no page result even if the engine's own verify succeeds.
- **Query again with the filter after seeding:** `filterQuery` and `filterRows` must show more than zero. Only data the page can actually find counts.
- **Cover the needed buckets:** if a case verifies that 离职人员 do not appear, seed a comparison row with that status too. Seeding only the matching row cannot prove the filter works.

## Configuration values are encrypted (`BEE_ENC_COMMON_`)

Some configuration values are encrypted with the `BEE_ENC_COMMON_` prefix and Java utility `com.cmb.bee.encrytion.BeeSm4EcbEncryptorUtils`. Passwords, credentials in connection strings, and custom configuration values may use it. Any value with this prefix can be decrypted, not only passwords.

**Find them first**, listing locations and masks without decrypting contents:

```bash
python "<plugin root>/hooks/beecrypt.py" --scan "<backend project directory>"
```

The scan considers only effective configuration. Commented dead configuration in YAML, properties, shell, TS, or XML is excluded and summarized separately.

**Usage, in recommended order:**

| Scenario | Form |
|---|---|
| Environment-resource probe in `test-targets.json` | Write `"env": {"MYSQL_PWD": "BEE_ENC_COMMON_xxx"}` and let the plugin decrypt it into the child process environment |
| Manual database query or seeding | `python "<plugin root>/hooks/beecrypt.py" --run --env CLICKHOUSE_PASSWORD="BEE_ENC_COMMON_xxx" -- clickhouse-client --host … --query "…"` |
| Application cannot connect because the local JDK lacks SM4/ECB/NoPadding | Start with `start_service.py --set spring.datasource.password="BEE_ENC_COMMON_xxx"`; the plugin decrypts and injects `SPRING_DATASOURCE_PASSWORD` |

**Red line:** plaintext must not enter `review/` artifacts, command lines, or reports. Probe commands containing plaintext or ciphertext passwords are rejected. Use `probe.env` or `--run --env` as above.

When a manual query or seed script is needed, put it under `<feature directory>/review/script/`, not in the code repository. A new repository file changes the workspace fingerprint and makes `verification.json` report that code changed after verification. See “Where to put temporary query/seed scripts” in [Declarative data execution](data-execution.md).

In the seeding engine, write `dataSources[].passwordRef` as `{"env":"variable name"}` or `{"bee":"BEE_ENC_COMMON_xxx"}`. Entire values or embedded `BEE_ENC_COMMON_...` strings in address, user, or password fields are decrypted before connection. Plaintext goes only to the Java executor's standard input, never to command lines or artifacts.

## ClickHouse (`_all` tables) and seeding discipline

The declarative engine supports MySQL protocol-family targets, including MySQL, **TDSQL**, and MariaDB with `kind: "mysql"`, and ClickHouse with `kind: "clickhouse"`. TDSQL is compatible with MySQL protocol and syntax, uses the same SQL dialect and project JDBC driver, and needs no extra client. ClickHouse uses its own dialect and the project dependency's JDBC driver. See [Declarative data execution](data-execution.md) for complete fields and examples.

A ClickHouse `dataSources` entry may omit `dialect` because it is derived from `kind`:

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

Rules:

- A table ending in `xxx_all` is usually `Distributed(...)`. It cannot use `alter … delete` and cannot use the engine's lightweight `DELETE FROM … WHERE …`. Cleanup must target the base table on every shard:
  ```sql
  alter table org_business_group_cust_info on cluster default_cluster
    delete where rtl_org_id like 'AUTODEV-D1-%'
  ```
- If write and read shard routing differ, seeded rows cannot form a deterministic group. Decide how many rows and which dimensions are required before seeding.
- Confirm snapshot dimensions are coherent before seeding. Required dimensions and the “same-group average” row must share `(dw_snsh_dt, dw_stat_dt)` or no complete group can be formed.
- Backend statistics dates are often derived dynamically from the earlier of the maximum table date and upstream job date. Frontend-provided dates may be ignored. Confirm who derives the time dimension and from which source before trying dates.

## Windows command-line length limit

- `mvn spring-boot:run` joins hundreds of dependency JAR paths into `-cp`, exceeding Windows' roughly 32767-character limit and causing `CreateProcess error=206`.
- The plugin detects the Spring Boot version from `pom.xml`. For 2.x it retries once with `-Dspring-boot.run.fork=false`. For 3.x it does not retry because that property was removed, and uses `java -jar` instead.
- If a manual test-class run also hits 206, copy dependency JARs into one directory and use a wildcard, for example `java -cp "target/test-classes;target/classes;lib/*" org.junit.runner.JUnitCore …`.

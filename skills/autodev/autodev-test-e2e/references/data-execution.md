# Declarative data execution

> Path convention. `<plugin root>` and `<feature>` are placeholders. Replace them with literal values before execution. `<plugin root>` is the plugin's literal absolute path using forward slashes, and the plugin root is two levels above this file. `<feature>` is the current feature name. **Do not use environment variables** such as `$PLUGIN_ROOT`, `$env:PLUGIN_ROOT`, or `$FEATURE_ID`. The host rejects environment expansion with `Command forbidden: unsupported or dynamic shell syntax`.

Read this reference only when the engine must execute SQL for the MySQL protocol family or ClickHouse, or seed through HTTP. The entry point is `<plugin root>/hooks/test_data.py`. Business data uses only the six states `只读查`, `已定位`, `已造`, `缺写入口`, `缺口径模板`, and `不可造·环境无数据`. Run and cleanup state is recorded separately.

## Call order and approval boundary

```bash
python "<plugin root>/hooks/test_data.py" --feature "<feature>" --project-dir "<project absolute path>" plan
python "<plugin root>/hooks/test_data.py" --feature "<feature>" --project-dir "<project absolute path>" status

# The following two commands must be run by the user in a terminal TTY.
# The agent must not call approve or fill an approval file.
python "<plugin root>/hooks/test_data.py" --feature "<feature>" --project-dir "<project absolute path>" approve \
  --plan-id "<planId>" --operation seed --approved-by "<user id>" --reason "<approval reason>"
python "<plugin root>/hooks/test_data.py" --feature "<feature>" --project-dir "<project absolute path>" run \
  --plan-id "<planId>" --approval-id "<seed approvalId>"

# Success, failure, or unknown can be inspected. Use verify read-only for unknown.
python "<plugin root>/hooks/test_data.py" --feature "<feature>" --project-dir "<project absolute path>" status
python "<plugin root>/hooks/test_data.py" --feature "<feature>" --project-dir "<project absolute path>" verify --run-id "<runId>"

# Cleanup is a separate approval and must be bound to the original run.
python "<plugin root>/hooks/test_data.py" --feature "<feature>" --project-dir "<project absolute path>" approve \
  --plan-id "<planId>" --operation cleanup --run-id "<runId>" \
  --approved-by "<user id>" --reason "<cleanup reason>"
python "<plugin root>/hooks/test_data.py" --feature "<feature>" --project-dir "<project absolute path>" cleanup \
  --run-id "<runId>" --approval-id "<cleanup approvalId>"
python "<plugin root>/hooks/test_data.py" --feature "<feature>" --project-dir "<project absolute path>" status
```

- `plan` validates offline and writes the local plan. It does not connect to a data source. Only `run` and `cleanup` write externally. `verify` is read-only, and `status` reads local evidence.
- A user receipt is not execution evidence. Statements such as “approved”, “finished”, or “data was created” do not prove that approval was consumed, a write occurred, or verification passed. Use `status`, and `verify` when needed, as the source of truth. If a receipt and status disagree, trust status and record the mismatch.
- A common failure is a user saying “approved” while `approve` was never run in a TTY. The approval file is absent and `run` fails. This means the operation was **never executed**, which has a different closeout path from a failed write.
- Seed and cleanup require separate approvals and each approval is consumed once. Re-running `plan` invalidates an unconsumed approval. Expired, consumed, or plan/run-mismatched approvals cannot be used.
- `approve` requires the user terminal TTY and confirmation `APPROVE <first 12 characters of planHash>`. The agent may display the command and plan summary but must not execute approval.
- `maxAttempts` is at most 2. The engine does not automatically retry writes. When write intent is persisted but the result is uncertain, do not run the seed again.

## Where temporary query and seed scripts go

Always put temporary scripts under `<feature directory>/review/script/`, for example `…/.autobizdevops/features/<feature>/review/script/`. Do not put them in the backend project or Git repository.

The plugin computes a workspace fingerprint from tracked and new untracked files. A script added to the repository changes the fingerprint and makes an existing `review/evidence/verification.json` stale with `VERIFIED_DIGEST_STALE`. Evidence becomes `incomplete`, forcing another verification, while the next script can start the same loop. Keeping the script under `review/script/` avoids this.

Use the plugin writer, which creates the directory when needed.

```bash
python "<plugin root>/hooks/write_artifact.py" --feature "<feature>" \
  --path review/script/seed_probe.py --from /tmp/seed_probe.py
```

- `--path` is relative to the feature directory. Use `--from`, `--text`, or `--stdin` for the content.
- Never put a plaintext password in a script. Use a `BEE_ENC_COMMON_…` ciphertext or an environment-variable reference. See [Data seeding](data-factories.md).
- A script may remain in `review/script/` as process evidence. It is not product code and must not be committed.

## Inspect frontend filters before seeding

Do not seed arbitrary values such as `status = A`, `department = 10`, or a guessed date range. If the values do not match the page's filters, the browser test sees an empty list even though the database row exists.

The order is mandatory. Log in and open the page first, record the real request and visible options, inspect the backend semantics, and only then seed.

| Field | Location | Requirement |
|---|---|---|
| `frontendPage` | `test-data.json` data | The page where the data must appear. |
| `frontendFilters` | `test-data.json` data | For example `[ {"field":"status","param":"status","value":"01","label":"在职","pageStep":"status=在职"} ]`. `op` defaults to `eq` and may be `eq`, `in`, or `between`. |
| `frontendFilterNote` | `test-data.json` data | Explain the page filter represented by `frontendFilters`. |
| `filterQuery` | `evidence/data-probe.json` | The post-seed query. Its state is `只读查`. |
| `filterRows` | `evidence/data-probe.json` | Rows returned by the post-seed query. It must be greater than zero. |
| `pageRequest` | `evidence/data-probe.json` | The actual request sent by the page, including `method`, `path`, and `params`. |
| `filterOptions` | `evidence/data-probe.json` | Options visible to the logged-in user, in the form `parameter → [{value,label}]`. |
| `appliedFilter` | `evidence/data-probe.json` | The backend filter actually applied, such as `dw_snsh_dt=2026-12-01, org_level=2, prop_type=monthDay`. |

Each `frontendFilters` field controls a different layer.

| Field | Layer | Reconciliation rule |
|---|---|---|
| `field` | Database | Must be the column being written and appear in the plan. |
| `value` | Database | Must be compatible with `filterQuery`; explain the page meaning. |
| `param` | Page request | Must appear in `pageRequest.params`. |
| `pageValue` | Page request | Must be the value actually submitted by the page and must be recorded when it differs from the stored value. |
| `label` | Page display | Must appear in `filterOptions` and is the text shown on the page. |
| `pageStep` | Page display | Describes how to select the filter, for example `分行=深圳罗湖支行`. It is required for a page filter and prevents a default-data case from being misclassified as an interface-only case. |

The page's actual request is authoritative. Check `pageValue` first and reconcile `value` and `label` with the page's request and options.

Missing `pageStep` is an error, not a warning. Preflight blocks the data stage immediately. If the page genuinely has no steps, write `pageStepsNotApplicable: true` and a required `pageStepsNotApplicableReason`. A data-dependent case must include every `frontendFilters[].pageStep`, `value`, and `label` in its `actions`. If those filters cannot be used, write `dataFiltersNotUsed: true` and the required `dataFiltersNotUsedReason`.

Keep enum codes and Chinese labels separate. If the stored code is `01` and the page shows `在职`, write `value: "01"` and `label: "在职"`. If the page submits a transformed value, record it in `pageValue`. The mapping is database field → request parameter → page display. `filterRows: 0` is a preflight blocker for a data-dependent case. For a date range, record the complete range, such as `{"field":"created_at","op":"between","value":["2026-11-01","2026-11-30"]}`.

## Record actual environment data semantics

An interface response of `200 + success=true` is not evidence that the page has matching business data. Distinguish a missing query match from a missing environment resource.

| Reason | Evidence |
|---|---|
| Missing snapshot, scope, or data | The actual query and `appliedFilter`, and a statement that the environment has no matching data. |
| Missing resource | The resource name and the probe or creation path. |

Do not conclude `环境无数据` from an empty response without recording the actual filter. A record with `环境无数据`, `不可造`, `缺写入口`, or `缺口径模板` must include `appliedFilter` and `query` in `evidence/data-probe.json`, for example `dw_snsh_dt='2026-12-01' and org_level='2'`. The preflight check reports an omission.

Record every `tried` action, including the write path, permissions, and data-template checks, in both `review/test-data.json` and `review/evidence/data-probe.json` where applicable.

## Confirm page and seed databases

When `dataSources` includes multiple targets, data must be seeded in the database the page actually reads. The plan stage resolves the service's effective data source and writes it to `review/evidence/runtime-config.json`. The artifact must contain the profile, host, port, database, and actual data source.

Inspect `application.yml`, `.yaml`, `.properties`, `application-{profile}.*`, `bootstrap.yml`, Spring Cloud profile configuration, `dynamic.datasource.master.url`, and `jdbc:` URLs. Record the actual `host`, `port`, and `database`, including values from `${VAR}` after resolution. ClickHouse commonly uses 8123 for HTTP and 9000 for native protocol. Do not mix targets because they share a host name.

## Declarative execution schema

`review/test-targets.json` declares `dataSources`. `review/test-data.json` declares each data item and its `execution` and `executionBudget`.

| Field | Requirement |
|---|---|
| `schemaVersion` / `managedBy` | Use `1` and `engine`. |
| `target` | Matches `dataSources[].id`. |
| `marker` | A column and prefix. The engine generates `AUTODEV-<feature>-<id>-<prefix>-<nonce>`. |
| `uniqueKey` | A SQL field list that includes the marker. |
| `locate` | The lookup operation. `minCount` defaults to 1. |
| `write` | The insert or HTTP write operation. |
| `verify` | The post-write query. `expectCount` defaults to `maxRows`. |
| `cleanup` | The delete or HTTP cleanup operation. |
| `limits` | `maxRows`, `maxAttempts` from 1 to 2, and `timeoutSeconds` no greater than 300. |

`executionBudget` limits `maxItems`, `maxTotalRows`, and `totalSeconds`, with defaults 10, 100, and 300. SQL `maxRows` must cover the inserted rows. HTTP permits one item.

The engine writes `review/evidence/data-plan.json`, `data-approval.json`, `data-execution.json`, and `data-runs/<runId>.json`. `verified`, `located`, and `cleaned` use the business states `已造` and `已定位` where applicable. Preflight matches `managedBy=engine` items to the current plan and requires current execution evidence.

## SQL (MySQL and ClickHouse)

`dataSources[].kind` is `mysql`, `clickhouse`, or `http`. A MySQL target covers MySQL, TDSQL, and MariaDB. Use the project JDBC dependency for `mysql` and `clickhouse`; do not rely on an unapproved native client. Credentials come from an environment variable or `BEE_ENC_COMMON_...`, never from plaintext. `dialect` is derived from `kind` unless explicitly written as `mysql` or `clickhouse`.

SQL operations are `sql.insert`, `sql.select`, and `sql.delete`. The operation may also be written under `mysql.insert`, `mysql.select`, and `mysql.delete` in `test-data.json`.

| Operation | MySQL | ClickHouse |
|---|---|---|
| String conversion | `CONVERT(0x.. USING utf8mb4)` | Use ClickHouse escaping. Do not use MySQL `CONVERT(0x..)`. |
| Equality | `BINARY col = BINARY val` when exact byte matching is required | `col = val`; ClickHouse String has no MySQL `BINARY` modifier. |
| Select | `SELECT JSON_OBJECT(...)` for JSON | `SELECT col AS alias,...` with the configured TabSeparated parser. |
| Insert | `INSERT INTO t (c1,c2) VALUES (...),(...)` | Use the configured ClickHouse insert operation. |
| Delete | `DELETE FROM t WHERE...` followed by `SELECT ROW_COUNT()` | Use `DELETE FROM t WHERE...`; record the count difference because ClickHouse has no `ROW_COUNT()`. |
| Aggregates | `COUNT`, `MIN`, and `MAX` are allowed | `COUNT`, `MIN`, and `MAX` are allowed. |

Every table must be in `allowTables`. `insert.columns` and `values` must include the marker. `select` may use `columns`, `aggregates`, `where`, `limit`, and `assertions`, with `COUNT`, `MIN`, and `MAX` aliases. A `where` reference is written as `{"eq":{"ref":"marker"}}`. Delete and verify filters must include the marker. DDL, UPDATE, UPSERT, arbitrary SQL, and out-of-scope tables are forbidden. `uniqueKey` is a declaration and does not create an index or constraint.
Use `dataSources[].passwordRef` as `{"env":"variable name"}` or `{"bee":"BEE_ENC_COMMON_xxx"}`. A configured `jdbcUrl` is evidence of the actual target. `clientPath` may identify a client executable, but the engine still checks the declared dependency and allow-list. Java targets use the project's Maven or Gradle dependency. Do not fall back to an untracked `clickhouse-client` invocation. TabSeparated `NULL` values are normalized to `None` by the parser. A target that cannot load the required Java dependency is `未执行` with its real reason.

### MySQL example

Save the following structures in `review/test-targets.json` and `review/test-data.json`. Cleanup uses `{"eq":{"ref":"marker"}}`.

`review/test-targets.json`:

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

`review/test-data.json`:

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
    "locate": {"kind": "sql.select", "table": "staff", "columns": ["id", "run_no"], "where": {"run_no": {"eq": {"ref": "marker"}}}, "minCount": 1},
    "write": {"kind": "sql.insert", "table": "staff", "columns": ["run_no", "name", "dept_id", "status"], "values": [[{"ref": "marker"}, "AUTODEV 员工", 10, "A"]]},
    "verify": {"kind": "sql.select", "table": "staff", "columns": ["id", "run_no", "dept_id", "status"], "where": {"run_no": {"eq": {"ref": "marker"}}}, "expectCount": 1, "assertions": [{"column": "dept_id", "equals": 10}, {"column": "status", "equals": "A"}]},
    "cleanup": {"kind": "sql.delete", "table": "staff", "where": {"run_no": {"eq": {"ref": "marker"}}}},
    "limits": {"maxRows": 1, "maxAttempts": 2, "timeoutSeconds": 10}
   }
  }
 ]
}
```

### ClickHouse example

Use `kind: "clickhouse"` and, when present, `dialect: "clickhouse"` in `review/test-targets.json`.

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

The ClickHouse `review/test-data.json` shape is the same as the MySQL example. It may use `frontendFilters: [{"field":"dept_id","value":10}]`, and the SQL values omit fields not present in the table.

ClickHouse `_all` tables are commonly `Distributed(...)` tables. A distributed table cannot use `ALTER ... DELETE` or the engine's lightweight `DELETE FROM ... WHERE ...` directly. Clean the base table on every shard. ClickHouse 23.3+ supports `DELETE FROM ... WHERE ...`, but cleanup still needs the marker and must record the count difference before and after because `ROW_COUNT()` is unavailable.

## HTTP execution

For `kind: "http"`, `dataSources[].baseUrl` is the target. `locate`, `write`, `verify`, and `cleanup` use request objects. The marker placeholder is `{{marker}}`.

```json
"execution": {
 "schemaVersion": 1, "managedBy": "engine",
 "target": "api", "marker": {"column": "name", "prefix": "user"},
 "request": {"url": "/api/users", "body": {"name": "{{marker}}", "status": "ACTIVE"}},
 "verify": {"url": "/api/users?name={{marker}}", "countPath": "total"},
 "cleanup": {"url": "/api/users?name={{marker}}"}
}
```

POST requires a 2xx result by default. `verify` must run before `cleanup`. Cleanup must identify the created resource and must not delete broadly. Every request uses `baseUrl`; request paths must be allow-listed.

- POST is allowed for writes. GET is allowed for locate and verify. DELETE is allowed for cleanup. Declare all methods in `allowMethods`.
- `path` and `pathTemplate` must be in `allowPaths`.
- Headers come from environment variables or `BEE_ENC_COMMON_...`, never plaintext.
- POST must declare `resourceIdPath`. Cleanup may use `pathTemplate: "/items/{resourceId}"` with the returned ID.
- GET uses `countPath` and JSON-path `assertions`.

`review/test-targets.json`:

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

`review/test-data.json`:

```json
{
 "executionBudget": {"maxItems": 1, "maxTotalRows": 1, "totalSeconds": 60},
 "data": [
  {
   "id": "D1",
   "name": "一条interface测试data",
   "how": "先按 marker 查询，未命中则 POST 并核验",
   "source": "api",
   "status": "",
   "reason": "",
   "frontendPage": "/staff/list",
   "frontendFilters": [{"field": "name", "value": "demo"}],
   "execution": {
    "schemaVersion": 1, "managedBy": "engine", "target": "api",
    "marker": {"column": "runNo", "prefix": "F1"},
    "locate": {"kind": "http.request", "method": "GET", "path": "/items", "query": {"runNo": {"ref": "marker"}, "name": "demo"}, "countPath": "/total", "expectStatus": 200, "minCount": 1},
    "write": {"kind": "http.request", "method": "POST", "path": "/items", "body": {"runNo": {"ref": "marker"}, "name": "demo"}, "expectStatus": 201, "resourceIdPath": "/data/id"},
    "verify": {"kind": "http.request", "method": "GET", "path": "/items", "query": {"runNo": {"ref": "marker"}, "name": "demo"}, "countPath": "/total", "expectStatus": 200, "expectCount": 1, "assertions": [{"path": "/data/0/name", "equals": "demo"}]},
    "cleanup": {"kind": "http.request", "method": "DELETE", "pathTemplate": "/items/{resourceId}", "expectStatus": 204},
    "limits": {"maxRows": 1, "maxAttempts": 2, "timeoutSeconds": 5}
   }
  }
 ]
}
```

## Failure handling

- Query before seeding. A matching row is `已定位` and requires `anchor`; only write when the query misses.
- New rows must carry the marker. Do not modify or delete existing rows or change DDL.
- Cleanup must stay inside the marker scope and finish with `remainingRows=0`; never broaden cleanup to make it pass.
- An unknown result must be recorded with `status` and `verify`. Write `已造` only after verification succeeds.
- A failed run is a real execution failure. Do not replace it with configuration or planning evidence.
- A `cleanup_failed` result records the cleanup command and reason. Inspect the remaining rows before deciding what to do.
- Do not exceed two attempts for `run` or `cleanup`. The workflow reference defines how the six business states and execution states are recorded.

DDL, table creation, UPDATE, UPSERT, arbitrary SQL, HTTP calls outside the allow-list, and CI-side data mutations are forbidden. Interface verification may use data-independent cases, but it must not invent business data evidence.

## Contract tokens that must remain exact

Data artifacts preserve the six-state values `只读查`, `已定位`, `已造`, `缺写入口`, `缺口径模板`, and `不可造·环境无数据`. User-facing test status values remain `通过`, `未通过`, `无法判定`, and `未执行`. Password material must use the `BEE_ENC_COMMON_` marker or an environment-variable reference.

When these references describe generated records, keep the exact tokens `通过`, `未通过`, `无法判定`, `未执行`, `只读查`, `已定位`, `已造`, `缺写入口`, `缺口径模板`, `不可造·环境无数据`, `BEE_ENC_COMMON_`, `测了什么`, `没测到什么`, `环境与前置`, and `结论`. Evidence schemas keep `requiresUserFeedback` and its user prompt fields unchanged.

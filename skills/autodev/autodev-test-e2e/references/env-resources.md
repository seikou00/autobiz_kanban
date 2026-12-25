# Shared environment resources and business data

Read this only during the environment and data stage for probing shared resources, preparing page data, and declarative seeding.

Path convention: `<plugin root>` and `<feature>` are placeholders and must be replaced with literal values before execution. `<plugin root>` is the plugin's literal absolute path with forward slashes, and the plugin root is two levels above this file. `<feature>` is the current feature name. **Do not use environment variables** such as `$PLUGIN_ROOT`, `$env:PLUGIN_ROOT`, or `$FEATURE_ID`. The host rejects commands containing environment expansion and reports `Command forbidden: unsupported or dynamic shell syntax`.

Upstream artifacts are `review/test-scope.json` and `review/test-targets.json`, produced by preparation. This stage writes `review/evidence/env-probe.json`, `review/test-data.json`, and `review/evidence/data-probe.json`.

## Shared environment resources

Use this for shared DDL, ES indexes, Kafka topics, or similar resources that application accounts cannot create and a pipeline must provision. Testcontainers-created resources are outside this flow.

Each `envResources` entry uses this shape:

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

- `probe.kind` supports `cmd` and `http`. ES can use `{"kind":"http","url":"http://es:9200/index","method":"HEAD"}`. HTTP probes allow only GET/HEAD, do not follow redirects, and keep the response body in memory solely for `contains`/`equals` comparison.
- `expect` supports `contains` by default, `notContains`, `equals`, and `exit0`.
- Credentials belong only in `probe.env`. Values with `BEE_ENC_COMMON_` are decrypted and injected by `beecrypt.py`. Plaintext and ciphertext must not enter command lines, artifacts, or reports.
- Do not write `ready` in the manifest. The only readiness source is `env-probe.json`. Missing probe, no probe, or a mismatched output means not ready.
- When a resource is not ready, ask the user to create it. Probe at most two more times and do not spin a third empty attempt. If it remains unavailable, mark related browser cases `无法判定`, unit tests `未执行`, and record them in `skipped-tests.json`.
- Do not mock resources, create them on the user's behalf, or report a false pass. Probe again after the resource is ready.

## Business data: locate before seed

An empty page does not prove that business data is absent. **Enumerate every scenario first**, including every dependent case in `browser-cases.json` and every passive affected page in `impact-analysis.json`. Give each scenario its own data ID and probe record. Finish each scenario in order. For declarative MySQL or HTTP seeding, configure `dataSources` and `execution` according to [Declarative data execution](data-execution.md) instead of writing engine evidence manually.

The following six states are business-data states shared by manual preparation and engine write-back. Engine run and cleanup state is recorded separately and does not add a seventh business state.

1. **只读查** — query the corresponding MySQL, ClickHouse, or ES with the real business semantics and record `query` and `rows`.
2. **已定位** — `rows>0`. Pin `expected` to a concrete dimension or row and write `anchor`.
3. **已造** — seed by default when no match exists. First inspect same-table insert precedents in Mapper, Repository, Service, XML, scripts, or tests. Write according to constraints and record `seed`, `marker`, and `cleanup`.
4. **缺写入口** — no usable write path remains after checking precedents. Write `tried` and `blockedBy:["code:missing-writer"]`.
5. **缺口径模板** — no trustworthy source exists for the field combination. Do not guess or concatenate values. Write `blockedBy:["code:missing-data-template"]`.
6. **不可造 / 环境无数据** — a write path exists but permission or channel is unavailable, or all write paths, permissions, and semantic templates were checked without data. Write `tried`. For an external resource block, also point to `env:<type>:<name>`. **Always record the actual backend filter semantics** in `appliedFilter` as described below.

`rows=0` is not a terminal state by itself. “The current Mapper is read-only” and “the repository has no interface, so this round does not write the business database” are not investigation attempts.

### Two artifacts

**One case maps to one independent data item.** Do not share `D1` across scenarios. List each item separately in the `data` arrays of both files and give each item its own query or seed record in `data-probe.json`.

`review/test-data.json`:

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

`review/evidence/data-probe.json`:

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

| Status | Required evidence |
|---|---|
| 已定位 | `query`, `rows>0`, `anchor` |
| 已造 | `query`, `rows`, `seed`, `marker`, `cleanup` |
| 缺写入口 | `query`, `rows:0`, `tried`, `code:missing-writer` |
| 缺口径模板 | `query`, `rows:0`, `tried`, `code:missing-data-template` |
| 不可造 | `query`, `tried`, plus `env:*` for a real resource block |
| 环境无数据 | `query`, `rows:0`, `tried` describing all three investigation classes, and `appliedFilter` describing the actual backend semantics |

`status` may use only the six values above. `tried` records actual actions and errors. A code gap must not be disguised as `envResources` or `env:*`.

**`appliedFilter` is required before writing “环境无数据”.**

An HTTP 200 with `success=true` and an empty list does not distinguish “the semantics did not match” from “the table has no data”. A different snapshot date or organization range may match the former. Only the latter is “环境无数据”. Therefore every record marked `环境无数据`, `不可造`, `缺写入口`, or `缺口径模板` must write `appliedFilter` in `data-probe.json`:

```json
"appliedFilter": "dw_snsh_dt=2026-12-01, org_level=2, prop_type=monthDay"
```

The concrete conditions may also be placed in the `query` text in `where ... = ...` form. If neither exists, the preflight check reports the omission.

### Page measurements (`pageRequest` / `filterOptions`)

These two fields prove which filters the page actually has and which values it submits. They prevent seeding filters that do not exist, enum codes the page never sends, or organizations invisible to the logged-in account.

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

| Field | Content | Checked by |
|---|---|---|
| `pageRequest.params` | Actual request parameters and **parameter values** sent by the page | Engine plan stage and preflight |
| `filterOptions` | Options the logged-in user can **see**, in the form `parameter name → [{value,label}]` | Engine plan stage and preflight |

- A parameter missing from `params` means the page has no such filter. Seeding by it cannot match.
- A value outside the set in `params` or `filterOptions` cannot match the page.
- A `label` that disagrees with the label for the value in `filterOptions` means the enum code and Chinese label do not match.

“Visible options” are the logged-in user's data scope. An organization absent from that dropdown cannot be found by the page even when engine verification succeeds, because the engine queried that row directly.

### The seed database must be the page's database

The plugin compares the service's effective runtime data source from `review/evidence/runtime-config.json`, falling back to `jdbc:*://host:port/db` in backend repository configuration, with every `dataSources` entry in `test-targets.json` by host, port, and database name. A mismatch fails the plan stage. If configuration is absent from the repository or variables cannot be resolved, the plugin warns instead of blocking.

### Keep execution state separate from the six business states

A manual data item may omit `execution` and is still written by the agent to `test-data.json` and `data-probe.json` using the table above. For `managedBy=engine`, the engine writes the six business states. Execution facts come only from these artifacts:

| Artifact | Content |
|---|---|
| `review/evidence/data-plan.json` | Current plan, target, marker, budget, and `planHash` |
| `review/evidence/data-approval.json` | Independent seed/cleanup approval, consumption, and invalidation records |
| `review/evidence/data-execution.json` | Summary of the current run's `status` and `cleanupState` |
| `review/evidence/data-runs/<runId>.json` | Per-item status, attempt count, verified row count, and cleanup details |

`preflight` must match engine items to the current plan and verify their execution and verification evidence. The old manual flow does not require these files. Approval boundaries, complete fields, and failure recovery for seeding and cleanup are in [Declarative data execution](data-execution.md).

## Shared database and warehouse discipline

- Add only rows with unique markers. Do not modify or delete existing rows, create/drop tables, or change DDL.
- `cleanup` must be precise. Record deleted rows and require `remainingRows=0` for engine cleanup.
- For wide warehouse tables, copy dimension templates from existing rows or code constants with the same semantics. Confirm snapshot date, statistics date, and organization dimensions are coherent.
- ClickHouse `_all` distributed tables usually cannot mutate directly. Clean the base table across every shard.
- When dates are derived by the backend, confirm the derivation source before trying dates.

A test independent of business data may use `data:""`, `dataIndependent:true`, and `dataNote`, but must still explain why data is unnecessary.

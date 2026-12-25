# Preparation, test targets, and scope

This reference covers only the `test.prepare` stage (`test_in_progress` → `test_prepare_done`).

> Path convention. `<plugin root>` and `<feature>` are placeholders. Replace them with literal values before execution. `<plugin root>` is the plugin's literal absolute path using forward slashes, and the plugin root is two levels above this file. `<feature>` is the current feature name. **Do not use environment variables** such as `$PLUGIN_ROOT`, `$env:PLUGIN_ROOT`, or `$FEATURE_ID`. The host rejects environment expansion with `Command forbidden: unsupported or dynamic shell syntax`.

## Scope preparation

```bash
python "<plugin root>/hooks/prepare_test.py" --feature "<feature>" --stage scope \
  --backend "<backend absolute path>" --frontend "<frontend absolute path>"
python "<plugin root>/hooks/preflight_check.py" --feature "<feature>" --stage scope
```

Each command must be issued independently. Do not use `cd <directory> &&`, command substitution, or `2>&1 | tail`. The host rejects dynamic shell syntax. See `<plugin root>/skills/references/command-execution.md`.

`--stage scope` collects candidate repositories, context paths, scope, pages, environment (`env-probe.json`), plan information, and the selected `testNodes`. It also generates `browser-cases.json`, `browser-script-plan.json`, and `browser-script-draft.spec.ts`. The `test.e2e` node may also generate these through `prepare_e2e.py` or `prepare_test.py --stage e2e`. The default `--stage all` runs every preparation stage and may start services.

| Artifact | Purpose |
|---|---|
| `review/test-targets.json` | Confirmed test targets and detected fields. |
| `review/test-scope.json` | Modules, files, commands, `untested`, `commandGap`, `regressionHints`, `junitDiscovery`, `depth`, and `testNodes`. |
| `review/impact-analysis.json` | Interfaces, pages, routes, affected pages, and candidates. |
| `review/test-plan.md` | The five-section plan skeleton and the selected scope. |
| `review/evidence/env-probe.json` | Environment results read by `test.runtime` and `test.e2e`. |
| `review/prepare-gaps.json` | Scope gaps visible to the user, including `test-nodes` gaps. |
| `review/browser-cases.json` / `browser-script-*` | Generated browser cases and script artifacts. `prepare_e2e.py` creates the skeleton for `test.e2e`. |

Generated artifacts are preserved by default. Use `--refresh` to regenerate them.

```bash
python "<plugin root>/hooks/test_scope.py" --feature "<feature>"
python "<plugin root>/hooks/impact_analysis.py" --feature "<feature>"
python "<plugin root>/hooks/test_plan.py" --feature "<feature>"
```

Use `write_artifact.py` for a JSON skeleton.

```bash
python "<plugin root>/hooks/write_artifact.py" --feature "<feature>" \
  --path review/browser-cases.json --from /tmp/cases.json
```

`--path` is relative to the feature directory. `--stdin` and `--text` are also supported. Do not place generated artifacts in the repository root.

### Preparation gaps

Record each gap with its path, actual start or commit, environment, data, and the affected command in `prepare-gaps.json`. A `test-nodes` gap explains which `nodes` field is missing and includes `test.e2e`, `test.review`, `options`, `description`, and `customOption.schema` when applicable. Supported options include version regression testing (`skip-ab`), extra coverage (`extra-coverage`), and extra effectiveness (`extra-effectiveness`, which requires `test.runtime.ab=required`). Use `ask-user-question.md` to ask the user for a test depth of `light`, `standard`, or `deep`, then write the selected `testNodes` to `review/test-context.json`.

The generated command and selected scope must appear in `test-plan.md`. Its summary must include `测了什么`.

## User-owned test context

The user provides the runtime details that an agent cannot safely infer. This includes tokens, login, service startup, environment, data, and requirement context. The preparation stage must turn those details into artifacts.

Write `review/test-context.json` in the feature directory.

```json
{
 "schemaVersion": 1,
 "recordedAt": "2026-12-08T19:40:00",
 "backend": {
  "baseUrl": "http://localhost:8080",
  "auth": {
   "type": "gateway-hmac",
   "howToGet": "测试account由host登录，凭据仅从environment变量注入",
   "signature": {
    "algorithm": "SM3-HMAC",
    "keySource": "env:SIGNING_KEY",
    "timestamp": "header:timestamp",
    "nonce": "header:nonce"
   },
   "headersFromEnv": {"Authorization": "TEST_AUTH_TOKEN"}
  }
 },
 "frontend": {"baseUrl": "http://localhost:5173"},
 "notes": [
  "签名密钥在网关侧configuration，前端只带 timestamp/nonce，服务端不校验request体签名"
 ]
}
```

The selected test depth is a user decision. Record `light`, `standard`, or `deep` in `testNodes`. The selection controls `test.prepare` and `dev.test`, whether `test.e2e` and `test.review` are enabled or skipped with a reason, whether `test.runtime` AB is enabled, skipped, or required, and any `options.dev.test.extraEvidence`. Ask through `<plugin root>/skills/references/ask-user-question.md` when the `test-nodes` gap requires a decision. `depth` is a data field and must be written, not inferred from a confirmation.

`prepare_test.py` snapshots `testNodes` and `depth` in `test-scope.json`. A user selection is recorded with `source=default` only when it is the actual default. Do not silently select a missing node. Explain the gap in `prepare-gaps.json` and record the custom option schema if the user chooses one.

Use the artifact writer to avoid BOM and encoding issues.

```bash
python "<plugin root>/hooks/write_artifact.py" --feature "<feature>" \
  --path review/test-context.json --stdin
```

The following rules apply.

- Record user-provided details exactly and mark `detected` values for user confirmation.
- Write `depth` to `test-context.json`. Do not treat an earlier confirmation, coverage setting, or default as a substitute.
- Record real paths, commands, tokens, environment values, and fields. Do not invent them.
- `backend`, `frontend`, and `browser` fields must agree with `review/test-targets.json`, including `auth.signature.algorithm`.
- `notes` is explanatory context, not authority for authentication. `auth.signature` is authoritative when it disagrees with `notes`.
- The user owns environment and service facts. The agent must record the path and evidence rather than fabricate a value.

### `test-targets.json`

| | `review/test-context.json` | `review/test-targets.json` |
|---|---|---|
| Owner | User input | Agent's preparation plus confirmation of detected values |
| Write phase | Agent during preparation | Preparation and runtime stages |
| Content | User paths, commands, credentials, and scope | Detected targets, service results, and probe evidence |

`prepare_test.py` merges `test-targets.json` from user context and detected targets. The merge must cover the targets the user confirmed. A detected field is a candidate until confirmed. Merge `auth.signature` and `auth.headersFromEnv` by key, with the user-confirmed value taking precedence. Do not ask the user to reconfirm a value that is already present in `backend.auth`, `backend.auth.signature`, or `backend.baseUrl`.

`--backend` and `--frontend` must be absolute existing paths. The command must not infer a different path from the current working directory.

## Parallel preparation

`test.prepare` uses `agentMode: "multi"`. `prepare_test.py --stage scope` may run three independent workers such as `Explore`, but the output must be one deterministic set of artifacts.

| Worker | Reads | Returns |
|---|---|---|
| scope | `test-scope.json`, `impact-analysis.json`, and the diff | Modules, files, commands, and scope gaps. |
| user-visible | PRD, `impact-analysis.json`, and the diff | Pages, routes, UI output, and a browser decision or generated cases. |
| environment/data | `test-targets.json`, `env-probe.json`, and `data-probe.json` | Resources, markers, and data requirements. |

Workers must not execute `prepare_test.py`, start services, perform cleanup, or mutate shared artifacts. They record evidence and conclusions. The agent that owns preparation checks every returned path and file.

Write `review/evidence/parallel-preparation.json`.

```json
{
 "schemaVersion": 1,
 "fallback": false,
 "tasks": [
  {
   "id": "backend-impact",
   "status": "completed",
   "durationSeconds": 0,
   "summary": "",
   "adopted": true,
   "reason": ""
  }
 ]
}
```

Use `null` only when a worker truly has no result. Do not invent a successful result to hide a failed worker.

## Complete test context example

The context must identify real paths, launch commands, authentication, browser requirements, code revision, environment, and build or coverage commands.

```json
{
 "backend": {
  "path": "D:\\work\\backend",
  "launch": "java -jar target/app.jar",
  "baseUrl": "http://localhost:8080",
  "auth": {
   "enabled": true,
   "type": "jwt",
   "howToGet": "Factory 造user后动态登录；不硬编码 token"
  }
 },
 "frontend": {
  "path": "D:\\work\\frontend",
  "launch": "npm run dev",
  "baseUrl": "http://localhost:5173"
 },
 "browser": {
  "enabled": true,
  "userVisibleOutput": true,
  "manualLogin": true,
  "note": "后端返回的话术会展示，必须浏览器verification"
 },
 "codeRef": {"branch": "feature/staff-export", "commit": "abc1234"},
 "envName": "测试environment A",
 "buildCommands": ["mvn -q -DskipTests package"],
 "coverageCommands": []
}
```

- `launch` must include the required JVM, profile, configuration, and context path. Verify `baseUrl` against the running service.
- Authentication must use the declared token or the declared timestamp/nonce flow. Never guess a token.
- If `auth` is empty, write `"enabled": false`. If authentication is configured, record the actual fields such as `algorithm`, `keySource`, `timestamp`, `nonce`, and `headersFromEnv`.
- `headersFromEnv` names environment variables. A frontend proxy is a candidate until the user confirms it. Record `frontend.proxy={"confirmed":true,"target":"...","prefix":"/api"}` only after confirmation.
- `userVisibleOutput` belongs under `browser`. Set it when a response field or backend wording is displayed on the page. If no visible output exists, write the actual reason and set `browser.enabled=false` only when the browser check is genuinely unnecessary.

### Merge `test-context.json`

`codeRef`, `envName`, and `envResources` are environment facts. Merge them into `review/test-context.json` and `test-targets.json` without losing user-provided values.

- `codeRef` and `envName` cover the corresponding target fields.
- `envResources` is merged with the user's environment resources. The user's confirmed resources take precedence.
- The merge must cover every target selected by the user.

## Missing repositories and services

`--backend` and `--frontend` paths must be real directories.

- If a repository is absent (`backend.repoUnavailable` or `frontend.repoUnavailable`), `prepare_test.py` exits 1 and records the missing path.
- If a repository, service, or version-regression test is unavailable, record `未执行` with `code:repo-unavailable` and the orchestration reason in the gap.
- `blockedClasses.browserTest` is `未执行` with the same reason.
- Never convert an unavailable test to `通过`.

For each executed command, record the path, the user or agent that ran it, the command and exit code, the artifact, and the execution result.

### `affectedPages`

`review/impact-analysis.json` `frontend.affectedPages[]` describes every impacted page.

| Field | Meaning |
|---|---|
| `page` | Page path, with `name` when available. |
| `menu` | Menu path, with `menuPath` when available. |
| `route` | Independent route. |
| `apis` | Interfaces used by the page and their impact. |

`name` and `menuPath` are required when available. Preflight checks that every page has a page path and menu path.

### Service artifact configuration

Record service start and configuration in the test context.

```json
{
 "backend": {
  "path": "D:\\work\\backend",
  "build": "mvn -q -DskipTests package",
  "buildArtifacts": ["target/app.jar"],
  "launch": "mvn spring-boot:run",
  "launchFromArtifact": "java -jar {artifact}",
  "baseUrl": "http://localhost:8080"
 }
}
```

- Every `buildArtifacts` entry must exist after the build. A missing path is an immediate failure.
- `launchFromArtifact` may use `{artifact}`, `{artifact0}`, and `{artifact1}` placeholders.
- On Windows classpath issues, `launch` may use `mvn spring-boot:run -Dspring-boot.run.fork=false` only for Spring Boot 2.x. `--set` may provide `spring-boot.run.arguments` or `jvmArguments`. `baseUrl` must match the running service and must be recorded in `review/evidence/runtime-config.json`.
- The code fingerprint includes command, artifact, and configuration evidence. Do not modify them after verification without rerunning the required checks.
- Write build evidence to `review/evidence/build-artifacts.json` and cache files under `review/evidence/build-cache/`.
- Version-regression tests use the current source. A worktree is valid only when its artifact is present and the artifact check passes with `--skip-build`.

Before starting a service, verify the real JAR under `target/`. For Spring Boot, resolve the parent `artifactId`, `finalName`, and version to the actual artifact. A `target/bee-starter-parent.jar` must not be confused with the application JAR such as `target/focusone-0.0.1-SNAPSHOT.jar`. If the real JAR disagrees with `backend.buildArtifacts` or `backend.launchFromArtifact`, update the context and rerun `run_test_pipeline.py` and `ab_compare.py`.

### `skipTests` and zero-test commands

A POM containing `<skipTests>true</skipTests>`, `<maven.test.skip>`, or a Surefire `<skip>` can make `mvn test` report `BUILD SUCCESS` with zero cases.

- Record the zero-case command in `review/test-scope.json` under `testsDisabled` and `commandGap`.
- Do not treat `skipTests` as coverage. A test command must override it with `-DskipTests=false` when appropriate.
- A zero-test command is `未执行`, never `通过`.

## Test-plan skeleton

```markdown
# 本次测试方案

## 测什么
- 模块、对应测试文件、建议命令
- 无对应测试的改动：补测或明确未测

## 判定标准
- 每个目标端点 happy/error path、Schema、写接口落库对账
- 本次业务改动的具体通过标准

## 明确不测（及原因）
- 无

## 回归范围
- 公共代码影响哪些依赖模块，为什么扩大或不扩大

## 阻塞项
- 资源、权限、数据或服务问题；谁来解决
```

`test_scope.py` writes `regressionHints`. Use it to identify affected utility, entity, common, DTO, and configuration dependencies. Do not draw conclusions from a hint without checking the repository.

## Test foundation dependencies

For application, interface, or database tests, use `<plugin root>/skills/autodev/autodev-test-prepare/references/setup.md` for dependencies and the directory skeleton. `TestBase`, `api()`, `jdbc()`, and `cleanDatabase()` belong to the verification stage. See `<plugin root>/skills/autodev/autodev-test-verify/references/test-base.md`.

## Contract tokens that must remain exact

Generated test summaries keep the headings `测了什么`, `没测到什么`, `环境与前置`, and `结论`. Produced records retain the status values `通过`, `未通过`, `无法判定`, and `未执行`.

When these references describe generated records, keep the exact tokens `通过`, `未通过`, `无法判定`, `未执行`, `只读查`, `已定位`, `已造`, `缺写入口`, `缺口径模板`, `不可造·环境无数据`, `BEE_ENC_COMMON_`, `测了什么`, `没测到什么`, `环境与前置`, and `结论`. Evidence schemas keep `requiresUserFeedback` and its user prompt fields unchanged.

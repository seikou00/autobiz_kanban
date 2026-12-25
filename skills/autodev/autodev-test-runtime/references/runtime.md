# Services, targeted tests, version regression, and budget

> Path convention. `<plugin root>` and `<feature>` are placeholders. Replace them with literal values before execution. `<plugin root>` is the plugin's literal absolute path using forward slashes, and the plugin root is two levels above this file. `<feature>` is the current feature name. **Do not use environment variables** such as `$PLUGIN_ROOT`, `$env:PLUGIN_ROOT`, or `$FEATURE_ID`. The host rejects environment expansion with `Command forbidden: unsupported or dynamic shell syntax`.

This reference covers service startup, targeted test execution, version-regression tests, and runtime evidence.

## Service hosting

Use only `<plugin root>/hooks/start_service.py` to start backend and frontend services. Do not start unregistered background processes with `bash &`, `java -jar`, or `npm run dev`, and do not use an infinite loop.

```bash
python "<plugin root>/hooks/start_service.py" --feature "<feature>" \
  --name backend --cwd "<backend absolute path>" --wait-url "http://localhost:8080" \
  -- java -jar target/app.jar

python "<plugin root>/hooks/start_service.py" --feature "<feature>" \
  --name frontend --cwd "<frontend absolute path>" --wait-url "http://localhost:5173" \
  -- npm run dev
```

Confirm that the port is listening and the health request succeeds. The script can restart its own stopped process, but it cannot stop services started outside the plugin.

### Port and proxy alignment

Before startup, preflight compares `launch`, `baseUrl`, and proxy targets. Compare a proxy only when it points to this backend. Its host must be the backend service (`localhost` or `127.0.0.1`) and its port must match `backend.baseUrl`. A context path such as `/wmlogproxyui` is excluded from the port comparison.

Use `review/evidence/proxy-port-alignment.json` `scannerFacts` as evidence. If a proxy intentionally targets another local service, record it in `review/test-targets.json` with a reason.

```json
{
 "proxyExclusions": [
  {"target": "http://127.0.0.1:9999", "port": 9999,
   "reason": "这条代理指向本地另一个服务，与本后端无关"}
 ]
}
```

Every exclusion requires a reason. Do not use an exclusion to hide a target that should match the backend.

Use repeatable `--set` arguments for startup configuration.

```bash
python "<plugin root>/hooks/start_service.py" --feature "<feature>" \
  --name backend --cwd "<backend absolute path>" --wait-url "http://localhost:18091" \
  --set server.port=18091 --set spring.profiles.active=dev \
  -- mvn spring-boot:run -pl ruoyi-admin
```

Record the `--set` values and the actual command. For Spring Boot `mvn spring-boot:run`, use `spring-boot.run.jvmArguments` for JVM options and `spring-boot.run.arguments` for application arguments such as `--k=v`. For an executable JAR, use JVM `-Dserver.port=...` before `-jar`. Do not put `-Dserver.port=...` after `mvn spring-boot:run`. `--wait-url` must cover the context path.

Do not combine `-Dspring-boot.run.fork=false` with `jvmArguments`. Fork-disabled mode ignores JVM arguments. Use `spring-boot.run.jvmArguments` with the normal forked mode and explain any memory option such as `-Xmx512m`.

Repository inspection marks only evidenced Spring Boot launch forms as supported. A generic `java -jar` or web server is `unknown` unless its readiness is proven. A `--set server.port` value must be reflected in the spawned process arguments or environment. A wait URL alone is not proof.

### Runtime configuration

After the service is ready, write the configuration actually in use to `review/evidence/runtime-config.json`, including profile, base URL, host, port, database, and data source. All later steps use this artifact. Do not fall back silently to `application.yml` when a profile-specific artifact exists. If the artifact is missing, record that the service is down or configuration evidence was not written and use repository configuration only as a clearly marked fallback.

### Startup results

| Result | Meaning and evidence |
|---|---|
| `ready` | The URL responds over HTTP and health probes stay stable. A 404 or 401 may still mean the service is alive and the route or auth is wrong. |
| `unstable` | The port listens but requests time out or do not respond. Record the dependency or service timeout. |
| `timeout` | The process remains alive but the URL is unreachable. Check CLI exit code, context path, and `baseUrl`, then use `stop_services.py --name <name> --force`. |
| `dead` | The process exited. Record `review/logs/service-<name>.log` and `spawnNotes`. |

A timeout is not a successful run. Check the service after up to 600 seconds where the stage permits, and keep logs UTF-8. On Windows, use `--no-popup` when a visible popup would interfere with the runner. Read legacy GB18030 output only when the command explicitly requires it.

```bash
python "<plugin root>/hooks/check_service.py" --feature "<feature>"
```

If the service is `hung`, do not keep adding requests. Restart it directly. A refused connection and a listening process with request timeouts are distinct conditions.

### Windows error 206

`CreateProcess error=206` indicates an overlong command or classpath. Use `mvn -q -DskipTests package` and an executable JAR where possible. For Spring Boot 2.x, retry once with `-Dspring-boot.run.fork=false`. For Spring Boot 3.x, use `java -jar` because the property was removed. Keep fork and JVM arguments in their correct fields.

### Temporary configuration and authentication

Never disable signing or authentication permanently. Obtain explicit user authorization before a temporary change and restore it with the hook. Do not edit a file and then use `git checkout HEAD -- <configuration>` to undo it.

```bash
python "<plugin root>/hooks/temporary_config.py" apply --feature "<feature>" \
  --file <config> --new-content-file <temporary content file> \
  --approved-by "<真实user>" --reason "<reason>"
python "<plugin root>/hooks/temporary_config.py" restore --feature "<feature>"
```

- `apply` snapshots the workspace file in `beforeSha256`. If the workspace already differs from HEAD, record `beforeDiffersFromHead=true`.
- If the file was manually edited, register the existing version first with `--before-file <file>`. Never overwrite a user edit with HEAD content.
- `restore` writes the snapshot and records `restoredSha256`. If the file changed after the temporary edit, report `user-modified-after-temporary-change` and reconcile through `--reconciled <configuration>=<mergefile>`.
- Record `review/temporary-config.json` fields `authorized`, `approvedBy`, `approvedAt`, `reason`, `status`, and `changes`. `evidence_check.py` verifies the file SHA-256 and checks `active`, `restore_failed`, `restoredSha256`, and `afterSha256`.
- `git checkout HEAD -- <configuration>` is forbidden. It can hide a 401 caused by stale configuration and destroy user changes. Credentials belong in environment variables only.

### Keeping and stopping services

```bash
python "<plugin root>/hooks/touch_services.py" --feature "<feature>" --note "浏览器第 2 组用例"
python "<plugin root>/hooks/stop_services.py" --feature "<feature>" --name backend --force
```

Keep services alive while testing is incomplete. Stop them at `test_done` through the stop hook. `preflight_check.py --finish` requires the service status to be stopped, not running. The correct order is service startup → tests or version regression → cleanup → `preflight_check.py --finish` with exit code 0 → stop services when the finish contract requires it. User-completed manual steps cannot authorize the agent to stop a service.

The default service TTL is 60 minutes and a stage may use 240 minutes. Use `--ttl-minutes` or a hard TTL when justified. Long tests need both `start_service.py --hard-ttl-minutes 480` and periodic `touch_services.py`. A service with an unhealthy check must be stopped and diagnosed. `--name`, `--force`, and `--reason` must be retained in stop evidence. Testcontainers owns its own processes and is outside this stop flow. Record service status, timestamps, and log paths in `review/SERVICE_LOG.md` and `processes.json`.

Do not use `taskkill` or manual process deletion. Use the process registry and the stop hook.

## Runtime pipeline

```bash
python "<plugin root>/hooks/run_test_pipeline.py" --feature "<feature>" \
  --compile --budget 5400 --segment-seconds 1800
```

The pipeline reads `test-targets.json` and `test-scope.json`, generates `review/evidence/runtime-plan.json`, executes the plan, writes `runtime-result.json`, `runtime-state.json`, and `runtime-run.json`, and records its status.

- `--segment-seconds` defaults to 1800. Exit code `2` means pause and requires `--resume`. Exit code `0` completes the pipeline. Exit code `1` is a failed run. `--resume` inherits `elapsedSeconds` and `budgetInheritedSeconds`. Use `--reset-budget` only when the contract permits it. Preflight checks `elapsedSeconds`.
- The default pipeline uses the declared service configuration. If the service is unavailable, record the service failure instead of inventing a pass.
- Parallel tests may write one JUnit file per segment such as `unit-test-<segment>.json`; the pipeline merges them into `unit-test.json`. Use `--serial-tests` when isolation requires it.
- A ready service and a valid artifact are required before `run_tests.py` starts.
- Version-regression tests use the declared artifact by default. Do not start a regression service from the source tree when the contract requires the built artifact.
- Default timeouts are 1200 seconds for compile, 600 for service, 1800 for unit tests, 1800 for E2E, 900 for version regression, and 5400 for the complete execution. `--test-timeout` and `--test-budget` must stay within the plan. Write the effective timeout to `test-scope.json` and use `--reset-budget` only when the feature contract allows it.
- `buildArtifacts` and `launchFromArtifact` are part of the code fingerprint. A service and regression worktree must use the recorded artifact. `AUTOBIZ_BUILD_CACHE=local` is a feature-level cache setting, not a replacement for artifact evidence.
- `--dry-run` generates the plan without executing. `--serial-services`, `--serial-compile`, `--no-ab-parallel`, `--serial-ab-start`, and `--no-ab` control scheduling.
- If `test.runtime.ab=skipped`, write it to `test-scope.json.testNodes.options.test.runtime`, pass `--no-ab`, and include `ab_compare.py` evidence. If `ab=required`, deep mode or `dev.test.extraEvidence` must produce `differential-test.json`.
- When execution changes, resume the pipeline. Do not switch to a Skill or `dev.test` to bypass exit code `2`.
- `runtime-run.json`, `runtime-state.json`, and `runtime-result.json` distinguish completed, paused, and interrupted states. Use `cleanup_test_pipeline.py` for an interrupted run.
- The E2E DAG owns its E2E service. Use the E2E finish check before stopping that service.

## Targeted unit-test execution

The stage checks imports, `pom.xml` dependencies, reactor modules, and test discovery.

- Java tests normally live under `src/test` and use `*Test.java`.
- Check the POM parent and XML dependencies. Do not infer a JUnit provider from a filename.
- JUnit 4 requires the Vintage provider. `junit:junit` with `Tests run: 0` and `BUILD SUCCESS` is not proof. Confirm the `maven-surefire-plugin` platform provider or record `unknown`.
- JUnit 5 requires Jupiter and a compatible Surefire provider.
- Run module tests with `mvn ... test`, a reactor with `-pl <module> -am`, or a directory POM with `-f <directory>/pom.xml`.
- Record discovery, provider, and gaps in `junitDiscovery` and `test-plan.md`. A zero-test command cannot be `通过`.

```bash
# Use the recommended command from test-scope.json and compile when required.
python "<plugin root>/hooks/run_tests.py" --feature "<feature>" --compile --budget 5400

# A custom command may be repeated.
python "<plugin root>/hooks/run_tests.py" --feature "<feature>" \
  --test-cmd "mvn -q -pl app -am test -Dtest=StaffTest"

# Rerun only classes that failed or errored last time.
python "<plugin root>/hooks/run_tests.py" --feature "<feature>" --only-failed
```

Merge JUnit XML into `review/evidence/unit-test.junit.xml`, write `unit-test.json`, write compile output to `compile.txt`, and put logs under `review/logs/`.

Do not use shell chains or redirection in the test command. Keep target files under the declared workspace and Maven cache. Use `-am` for required reactor dependencies. The default test budget is 5400 seconds, and timeout or skipped cases must be recorded in `skipped-tests.json`. Preserve exit code, failure, error, and skipped counts. A selected `-Dtest=` value may be an FQCN or `Class#method`, but it must not silently broaden or narrow the command. Record `silentSkips` and `silentSkipNote` when the test runner selects no cases. A failed, timed-out, or zero-case run is not `通过`. Keep command output UTF-8 unless the tool explicitly declares another encoding.

## Timeline steps

Record service, data, browser, and code steps with `record_step.py`.

```bash
python "<plugin root>/hooks/record_step.py" --feature "<feature>" \
  --step "等user登录" --phase wait --seconds 180 --detail "completed manually by the user登录"

python "<plugin root>/hooks/record_step.py" --feature "<feature>" \
  --step "造数:员工基础data" --phase data --start
# Work here.
python "<plugin root>/hooks/record_step.py" --feature "<feature>" \
  --step "造数:员工基础data" --phase data --end --status ok
```

`--phase` accepts `wait`, `data`, `e2e`, `service`, or `code`. Record the start and end in `timeline.json` and `review/TIMELINE.md`. An unexecuted step must be `未执行` with a reason and zero duration.

## Version regression tests

Use real interfaces from `impact-analysis.json` and write `review/ab-cases.json`.

```json
{
 "baseUrl": "http://localhost:18090",
 "cases": [{
  "name": "人员分页第 2 页",
  "method": "GET",
  "path": "/api/staff/page?pageNo=2&size=10",
  "headers": {},
  "body": null,
  "expectStatus": 200,
  "repeat": 3,
  "mutating": false,
  "ignoreFields": ["timestamp", "traceId", "requestId"]
 }]
}
```

```bash
python "<plugin root>/hooks/ab_compare.py" --feature "<feature>"
```

The command starts a HEAD worktree and `backend-ab-old` / `backend-ab-new`, sends each request, and writes `review/evidence/differential-test.json`. A version-regression failure blocks the dependent follow-up.

Ports must be in `1–65535`. Java services use `8080~8099`. Check TCP readiness, current worktree and artifact, command working directory, and service logs. A missing or failed service, directory, artifact, or worktree blocks the regression.

- Use `--old-port` and `--new-port` only in `8080~8099` for Java or Spring Boot. A port outside that range is a failed setup with a recorded reason.
- Node services use their declared `PORT` or `SERVER_PORT`. Do not assume the Java range for Node.
- If the environment or interface is unavailable, write `blockedClasses.abCompare` in `review/evidence/skipped-tests.json` with the real reason and `blockedBy`. Add an `not-applicable.json` only when the contract explicitly requires it.
- Each skipped case belongs in `differential-test.json` `skippedCases` with its `name` and reason.
- Read-only probes use `probe:true` and `readOnly:true`. Mutating interfaces require `mutating:true`, explicit user approval, an impact description, and a cleanup plan. The script does not replace authorization.
- Do not select a POST or other write interface as a read-only probe. Such a case must be `mutating:true`; otherwise the early probe fails and the follow-up is blocked.
The probe classification is `early-probe`. A read-only POST must have both `probe:true` and `readOnly:true`; a POST with neither is skipped rather than guessed. `allowEmptyResult` is the explicit exception for a valid empty response. `allowUnverifiedFilterValues` and `allowUnverifiedFilterValuesReason` are required when the page filter cannot be verified. Use `incompleteCases` for any case that lacks a request, expected status, or business-data evidence.
- Spring `server.port` is set through `--set` or the declared command. For a failed launch, record the command and reason rather than retrying with an untracked flag.
- Configuration files such as `application*.yml` and `*.properties` must be in the baseline or recorded in `uncommittedConfigNotInBaseline`. A configuration that causes 401 or changes data semantics is a setup issue, not a business result.
- `backend.path` is the reactor root. The command's `cwd` must be the worktree directory. `java -jar` must point to the actual JAR. `--skip-build` is valid only after the artifact check passes.
- `services.start` records PID, readiness, and cleanup. A timeout or unhealthy service must be stopped. `services.stop` records its result. A complete run with exit code 0 requires a successful stop and worktree cleanup.
- `expectStatus` and response-body assertions are part of the case. Any incomplete case makes the outcome incomplete, even if the command exits 0.
- A zero-result response needs data evidence. If it is expected because a default filter has no data, write `allowEmptyResult: true` and the reason. Do not silently treat a page with the wrong default filter as a pass.
- `preflight.check_ab_cases_against_probe` compares each case path and request body with `pageRequest.path` and the recorded filter options. Data-dependent cases must have `frontendFilters` with status `已造` or `已定位` and a data probe that verifies them. When a filter value is genuinely unavailable, write `allowUnverifiedFilterValues: true` and a required reason.
- `ab_compare.py` may exit 0 with an empty comparison. `preflight_check.py --finish` still requires the comparison artifact and a truthful `passed` result. A `bothEmpty` result requires `allowEmptyResult:true`.
- Remove version-regression worktrees after the run with `git worktree prune` and the approved cleanup. Do not leave `.autobiz-ab-*` directories.
- Remove volatile fields such as timestamps and trace IDs recursively with `ignoreFields`. A `diffs` entry is a business difference. `timing.slower` is a relative latency regression and is not a load-test conclusion.

When a gate-required class cannot run, record the actual reason.

| Condition | Artifact | `blockedBy` |
|---|---|---|
| Environment resource unavailable | `blockedClasses.<gate category>` | `env:<type>:<name>` |
| Missing write path or data template | The corresponding blocked class | `code:missing-writer` or `code:missing-data-template` |
| Dependency node failed | The dependent class | `code:dependency-failed` |
| Budget exhausted | The skipped class | `code:budget-exceeded` |
| Version regression not run this round | `blockedClasses.abCompare` | The recorded reason |

Gate categories `compile`, `unitTest`, `e2eTest`, and `runtimeCheck` must use `blockedBy: absentInRepo` when the required artifact is absent from the repository. `abCompare` and `browserTest` are gate-required classes and must have an explicit reason when `未执行`.

## Contract tokens that must remain exact

Runtime evidence keeps the status values `通过`, `未通过`, `无法判定`, and `未执行`. Data handoffs retain `只读查`, `已定位`, and `已造`, plus the unresolved states `缺写入口`, `缺口径模板`, and `不可造·环境无数据`.

When these references describe generated records, keep the exact tokens `通过`, `未通过`, `无法判定`, `未执行`, `只读查`, `已定位`, `已造`, `缺写入口`, `缺口径模板`, `不可造·环境无数据`, `BEE_ENC_COMMON_`, `测了什么`, `没测到什么`, `环境与前置`, and `结论`. Evidence schemas keep `requiresUserFeedback` and its user prompt fields unchanged.

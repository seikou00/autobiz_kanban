---
name: autodev-test-runtime
description: "Targeted Test-stage execution node (test.runtime). Reuse services started by test.prepare, run targeted unit tests, and run new-versus-old version-regression tests when the test.runtime.ab option enables them, collecting runtime evidence. Use for this release's test commands, JUnit reports, or differential verification. Not for: deciding scope/plan, compiling or starting services, generating E2E cases/data, browser E2E, API-to-database assertions, or acceptance decisions."
license: MIT
---

# autodev-test-runtime

## Responsibility

**Only execute tests.** Run targeted unit tests for this release, run version-regression tests according to the node option, and collect runtime evidence. This optional board node is `test.runtime` (`test_runtime_in_progress` → `test_runtime_done`).

Compilation and services are completed by `test.prepare`, producing `review/evidence/compile.txt` and `review/processes.json`. Reuse those services here. Do not compile or start them again because duplicate startup can collide on ports.

Do not decide scope, generate E2E cases/data, seed data, use a browser, write API assertions, or decide acceptance.

## 0. Entry and version-regression option

Run commands one at a time. Do not use `cd ... && ...`, pipes, or `2>&1`. Read `flow.json` with `python -X utf8 "<plugin root>/hooks/flow_sections.py" --feature "<feature>"`. Full rules are in `<plugin root>/skills/references/command-execution.md`.

```bash
python "<plugin root>/hooks/update_checkpoint.py" --feature "<feature>" --checkpoint test_runtime_in_progress
```

Read `review/test-scope.json` `testNodes.options.test.runtime` first. If absent, use the preset default:

- `ab: "enabled"` or `"required"` runs version-regression tests through the normal DAG or the `ab_compare.py` fallback.
- `ab: "skipped"` explicitly skips them. `run_test_pipeline.py` must receive `--no-ab`, the fallback must not call `ab_compare.py`, and `abReason` must remain in `skipped-tests.json` or the report. Never skip silently.
- `ab: "required"` requires real `review/evidence/differential-test.json`; recording a reason or declaring the class inapplicable is not sufficient.
- Conflicts such as `ab=skipped` with an extra-evidence requirement are errors from `prepare_test.py` / `preflight.check_test_selection`. Return to `test.prepare` and fix the selection.

When evidence is complete, advance:

```bash
python "<plugin root>/hooks/update_checkpoint.py" --feature "<feature>" --checkpoint test_runtime_done
```

Keep services for later nodes. Do not stop them. After the checkpoint, follow `${pluginPath}/skills/references/ui-continuation-guide.md`, report results and artifacts, and tell the user to open a new conversation for the next enabled node, `dev.test`. Do not call it here.

Replace `<plugin root>` and `<feature>` with literal values. Do not use `$PLUGIN_ROOT`, `$env:PLUGIN_ROOT`, or `$FEATURE_ID`.

| Reference | Content |
|---|---|
| `<plugin root>/skills/autodev/autodev-test-runtime/references/runtime.md` | Service diagnostics, JUnit collection, version-regression tests, budget, and timing |

## Inputs and outputs

| | Artifact |
|---|---|
| Read-only input | `review/test-context.json`, `review/test-scope.json`, `review/test-targets.json`, and `review/evidence/compile.txt` |
| Output | `review/evidence/unit-test.json` with `unit-test.junit.xml`, `review/evidence/differential-test.json`, and `review/evidence/skipped-tests.json` |

Accept only JUnit reports generated in this run. Unit tests need exit code `0` and `total>0`. Version-regression tests need `diffs` evidence. Write over-budget unexecuted items to `skipped-tests.json`.

Before entry, verify services with `<plugin root>/hooks/check_service.py --feature "<feature>"`. If a service is gone, return to `test.prepare`. Do not restart it here. The preparation node owns the registry.

Read `review/test-context.json` before diagnosing 401. It contains signature acquisition and key source. Distinguish token expiry, signature mismatch, and ordinary unauthorized. If context is missing, write `签名口径未提供 + 需主 agent 补` and do not guess.

## 1. Prefer unified runtime orchestration

Run the pipeline with `--phase test`:

```bash
# ab=enabled / required
python "<plugin root>/hooks/run_test_pipeline.py" --feature "<feature>" \
    --phase test --budget 5400 --test-budget 1800 --segment-seconds 1800
# ab=skipped
python "<plugin root>/hooks/run_test_pipeline.py" --feature "<feature>" \
    --phase test --no-ab --budget 5400 --test-budget 1800 --segment-seconds 1800
```

`--phase test` runs only the early probe, targeted unit tests, and version-regression tests. It does not compile or start services. Without `--phase` the legacy manual entry also compiles/starts and is not the node command.

Run segments no longer than 30 minutes. Exit code `2` means more nodes remain. Resume with the same command and `--resume` until `0` or `1`. Each segment writes `runtime-state.json`; completed nodes do not repeat. Do not alter host background-execution settings.

Defaults are service wait 600s, ordinary test 1800s per case, unit-node budget 1800s, compile 1200s, version regression 900s, and total 5400s. `--test-timeout` controls a case, `--test-budget` the node, and `--service-timeout`, `--compile-timeout`, and `--ab-budget` override the others. A command-specific `timeout` in `test-scope.json` overrides the global case timeout.

Without `--resume`, a same-Feature rerun inherits `elapsedSeconds`. Use `--reset-budget` only to clear it. Maven and Node compile groups may overlap, but one build system stays serial. `--serial-compile` disables overlap. Compilation belongs to `test.prepare`.

Unit nodes run in parallel by repository. Nodes in one repository are always serial so JUnit files are not misattributed. `--serial-tests` serializes all. Each node writes `unit-test-<node>.json`; orchestration merges into `unit-test.json`.

Version-regression tests run in parallel with unit tests only for read-only cases using `buildArtifacts + launchFromArtifact`. Write APIs or direct Maven startup force serial execution and record the reason. `--no-ab-parallel` forces serial. Old/new instances start in parallel unless `--serial-ab-start`. Services run in parallel unless `--serial-services`.

Java/Spring Boot version-regression ports must be `8080~8099`. The script allocates only that range unless an explicit out-of-range port fails immediately. With `buildArtifacts` and `launchFromArtifact`, repository-level build cache is reused. `AUTOBIZ_BUILD_CACHE=local` restores the old Feature cache.

The early probe sends one request and `preflight_check.py` rechecks. `run_tests.py` consumes the one authorized probe. Browser E2E is outside this DAG. Keep services until E2E and stop only after `preflight_check.py --finish`; E2E has a separate 3600-second budget in `review/evidence/e2e-budget.json`, with 300 seconds per case and `E2E_STAGE_BUDGET_EXHAUSTED` written to `skipped-tests.json` when exhausted.

Use `--dry-run` to plan without execution and `--no-ab` only when `testNodes.options.test.runtime.ab=skipped`. The Feature lease rejects duplicate pipelines. At entry read `runtime-run.json`, `runtime-state.json`, and `runtime-result.json`: completed same-round state means validate evidence and close, paused means `--resume`, interrupted means `cleanup_test_pipeline.py` then rerun.

## 2. Fallback startup and diagnostics

When orchestration is unavailable or precise control is required, use the plugin scripts below only when the preparation service truly failed:

```bash
python "<plugin root>/hooks/start_service.py" --feature "<feature>" \
    --name backend --cwd "<backend absolute path>" --wait-url "<baseUrl>" -- <launch command>
python "<plugin root>/hooks/start_service.py" --feature "<feature>" \
    --name frontend --cwd "<frontend absolute path>" --wait-url "<baseUrl>" -- <launch command>
```

Use `--set key=value` for temporary overrides. Keep ports aligned with `--wait-url`. The plugin rewrites `-Dspring-boot.run.fork=false` through `spring-boot.run.arguments` because `jvmArguments` are ignored with fork=false. Read `runtime-config.json` after backend readiness for actual profile, port, and data source. Retry one start command at most twice. `ready` continues, `unstable` needs restart/dependency repair, `timeout` needs URL review, and `dead` needs crash logs.

Before formal tests, create one read-only `ab-cases.json` case from impact analysis/real API and run:

```bash
python "<plugin root>/hooks/post_verify.py" --feature "<feature>" --http-only
python "<plugin root>/hooks/preflight_check.py" --feature "<feature>"
```

`--http-only` sends one same-origin GET/HEAD or explicit `probe:true` + `readOnly:true` POST. It does not mutate, retry, or store raw POST bodies.

Classify 401 exactly: token expiry is `env:auth:token-expired`, signature mismatch is `env:auth:signature`, and ordinary unauthorized is `env:auth:unauthorized`. An unrecognized case must say `未授权 + 真实响应体`. A 200 with empty business data is `empty-result`, meaning a query condition missed data. It is neither authentication success nor an auth error. Check the database for matching filter data.

For a non-change or unclear 401, write `requiresUserFeedback=true` with endpoint, status, error, impact, blocked count, and action. Do not continue formal tests or change auth/proxy/signature settings without authorization. Inject credentials only from host environment variables via `auth.headersFromEnv`; never put values in targets, logs, integration, or reports.

When requests time out, check services before retrying. Use `touch_services.py` around long browser work. Stop early only with `stop_services.py --force`, and only after finish checks. Temporary auth/signature/proxy changes require `temporary_config.py apply` with user, reason, and a pre-change workspace snapshot, followed by `restore`. Never use `git checkout HEAD -- <config>` or put the HEAD hash in `beforeSha256`; merge changes and use `--reconciled` when a file changed after the temporary edit.

## 3. Execute targeted tests

```bash
python "<plugin root>/hooks/run_tests.py" --feature "<feature>" --budget 5400
python "<plugin root>/hooks/run_tests.py" --feature "<feature>" --only-failed
```

Compilation is already recorded in `review/evidence/compile.txt`; add `--compile` only for a necessary temporary compile. Commands come from `test-scope.json`. Run each as a single command without shell operators. Same build systems are serial and different systems may be parallel. Keep the 5400-second budget. Accept only new JUnit reports. Exit code 0 with `total=0` is unverified. Read full logs before retrying and record manual waits, data creation, and exploration with `record_step.py`.

## 4. Version-regression tests

When `test.runtime.ab=enabled/required`, write `review/ab-cases.json` from `impact-analysis.json` and real APIs. Default cases are read-only GETs with dynamic fields removed by `ignoreFields`.

POST/PUT/PATCH/DELETE must explicitly identify intent. `mutating:true` is an approved write and runs in version regression, while `probe:true` + `readOnly:true` is an approved read query and also the early-probe endpoint. Unmarked writes are ambiguous, so both probe and regression skip them and record the reason in `skippedCases`.

The unified pipeline already executes the DAG node. Do not call `ab_compare.py` again. In the fallback, call:

```bash
python "<plugin root>/hooks/ab_compare.py" --feature "<feature>"
```

The script creates an external HEAD worktree, starts old/new instances, sends the same request set, and cleans up. Map backend cwd to a repository-relative subdirectory. Mark writes `mutating:true` and describe cleanup. Read `evidence/differential-test.json` `diffs` and `timing.slower`; it is not a load-test result. Check `uncommittedConfigNotInBaseline` before blaming code.

“Zero diff” is not proof when both responses contain empty business data. Use page-measured filters with actual data, never default page values. Preflight blocks a case whose `pageRequest`, `filterOptions`, or `frontendFilters` does not match data-stage evidence. Confirm response bodies contain real business content.

Do not stop services immediately after regression. The required order is `probe → tests/regression → refresh probe → preflight_check --finish (zero changes) → refresh report → stop services`. When evidence is missing, write the reason in `skipped-tests.json.blockedClasses.abCompare` or declare no backend in `not-applicable.json`. Gate classes such as compile/unitTest/runtimeCheck need a checkable `blockedBy` (`env:<type>:<resource>` or `code:dependency-failed` / `code:budget-exceeded`).

## This skill does not cover

Do not decide scope/plan, compile or start services in the normal path, generate E2E cases/data, run browser E2E, write API/database assertions, decide acceptance, write the summary, or stop services. Hand those to `test.prepare`, `test.e2e`, `test.review`, or `dev.test`, or state `本轮未覆盖 + 原因`.

# Trustworthy verification, acceptance, self-checks, and handoff

> Path convention. `<plugin root>` and `<feature>` are placeholders. Replace them with literal values before execution. `<plugin root>` is the plugin's literal absolute path using forward slashes, and the plugin root is two levels above this file. `<feature>` is the current feature name. **Do not use environment variables** such as `$PLUGIN_ROOT`, `$env:PLUGIN_ROOT`, or `$FEATURE_ID`. The host rejects environment expansion with `Command forbidden: unsupported or dynamic shell syntax`.

This reference covers execution evidence, per-criterion acceptance decisions, self-checks, and the `dev.test` summary.

## Early same-origin read-only business probe

When the service is ready, run one read-only probe before formal testing.

```bash
python "<plugin root>/hooks/post_verify.py" --feature "<feature>" --http-only
python "<plugin root>/hooks/preflight_check.py" --feature "<feature>"
```

- Use GET or HEAD, or a POST explicitly marked `probe:true` and `readOnly:true`. Prefer endpoints from `review/ab-cases.json` or a declared interface with a write gap in `integration.json`.
- A `mutating:true` POST or any write interface requires an approved write path. Skip it when that authorization is absent. Do not retry automatically or follow redirects. Record only a request SHA-256 and never save the original request text. Credential headers may use only `${ENV}` references.
- In `review/ab-cases.json`, a POST used for version regression must be marked `probe:true` and `readOnly:true`. A write interface must be `mutating:true`. If neither applies, the probe cannot select it, `early-probe` fails, and dependent unit or version-regression tests are blocked. Keep at least one GET or HEAD probe.
- Write `review/evidence/integration.json` with `outcome=pass`, `fail`, `blocked`, or `incomplete`, plus `classification`, `blockedBy`, `affectedCases`, `impactScope`, and `blockedCount`.
- Distinguish 401 causes. An expired token is `env:auth:token-expired`, confirmed from JWT `exp` or a token-expired response. Re-login or refresh the token. A signature failure is `env:auth:signature`. An unauthorized role or scope is `env:auth:unauthorized`. Record the real status and do not guess a fix.
- A `200` response with empty business data is `classification=empty-result`, not an authentication failure. Check HTTP status, data, and the page result in that order. Verify the data with `filterQuery` and `filterRows` before calling the case `通过`.
- If an interface result and data-stage evidence contradict each other, stop and investigate. The data item in `review/test-data.json` and its `frontendFilters` must have status `已造` or `已定位`, and the page request must agree with its filter evidence.
- Use `env:auth:forbidden`, `env:route:not-found`, `env:server:5xx`, or `env:network:timeout` for 403, 404, 5xx, or timeout conditions.
- For a 401, set `requiresUserFeedback=true`. `userFeedback` must state the interface, status, required role or scope, and the requested action. Do not continue with authorization or configuration changes without the user.
- If the user authorizes a probe, write `review/evidence/probe-authorization.json` with `authorized:true`, the real `approvedBy`, `approvedAt`, and `reason`. `integration.json` records `probeId`, `probeNonce`, `checkedAt`, `service`, `interface`, and `blockedBy`. `approvedBy=agent/plugin` is not user authorization. An authorized probe allows continuation, but associated cases remain `无法判定` until their evidence is complete.
- Use only `auth.headersFromEnv` for credentials. Never write tokens in a request, artifact, or report.
- Temporary configuration requires `<plugin root>/hooks/temporary_config.py apply`, a workspace snapshot with `beforeSha256` and `afterSha256`, and `restore` with `restoredSha256`. `git checkout HEAD -- <configuration>` is forbidden because it can erase user edits and conceal a 401.

## Fresh verification

Run the test-stage verification before `test_done`.

```bash
python "<plugin root>/hooks/post_verify.py" --feature "<feature>" --stage test
```

Opt into the following checks explicitly when required.

```bash
# Run repository compile and tests. Read coverageCommands from the context.
python "<plugin root>/hooks/post_verify.py" --feature "<feature>" --stage test --run

# Same-origin GET smoke checks with a light p50/p95 baseline.
python "<plugin root>/hooks/post_verify.py" --feature "<feature>" --stage test --http --repeat 3

# Run existing npm, pip, cargo, and gitleaks audits.
python "<plugin root>/hooks/post_verify.py" --feature "<feature>" --stage test --security
```

`--http` is not load testing. `--security` must record `未执行` when it is not available. Do not default to `--run` without the test-stage decision.

The verification artifacts include `quality-floor.json`, `verification.json`, `changed-line-coverage.json` when a coverage report exists, `traceability-candidates.json`, `boundary-test-plan.json`, `copy-files.json`, `release-record.json`, `observability-check.json`, and `next-actions.json`. `verification.json` records the command, evidence, exit code, and current code revision. Candidate traceability does not equal human confirmation. Observability IDs and timeout checks do not prove production health. If code changes after verification, mark the evidence `incomplete`, rerun affected checks, and refresh the report.

## High-risk test-effectiveness spot check

For a critical behavior involving permissions, status, validation, persistence, or security, run at least one mutation check.

1. Temporarily invert a condition, remove a validation, or introduce a wrong side effect.
2. Run the selected test and confirm RED for the expected reason.
3. Restore business code.
4. Rerun and confirm GREEN with exit code 0.
5. Write `review/evidence/test-effectiveness.json`.

```json
{
 "required": true,
 "outcome": "pass",
 "cases": [{
  "name": "越权request被拒",
  "file": "src/AuthService.java",
  "mutation": "临时去掉角色校验",
  "testCommand": "mvn -q -pl app -am -Dtest=AuthServiceTest test",
  "redObserved": true,
  "restored": true,
  "greenObserved": true,
  "greenExitCode": 0,
  "evidence": "review/logs/effectiveness-red.log、review/logs/effectiveness-green.log"
 }]
}
```

The plugin does not mutate business code automatically. When no high-risk change exists, write `required:false`. Do not pad the case count.

## Conditional runtime checks

For frontend changes, user-visible output, authentication or input validation, external calls, or critical services, write `review/evidence/runtime-check.json`.

```json
{
 "required": true,
 "outcome": "pass",
 "checks": [
  {"kind": "console", "status": "pass", "detail": "0 error / 0 warning"},
  {"kind": "network", "status": "pass", "detail": "关键requeststatus码与field正确"},
  {"kind": "a11y", "status": "not_applicable", "reason": "本次无可访问性影响"},
  {"kind": "security", "status": "pass", "detail": "越权与非法输入通过"}
 ]
}
```

`kind` may be `console`, `network`, `a11y`, `security`, `observability`, or `performance`. `status` may be only `pass`, `fail`, or `not_applicable`. Record the real difference for a failure and a reason for `not_applicable`.

## Unexecuted cases

Record every unexecuted item in `review/evidence/skipped-tests.json`. Use `blockedClasses` only for a whole class.

```json
{
 "cases": [{
  "name": "StaffExportApiTest#export",
  "reason": "t_staff_export 表未建",
  "blockedBy": ["env:ddl:t_staff_export 表"]
 }],
 "blockedClasses": {
  "unitTest": {
   "reason": "t_staff_export 表未建",
   "blockedBy": ["env:ddl:t_staff_export 表"]
  },
  "abCompare": {
   "reason": "当前environment无可用后端服务"
  }
 }
}
```

- Every case needs a reason and, when applicable, a real `blockedBy` value.
- `blockedClasses` may contain only `compile`, `unitTest`, `e2eTest`, `runtimeCheck`, `abCompare`, or `browserTest`.
- Gate classes `compile`, `unitTest`, `e2eTest`, and `runtimeCheck` must use `blockedBy: absentInRepo` when the required artifact is absent from the repository. `abCompare` and `browserTest` also require a reason.
- `env:<type>:<name>` must identify an actual unavailable `envResources` item.
- Code gaps use only `code:missing-writer` or `code:missing-data-template`. Do not disguise a code gap as an environment resource.
- Orchestration failures use `code:dependency-failed`. Budget exhaustion uses `code:budget-exceeded`.
- A case skipped because the round budget ended uses `未执行` plus the budget reason. Never write an empty reason.
- A not-applicable class uses `not-applicable.json`, for example `{"classes":["unitTest"],"reason":"..."}`.

## Per-criterion acceptance decision

Collect machine facts first.

```bash
python "<plugin root>/hooks/acceptance_facts.py" --feature "<feature>"
```

Match PRD criteria to cases and results through explicit associations. A passing result is `通过`, a failed result is `未通过`, and a blocked or unavailable result is recorded with its actual state. Write `review/evidence/acceptance.json`.

```json
[
 {"id":"FR1-1","status":"通过","evidence":"unit-test.junit.xml · test_FR1_1_paging_ok","input":"pageNo=2&pageSize=10","expected":"返回第 2 页 10 条","actual":"返回第 2 页 10 条"},
 {"id":"FR1-3","status":"未通过","evidence":"unit-test.junit.xml · test_FR1_3_authz","reason":"越权request返回 200 而不是 403"}
]
```

- Record every PRD acceptance criterion.
- `status` uses only `通过`, `未通过`, `无法判定`, or `未执行`.
- `evidence` must exist. `input`, `expected`, and `actual` are required for the relevant criterion.
- A case's `criteria` must explicitly contain the criterion ID. Do not use fuzzy keyword matching.
- A `通过` criterion must have a passing case and evidence. Do not infer it from a summary number.

Write requirement-to-code mapping to `review/evidence/traceability.json`.

```json
[{"requirement":"FR1-1","code":"src/main/java/com/demo/PersonController.java:42","evidence":"unit-test.junit.xml · test_FR1_1_paging_ok","note":""}]
```

The `code` path must exist. Remove missing entries and call out the missing coverage.

## Evidence self-check

```bash
python "<plugin root>/hooks/evidence_check.py" --feature "<feature>"
```

The script writes `review/selfcheck.json`. It reports facts and does not repair evidence. Checks cover the following.

- Every criterion, case, and data item is associated.
- Commands, artifacts, result files, and paths exist.
- Every file has a page, status, and required `manualSteps`.
- `未执行` has a reason and `blockedBy` is real.
- Unit-test, browser, and E2E totals are non-zero when the class was required.
- Screenshots, paths, hashes, and `shotReview` match.
- RED/GREEN effectiveness evidence and runtime checks are present.
- Summary artifacts contain all required headings and blockers.

Run the self-check before refreshing the report. When a check finds a gap, stop and write the truthful `未执行` or `无法判定` state. Do not repair evidence by inventing a result.

## Completion and report refresh

```bash
python "<plugin root>/hooks/update_checkpoint.py" --feature "<feature>" --checkpoint test_done
```

Follow a returned `reviewRequired` command, such as `<plugin root>/hooks/refresh_report.py --feature "<feature>"`, and generate the final report. Do not stop at an intermediate version. Use `<plugin root>/hooks/require_summary.py` to verify the summary and record any gap.

## `dev.test` summary

Use `<plugin root>/skills/SUMMARY-CONTRACT.md` and write the five required sections. Do not copy `dev.delivery`.

| Heading | Content |
|---|---|
| `## 测了什么` | Modules, test classes, and the actual execution scope from `test-scope.json`. |
| `## result` | The actual `通过`, `未通过`, `无法判定`, or `未执行` results. |
| `## 没测到什么` | `untested` items and reasons for `未执行` or `无法判定` cases. |
| `## 环境与前置` | Branch or commit, environment, resource readiness, and manual steps. |
| `## 结论` | Whether the round can close and who owns remaining blockers. |

Hard requirements:

- Verify JUnit and browser evidence. Do not claim a clean run when the result has failed cases or zero executed cases.
- Do not count `无法判定` as `通过`. Do not omit `未执行` cases.
- State manual steps such as user login and browser script replay.
- Include blockers and the user decision needed to clear each blocker.
- If code changes after testing, rerun verification and regenerate the summary.
- The conclusion must cite HTTP status, command exit code, and an artifact path under `review/evidence/...`. See `SUMMARY-CONTRACT.md`.

## Contradictory evidence

The finish check compares interface evidence from `review/evidence/integration.json` and version-regression evidence from `review/evidence/differential-test.json`.

| Artifact | Fields |
|---|---|
| `review/evidence/integration.json` | `cases[].path`, `status`, and `businessState.hasData` |
| `review/evidence/differential-test.json` | `comparisons[].path`, `oldStatus`, `newStatus`, `oldBusinessState.hasData`, and `newBusinessState.hasData` |

A status code and business-data statement cannot contradict each other. For example, a response cannot be recorded as both HTTP 200 with data and a page-level 401. Stop reasoning from a false premise, record the actual state, and ensure report numbers agree.

## Contract tokens that must remain exact

Acceptance and summary artifacts keep `通过`, `未通过`, `无法判定`, and `未执行`. Required summary headings remain `测了什么`, `没测到什么`, `环境与前置`, and `结论`. Evidence records retain `requiresUserFeedback` and its user prompt fields exactly.

When these references describe generated records, keep the exact tokens `通过`, `未通过`, `无法判定`, `未执行`, `只读查`, `已定位`, `已造`, `缺写入口`, `缺口径模板`, `不可造·环境无数据`, `BEE_ENC_COMMON_`, `测了什么`, `没测到什么`, `环境与前置`, and `结论`. Evidence schemas keep `requiresUserFeedback` and its user prompt fields unchanged.

---
name: autodev-test-verify
description: "Acceptance and closeout node for the Test stage (dev.test). Write API tests and database reconciliation assertions, decide each acceptance item, perform trustworthy verification and evidence self-checks, apply dev.test.extraEvidence quality checks, and return the dev.test five-section summary. Use when API contracts and persistence consistency must be verified, PRD criteria must be classified as pass/fail, evidence must be checked, or the final summary is required. Not for: deciding scope/plan, generating E2E cases/data, seeding data, starting services, unit tests, or browser E2E."
license: MIT
---

# autodev-test-verify

## Responsibility

**Own acceptance through closeout.** Verify API-to-database consistency, decide each acceptance item, run trustworthy verification and evidence self-checks, apply the selected quality options, return the `dev.test` five-section summary, and finish the stage. This required node is `dev.test` (`test_verify_in_progress` → `test_done`) and retains both validators.

Do not decide scope, generate E2E cases/data, probe shared-resource creation, seed data, start services, run unit or version-regression tests as the main flow, or operate a browser.

Use literal absolute values for `<plugin root>` and `<feature>`. Do not use `$PLUGIN_ROOT`, `$env:PLUGIN_ROOT`, or `$FEATURE_ID`. Run commands one at a time without `cd ... && ...`, pipes, or `2>&1`. Read flow records with `flow_sections.py`. Full command rules are in `<plugin root>/skills/references/command-execution.md`.

| Reference | Content |
|---|---|
| `<plugin root>/skills/autodev/autodev-test-verify/references/api-patterns.md` | API test style, Schema assertions, error paths, and auth cases |
| `<plugin root>/skills/autodev/autodev-test-verify/references/db-assertions.md` | Raw SQL constraint assertions, persistence reconciliation, unique keys, and logical deletion |
| `<plugin root>/skills/autodev/autodev-test-verify/references/test-base.md` | `TestBase`, `api()` / `jdbc()` handles, and `cleanDatabase()` |
| `<plugin root>/skills/autodev/autodev-test-verify/references/evidence.md` | Trustworthy verification, evidence self-check, acceptance decisions, and summary |

## Inputs and outputs

| | Artifact |
|---|---|
| Read-only input | `review/test-context.json`, all previous-stage artifacts, and `review/evidence/` |
| Output | `review/evidence/verification.json`, `acceptance.json`, `selfcheck.json`, `traceability.json`, `test-effectiveness.json`, `runtime-check.json`, temporary scripts under `review/script/`, and the **dev.test five-section summary** |

Keep associations explicit. All machine candidates must pass. For high-risk changes perform a RED → GREEN spot check. Never report a false green.

Read `review/test-context.json` first. Use its signature wording to distinguish token expiry, signature mismatch, and ordinary unauthorized. If it is unavailable, write `签名口径未提供 + 需主 agent 补` and do not classify an unconfirmed 401 as a signature or auth problem.

## 0. Entry and options

```bash
python "<plugin root>/hooks/update_checkpoint.py" --feature "<feature>" --checkpoint test_verify_in_progress
```

Read `review/test-scope.json` `testNodes.options.dev.test.extraEvidence`:

- `changed-line-coverage` requires `review/evidence/changed-line-coverage.json`.
- `test-effectiveness` requires a RED → GREEN spot check and `review/evidence/test-effectiveness.json` with `required: true`. It also requires `test.runtime.ab=required`; missing differential evidence is blocked at closeout.
- An empty list, the light/standard preset, requires neither extra check.
- Unknown or conflicting values are errors from `prepare_test.py` / `preflight.check_test_selection`. Fix selection first.

After `test_done`, refresh the report, write the five-section summary, and stop services last. Intermediate nodes do not write the summary.

## 1. API-to-database verification

Read `.agents/qa-project-context.md` and project dependencies to confirm stack, auth, OpenAPI, error format, unique keys, and logical deletion. Use the matching tools:

| Stack | HTTP / Schema | Raw SQL | Real DB container |
|---|---|---|---|
| Java / Spring Boot | REST Assured 5 + JUnit 5, MockMvc only as a light fallback | JdbcTemplate | Testcontainers |
| Python | httpx + pytest + jsonschema | direct connection / psycopg | testcontainers-python |
| Node | Supertest or Playwright APIRequestContext + Ajv | pg / `$queryRaw` | testcontainers-node |

Every endpoint needs CRUD lifecycle and happy/error paths, whole-response JSON Schema from OpenAPI with `additionalProperties: false` where possible, successful/invalid/no-token/forbidden auth with dynamic tokens, key headers, pagination metadata/out-of-range/invalid page size, and a baseline-derived performance threshold.

A write API must query the database with the returned ID. Do not use GET as the source of truth. Verify SQL rejection of UNIQUE, NOT NULL, and FK constraints, cascade/orphan behavior, amount precision, timezone, and logical deletion for each key entity.

Share a TestBase with suite-level real containers, data-source interception, and a cleanup hook. Each test creates its own data with sequence-based unique fields. API tests must not use `@Transactional` rollback because application writes use a different pool. See the three reference files for complete code.

### 1.1 In-process API test factory

In-process API tests and the E2E declarative data engine (`test.e2e` uses `hooks/test_data.py` and markers in a shared database) are separate systems. The former uses the test container and application transaction stack. Use a small static Java factory with `net.datafaker.Faker`, a sequence, explicit overrides, an `admin()` trait, and `buildList()`. Faker may fill fields that are not asserted, but asserted fields such as username, email, and role must come from the sequence or explicit overrides. Nested factories should create related objects together.

Default cleanup is `@BeforeEach` TRUNCATE for in-process API tests, API reverse deletion for black-box HTTP without database access, and transaction rollback only for pure DB tests on the same connection. API tests must not rely on transaction rollback. TRUNCATE follows reverse foreign-key order and temporarily disables `FOREIGN_KEY_CHECKS`. JUnit 5 is serial by default. If parallel execution is enabled, isolate or serialize global TRUNCATE assertions.

Reference-data seed scripts must be idempotent upserts by business key, never primary-key reset scripts. Verify twice against the test database with unchanged row count and exit code 0. `SEED_ENV` may select test (2–3 rows), staging (50+), or demo. Factories should provide boundary data for long strings, empty/whitespace strings, zero/negative/large amounts, date extremes and leap days, emoji, RTL controls, and quotes.

## 2. Trustworthy verification, acceptance, and closeout

Before `test_done` run:

```bash
python "<plugin root>/hooks/temporary_config.py" restore --feature "<feature>"
python "<plugin root>/hooks/post_verify.py" --feature "<feature>" --stage test
python "<plugin root>/hooks/acceptance_facts.py" --feature "<feature>"
python "<plugin root>/hooks/evidence_check.py" --feature "<feature>"
```

Restore temporary auth/signature/proxy configuration from the pre-change workspace snapshot and record `restoredSha256`. On conflict merge the user edit and backup, then use `--reconciled`. Never use `git checkout HEAD -- <config>`, which would erase uncommitted allowlisted changes. Do not call `post_verify.py --run` after unified or targeted tests. `--http` is a light same-origin smoke check and `--security` checks existing audit tools only. A post-test code change invalidates `verification.json` and requires re-verification.

Put every temporary data/query script under `<feature dir>/review/script/`, never in the repository. Repository files change the workspace fingerprint and cause `verification.json` to report that code changed after verification.

High-risk auth, amount, status-transition, concurrency, transaction, and boundary changes need one real RED → restore → GREEN check and `test-effectiveness.json`. When selected, `changed-line-coverage.json` and `runtime-check.json` are also required. Use `acceptance_facts.py` to write `evidence/acceptance.json` with only `通过`, `未通过`, or `待人工确认`. Link evidence explicitly through browser `criteria` or a test name/class containing the acceptance ID. All linked candidates must pass for `通过`; a failure is `未通过`; any skipped or indeterminate candidate cannot be hidden by another pass. `traceability.json.code` must be a real path.

Self-check facts only. Repair gaps or record them as `未执行` / `未验证`, then advance:

```bash
python "<plugin root>/hooks/update_checkpoint.py" --feature "<feature>" --checkpoint test_done
```

Follow returned `reviewRequired` and run `refresh_report.py` when required.

## 3. Closeout order

Keep services alive through the finish check:

```text
probe → tests/version regression → refresh probe → preflight_check --finish (zero changes)
→ refresh report → stop services
```

`preflight_check.py --finish` makes a live service request. Stopping first fails the check and the Stop hook. The machine gate prevents `stop_services.py` before a successful finish check.

```bash
python "<plugin root>/hooks/preflight_check.py" --feature "<feature>" --finish
python "<plugin root>/hooks/refresh_report.py" --feature "<feature>"
python "<plugin root>/hooks/stop_services.py" --feature "<feature>"
```

## 4. Make conclusions auditable

Personally verify a prior-stage conclusion before copying it into an artifact. This matters especially for免责-style claims such as `环境缺陷` and `不是本次改动的问题`. Write reproducible observations rather than inferred mechanisms, for example HTTP 200 and the actual empty response body. Resolve contradictory observations immediately. Use this fixed order: HTTP status → whether business data is empty → authentication suspicion. `200 + empty data` means filters missed data.

## 5. Return the dev.test five-section summary

Use `<plugin root>/skills/SUMMARY-CONTRACT.md` and return exactly these sections: `测了什么`, result, `没测到什么`, `环境与前置`, and `结论`.

Keep numbers consistent with artifacts. Explain every unexecuted item and manual step. Derive conclusions only from artifact evidence. Do not turn `未执行` into a pass. After closeout, final report, summary, and service stop, follow `${pluginPath}/skills/references/ui-continuation-guide.md`, output conclusions and artifacts, and start the next stage only through the board's new conversation. Do not call it here.

## 5.1 Also submit `dev.delivery`

The five-section summary is not the full closeout. Submit `<FEATURE_DIR>/summaries/dev.delivery.json` whenever `test.review` ran or was intentionally skipped. Do not submit it when review was required but never run and no result exists.

Use four sections from `SUMMARY-CONTRACT.md`: `## 结论`, `## 风险与遗留`, `## 待用户确认`, and `## 下一步`. Include whether delivery can close, review findings outside the report, user decisions, and the next owner. The four sections are required. Register it before stopping services:

```bash
python "<plugin root>/hooks/collect_summary.py" --feature "<feature>" --node dev.delivery
```

For an intentional skip, write `本轮未做代码检视` and the reason from `workflowSkipReasons["test.review"]` or `testNodes.test.review.reason`.

## This skill does not cover

Do not decide scope/plan, generate E2E cases/data, probe shared-resource creation, seed data, start services, run the main unit/version-regression flow, or execute browser E2E. Hand those tasks to `test.prepare`, `test.runtime`, `test.e2e`, or `test.review`, or state `本轮未覆盖 + 原因`.

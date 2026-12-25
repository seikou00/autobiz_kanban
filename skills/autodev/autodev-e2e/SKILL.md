---
name: autodev-e2e
description: Real Playwright verification, quality checks, and evidence closeout for final B-E2E in the fixed Workflow.
version: v2.0
---

# Final B-E2E

Run only after the fixed Workflow starts `e2e_test` for V-E2E. Keep the global checkpoint at `code_in_progress`. The final aggregate validates evidence only. It does not repeat tests or create an independent Verify stage.

## Context and cases

Read Runtime's current candidate, the task contract, `deferredValidationIssues`, and relevant Specs/Design. For behavior in this release, read matching SRC originals/snapshots and the project's Playwright configuration. Do not reread every historical report or retired Review report. Resolve conflicting source constraints against original material rather than trusting an implementation summary.

`E2E_TEST_CASES.yaml` is the only test-case plan. On the first run, use `reference/testcase-generation.md` to generate cases for every scenario in this release and every required external interface. Every related SRC must have a real mechanical assertion. Bind test assets by `caseId`; reuse existing specs, fixtures, helpers, and Page Objects and fill only real gaps.

Explore with a headed browser under `reference/test-playwright-script.md` only when a UI entry point, locator, authentication, or data is unknown. Reuse verified and still-valid page information. Exploration, screenshots, and static code presence are not PASS. Run side-effect calls only in a test/sandbox environment. In production, perform only explicitly authorized read-only verification. Without a safe environment or credentials, retain `BLOCKED`/`missing`. For `snapshot_only`, use the existing snapshot and do not request the original again.

## Quality, execution, and recovery

1. Use `e2e_result_writer.py init/add-case` to create cases and `begin-round --kind initial` to open the round.
2. Run the quality scan and resolve concrete findings according to `reference/e2e-quality-gate.md`. Reuse a scan only when the complete input version is identical. New dependencies, removed files, directory changes, or configuration changes invalidate it.
3. For each case, use `run_e2e_command.py run` with the exact Playwright Test command and `--grep caseId`. Bind the real task, spec/test file, entry point, and authentication. The runner produces the report, logs, and Evidence chain. Do not declare PASS through a package script or exploration CLI. Zero cases, unknown execution counts, invalid output, or invalid hashes cannot PASS.
4. For pending, use `run_e2e_command.py resume --run-id <original ID>` only to record the result. Do not rerun the original command. Read only Runtime's current diagnosis and recovery location. Do not enumerate every historical log.
5. Before repair, run `begin-round --kind repair`. After repair and scanning, use `refresh-reuse` to obtain `affectedCaseIds`. Without a committed read-only environment probe, default to full execution and do not treat a URL/config hash as environment proof. See `reference/execution.md` as needed. Reuse an independent case only when Runtime explicitly marks it inheritable, its original execution chain remains valid, and source, shared configuration, environment, and case binding are unchanged. Any test-asset, fixture, authentication, or unknown impact requires Runtime `affectedCaseIds`/full execution. Never copy an old PASS.
6. Close with `derive-scenario-coverage`, `finalize`, and `validate --gate`. `finalize` derives results from current execution or valid inheritance, quality gates, and real Evidence. There is no hand-written PASS parameter.

Read `reference/execution.md` only for the first execution or when exact CLI fields are needed. Do not preload plugin source.

## Failure and handoff

Use the current trace/report, console, and network evidence to locate a concrete root cause. Repair only test assets for `test_bug`; send `source_bug` to the fixed Workflow's production repair; send `contract_gap` to Specs/Design. Keep environment, permission, data, flaky, and unknown classifications with real evidence. Allow at most three rounds. Do not increase retries, timeouts, or fixed sleeps to make the result green. Perform full verification when source/shared dependencies changed or local impact cannot be proved.

The fixed Workflow retains FAIL/BLOCKED diagnostics and the verification Worktree, records the issue under the current policy, and then enters aggregate and the final report. Do not update the global checkpoint or expand to unauthorized external operations. `E2E_REPORT.md` is a derived human view. API detail and upload belong to the independent artifact-sync skill when requested by the user.

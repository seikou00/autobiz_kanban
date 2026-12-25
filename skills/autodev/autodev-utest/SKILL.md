---
name: autodev-utest
description: Generate tests, run exact targets, and perform limited repairs for a fixed Batch while reusing the implementation handoff and retaining real evidence.
version: v2.0
---

# Batch UTest

Run only in the Code Workflow test sub-stage while the global checkpoint remains `code_in_progress`. The fixed Workflow owns cross-Batch scheduling. Execute in order within one assignment and never create another global serial queue or nested coordinator.

## Preparation and testing

1. Reuse Runtime's UTEST_ASSIGNMENT, engineeringContext brief, valid facts, actual implementation handoff, and recovery position. Do not reopen the Plan to add fields or explore the project from scratch. Investigate only unknown or stale items and reuse suitable tests and fixtures.
2. Frontend UTest is temporarily disabled. `prepare-test` records `skipped` with reason `frontend_utest_temporarily_disabled`. Do not initialize an environment, generate tests, compile, or record PASS. Backend tests remain real.
3. Use the real repositories/modules, preset, capability gaps, and fixed budget from `utest_runtime.py prepare`. The repository is the current Batch Worktree and `scope.modules` is advisory. Locate engineering directories from TASK implementation files, compile directories, build manifests, and test files. When a focused check is needed, read the relevant code and do not ask the user to change the Plan.
4. Write real behavior assertions from testPoints, verificationIntent, and linked AC. Use implementationPoints only for location. Start with existing tests and recent relevant examples. Use `render_spring_test_reference.py` or `render_frontend_test_reference.py` only when the framework domain requires it.
5. After writing the test, run `preflight --test-file <relative file> -- <exact argv>` and execute the returned `bashCommand` unchanged. Runtime validates identity, deadline, test file, argv, exit code, tee state, and actual test count, then registers Evidence. Registration is not a passing test. Zero or unknown case counts cannot PASS. `awaiting_record` only records the original output and cannot be fixed by rerunning another command.

Read `reference/test-engineer-task-protocol.md` only when full binding parameters and failure handoff are needed. Read `reference/test-environment-profiles.md` only when the test environment is missing, and `reference/legacy-static-test-patterns.md` only for a real static dependency issue. Do not preload every template.

## Change and failure boundaries

- Modify only tests, fixtures/mocks/helpers, and test configuration for the current assignment. Guard POM test-scope dependencies and necessary Surefire/Failsafe settings by meaning, without reopening a production TASK. Preserve production dependencies, parent/BOM, profiles, and shared properties. Send production code to Workflow Rework.
- Diagnose dependencies and environments from existing caches. Execute the Bash command returned by `preflight-setup` for Maven setup and reuse a cached setup. Locate classes with `lookup-class` or `inspect-class` on the existing classpath. Do not recursively scan the local Maven repository or repeat a valid failed probe.
- A `test_bug` gets at most one repair, followed by the original target/argv. A `source_bug` requires current failure Evidence and a source-bug validator, then one controlled production repair and the original command resumes. Do not add Review. Close environment, permission, and unknown-root causes according to Runtime deferred/blocking semantics. Do not switch runner or target to make the result green.
- Use Runtime `utestPolicy` for the budget. Preparation, queries, and repairs count. Recovery does not reset it. Do not copy seconds into multiple places. Read this run's `evidenceLogPath` first on failure and, if needed, the complete log segment for the target. Do not inspect plugin source for a bypass.
- After the exact target passes, expand verification only for new changes, failures, or uncovered impact. If an existing execution proves current compilation, do not compile again. A command name or historical PASS is not proof of compilation coverage.

## Results and closeout

Runtime seals test assets at `commit-stage utest`, with a Chinese summary describing actual changes and the real `passed`, `deferred`, or `timed_out` result. `skipped` and `deferred` are not PASS and do not change the global checkpoint. Existing gates decide candidate integration.

Only the writer/runner maintains `UNIT_TEST_RESULT.json`, Evidence streams, and indexes. Human reports derive from those results and add only actual failure explanations, uncovered testPoints, and e2e_handoff. Do not generate an empty seven-section report or hand-fill a coverage table. Browser, multi-page, and real-network paths belong to B-E2E. The fixed Workflow performs final aggregation and does not rerun completed tests.

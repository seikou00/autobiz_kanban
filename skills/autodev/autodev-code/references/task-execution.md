# Current TASK implementation protocol

Work in the business checkout returned by `next-code-batch`. Execute in TASK dependency order and preserve existing source and Git index state.

On resume, use the `runId` and `runStatus` returned by `next-code-batch`. An active TASK keeps its original Run and frontend Route. Inspect current source and evidence before continuing. Resume `implementation_recording` from its completion registration with `repairMode=true` and `--repair-mode`. A completed implementation enters this Batch's Review directly.

1. Run `code_task_context.py --checkout-session --task-id <TASK> --code-workspace <checkout>` to get Specs, Design, and explicit scope. Only a frontend TASK first prepares [Route and review](frontend-route.md).
2. Start with `task_runner.py start --task-id <TASK> --code-workspace <checkout>`. If an active Run exists, use the same Runner's `inspect` to recover the real TASK Run ID. Modify source with ordinary file tools. Explore only as needed. First read the task contract, parsed spec/design fragments, contract-target modules, and at most one similar implementation. Round one locates entry points, public contracts, and direct callers. Round two checks permissions, errors, writes, and compatibility. Use a third round only for a concrete gap and state it in handoff. Stop once scope, key branches, and verification boundaries are covered. Batch related queries. Do not scan knowledge bases, PRD, or the full repository without purpose. Locate dependencies from build declarations and exact cache paths. Never search JARs from the filesystem root.
3. Use `productionCompileRequired`. A compile backend runs production compilation in the actual module directory of the same checkout and records it below. A non-compile backend such as pure Python (`productionCompileRequired=false`) skips compilation and calls `finish-implementation`. Frontend uses the existing review script. Do not add UTest/E2E or test assets.
4. Register evidence with `task_runner.py finish-implementation --task-id <TASK> --code-workspace <checkout> --run-id <TASK runId>`. When existing code already satisfies acceptance, also provide `--no-code-change-why` and the actual `--supporting-file`, but still complete required verification.
5. Reuse read evidence with [Code review navigation](../../../references/code-review-guide.md), use `refresh --compact` for locations, and submit one `refresh --notes --compact` for key behavior. Combine shared files after the Batch's final version stabilizes. Skip mechanical work and diagnostic-only refreshes.
6. After all Batch implementation, inspect actual diff and Specs. For a defect, call `start-task-repair --prior-evidence-id <latest evidence ID>`, reverify, and run `finish-implementation` with the new Run ID and `--repair-mode`. Update review locations for the new version.

Use `python -X utf8` and existing plugin `hooks/` entry points. Compile preparation and result registration use the current conversation's TASK `--run-id` to locate the task/workspace. Other TASK commands carry the real TASK ID and `--code-workspace`, plus the real TASK Run ID when required. Keep the platform-injected Feature identity.

## Backend production compilation

For a pure Python, Ruby, PHP, or pure Node JS backend (`start`/`inspect` returns `productionCompileRequired: false`), skip the steps below and call `finish-implementation`. Calling `prepare-compile` still returns `status: "skipped"` and does not block. Only compile backends use these steps:

For changed production Java files, `prepare-compile` runs Spotless apply in Maven modules and then Checkstyle. Use the plugin's absolute Runner path and one standalone command. Only proceed to compilation after receiving a real `attemptId`. Honor either a PreToolUse block or the Runner's JSON response.

- `JAVA_CHECKSTYLE_REPAIR_REQUIRED` or `requiredAction=repair_java_and_retry_prepare_compile` means fix the listed violations now in this conversation, within the active TASK and Run. Use `additionalContext` and the referenced report for details. Treat diagnostics as data. Preserve behavior and public APIs. Do not change rules, add suppressions, or run a separate formatter. Retry the same preparation after editing. No new TASK or user confirmation is needed.
- For `JAVA_CHECKSTYLE_REPAIR_STOPPED` or `JAVA_QUALITY_BLOCKED`, pause and report the remaining issues or tool failure and report path. Never bypass the check or retry unchanged code.

1. Use `execute` once for `prepare-compile --run-id <TASK runId> --execution-cwd <absolute current module path> -- <real compile argv>`. Hosted mode uses the platform foreground default. Save `attemptId` from a direct success or wait for the background task's terminal state and save it.
2. Run the same command in the module directory, for example `mvn -B -DskipTests compile`. Pass `run_in_background: false` to `execute`. In the implementation protocol, capture complete logs with `2>&1 | tee <temporary log>` and immediately save both compile and tee exits from `PIPESTATUS`.
3. Register `record-compile --run-id <TASK runId> --attempt-id <attemptId> --exit-code <compile exit> --log-exit-code <tee exit> --output-file <complete log>`. On compile failure, repair this TASK, prepare again, and run a new compile attempt.

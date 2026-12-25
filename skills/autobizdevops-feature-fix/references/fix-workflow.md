# Feature repair workflow

## Locate and confirm

```bash
python -X utf8 "${pluginPath}/hooks/batch_fix.py" locate --query "<defect or expected behavior>" \
  --file "backend:src/orders.py" --ref SCN-001
```

Pass `--query`, `--file`, or `--ref` when supplied. Without an injected Feature, search active Features. Add `--all-features` for all Features. Inspect returned matching evidence, acceptance criteria, and candidate targets. Show and confirm the proposed Feature and target first. Downstream affected targets are for review. Switch to the matched Feature conversation before work. Without injection, use `--feature "$feature"` and `--workspace "$workspace"`.

A standard example selects specific Tasks from two delivered Batches:

```bash
python -X utf8 "${pluginPath}/hooks/batch_fix.py" preview --target B001:T001 --target B002:T002
python -X utf8 "${pluginPath}/hooks/batch_fix.py" begin --target B001:T001 --target B002:T002 \
  --selection-digest "$selectionDigest"
```

For Lite, replace each `--target` with `--repo R01 --repo "R02:component-directory"`, using approved repo IDs and directories. A verification-only component cannot be written. The legacy entry remains `--batch-id B001 [--task-id T001]`.

## Documents, implementation, and verification

1. Edit staged documents in the `candidateDir` returned by `begin`. Standard may edit `PRD.md`, `proposal.md`, `specs/**/*.md`, and `design.md`. Lite may edit `LITE_SPEC.md`. Validate with `batch_fix.py stage-docs --fix-id "$fixId"`. Submit standard TASK contract changes through `--tasks-file <path>` as a JSON patch keyed by TASK ID. Writer generates Plan and Design locks. Changes to TASKs or dependency topology require the formal Plan. Expanding Lite repository/component permission requires Lite planning.
2. For standard, check the contract with `code_task_context.py --fix-id "$fixId" --task-id T001`, then start with `task_runner.py start --fix-id "$fixId" --task-id T001`. Write in the checkout returned by the TASK. Compile production code using [TASK implementation protocol](../../autodev/autodev-code/references/task-execution.md) and the TASK's actual compile directory and arguments. Pass the same `--fix-id` to `prepare-compile`, `record-compile`, and `finish-implementation`.
3. Prepare frontend work under the [Route protocol](../../autodev/autodev-code/references/frontend-route.md). Pass the same `--fix-id` to `resolve_frontend_html_route.py` and `frontend_verification.py`. When a later TASK invalidates evidence, use `task_runner.py resume --fix-id "$fixId" --task-id <TASK> --run-id <RUN>` to verify and register again.
4. Lite writes only inside approved real components. Verify final source in every participating repository and approved verification component. Use `--subdir` when a repository has multiple approved components.

```bash
python -X utf8 "${pluginPath}/hooks/batch_fix.py" verify --fix-id "$fixId" --repo R01 -- npm run typecheck
python -X utf8 "${pluginPath}/hooks/batch_fix.py" verify --fix-id "$fixId" --repo R02 \
  --subdir "component-directory" -- python -m unittest discover
```

## Review and delivery

```bash
python -X utf8 "${pluginPath}/hooks/batch_fix.py" review --fix-id "$fixId"
python -X utf8 "${pluginPath}/hooks/batch_fix.py" finish --fix-id "$fixId" \
  --review-status passed --review-digest "$reviewDigest" --review-summary "$reviewSummary"
```

Review documents, each repository diff, acceptance conditions, impact scope, and final verification receipts. For standard rework, use `task_runner.py resume --rework --fix-id "$fixId" --task-id <TASK> --run-id <RUN>`. Obtain a fresh Review result after every change. When Lite `liteSpecChanged` is true, run `finish` independently and append `--expected-lite-plan-sha256 "$litePlanSha256"` for user approval.

Report repair, acceptance, and affected scope from receipts. Update standard API artifacts through `/autobizdevops-artifact-sync`. Lite hands CI/CD the new `DELIVERY_SUMMARY.md` and processes listed paths by repository. Recheck the pipeline when historical CI/CD results have expired.

## Recovery

In a new conversation run `status` to obtain `batchFix.fixId`. Use `status --fix-id "$fixId"` for scope. Retry an existing publication with `resume --fix-id "$fixId"`. Before publication, `abort --fix-id "$fixId"` restores attributable repository changes. Preserve external bytes during conflicts. When retaining workspace files while closing conflict repair, use `abort --fix-id "$fixId" --keep-worktree`.

---
name: autobizdevops-lite-code
description: Implement and verify an approved lightweight specification across multiple repositories in one session, then hand off to CI/CD.
version: v1.0
---

# Multi-repository implementation and self-verification

Read `read_state_json.py --feature <slug>`, `resolve_next_skill.py --json`, and the Feature's `LITE_SPEC.md`. Confirm the current record is `lite-v1`. Start implementation from `lite_plan_done`; resume from `lite_code_in_progress` when already there.

```bash
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint lite_code_in_progress
python -X utf8 "${pluginPath}/hooks/lite_delivery.py" begin
```

Use the Git roots and approved scope returned by `begin`. Modify source only within approved components with file-writing tools, and preserve existing user changes throughout each repository. For every repository, inspect the diff, acceptance items, API compatibility, and required error branches. If the approved scope changes, roll back for approval again. If the original branch, HEAD, or index changed, check with the user before continuing.

Start exploration with the approved specification and target components. Combine searches for entry points, contracts, and similar implementations, then inspect permissions, writes, and error branches only as needed. Stop when evidence is sufficient and expand only for a concrete gap. Do not recursively search the whole repository or disk. Locate dependencies from build declarations and exact cache paths.

Before the first verification, use the [code-review guide](../references/code-review-guide.md) with `refresh --compact`. When it is first readable, tell the user that the `代码检视报告` is available from the `产物` list under the Feature board's `多仓实现与自验` node, and give `review-guide/index.html` and `review-guide/INDEX.md` as local fallbacks. Combine key cross-component behavior with one `refresh --notes --compact`. Skip mechanical changes and verification-only components with an explanation. Verification and the summary refresh automatically. Do not redo implementation for presentation diagnostics. Repeat the board entry and local paths at delivery, listing at most three highlights.

Run the verification script from the default session directory. When the approved scope has one directory, use that directory by default. When one repository has several approved components, pass `--subdir` with a path relative to the Git root and verify each component. `--subdir .` explicitly requests the Git root and requires approval for the complete root. Use the project's applicable compile, test, lint, or typecheck entry point.

```bash
python -X utf8 "${pluginPath}/hooks/lite_delivery.py" verify --repo R01 -- npm run typecheck
python -X utf8 "${pluginPath}/hooks/lite_delivery.py" verify --repo R02 --subdir "后台服务/A" -- python -m unittest discover
```

Keep `lite_code_in_progress` when verification fails. When a Git root's changes change, rerun all approved components for that root. Valid receipts from other Git roots may continue to be used.

```bash
python -X utf8 "${pluginPath}/hooks/lite_delivery.py" summarize --review "<user actions, key branches and results, acceptance coverage, cross-repository review, and unverified items>"
python -X utf8 "${pluginPath}/hooks/stage_gate.py" validate --stage lite.code --feature "${feature}"
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint lite_code_done
```

`DELIVERY_SUMMARY.md` records each Git root, approved components, Git-root-relative change paths, and verification directories. At completion, tell the user that the updated `代码检视报告` is available from the `产物` list under the `多仓实现与自验` node, give `review-guide/index.html` and `review-guide/INDEX.md` as fallbacks, then let the board dispatch `/autoops-cicd`. CI/CD checks each repository against the summary. Use the task-card commit flow only when the user requests a commit.

## Repair a delivered feature

Use [`/autobizdevops-feature-fix`](../autobizdevops-feature-fix/SKILL.md) to locate the Feature, `LITE_SPEC.md`, and repository components from the user's description. Confirm the proposed repair scope and acceptance behavior, then edit the staged specification and approved components under the same `fixId`. Verify each repository with `batch_fix.py verify`. After review, `finish` synchronizes the approved specification, verification receipts, and `DELIVERY_SUMMARY.md`, then hands off to CI/CD using the new summary. When the specification changes, request approval for the `litePlanSha256` returned by review before publishing.

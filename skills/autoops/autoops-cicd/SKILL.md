---
name: autoops-cicd
description: Generate a CI/CD checklist and PR description, use DevClaw to submit the current Feature code, and handle pipeline builds and blockers.
version: v1.2.08311
author: zhangQiuFeng
---

## Missing-artifact handling

```bash
python -X utf8 "${pluginPath}/hooks/inspect_skill_contract.py" autoops-cicd --feature "${feature}" --plain
```

# /autoops-cicd — CI/CD checklist and pipeline blockers

Read and follow `${pluginPath}/skills/references/ask-user-question.md` before any `request_user_input`.

## Normal mode

Use after the Biz/Dev chain completes to generate the CI/CD checklist and PR description.

## Artifact paths

Write Feature deliverables in `.autobizdevops`:

- `${pluginWorkspace}/${projectDir}/.autobizdevops/features/${feature}/CICD_CHECKLIST.md`
- `${pluginWorkspace}/${projectDir}/.autobizdevops/features/${feature}/PR_BODY.md`

If the user supplies `PRD.md` or `design.md`, record the source path. If absent, continue but explicitly record `需求/设计文档缺失或未提供`.

## Uses

Generate a release checklist, prepare a PR description, submit current Feature code through DevClaw, trigger/track a pipeline build, or organize pipeline blockers in process documents.

## Inputs

`pipeline_code` is optional, for example `pl689872`. `--feature {slug}` is recommended.

## Procedure

Read state through the script every time:

```bash
python -X utf8 "${pluginPath}/read_state_json.py" --feature "${feature}"
```

Read repository build configuration, pipeline settings, existing process artifacts, and user input. For `lite-v1`, read the latest `DELIVERY_SUMMARY.md` and verify approved components, pending edits, and receipts by Git root. Send delivered-feature defects to [`/autobizdevops-feature-fix`](../../autobizdevops-feature-fix/SKILL.md).

Advance the Feature checkpoint with:

```bash
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint cicd_in_progress --stage "CI/CD（来源: Dev 验收）" --allow-create
```

Generate `CICD_CHECKLIST.md` and `PR_BODY.md`. Cite known PRD/API/design paths. If requirements are absent, include:

```markdown
- **需求文档状态:** 缺失/未提供
- **影响:** 仅能按当前代码仓库状态生成 CI/CD 清单，后续需人工复核需求一致性
```

## Submit code

Only when the user requests a commit, include current-Feature code and CI/CD artifacts. For `lite-v1`, process each changed Git root from `DELIVERY_SUMMARY.md` separately. Run `git -C "<repoRoot>" status`, then separate literal-pathspec `git add` and `git commit -m "<summary>"` commands for the listed paths. Never combine commands with `&&`. The DevClaw commit card must complete successfully before considering the commit done. On cancellation or failure, tell the user that files are staged but uncommitted and keep `cicd_in_progress`. Push, PR creation, and merge require explicit user authorization.

## Build pipeline

With `pipeline_code`, use `pipelineBuild` with the configured employee and user information, then poll:

```bash
python -X utf8 "${pluginPath}/skills/autoops/autoops-cicd/hooks/poll_pipeline_status.py" --pipelineCode <pipeline_code> --pipelineNum <pipeline_build_num>
```

This may run in the background. While building, report that the maximum polling cycle was reached and record `流水线仍在执行中`. On success or unavailable status, report the state and keep `cicd_in_progress` until the user confirms. On failure, classify the blocker in `CICD_CHECKLIST.md` and wait for manual handling or an explicitly assigned skill. Do not dispatch a nonexistent skill.

Recommended blocker format:

```markdown
## Known blockers
- [type] [title]
  - Source: pipeline/blocker file/manual note
  - Current state: pending
  - Suggested return stage: Biz / Dev / Ops
  - Notes: [required human action or context]
```

## Complete after user confirmation

Ask through `ask-user-question.md` with at least `已完成、推进到 cicd_done (Recommended)` and `尚未完成、保持当前状态`. If the UI cannot call `request_user_input`, ask exactly whether CI/CD is complete and request `已完成` or `未完成`. Advance only after an explicit affirmative response such as done/ok:

```bash
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint cicd_done
```

## Rerun decision

Before retriggering a pipeline or rebuilding the checklist, ask with recommended `不再重跑 (Recommended)` first and `重新触发流水线或重整清单` second. Without explicit consent, do not rerun. After completion, follow `${pluginPath}/skills/references/ui-continuation-guide.md`.

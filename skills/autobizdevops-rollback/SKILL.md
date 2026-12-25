---
name: autobizdevops-rollback
description: Safely roll a Feature back to a specified Biz, Dev, or Ops stage, clean later artifacts, reset Code execution state, and optionally restore Code-session source. Use for an explicit rollback, runtime-data cleanup, or Code-session source recovery.
version: v1.0.08311
---

# /autobizdevops-rollback - Feature stage rollback

This skill independently performs stage rollback, artifact cleanup, Code execution-state reset, and optional source recovery. Use it when the user explicitly requests a Biz/Dev/Ops rollback, later-artifact cleanup, or Code reset. Do not use it as a normal Workflow routing entry point.

## Execution protocol

Always read current state first. Never infer a checkpoint from `STATE.md`, hook logs, or artifacts:

```bash
python -X utf8 "${pluginPath}/read_state_json.py" --feature "${feature}"
```

When the user has not supplied a Feature, read all state and ask them to select one. After the target stage is confirmed, always run a dry run first:

```bash
python -X utf8 "${pluginPath}/hooks/rollback_stage.py" \
  --feature "${feature}" \
  --to-stage "<node-id-or-stage-alias>" \
  --code-source keep \
  --dry-run --json
```

Do not pass `--state-mode` on the first dry run. The script returns `stateOptions` and `plannedArtifacts` and marks `confirmationRequired=true`. It does not choose a new checkpoint. Show the available state options and cleanup list and ask explicitly:

- `target_in_progress`: roll back to `in_progress` for the selected target stage.
- `previous_done`: roll back to the last valid `done` stage before the target.

The user must explicitly choose an available mode. The first valid stage has no `previous_done` and can use only `target_in_progress`. Archive-style nodes without a `*_in_progress` checkpoint show only `previous_done`. The cleanup range is identical for either mode. Artifacts for the target and all later stages are cleaned.

After the selection, rerun the dry run with the same mode. Show the selected current/target checkpoint, artifacts to clean, Code-task reset list, source impact, and blocking errors. Do not call `--apply` until the user explicitly confirms both the state choice and the rollback:

```bash
python -X utf8 "${pluginPath}/hooks/rollback_stage.py" \
  --feature "${feature}" \
  --to-stage "<node-id-or-stage-alias>" \
  --state-mode target_in_progress \
  --code-source keep \
  --dry-run --json
```

After confirmation, execute with the same mode:

```bash
python -X utf8 "${pluginPath}/hooks/rollback_stage.py" \
  --feature "${feature}" \
  --to-stage "<node-id-or-stage-alias>" \
  --state-mode target_in_progress \
  --code-source keep \
  --apply --json
```

When finished, rerun `read_state_json.py` and `resolve_next_skill.py --json`. Report only the state and routing result returned by the scripts.

## Artifact cleanup scope

The rollback script uses the active Workflow's `artifacts.outputs` and `rollback.archive` to clean artifacts for the target and later stages. It also archives Feature-local temporary drafts and interrupted writes that match the implementation convention. Use the dry run's `plannedArtifacts` as the source of truth. Do not add manual `rm` commands.

When showing the cleanup list and review result, read [artifact ownership and cleanup scope](references/cleanup-scope.md). It covers engineering caches, Batch handoffs and repair bundles, UTest state, frontend analysis copies, derived indexes, and old artifacts. Archiving a directory includes newly added files and locks inside it and does not depend on listing each hash filename.

Review lock files against that reference's lock-cleanup table. Feature-local run, lease, event, cache, candidate, TASK, evidence, and E2E locks are archived with their directory. A directory containing only a lock is also cleaned. `.plan.lock` must not reappear after Code-task reset. Handle `.design-contract.lock.json` as a Design contract artifact. Do not suffix-delete project concurrency locks or business-repository locks.

## History cleanup

Rollback does not delete history by default. To maintain disk space, preview records older than the latest 10 for every Feature:

```bash
python -X utf8 "${pluginPath}/hooks/rollback_stage.py" \
  --prune-history \
  --keep-history 10 \
  --dry-run --json
```

Run `--apply` only after confirmation. Pass `--feature "${feature}"` to clean one Feature. Never automatically delete an unknown or corrupt history manifest.

## Code-stage rules

Code rollback has no Batch-level target. When the cleanup includes `dev.code`, roll the entire Code Session back to before Code started:

- Clean Code and later artifacts, complete `evidence/`, `.task-runs/`, `.parallel-runs/`, `.runtime/`, `.engineering/`, and Feature-local derived copies under `.frontend/html-analysis/` and `.frontend/html-input/`. Archive this runtime data in rollback history. Do not delete only indexes while leaving evidence streams, caches, or claims.
- `.engineering/` includes facts and dependency fingerprints, dependency resolution, test environment, command diagnostics, deployment contracts, command catalogs, observation statistics, and their claim/lock files. Archive the entire `.parallel-runs/` run with engineering context, usage, handoff/snapshot, repair, UTest scripts/output/budget, dispatch records, and Merge Train context. Also remove legacy root `UTEST_ENVIRONMENT.json` and `UTEST_EXECUTION.json`.
- Scheduling manifests, leases, and failed run directories under `.parallel-runs/`, including a directory with only `.lock` and no `manifest.json`, are runtime for this Code Session. Do not keep them or reuse them in a later `ensure`.
- Archive the Feature-owned `.cmbdevclaw/workflows/<feature>/` in the artifact workspace, including fixed launcher copies and journal, state, toolstream, and lock files. After rollback, inspect the business repository's `.cmbdevclaw/workflows/`, platform dynamic-worktree registrations, and orphan records. Only without an active Workflow may you clean failed journal/toolstream files identified by explicit runId/path, run `git worktree prune`, or remove confirmed unregistered orphan Batch worktrees. Never delete a directory referenced by an active Workflow, another Feature, or Git's worktree registry.
- Reset all Code tasks, implementation/completion evidence references, and the active Batch. Keep task contracts, dependencies, and acceptance criteria.
- The default is `--code-source keep`, which does not modify the business Git repository and reports source changes only.
- Use `--code-source restore` only after explicit user confirmation and when a baseline exists. Before restoration, verify the current hash still equals the Feature's final Code snapshot. Block on mismatch and never overwrite an external change.

After Code rollback, confirm at least:

```bash
test ! -e "${FEATURE_DIR}/.parallel-runs"
test ! -e "${FEATURE_DIR}/.task-runs"
test ! -e "${FEATURE_DIR}/evidence"
test ! -e "${FEATURE_DIR}/.engineering"
test ! -e "${FEATURE_DIR}/.runtime"
test ! -e "${FEATURE_DIR}/.frontend/html-analysis"
test ! -e "${FEATURE_DIR}/.frontend/html-input"
git -C "<business-repository>" worktree list --porcelain
```

The platform Workflow directory is `.cmbdevclaw/workflows/` in the business repository and is outside Feature artifact archiving. Delete failed run journal, JSON, toolstream, and `.bak` files only after confirming no active Workflow, using explicit runId/path. Never recursively delete a business repository or an entire worktree root.

Before Code starts, use the same independent script to capture one complete Session baseline:

```bash
python -X utf8 "${pluginPath}/hooks/rollback_stage.py" \
  --capture-code-session \
  --feature "${feature}" \
  --code-workspace "<business-repository>" \
  --json
```

Without a baseline, `--code-source restore` must fail and tell the caller to use `keep` or capture a baseline first. Do not use `git stash`, `git reset --hard`, or silently create a commit/tag.

## Safety boundaries

- `--dry-run` and `--apply` are mutually exclusive. The script does not write by default. `--apply` must explicitly include `--state-mode` and may not use an implicit default.
- The target stage must have been reached. A skipped node cannot be a target. The first valid stage may roll back to its own `in_progress`, but not to a nonexistent prior `done`.
- Baseline capture and rollback for one Feature are serialized by the Feature lock. Do not concurrently write `active.json`.
- Before cleanup, end active Workflow, TASK, and UTest processes for this Feature so an old process cannot write a cache or execution state after archiving. Do not stop another Feature's tasks.
- Only `rollback_stage.py` writes state. Never hand-edit `state.json`, `STATE.md`, or `plan.json`.
- Rollback transactions, recovery, and archive records live in `.autobizdevops/rollback/`. Do not delete business-repository files outside history.

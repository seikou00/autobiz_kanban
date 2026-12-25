# Artifact ownership and cleanup scope

The executable cleanup list comes from `artifacts.outputs` and `rollback.archive` in `board_core/board_config.json`, plus public temporary paths declared by `FEATURE_TRANSIENT_ROLLBACK_PATHS` in `hooks/rollback_stage.py`. This table explains dry runs and never replaces the script's actual cleanup list.

All paths below are relative to the current Feature directory. Only artifacts owned by the target and later valid stages are cleaned. For example, Code rollback keeps Plan and CI/CD rollback keeps Code caches. Cleanup moves artifacts from the active directory to `.autobizdevops/rollback/history/<rollbackId>/artifacts/`. A successful rollback is not reused by a later run. A failed transaction restores moved artifacts.

| Stage | Artifacts archived together |
|---|---|
| PRD | `PRD.md`, derived source index `source-context.json` |
| Specs | `proposal.md`, `specs/**/*.md`, legacy `SPECS_REVIEW.md` |
| Design | `design.md`, `.design-contract.lock.json` |
| Plan | `PLAN.md`, `plan.json`, complete `plans/` Batch plans |
| Code | Runtime state, stage results, and synchronization derivatives listed below |
| CI/CD | `CICD_CHECKLIST.md`, `PR_BODY.md` |

## Complete Code Session directories

| Path | Contents |
|---|---|
| `.engineering/` | `facts/` including dependency fingerprints, `dependencies/`, `environments/`, `diagnostics/`, `deployments/`, `observations/`, `commands-*.json`, claim/lock/temp files, and new derived files |
| `.parallel-runs/` | manifest, events, leases, dispatch, stages, engineering context/usage/handoff/snapshot/repair, UTest bindings/scripts/output/deadlines, candidate verification, `resolution-context/`, integration promotion, final evidence aggregation, and interrupted runs without a manifest |
| `.task-runs/` | TASK execution records, snapshots, source-change records, and logs |
| `evidence/` | Complete evidence stream, indexes, individual evidence, logs, and `.pending/`. Never remove only indexes. |
| `.runtime/` | Derived Runtime review state |
| `.frontend/html-analysis/`, `.frontend/html-input/` | Feature HTML analysis, checklists, asset mappings, merged/copied HTML input. Do not clear other `.frontend/` files. |
| `.cmbdevclaw/workflows/<feature>/` | Fixed script copies, journal, state, toolstream, sidecar, and locks. Archive separately under history `workflow-runtime/`. |

The Code root also archives `FRONTEND_ROUTE.json`, Smoke plans/results, `completion-proposal.json`, `REQUIREMENTS_EVAL.md`, `UNIT_TEST_REPORT.md`, `UNIT_TEST_RESULT.json`, `test-output.log`, legacy root `UTEST_ENVIRONMENT.json`/`UTEST_EXECUTION.json`, E2E cases/reports/results/quality scans/logs/diagnostics, verification reports/decisions, `FIX_REQUEST.json`, `FEATURE_API_DETAIL.md`, `ARTIFACT_CATALOG.json`, `sync-status.json`, `artifact-sync/`, and old `hooks.ndjson`. Rollback may recreate `hooks.ndjson` as a new audit record.

All stage rollbacks also archive convention-based `.tmp/` drafts, `.autobiz-*.tmp` atomic-write remnants, Plan transactions/locks, and listed report, synchronization, and HTML temporary files. Do not discover artifacts with recursive `*.json`, `*.lock`, or whole-directory deletion.

## Lock cleanup

`FileLock` releases the system lock but leaves a disk file. Its presence does not prove a lock is held. End Feature write processes first, then let rollback archive the paths below. An interrupted directory containing only a lock also belongs to cleanup.

| Location | Locks cleaned with rollback |
|---|---|
| Feature root | `.plan.lock`; Code reset may recreate it briefly, but the script removes it after handles close |
| `.engineering/` | facts, dependency, diagnostic, environment-cache `*.lock`, observation `<shard>.lock`, and cache claim files |
| `.parallel-runs/` | `.run-id.lock`, run `.lock`, `events.lock`, `leases/<batch>.lock`, `integration-locks/<repo>.lock`, `merge-trains/<repo>/.candidate.lock`, engineering handoff/usage `<task>.lock`, `.repair.lock` |
| `.task-runs/`, `evidence/` | Each directory's `.lock`, archived with execution records and evidence |
| `e2e-diagnostics/` | `e2e-run.lock`, archived with diagnostics |
| `.cmbdevclaw/workflows/<feature>/` | Feature script/Workflow locks, archived with the directory |

`.design-contract.lock.json` is a confirmed Design snapshot, not a mutex. Archive it when rolling back Design or earlier. Keep it for Plan, Code, or CI/CD-only rollback.

Project-level `.autobizdevops/.parallel-run-id.lock`, `.autobizdevops/rollback/history.lock`, `.autobizdevops/rollback/locks/<feature>.lock`, and Git common-dir `autobiz-main-promotion.lock` are persistent concurrency controls and are never deleted as Feature artifacts. Do not suffix-delete business `index.lock`, dependency-manager lockfiles, or ordinary user `*.lock`. Plugin-owned Worktree metadata is reclaimed by its lifecycle manager.

## Preserved inputs and outside assets

- Keep confirmed `UI_CONTEXT.json` and `UI_CONTEXT.md`, `IMPLEMENTATION_SCOPE.json`, `SCOPE_SPLIT.md`, and `sources/`. Rolling back PRD clears only the derived source index. Original snapshots can rebuild it. Ordinary user files are outside the cleanup list.
- Lifecycle management first removes Git registrations, temporary branches, and leases for native Batch, candidate, and integration Worktrees, then archives the run. Do not reset stage state after failed cleanup.
- Do not automatically delete business-repository `.frontend/`, HTML sources, or platform Workflow records because names match. Plugin-owned Worktree derivatives follow lifecycle cleanup. Baseline files follow `--code-source keep/restore`; external platform assets follow the main skill's explicit runId/path checks.
- Project `state.json`, another Feature's caches/Worktrees, rollback baselines, and history are outside this cleanup. History is deleted only through the separate `--prune-history` flow.

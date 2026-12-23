# Feature 修复流程

## 定位与确认

```bash
python -X utf8 "${pluginPath}/hooks/batch_fix.py" locate --query "<缺陷或预期行为>" \
  --file "backend:src/orders.py" --ref SCN-001
```

按已有条件传入 `--query`、`--file` 或 `--ref`。未注入 Feature 时默认跨活跃 Feature 搜索。显式添加 `--all-features` 可跨 Feature 搜索。核对返回的匹配证据、验收条件和候选目标。先向用户展示并确认拟修复的 Feature 和目标，受影响的下游目标用于复核。切换到已匹配的 Feature 会话后再开工。没有注入时用 `--feature "$feature"` 和 `--workspace "$workspace"`。

标准示例选择两个已交付 Batch 中的指定任务。单独提供 Batch ID 选择该 Batch 下可修复的 TASK。

```bash
python -X utf8 "${pluginPath}/hooks/batch_fix.py" preview --target B001:T001 --target B002:T002
python -X utf8 "${pluginPath}/hooks/batch_fix.py" begin --target B001:T001 --target B002:T002 \
  --selection-digest "$selectionDigest"
```

Lite 将两个命令中的 `--target` 替换为 `--repo R01 --repo "R02:组件目录"`，以实际批准的 repoId 和目录为准。仅验证组件不能写入。标准旧入口仍支持 `--batch-id B001 [--task-id T001]`。

## 文档、实现与验证

1. 用 `begin` 返回的 `candidateDir` 编辑暂存文档。标准可改 `PRD.md`、`proposal.md`、`specs/**/*.md` 和 `design.md`。Lite 可改 `LITE_SPEC.md`。运行 `batch_fix.py stage-docs --fix-id "$fixId"` 校验。标准 TASK 契约改动用 `--tasks-file <path>` 提交以 TASK ID 为键的 JSON 字段补丁。Plan 和 Design lock 由 writer 生成。调整 TASK 或依赖拓扑需走正式 Plan，Lite 扩大仓库或组件权限需走 Lite 规划。
2. 标准用 `code_task_context.py --fix-id "$fixId" --task-id T001` 核对契约，再用 `task_runner.py start --fix-id "$fixId" --task-id T001` 开工。按返回的 TASK 和真实 checkout 写文件。生产编译沿用 [TASK 实现协议](../../autodev/autodev-code/references/task-execution.md)，参考对应 TASK 的编译目录和参数。给 `prepare-compile`、`record-compile` 和 `finish-implementation` 传入同一 `--fix-id`。
3. 前端按 [Route 协议](../../autodev/autodev-code/references/frontend-route.md)准备任务 Route。调用 `resolve_frontend_html_route.py` 和 `frontend_verification.py` 时传入同一 `--fix-id`。后续 TASK 导致已有证据过期时，用 `task_runner.py resume --fix-id "$fixId" --task-id <TASK> --run-id <RUN>` 重新验证并登记。
4. Lite 在获准实现的真实组件内写源码。每个参与仓库及其获准验证组件均使用最终源码验证。一个仓库包含多个获准组件时，用 `--subdir` 指定组件目录。

```bash
python -X utf8 "${pluginPath}/hooks/batch_fix.py" verify --fix-id "$fixId" --repo R01 -- npm run typecheck
python -X utf8 "${pluginPath}/hooks/batch_fix.py" verify --fix-id "$fixId" --repo R02 \
  --subdir "组件目录" -- python -m unittest discover
```

## Review 与交付

```bash
python -X utf8 "${pluginPath}/hooks/batch_fix.py" review --fix-id "$fixId"
python -X utf8 "${pluginPath}/hooks/batch_fix.py" finish --fix-id "$fixId" \
  --review-status passed --review-digest "$reviewDigest" --review-summary "$reviewSummary"
```

复核文档和各仓库 diff、验收条件、影响范围与最终验证回执。标准修复需返工时用 `task_runner.py resume --rework --fix-id "$fixId" --task-id <TASK> --run-id <RUN>`。每次改动后重新取得 Review 结果。Lite 的 `liteSpecChanged` 为真时，独立执行 `finish` 并在原命令追加 `--expected-lite-plan-sha256 "$litePlanSha256"` 供用户批准。

完成后按回执汇报修复、验收及受影响范围。需要更新标准接口产物时使用 `/autobizdevops-artifact-sync`。Lite 使用新 `DELIVERY_SUMMARY.md` 交接 CI/CD，按摘要列出的待提交路径逐仓处理。历史 CI/CD 结果过期时重新核对流水线。

## 恢复

新会话运行 `status` 获取 `batchFix.fixId`。用 `status --fix-id "$fixId"` 查看具体范围。已有发布日志时用 `resume --fix-id "$fixId"` 重试。发布前可用 `abort --fix-id "$fixId"` 恢复各仓库内可归因的改动。发生冲突时保留外部字节，按诊断处理后再重试。确认要保留工作区文件并关闭冲突修复时使用 `abort --fix-id "$fixId" --keep-worktree`。

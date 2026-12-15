# 已交付批次的修复流程

使用平台注入的 Feature，或在各命令中指定 `--feature "$feature"` 和 `--workspace "$workspace"`。修复由 Feature 和 `fixId` 标识。打开新会话后可用同一 `--fix-id` 继续。

```bash
python -X utf8 "${pluginPath}/hooks/batch_fix.py" list
python -X utf8 "${pluginPath}/hooks/batch_fix.py" preview --batch-id B001 --task-id T001
python -X utf8 "${pluginPath}/hooks/batch_fix.py" begin --batch-id B001 --task-id T001
```

省略 `--task-id` 选择批次全部任务。可重复传入该参数选择多项。后续批次已交付且文件内容与最近一次交付写入一致时，可以在当前版本上修复早期 TASK。`preview` 的 `sourceAttribution` 会列出对应的批次、TASK 和证据。若返回 `batch_fix_code_dialogue_active`，等待已领取的批次交付。工作区出现冲突时，保留外部改动并按诊断处理。只有当前标准 Code 对话交付支持此入口。

## 契约与实现

1. 用 `code_task_context.py --fix-id "$fixId" --task-id T001` 查看候选契约。需要改规格或设计时，编辑 Feature 下 `.runtime/batch-fixes/<fixId>/staged/` 中的 `design.md` 或 `specs/**/*.md`。运行 `batch_fix.py stage-docs --fix-id "$fixId"` 校验。需要同步 TASK 契约字段时，先准备以 TASK ID 为键、字段补丁为值的 JSON，再传 `--tasks-file <path>`。涉及任务或依赖拓扑重排时走正式 Plan。
2. 用 `task_runner.py start --fix-id "$fixId" --task-id T001` 开工。只修改返回范围内的目标代码。生产编译沿用 [TASK 实现协议](../../autodev/autodev-code/references/task-execution.md)。参考 `preview` 或 `begin` 返回的 `compileReferences`，在原批次对应的构建目录按记录的命令编译当前源码。缺少记录时，按当前项目的构建配置和 TASK 实现协议执行。给 `prepare-compile`、`record-compile` 和 `finish-implementation` 都带上 `--fix-id`。
3. 前端先按 [Route 协议](../../autodev/autodev-code/references/frontend-route.md) 重建任务的 Route 记录。调用 `resolve_frontend_html_route.py` 和 `frontend_verification.py` 时传入同一个 `--fix-id`，使用实际 TASK、Run 与 checkout。按当前前端和后端规则完成验证。
4. 全部修改完成后，编译型后端以最终源码的生产编译通过作为进入 Review 的条件。若后一项 TASK 的改动使编译或回检证据过期，用 `task_runner.py resume --fix-id "$fixId" --task-id <TASK> --run-id <RUN>` 重新验证，并再次登记实现。

## Review 与交付

所有选中的 TASK 完成后，先取得当前 Review 范围和 `reviewDigest`。

```bash
python -X utf8 "${pluginPath}/hooks/batch_fix.py" review --fix-id "$fixId"
```

对照返回的修复前备份、实际源码差异和候选契约，核对验收条件、对后续批次的影响和最终编译或回检结果。发现代码问题时，用 `task_runner.py resume --rework --fix-id "$fixId" --task-id <TASK> --run-id <RUN>` 打开该 TASK 返工，再验证、登记实现并重新 Review。全部问题解决后，用当前 `reviewDigest` 和实际通过结论登记交付。

```bash
python -X utf8 "${pluginPath}/hooks/batch_fix.py" finish --fix-id "$fixId" \
  --review-status passed --review-digest "$reviewDigest" --review-summary "$reviewSummary"
```

## 恢复与交接

新会话先运行 `batch_fix.py status`，从 `batchFix.fixId` 获取当前修复 ID。已知 ID 时，用 `status --fix-id "$fixId"` 查看详情。状态为 `active` 时，直接带该 ID 继续现有修复。发布中断用 `resume --fix-id "$fixId"` 重放同一笔事务。发布前可用 `abort --fix-id "$fixId"` 取消。若文件已被其他进程改动，Runner 会保留文件并报告冲突。

如果状态为 `conflict`，撤销未归因的修改后可用 `resume --fix-id "$fixId"` 恢复。需要结束修复并保留工作区文件时，用下面的命令。同一命令可重试中断的取消操作。

```bash
python -X utf8 "${pluginPath}/hooks/batch_fix.py" abort --fix-id "$fixId" --keep-worktree
```

此操作保留冲突记录、备份与候选文档。再次执行 `begin` 前，可能需要手动处理保留下来的改动。不要用 `git checkout` 处理已交付但尚未提交的文件，以免覆盖交付内容。

根据回执中的受影响 TASK、批次和历史产物安排复验。需更新交付文档时，用 `/autobizdevops-artifact-sync` 生成当前接口文档并做增量同步。

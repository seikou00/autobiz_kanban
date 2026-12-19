---
name: autodev-code
description: 在当前仓库的普通对话中执行一个 Code Batch，完成编译与同会话 Review。
version: v3.1
allowed-tools: execute monitor read_file grep glob write_file edit_file write_todos
---

# /autodev-code

每条对话只执行一个 Batch。进入对话先调用现有 TASK Runner 领取当前任务。新开 Code 对话并领取时，默认上一个执行对话及其命令已经停止。Runner 自动接手未交付的 Batch，沿用原 TASK Run、工作区和有效证据。

```bash
python -X utf8 "<pluginPath>/hooks/task_runner.py" next-code-batch
```

- `execute_batch`：在调用任何 TASK 工具之前，先向用户显示返回的 `notice`，报出当前 Batch 的编号、名称，以及本批每个 TASK 的编号和名称。再按返回的执行范围在当前分支执行 [TASK 实现协议](references/task-execution.md)。
- `code_dialogue_already_assigned` 或 `code_dialogue_task_not_assigned` 返回 `requiredAction=next_code_batch` 时，先在当前对话执行领取命令，再按返回结果动作。
- `code_dialogue_superseded`、`requiredAction=end_superseded_code_dialogue` 或 Hook 返回 `CODE_DIALOGUE_SUPERSEDED` 时，执行权已交给新对话，结束本回合。
- `code_dialogue_requires_code_rollback_for_old_execution`：旧 Code 执行态需要先用阶段回退保留源码、重置 Code，再新开对话。
- 看板消息指定 `--expected-batch` 时，领取命令带上原值。`code_batch_dispatch_changed` 表示派发已过期，结束本回合。
- `resume_delivery`：Review 回执已保存。直接用返回的 `batchId` 和 `reviewSummary` 重试下方交付登记。
- `batch_done`：显示返回的 `notice` 后结束本回合。托管模式由看板新开对话，手动模式由用户新开。
- `code_done`：全部 Batch 已完成并通过完成门禁。结束本回合。

只修改本批涉及的生产代码，保留已有未提交改动。禁止切换分支、建 worktree、暂存、提交、合并或触发 Workflow。失败时报告具体编译、验证或权限问题。其他 Batch 保持等待。

每个 TASK 完成后按[代码检视导航](../../references/code-review-guide.md)补充关键变化、业务图和需要人工判断的地方，首次可读时给用户检视页入口。当前批次所有 TASK 实现通过后，在本对话 Review。发现问题直接启动对应 TASK 返修，用原分支编译或回检，再复核实际变更。全部问题解决后登记真实结论。

```bash
python -X utf8 "<pluginPath>/hooks/task_runner.py" finish-code-batch --batch-id "<batchId>" --review-summary "<实际复核结论>"
```

登记成功后报告本批结果，并显示返回的 `notice`。最后一批由 Runner 通过门禁后更新 `code_done`，直接告知用户 Code 已完成。附当前检视页入口和最多三条重点，不粘贴完整差异。

进入 `code_done` 后，用户询问下一阶段时参考 `${pluginPath}/skills/references/ui-continuation-guide.md`。

交付后的功能修复使用 [`/autobizdevops-feature-fix`](../../autobizdevops-feature-fix/SKILL.md) 定位相关批次，在同一修复中验证涉及的 TASK 和仓库。

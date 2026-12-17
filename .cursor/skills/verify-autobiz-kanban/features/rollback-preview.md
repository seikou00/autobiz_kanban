# 预览 Specs 阶段回退

用户在回退前比较重新进入 Specs 和回到 PRD 完成状态的影响，核对将被清理的产物。

## Sub-features

- `choices` 查看可选状态和清理清单。
- `target_in_progress` 预览重新进入 Specs。
- `previous_done` 预览回到 PRD 完成状态。

## How to get to it (user POV)

在 `order-export` 已进入行为规格阶段后，通过 `/autobizdevops-rollback` 选择 `dev.specs`，保留源码并查看两种预览。

## Driving it with verify.py

Preconditions: [PRD 交接](handoff.md)完成，当前状态为 `specs_in_progress`。验证用的规格提案为 `proposal.md`。

```bash
python3.7 -B -X utf8 "${pluginPath}/.cursor/skills/verify-autobiz-kanban/verify.py" rollback-preview
```

- **查看选项**　首次使用 `--to-stage dev.specs --code-source keep --dry-run`，返回两种状态，`confirmationRequired=true` 且 `newCheckpoint` 为空。
- **对比落点**　分别预览 `--state-mode target_in_progress` 和 `--state-mode previous_done`，目标依次为 `specs_in_progress`、`prd_done`。
- **复核影响**　三次预览均列出 `proposal.md` 和 `hooks.ndjson`，已删除产物及拟变更源码清单为空。每次文件快照相同，重读仍为 `specs_in_progress`。

## Gotchas

- 标准路线的首个节点没有前一阶段，无法覆盖两种选项。
- `plannedArtifacts` 是预计清理范围。此路径只验证预览。

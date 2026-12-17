# 从看板和会话跳过节点

用户可以在看板或技能会话中预览跳过 PRD 的结果，再进入行为规格阶段。

## Sub-features

- `board-unknown` 与 `session-unknown` 检查无效节点提示。
- `board-preview` 与 `session-preview` 核对预览落点。
- `board-skip` 与 `session-skip` 对照两种入口的执行结果。

## How to get to it (user POV)

在 `order-export` 的看板上选择跳过需求澄清与 PRD。另建 `order-sync`，从该 Feature 的会话发起同一操作。

## Driving it with verify.py

Preconditions: 两次操作各自从新建的标准 Feature 开始，`skippableNodes` 包含 `biz.prd`。

```bash
python3.7 -B -X utf8 "${pluginPath}/.cursor/skills/verify-autobiz-kanban/verify.py" skip
```

- **错误提示**　分别预览 `--skip-node dev.invalid`，两次均返回 `ok=false` 并指出无效节点。
- **预览**　两个入口的 `--skip-node biz.prd --dry-run` 都指向 `specs_in_progress`，文件快照不变。
- **执行**　分别提交跳过操作。两个 Feature 的 `workflowSkippedNodes` 均为 `["biz.prd"]`，看板显示 PRD 已跳过、Specs 进行中。各自的 `hooks.ndjson` 记录成功的 `node-skip`。

## Gotchas

- 未知节点在看板入口的退出码为 0，错误在 `message` 中。会话入口退出码为 1，错误在 `errors` 中。
- 跳过的节点仍在看板中，状态为 `skipped`。

# 完成 PRD 并进入 Specs

需求负责人发现缺少的交付物，补齐订单导出需求和后端范围后，将需求交给开发。

## Sub-features

- `missing` 检查缺件提示。
- `draft`、`scope` 与 `confirm` 核对草稿和 UI 范围。
- `preview`、`complete` 与 `validate` 验证 PRD 定稿。
- `enter-specs` 检查看板与会话交接。

## How to get to it (user POV)

从 `/autobiz` 的需求澄清阶段完成 PRD，再从看板继续到 `/autodev` 的行为规格阶段。

## Driving it with verify.py

Preconditions: 标准 Feature 处于 `prd_in_progress`，尚无 PRD 和 UI 范围文件。样例需求只提供 CSV 导出接口。

```bash
python3.7 -B -X utf8 "${pluginPath}/.cursor/skills/verify-autobiz-kanban/verify.py" handoff
```

- **缺件**　预览 `prd_done` 返回失败，列出 `PRD.md` 和 `UI_CONTEXT.json`，工作区快照不变。
- **补齐**　写入样例 PRD 并通过草稿校验。确认无需 UI 后，`UI_CONTEXT.json` 显示 `uiRequired=false`、`decisionStatus=confirmed`，Markdown 视图写明原因。
- **定稿**　再次预览可达 `prd_done`，提交后正式校验通过。详情中 PRD 节点为 `done`，两项产物均为 `generated`。
- **继续**　会话给出 `autodev-specs`。进入 `specs_in_progress` 后，详情与路由均指向 `dev.specs`。

## Gotchas

- 精简路线没有 PRD 阶段，校验结果中的 `skipped=true` 表示未执行该项校验。
- `prd_done` 时当前节点仍为 `biz.prd`，下一步才进入 Specs。

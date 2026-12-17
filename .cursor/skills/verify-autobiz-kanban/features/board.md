# 查看项目看板与继续操作

用户在同一项目切换标准和精简路线的需求，从看板详情继续对应的工作。

## Sub-features

- `create-lean` 为小改动选择精简路线。
- `overview` 与 `detail` 对照项目概览和两个 Feature 的详情。
- `checkpoint` 与 `route` 核对会话的继续操作。

## How to get to it (user POV)

在 `shop` 的标准需求旁新建精简需求 `order-fix`。从项目概览依次打开两条记录，查看各自的继续操作。

## Driving it with verify.py

Preconditions: `order-export` 已就绪，模板目录中有 `lean`。

```bash
python3.7 -B -X utf8 "${pluginPath}/.cursor/skills/verify-autobiz-kanban/verify.py" board
```

- **概览**　使用 `--workflow-template lean` 创建第二条记录。`--mode project` 返回两个进行中的 Feature。
- **详情**　分别查看 `--mode run`。节点顺序与概览一致，标准路线停在 `biz.prd`，精简路线只有 `dev.specs → dev.code → ops.archive`。
- **继续**　标准记录对应 `prd_in_progress` 和 `autobiz-requirement-discuss`，精简记录对应 `specs_in_progress` 和 `autodev-specs`。

## Gotchas

- 按 `featureId` 匹配概览与详情。精简路线看 `workflowTemplate`。
- 进行中节点的 `recommendedNextSkill` 可能为空，查看 `nextAction.slashSkill`。

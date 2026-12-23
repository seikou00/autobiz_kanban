---
name: autobizdevops-lite-plan
description: 为 lite-v1 Feature 澄清需求、确认多仓范围并形成轻量规格与计划。
version: v1.0
---

# 轻量规格与计划

读取 `read_state_json.py --feature <slug>` 和 `resolve_next_skill.py --json`。仅在 `lite-v1` 的 `lite_plan_in_progress` 执行。规划期间只读代码，用文件工具写当前 Feature 的产物或项目词汇表 `CONTEXT.md`。有影响验收的歧义时，按共享 `skills/references/ask-user-question.md` 澄清。

```bash
python -X utf8 "${pluginPath}/hooks/lite_delivery.py" inspect
```

从候选仓库和会话 `<SCOPE>` 核对本次范围。同一个 Git 根下的组件共享 `repoId`，以 Git 根相对目录区分。若为 `deferred`，运行 `lite_delivery.py bind` 绑定 `WORKSPACE_PATH` 或当前目录，也可用 `bind --path <会话或用户确认的组件目录或完整 Git 根>`。检查各组件的代码、约束与实际验证入口。需要修改共享配置或从 Git 根验证时，确认完整 Git 根已绑定并纳入计划。

在 Feature 目录写 `LITE_SPEC.md`，使用 `## 目标`、`## 验收标准`、`## 仓库与计划` 三节。验收项写可观察结果，仓库与计划列出每个参与的 `repoId`、组件目录、实现或仅验证职责及验证方式。`--repo R01` 选择该仓全部绑定组件。需要指定组件时，使用 `--repo "R01:后台服务/A" --verify-only "R01:后台服务/B"`。

```bash
python -X utf8 "${pluginPath}/hooks/lite_delivery.py" plan --repo R01 --verify-only R02
python -X utf8 "${pluginPath}/hooks/stage_gate.py" validate --stage lite.plan --feature "${feature}"
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint lite_plan_done --expected-lite-plan-sha256 "<plan 返回的摘要>"
```

最后一条命令独立执行，由平台 Human Gate 请求批准。若被拒绝或摘要变化，留在当前阶段。成功后汇报验收及批准的仓库、组件范围，通过看板继续 `/autobizdevops-lite-code`。

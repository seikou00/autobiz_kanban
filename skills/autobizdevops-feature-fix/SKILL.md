---
name: autobizdevops-feature-fix
description: 根据功能缺陷或行为变更定位已交付的 Feature，统一修复标准流程的多个 Code Batch 或 lite-v1 的多个仓库组件。
---

# Feature 修复

修复正式发布后，按[代码检视导航](../references/code-review-guide.md)核实受影响文件的最新定位，只对关键行为一次提交精简说明，附检视入口。报告刷新后告诉用户可在 Feature 看板「代码实现」或「多仓实现与自验」节点的「产物」列表点击更新后的「代码检视报告」打开 HTML，并给出本地 `review-guide/index.html` 路径。机械改动跳过，不因展示诊断返工。暂存、冲突和恢复过程中保留上次已交付的检视版本。

当用户描述已交付功能的缺陷或期待的新行为时使用。先运行 `hooks/batch_fix.py locate --query "<用户描述>"`，有文件或契约 ID 时加 `--file` 或 `--ref`。默认搜索注入的 Feature。没有注入时搜索当前项目的活跃 Feature，也可用 `--all-features` 扩大搜索。

展示命中的 Feature、验收条件和关联产物。标准流程展示 PRD、Proposal、Specs、Design 与 Batch/TASK。Lite 展示 `LITE_SPEC.md` 与仓库和组件。区分拟修改范围和仅受影响的范围，按[共享提问协议](../references/ask-user-question.md)确认范围和预期行为。之后按[修复流程](references/fix-workflow.md)执行 `preview`、`begin`、`stage-docs`、实现、验证、`review` 和 `finish`。标准流程修复已通过 Code 对话交付的 Batch。并行 Worktree 交付可搜索，但需要走原交付流程处理。

在同一个 `fixId` 下编辑暂存文档、在原仓库修改并验证源码，再由 `finish` 发布已复核的产物。Lite 规格变更在 `finish` 时用本次复核返回的 `litePlanSha256` 请求批准。完成后汇报改动、验收证据和需要复验或同步的产物，并说明可从 Code/Lite 节点的「产物」列表打开更新后的「代码检视报告」，本地备用路径为 `review-guide/index.html`。接手续做先用 `status` 获取 `batchFix.fixId`，发布中断用 `resume` 重放，发布前用 `abort` 撤销归属于 Fix 的源码改动。

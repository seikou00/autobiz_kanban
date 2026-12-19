---
name: autobizdevops-lite-code
description: 按已批准的轻量规格在一个会话中实现和验证多个仓库，再交接 CI/CD。
version: v1.0
---

# 多仓实现与自验

读取 `read_state_json.py --feature <slug>`、`resolve_next_skill.py --json` 和 Feature 的 `LITE_SPEC.md`。确认当前记录为 `lite-v1`。从 `lite_plan_done` 进入实现，若已处于 `lite_code_in_progress` 则续跑。

```bash
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint lite_code_in_progress
python -X utf8 "${pluginPath}/hooks/lite_delivery.py" begin
```

按 `begin` 返回的 Git 根和批准范围执行。使用文件写入工具在获准实现的组件内修改源码，保留整仓已有用户改动。逐仓检查 diff、验收项、接口兼容和必要异常。批准范围变化时回退重新审批。若原有分支、HEAD 或暂存区已变化，先与用户核对。

每个组件完成一段业务改动，在首次验证前按[代码检视导航](../references/code-review-guide.md)刷新草稿并提交验收项、关键判断和图关系。首次可读时给出检视页入口。仅验证组件只展示依赖和验证信息。验证与摘要会自动刷新结果，交付时再次附入口和最多三条重点。

在默认会话目录调用验证脚本。批准范围只有一个目录时，默认在该目录执行。同仓有多个批准组件时，用 `--subdir` 指定 Git 根相对目录并逐个验证。`--subdir .` 明确要求在 Git 根执行，需批准完整 Git 根。按工程的验证入口运行适用的编译、测试、lint 或 typecheck。

```bash
python -X utf8 "${pluginPath}/hooks/lite_delivery.py" verify --repo R01 -- npm run typecheck
python -X utf8 "${pluginPath}/hooks/lite_delivery.py" verify --repo R02 --subdir "后台服务/A" -- python -m unittest discover
```

验证失败时保持 `lite_code_in_progress`。同一 Git 根的改动变化后，重新验证该仓已批准的全部组件。其他 Git 根的有效回执可继续使用。

```bash
python -X utf8 "${pluginPath}/hooks/lite_delivery.py" summarize --review "<验收覆盖、跨仓复核和不适用的检查>"
python -X utf8 "${pluginPath}/hooks/stage_gate.py" validate --stage lite.code --feature "${feature}"
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint lite_code_done
```

`DELIVERY_SUMMARY.md` 记录每仓 Git 根、批准组件、Git 根相对改动路径和验证目录。完成后由看板派发 `/autoops-cicd`。CI/CD 按摘要逐仓核对，仅在用户要求提交时使用任务卡流程提交摘要列出的文件。

## 修复已交付功能

使用 [`/autobizdevops-feature-fix`](../autobizdevops-feature-fix/SKILL.md) 根据用户描述定位 Feature、`LITE_SPEC.md` 和仓库组件。向用户确认拟修复范围和验收行为，再在同一 `fixId` 下修改暂存规格与获准组件。用 `batch_fix.py verify` 逐仓验证，复核后由 `finish` 同步已批准规格、验证回执和 `DELIVERY_SUMMARY.md`，再按新摘要交接 CI/CD。规格有改动时，在发布前请求用户批准复核返回的 `litePlanSha256`。

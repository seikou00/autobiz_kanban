---
name: autodev-test-review
description: "Test 阶段代码检视节点（test.review）：运行 hooks/run_review.py 对本次未提交改动做规则检视，产出 review/review.json、review/summary.json、CODE_REVIEW.md 与中间版报告；可选节点，可在 testNodes 中跳过并写明原因。Use when test.review 节点启用，需要执行代码检视。Not for: 修改业务代码、起服务、跑单测/版本回归测试、端到端验证、接口到库断言、验收判定与五块总结。"
version: v1.0
---

# autodev-test-review

## 职责

**只做代码检视**：调用 `hooks/run_review.py` 扫描本次工作区改动，生成检视结果、总结与中间版报告。
本节点是看板节点 `test.review`（`test_review_in_progress` → `test_review_done`），位于 `test.e2e` 之后、`test.runtime` 之前，是**可选节点**（可选跳过，须写原因）。

**不做**：不修改业务代码、不起服务、不跑定向单测/版本回归测试、不做端到端验证、不写验收判定与 `dev.test` 五块总结、不停止已有服务。

路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

**命令一条一条跑**（Test 节点命令不写 `cd … && …`、管道、`2>&1`；宿主会直接拒掉这种复合写法，实测报错：`Command forbidden: unsupported or dynamic shell syntax`）；流程记录 `flow.json` 用
`python -X utf8 "<插件根目录>/hooks/flow_sections.py" --feature "<特性名>"` 读，不要手写 `python -c` 猜结构。
完整规则见 `<插件根目录>/skills/references/command-execution.md`。

## 0. 节点入口与出口

进入节点先推进起点 checkpoint（幂等）：

```bash
python "<插件根目录>/hooks/update_checkpoint.py" --feature "<特性名>" --checkpoint test_review_in_progress
```

**先读 `review/test-scope.json` 的 `testNodes`**：

- `test.review` 为 `skipped` → 本节点不应被执行（看板会桥接跳过），直接结束本回合；
- 缺失或为 `enabled` → 按下面流程执行代码检视。

## 1. 执行代码检视

```bash
python "<插件根目录>/hooks/run_review.py" --feature "<特性名>"
```

- 默认扫描工作区未提交改动（暂存区 + 工作区 + 未跟踪文件）；需要指定仓库根时加 `--repo "<代码仓库根>"`，指定文件时加 `--files <a,b>`。
- 产物：`review/review.json`（检视原始结果）、`review/summary.json`（检视总结）、`CODE_REVIEW.md`（人读报告）、`review.html`（中间版报告页，最终版由 `dev.test` 刷新）。
- 只读现有检视结果，**不要手写或伪造 `review/review.json` / 通过结论**；`run_review.py` 失败或没有可检视改动时，按其输出如实报告，不伪造成功。
- 规则范围由 `board_core/review/review_config.json` 控制，不改业务代码。
- `run_review.py` 的输出末尾会直接打出**还差哪一节收尾总结**（`dev.delivery` 交付总结）
  的文件路径、模板与入库命令 —— **照着那个写**，口径见
  `<插件根目录>/skills/SUMMARY-CONTRACT.md` 的 `dev.delivery` 一节。
  这一节**由 `dev.test` 节点收口时交**（本节点只产出检视结果与提示，不代交）。

## 2. 完成节点

```bash
python "<插件根目录>/hooks/update_checkpoint.py" --feature "<特性名>" --checkpoint test_review_done
```

推进成功后按 `${pluginPath}/skills/references/ui-continuation-guide.md` 处理阶段完成：
输出检视结论与产物，提醒用户回到项目 UI、打开当前 Feature，按看板下一步提示新建对话进入 `dev.test`；
**不得在当前对话中直接调用下一节点技能**。

## 3. 跳过本节点

- 在准备阶段由用户选择跳过：`review/test-context.json` 的 `testNodes.test.review` 写
  `{"state": "skipped", "reason": "<原因>"}`，再重跑 `prepare_test.py --stage scope`；
  未写原因会由 `testselection` / `preflight.check_test_selection` 报错。
- **运行时不再有跳过入口**：看板节点卡片上的「跳过当前节点」按钮已移除
  （插件不再向宿主注册 `skip_node` 命令），`hooks/skip_node.py` 也不再是看板 UI 的入口。
  本节点是否执行在准备阶段一次定下来 —— 走到本节点时若 `testNodes.test.review` 是
  `skipped`，直接结束本回合，不在运行时临时改口径。
- **跳过原因会被记进 feature 记录**：准备阶段声明的 `reason` 写进该 feature 记录的
  `workflowSkipReasons`（`{"test.review": "<原因>"}`）；报告第 6 章据此渲染
  「本轮按节点决策未做代码检视（原因…）」，**与「压根没扫到文件」区分开** ——
  所以 `reason` 一定要写，缺了就只剩一句「未做」，读者分不清是主动跳过还是没扫到文件。

### 3.1 跳过时的产出要求（主动跳过 ≠ 没扫到文件）

- **主动跳过**（用户在准备阶段选跳过）与**扫不到文件**（工作区没有未提交改动、
  不是 git 仓库）是两回事，报告里必须分得清：
  - 主动跳过 → **交付总结（`dev.delivery`）与本节点输出里写明「本次未做代码检视」+ 跳过原因**
    （原因取 `review/test-context.json` 的 `testNodes.test.review.reason`，
    或 feature 记录 `workflowSkipReasons["test.review"]`）；**不要**写成「工作区没有未提交改动 / 不是 git 仓库」
    这类与事实不符的解释，也**不伪造**检视结论或 `review/review.json`。
  - 扫不到文件 → 那是 `run_review.py` 自己的结论（`review/summary.json` 里
    scope 为 `clean` / `unavailable`），如实引用，不改写、不美化。
- **跳过也要交交付总结**：跳过 `test.review` 时 `dev.delivery` 这一节**仍然要交** ——
  整节写明「本轮未做代码检视及原因」，比整节不交强（少了它，交付结论就没有依据与边界说明）。
  文件与写法见 `<插件根目录>/skills/SUMMARY-CONTRACT.md` 的 `dev.delivery` 一节；
  写完跑一次入库：

  ```bash
  python "<插件根目录>/hooks/collect_summary.py" --feature "<特性名>" --node dev.delivery
  ```

- 跳过后**不跑 `run_review.py`**，也不手工推进 `test_review_done` ——
  跳过的 checkpoint 推进由准备阶段的选择写入（`apply_test_selection.py`）；后续 `dev.test` 仍可继续收口。

## 本技能不覆盖的事

不确定测试范围与测试方案、不生成 E2E 用例/数据、不探测共享环境资源、不造数、不起服务、不跑定向单测与版本回归测试、不做浏览器端到端执行、不做验收判定与五块总结。需要时交给 `test.prepare` / `test.runtime` / `test.e2e` / `dev.test` 节点技能。

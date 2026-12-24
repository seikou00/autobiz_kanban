# 测试覆盖与截图核对根因修复说明

## 1. 背景

执行 `dev.test` 时出现四个问题：

| # | 现象 | 根因 |
|---|---|---|
| 1 | 探测数据只覆盖一种场景就停止，其他场景没有数据 | 没有门禁要求「每个场景都要有独立的数据条目和探测记录」，共享同一份数据也能通过 |
| 2 | 造数同样只覆盖一种场景就停止 | 用例可以共用同一个 `data` id，且没有要求 PRD 验收点逐条落到用例 |
| 3 | 被动波及的页面没有造数和测试，只截了一张空页面图 | 影响分析不区分直接改动与被动波及；准备阶段只为 PRD 验收点生成用例，波及页面被漏掉 |
| 4 | 截图没有核对是否对得上场景，不符要求的图留在产物里 | 端到端结果没有逐图核对字段，孤立图/探索图/不符图没有清理机制 |

本次修复只改插件侧的确定性门禁、脚本与技能文档；**不修改业务仓库、数据库结构、Agent 核心或 CI**。

## 2. 代码改动

### 2.1 被动波及页面识别（问题 3）

涉及：`board_core/review/impact.py`、`hooks/prepare_test.py`

- `analyze_frontend()` 的 `affectedPages` 条目增加：
  - `impactKind`：`direct`（前端改动页面/接口/代理直连）或 `collateral`（后端接口调用链、路由配置波及）
  - `collateral`：布尔值。
- `prepare_test.py` 生成用例骨架时（有 PRD 验收点也追加）为每个波及页面生成用例：
  - `criteria: []`、`impactPage: <页面>`、`collateral: true`、`source: "impact"`。

### 2.2 场景数据覆盖门禁（问题 1、2）

涉及：`board_core/review/preflight.py`

- 新增 `check_impact_page_coverage()`：影响分析存在 `affectedPages` 时，每个页面都必须有对应用例；
  **波及页面的用例不得使用 `dataIndependent` 绕过造数**，且必须有非空、非弱断言。
- 新增 `check_scenario_data_coverage()`：
  - 非 `dataIndependent` 用例不得共用同一个 `data` id；
  - 引用的 `data` id 必须存在于 `test-data.json`，且在 `data-probe.json` 中有探测记录。
- 修改 `check_browser_cases()`：允许波及页面用例 `criteria: []`，同时要求 PRD 每条验收标准都有用例覆盖。
- 上述门禁已接入 `check_before_run` 与 `check_all`。

### 2.3 截图核对与清理（问题 4）

涉及：`board_core/review/preflight.py`、`board_core/review/browserplan.py`、`hooks/prune_shots.py`

- `browserplan.py` 的结果模板补充 `focus`，便于核对截图是否拍的是原定验证焦点。
- `check_e2e_scope_alignment()` 增加：
  - 每个带 `shot` 的结果必须有 `shotReview`：`case`、`shot`、`scenario`、`observed`、`matchesScenario`；
  - `matchesScenario=false` 直接报错「不符，不得保留」；
  - 校验 `shotReview` 的 `case`/`shot`/`page` 与用例一致，`focus` 与用例一致；
  - 禁止多用例共用同一张截图、禁止使用 `explore/` 探索图作为证据；
  - `review/evidence/screenshots/` 下未被任何保留用例引用的图片会报错并提示用 `prune_shots.py` 清理。
- 新增 `hooks/prune_shots.py`：
  - 删除 `matchesScenario=false` 的截图、`screenshots/` 下孤儿图、`explore/` 探索图（默认清，`--keep-explore` 可保留）；
  - 支持 `--dry-run` / `--project-dir`；只删 `review/evidence/` 内图片，不修改 `browser-test.json`。

## 3. 技能文档更新

- `skills/autodev/autodev-test-data/SKILL.md`：新增「所有场景都要探测与造数（不得探到一种就停）」，明确波及页面也要造数。
- `skills/autodev/autodev-test-data/references/env-resources.md`：补充每个场景独立数据 id 与探测记录要求。
- `skills/autodev/autodev-test-browser/SKILL.md`：补充波及页面用例规范、独立造数、`shotReview` 与截图清理步骤。
- `skills/autodev/autodev-test-browser/references/browser-e2e.md`：新增 `shotReview` 字段示例、截图核对规则与 `prune_shots.py` 用法。
- `skills/autodev/autodev-test/SKILL.md`：同步阶段 2/4 的输入、输出与完成条件。

## 4. 验证

| 命令 | 结果 |
|---|---|
| `python scripts/smoke_scenario_coverage_shots.py` | ALL OK |
| `python -m unittest tests.test_review_gates tests.test_hook_rules -q` | 114 tests OK |
| `python scripts/smoke_data_and_shot.py` | 32 / 32 通过 |
| `python scripts/smoke_test_node_issues.py` | 121 / 121 符合预期 |
| `python scripts/smoke_impact_analysis.py` | 通过 |
| `python scripts/smoke_evidence_and_coverage.py` | 全部通过 |
| `python scripts/smoke_real_scenario.py` | 全部通过 |
| `python scripts/smoke_shot_version.py` | 全部通过 |
| `python scripts/smoke_summary_report.py` | 7 / 7 通过 |
| `python scripts/smoke_delivery_section.py` | 通过 |
| `python scripts/smoke_test_artifacts.py` | 通过 |

## 5. 边界说明

- 插件不做图像语义识别；「截图是否是该场景验证内容」由执行者在 `shotReview.scenario/observed`
  中如实记录，`matchesScenario` 必须是布尔值，门禁负责校验结构、用例身份、页面、焦点与引用一致性。
- `prune_shots.py` 不会自动改 `browser-test.json`；删除不符截图后，收工检查仍会提示「截图找不到」，
  促使重拍或把用例改为未执行并写明原因。

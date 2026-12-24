# Test 节点执行情况 —— 报告页上逐节点列口径与实况

**日期**：2026-12-22
**起因**：用户问「现在 test 阶段分成了五步，这个有没有在生成的 reviewhtml 中展示，执行了哪些，跳过了哪些节点吗？」

## 结论：原来**没有**

改之前，报告页上跟这五个 Test 节点有关的只有两处：

| 位置 | 内容 | 说的是什么 |
| --- | --- | --- |
| 0.4「验证覆盖一览」里的「Test 节点选择」一行 | `测试准备=启用；端到端验证=跳过（…）；…` | **口径** —— 这一轮选了哪些节点 |
| 11.4「各阶段总结」 | 只有真跑了并交了总结的节点才有条目 | **跑了且有结论的节点** |

两处之间缺了一层：**选了「启用」但实际没跑的节点，报告页上一个字都没有**。

实测（假后端 + 夹具，`diagnostics/repro_review_html_test_nodes.py` 场景 B）：
把「定向测试」设为启用、但不交总结，它在 HTML 里**只出现 1 次** ——
就是那行口径里的「定向测试=启用」。没有「未执行」、没有「没交总结」、没有痕迹。

**读者分不清「这个节点跑了并通过」和「这个节点压根没跑」** ——
这跟把 test 阶段拆成五步的目的（让读者看清每一步跑了什么）是冲突的。

顺带发现一处读法混乱：0.4 那行的「跳过原因」半句用的是**节点 id**
（`test.e2e：本次没有可用的浏览器环境`），而前半句用的是**显示名**
（`端到端验证=跳过`）—— 同一句话里两套叫法，读者要自己对得上。

## 改了什么

### 1. 新增事实模块 `board_core/review/testnodes.py`

`node_rows(feature_dir, sections)` —— 五个节点各一行，三段信息：

| 段 | 来源 | 说明 |
| --- | --- | --- |
| **本轮口径** | `testselection`（用户选择 + 看板运行时跳过） | 「启用」/「跳过」；跳过带原因 |
| **实际执行** | 该节点有没有交总结（`summaries/<节点 id>.json` 或流程记录小节） | 已执行并有结论 / 已执行但没交节点总结 / 未执行 / 已跳过 |
| **证据** | `board_config.json` 里该节点声明的**必需产物**有没有落盘 | 缺哪些文件 |

**判「跑了没跑」只看必需产物** —— `dev.test` 声明了 `review.html`（交付报告页本身），
报告生成完它一定在；拿它判「跑没跑」，任何一轮都会显示成「跑了」。

**必需产物清单不另抄** —— 事实源仍是 `board_config.json` 的 `artifacts.outputs`，
为此在 `board_core/review/node_scope.py` 加了 `node_artifact_specs(node_id)`
（返回 `path` / `label` / `required`）。

### 2. 页面与 Markdown 同源

- **位置**：**单独成 0.7「Test 节点执行情况」小节**（交付速览篇的最后一节，
  读者先看的部分），不是挂在 0.6 下面。
  - 小节定义：`board_core/review/outline.py` 的 `CHAPTERS` 里 CH 00 新增
    `("0.7", "Test 节点执行情况", "ok", "test_node_execution")`
    （**编号不重排** —— 0.1–0.6 原样，同 1.2 / 3.4 / 5.6 的先例）；
  - Markdown：`AI_DELIVERY_REPORT.md` 的 0.7 由
    `board_core/review/delivery.py::_sec_test_node_execution` 渲染，
    来源键注册在 `_SECTION_RENDERERS`；
  - 页面：`board_core/review/page.py::_test_nodes_panel` 挂在
    `_SECTION_WIDGETS["0.7"]`。
- **视图模型**：`board_core/review/overview.py::_test_nodes` 把这份数据
  交给页面（`view["testNodes"]`）。

**为什么单独成节而不是挂在 0.6 下面** —— 挂在小节下面会让读者以为它是
浏览器端到端的一部分；独立成节有自己的编号与标题，侧栏目录里能直接跳过去。

### 3. 节点 id 不再出现在给人读的句子里

0.4 那行的「跳过原因」改用**显示名**（`端到端验证：本次没有可用的浏览器环境`）。
节点 id 仍保留在内嵌 JSON 与证据文件路径里（那是真实数据，不是句子）。

### 4. 真跑页面时发现并修掉的一个 bug（class 串扰）

新表最初复用了 0.4 验证覆盖表的行 class（`verification-row vfunc-row`）。
**页面上表头在、行全不见了** —— 原因不在 HTML，在 JS：

```js
initPagination({ rows: '.vfunc-row', ... })   // 0.4 验证覆盖表的分页
→ rows.forEach(function (row) { row.hidden = true; });
```

分页脚本按 class 选中**全页**的行，把别的表的行也收进自己的集合再隐藏。
**HTML 里行是在的**（单测全绿、脚本检查也全过），只有真跑页面才暴露。

改法：新表用独立 class `test-node-row`，表格加 `test-node-table` 独立列宽
（22% / 15% / 20% / 43%，说明列最宽 —— 跳过原因与缺产物都放那儿，
挤在窄列里会断成竖条）。

**这一条已补成单测与验收脚本**：行 class 不撞车、表格有独立列宽定义。

## 效果（实跑）

场景 B（定向测试选了启用但没跑）的页面原文：

```
Test 节点执行情况 | 已执行并有结论 1；未执行 2；已跳过 2

节点         | 本轮口径         | 实际执行         | 结论与说明
测试准备     | 启用（必做）     | 已执行并有结论   | 编译通过，服务已起
端到端验证   | 跳过             | 已跳过           | 本次没有可用的浏览器环境
代码检视     | 跳过             | 已跳过           | 改动只是配置项，不做代码检视
定向测试     | 启用（可选）     | 未执行           | 缺产物：review/evidence/unit-test.json
测试验收与收口 | 启用（必做）   | 未执行           | 缺产物：review/evidence/verification.json
```

**演示页**：`python scripts/make_test_nodes_preview.py` → `preview/F-TEST-NODES/review.html`
（五个节点五种状态全覆盖）。

## 验证

| 命令 | 结果 |
| --- | --- |
| `python diagnostics/repro_review_html_test_nodes.py` | **31 项全过**（含 class 串扰检查、面板位置检查与场景 B） |
| `python -m unittest discover -s tests` | **227 通过 / 0 失败**（改前 206，新增 `tests/test_test_node_execution.py` 21 条） |
| `python scripts/run_smoke.py` | **12 个脚本全过** |
| `python scripts/make_test_nodes_preview.py` | 演示报告页生成正常，浏览器实跑确认 0.7 独立成节、五行可见、无横向滚动条 |

## 没验证什么

- **本机没有被测工程**（focusone 与前端仓库都不在这台机器）——
  上面全部基于假后端与夹具，**没有对真实 Java 仓库跑过一轮**。
- 没验证真实浏览器端到端场景下的报告页（截图回放不在本轮范围）。

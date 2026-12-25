# 代码检视导航

标准版 Code 与精简版 Lite Code 共用本说明。沿用平台注入的工作区和 Feature，检视只写当前 Feature 的 `review-guide/`。设置 `AUTOBIZ_REVIEW_GUIDE=0` 时跳过。生成失败只告知原因，继续原流程。检视不改变交付、编译、验证和人工批准。

## 一次提交关键变化

- 标准版在 TASK 登记后自动刷新事实。同一 Batch 内还会继续修改的文件，等本批最后一次改动稳定后合并说明，可与本批已有 Review 一起完成。不要跨对话或跨批次延后。长任务可在首个可读分支完成时给出草稿。
- Lite 在首次验证前刷新可读草稿。跨组件的同一操作合并说明，仅验证组件只看验证记录。verify、summarize 自动更新，不重复刷新。已交付功能的修复等正式发布后再更新。
- 复用实现和 Review 已读到的证据。无净变化、纯文案、重复 SQL 方言适配、简单枚举或格式调整，使用自动清单，跳过逐文件说明。破坏性迁移、持久化值、权限或 API 契约有独立变化时单独说明。不要为写检视页发起额外模型调用、全仓扫描或测试。

需要说明时，先一次获取当前版本和定位。已知目标时可重复追加 `--target R01:src/Visit.java` 或 `--target 相对路径`。不加目标会返回所有文件的精简定位。

```bash
python -X utf8 "${pluginPath}/hooks/review_guide.py" refresh --compact
```

需要候选范围时可显式追加 --anchors，默认 compact 输出保持原有定位字段。

只使用当前对话负责的文件。旧格式的 `side`、`line` 继续有效，范围说明可增加 `behaviorType`、`context`、`anchor` 和 `relatedAnchors`。`anchor` 使用 `side`、`startLine`、`endLine`，可附 `symbol`、`role`、`match`。主范围至少覆盖一条变更行，`match` 应落在该范围内。一个问题选一个能证明判断、异常或副作用的主范围，方法签名只有在问题关于入口或签名时使用。以 UTF-8 JSON 通过标准输入一次提交，替换列出文件的整组说明。

```bash
python -X utf8 "${pluginPath}/hooks/review_guide.py" refresh --notes --compact
```

示例中的版本、文件、行号和业务事实均需替换为本次真实数据。

```json
{"revision":"<revision>","notes":[{"repo":"R01","path":"src/OrderService.java","version":"<version>",
  "behaviorType":"added","context":"原接口没有幂等处理","after":"按请求编号复用已有订单",
  "question":"并发请求能否绕过去重？","side":"new","line":42,
  "anchor":{"side":"new","startLine":42,"endLine":51,"symbol":"findOrCreate","role":"branch","match":"requestId"}}]}
```

## 取舍与证据

- `level=0` 为需要优先确认的决定，如放行条件、损失风险、兼容性取舍。每个 Feature 通常 0～3 个独立决定，真实高风险如实保留。
- `behaviorType=added` 只写 `after`，旧 `before` 在新增文件中按背景显示。`changed` 写 `before` 和 `after`，`removed` 只写 `before`。省略类型时，新增文件按 added，删除文件按 removed，修改或重命名按 changed。
- `level=1` 为关键实现，如入口、异常返回和状态变化，默认使用此级。 `level=2` 为必要的配套说明。可选的 trigger、impact、relation 只补充新信息。ref 只填已经核实的验收原文、所属任务标题或引用，无把握则省略。
- `scene` 按用户操作命名，复用返回的 scenes。跨组件、跨 TASK 复用完全相同的节点名。分支使用相同 from，分别填写 branch 和 to。只记录有依据的边。未知关系省略 from、to，使用 flow 和 order 表示阅读顺序。
- flow 用于分支，sequence 用于交互，state 用于状态迁移，class 只允许真实类型名称，禁止用「校验信息」「接受提交」等动作充当类名。er 需核实实体关系和 cardinality，允许 `||--||`、`||--o{`、`||--|{`、`||--o|`、`}o--o{`。
- 提交后只看成功回执。图不连通、优先级过多、说明重复由本地脚本处理，禁止为样式、图形或优先级诊断循环补写、重试或再调用模型。版本失效时不沿用旧定位，等正常工作中再次核实最新变化后再提交。不要把规则命中当成缺陷，把静态线索当成运行轨迹，或把计划测试、编译成功当成业务验收通过。

首次可读、交付或修复完成时告诉用户，回到 Feature 看板，在「代码实现」（全流程版）或「多仓实现与自验」（精简版）节点的「产物」列表点击「代码检视报告」即可直接打开 HTML。聊天最多列三条重点，并保留本地 `review-guide/index.html` 路径和 `review-guide/INDEX.md` 备用入口。打开报告查看差异，已看状态只存在浏览器本地。复制复核请求只生成文字。可用 `review_guide.py rebuild --compact` 恢复页面，按需传 `--workspace` 和 `--feature`，无需重跑交付。不要直接编辑索引。页面可能包含源码，按源码权限保管，禁止上传外部服务。

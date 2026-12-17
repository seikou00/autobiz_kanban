# 前端技能迁移完整修复方案

日期：2026-11-09。本文保留完整设计；当前已按用户要求实现最小执行版。

实施时采用的最新约束（优先于下文原始设计）：

- 没有高保真稿的页面正常按规格实现；已声明来源不可读时沿用降级并记录缺口，不阻断写入、不声称高保真已还原。
- 沿用现有 uiRequired/uiRefs/Route 契约，不新增 UI_CONTEXT/Plan 大版本迁移。
- 用一个 frontend_verification.py 复用静态回检及任务状态，按页面导入/共享样式/配置决定证据失效；不新增顶层 DAG 阶段或验证 Worktree。
- 默认不跑全量 build/lint/test；工程检查与托管预览按需。可读 HTML 的视觉证据可来自已有浏览器工具，或项目已装的 Playwright；不自动安装依赖。
- 新 TASK 冻结 frontendVerificationVersion；旧 TASK run 不回填新版 PASS。finish、Batch gate、候选推广检查当前证据。后端 lane 跳过前端门禁。
- 资源 schema v2 保留真实资源、处理来源/重名/CSS 引用与失败传播。核心 HTML 分析器继续复用。

下文中的完整预研设计仅在与以上实施约束一致时适用，未列入最小版的增强不应当作已实现功能。

依据：[迁移差异分析](frontend-skill-migration-analysis.md)。原技能基线 `06cd904718b3dbf60760664192dec48675dbe9ea`；当前项目分析基线 `209af914a361fb938a0ef9dd0c85710ae356df78`。实施前核对最新源码差异。

## 一、目标与边界

目标是恢复原技能的保真原则、上下文和验证能力，并让流程完成状态能反映真实交付质量。

必须达到：

1. 不再把未识别 SVG、图片或图表自动替换成占位块。
2. 原始 HTML、关联 CSS/字体/图片及页面绑定可追溯；缺稿时允许按规格实现并明确标记差异。
3. 前端规则完整、单一来源、引用有效，实际执行入口明确加载。
4. 实现、回检和执行 guard 对允许的操作保持一致。
5. 修复后的当前源码通过实际检查；旧证据不能给新源码放行。
6. 缺输入、缺依赖、环境不可用和实现缺陷分别报告；未执行不等同通过。

保留 Batch DAG、TASK start/finish、lease、Worktree、封存和集成机制。Review 保持只读。前端验证作为受控子步骤加入，行为单测/E2E 不在本次恢复范围；插件自身的回归测试仍正常编写和运行。原始技能仓库保持只读。

现有证据足以修复确定性问题，但尚不能把每个问题归因到某次业务生成；真实页面对照评估负责验证收益。

## 二、目标流程

```text
Plan/准备阶段：声明保真要求、页面绑定、组件能力、验证配方
  ↓
当前 TASK 只读准备：读取前端规则、输入、项目证据；校验缺口
  ↓
TASK start 成功
  ↓
分析 HTML → 资源清单/复制 → 页面结构实现 → 必要组件化与业务接入
  ↓
受控前端验证：静态回检 → 最小工程验证 → 浏览器与视觉核对
  ↓
有可修复缺陷：同一活动 TASK 内定向修复 → 重新验证（默认最多两轮）
  ↓
finish-implementation：检查当前源码绑定证据
  ↓
Batch seal → 只读 Review
  ↓
如有生产返修：start-task-repair → 修改 → 重新前端验证 → finish/seal
  ↓
候选集成：检查影响页面及证据是否失效；必要时重新验证
  ↓
交付汇总：功能、资源、运行、视觉分别展示实际结果
```

已有的“一次 Review 返修后不再 Review”可以保留；该策略不得绕过返修后的前端验证。验证不是增加第二轮代码 Review。

对于无法独立运行的页面片段任务，Plan 明确其验证所有者：当前任务完成资源和静态检查，页面集成任务完成浏览器验证；这类任务不得被标记为整页视觉通过，最终交付必须等待页面级证据。

## 三、工作包 A：修复资源处理（P0）

### A1. 决策原则

将资源映射分成“源资源事实”和“替换候选”两部分。脚本不能凭文件名决定最终外观。

| 情形 | 默认处理 |
| --- | --- |
| 未识别、匿名、哈希文件名 SVG | 保留真实资源；候选类别标 unknown |
| 照片、头像、品牌图、插画 | 保留，不因 user/search 等名称命中组件替换 |
| 真实小型图标 | 优先查项目规则和现有图标，视觉足够接近且依赖可用才替换 |
| 简单几何装饰 | 有内容证据且尺寸/颜色/形态可等价实现时才允许 CSS |
| sparkline、趋势图、复合图表 | 标记 chart，禁止 line 子串触发横线替换 |
| 源图表资产 | 可在结构恢复阶段保留；最终需交互/真实数据时必须落地真实图表实现 |
| 必需资源不存在或复制失败 | 记录明确缺口并阻止 assetsReady，不用占位图假装成功 |

删除保留率不超过 30% 的质量要求。保留率仅可作为统计信息，100% 保留不应产生警告。删去 parser “不得改变脚本决策”；改为原始视觉证据优先，覆盖候选时记录理由。

### A2. 解析与复制

- 每条引用记录 sourceHtml、sourceStylesheet（如有）、原始 URL、归一化路径、内容摘要、用途和加载状态。
- HTML 相对 URL 按各自文档位置解析；外部 CSS 的 url 按样式表位置解析。识别 img/srcset、CSS url、SVG href/xlink:href 等适用引用。
- `assets/`、`./assets/`、`../assets/` 按归档范围解析；`/assets/` 必须有明确站点/public 根映射，不能猜成操作系统根目录。
- data URL 保留其类型与内容摘要；fragment、query 分离处理但保留引用语义。远程资源显式标记，不在运行中无限下载或因网络失败替换成假资源。
- 允许访问归档声明的资源根；越界、未知根或不完整归档报缺口。不要为了兼容路径扩大到任意本机文件。
- 去重按规范化源身份和内容摘要；目标文件名包含稳定短摘要，避免两个目录的 logo.svg 互相覆盖。
- 按工程真实样式、资源目录、alias 和 SVG loader 决定 import/URL；不硬编码 `@/src/assets` 或 Tailwind class。
- 复制完成后校验文件存在与摘要；失败退出码非零。调用方将“分析脚本失败”和“必需资源失败”区分处理。

### A3. 映射结构（建议）

```json
{
  "schemaVersion": 2,
  "sourceBundleDigest": "...",
  "assetsReady": true,
  "items": [{
    "assetId": "...",
    "sourceHtml": "...",
    "sourceUrl": "./assets/a1b2c3.svg",
    "resolvedSource": "...",
    "sourceDigest": "...",
    "kind": "unknown",
    "selectedAction": "preserve",
    "candidateReplacement": null,
    "decisionEvidence": [],
    "targetPath": "src/assets/a1b2c3-<digest>.svg",
    "copyStatus": "verified"
  }]
}
```

替换审批是执行者依据视觉/组件证据做出的技术判断，不新增逐图标询问用户流程。缺乏证据时保留。

修改：`process_assets.py`、`prepare_html_analysis.py`、`assets-processing-guide.md`、两条 route SKILL 和两个 parser。

## 四、工作包 B：恢复完整规则与执行上下文（P0）

新增 `skills/autodev/autodev-code/references/frontend-html/references/frontend-policy.md`，作为前端专业规则唯一入口。

从原根技能提取并适配：项目说明顺序、组件/图标/图表选择、视觉约束、行内内容、伸缩布局、真实图表、组件默认样式纠偏、样式收尾。无需搬回原技能的 PRD 确认和任务调度流程。

各层责任明确：

| 层 | 负责 |
| --- | --- |
| 用户要求、Specs | 业务行为、字段和交付目标 |
| HTML 和资源 | 视觉布局、样式、形状与层级 |
| 项目资料和源码 | 技术栈、可复用组件、目录/API/资源接入 |
| frontend-policy | 实现与还原方法、证据不足时如何处理 |
| Workflow/Runtime | 状态、租约、写入权限、验证执行与交付 |
| 分析脚本 | 内容盘点、候选和确定性检查，不能覆盖视觉事实 |

固定读取顺序：当前 TASK 契约 → frontend-policy → 命中 route → 完整原始输入及项目相关证据 → 按 route 推进到 parser。发生截断要补读，但不重复全文加载所有路线。

在 `code_task_context.py` 返回有界的 frontendContext：pageIds、fidelityRequired、视觉来源及摘要、相关资源、准确规则路径、目标页面/路由、已验证组件能力、验证配方和 allowedReads。视觉输入路径须进入合法读取范围，消除“只准读工程 allowedReads”与“必须读原稿”的歧义。

多个 TASK 属于同页时共享页面布局/资源基准和 pageId，保留任务级业务范围。首版不重写 DAG，不依据“可能上下文太多”重新拆分所有任务。

修改：根 SKILL、frontend-route、两条 route、两个 parser、相关 component/reference 文件、Workflow 实现/返修提示、code_task_context、engineering_context 读权限装配。

## 五、工作包 C：输入契约、路由与依赖（P0/P1）

### C1. 保真要求

在 UI capability 声明 `fidelityRequired`、页面标识和 visualSourceRefs，由 writer 投影到 Task，避免多处独立维护。UI_CONTEXT 与 Plan 的读写/校验/摘要同步更新。

| 状态 | 行为 |
| --- | --- |
| 高保真 HTML 来源缺失或页面没有稿件 | 当前任务继续 spec-driven-ui，记录来源缺口和实际实现模式 |
| 无 HTML、任务本来是规格生成 | 正常 spec-driven-ui |
| 有输入且高保真必需 | 不因脚本识别失败改成规格生成；模型可基于原稿继续 |
| 用户已有明确低保真授权 | 保存授权引用和降级原因；显示 degraded，不显示 fidelity passed |
| 归档摘要不符 | 要求修复输入一致性，不消费未经解释的替代文件 |

旧记录缺字段时：已有 HTML route/明确高保真来源记录原始意图；缺稿允许降级，纯 spec-driven 保持无原稿要求；矛盾记录保留缺口，不自动宣称高保真完成。

### C2. 路由

补充 class 级 absolute、inset、left/top/right/bottom 任意值、变体类及设计导出信号。仅出现少量装饰性 absolute 不足以切换整页路线；结合主体区域和布局证据。分类输出 reasons、confidence，显式上游 route 仍保留来源和复核记录。

低置信度时保留原始 HTML 主判断，禁止分类摘要压过实际布局。人工纠偏通过 resolver 正式登记并更新 routeRunId，不能读 standard parser 却写 absolute 证据。

### C3. 依赖能力

准备阶段核实框架、组件库、图标库、图表库、包管理器和真实导出/用法。生成能力表并给当前任务使用。

优先使用已有能力；新增依赖在已有授权与项目依赖策略范围内，由准备环节统一安装并更新锁文件。需要额外授权的依赖问题集中呈现，不在各 TASK 反复询问。缺关键图库且无等价实现时标记能力缺口，不自动降级成静态假图表。

修改：`ui_context.py`、`ui_context_writer.py`、`plan_json.py`、Plan 技能及 UI 投影调用方、`resolve_frontend_html_route.py`、`code_task_context.py`、artifact_check 相应校验。

## 六、工作包 D：受控验证与有限修复（P1）

### D1. 执行位置

新增建议入口 `hooks/frontend_verification.py`，作为 Runtime 管理的 TASK 内验证子步骤；不要求扩充顶层 DAG 的全部阶段枚举。

建议操作：prepare、run-static、run-project-check、start-preview、record-visual-review、stop-preview、finalize、inspect。准确 CLI 实施时按现有命令风格设计，上述名字不是当前可执行命令。

prepare 固定 task/run/batch/worktree/lease、源摘要、代码摘要和实际命令；同一 attempt 幂等。验证期间不修改生产源码，发生修改则 attempt 失效，停止旧预览并创建新 attempt。

### D2. 三类验证

1. **静态回检**：显式运行已有 review_runner，按适用性传完整 source-html/analysis/plan；读取 html-post-review 专业检查规则。0 无发现，1 分 must-fix/suggestion，2 工具执行失败；非零不是全部等同业务缺陷。
2. **最小工程验证**：按项目现有脚本选择必要类型检查或构建。检查脚本实际内容及 pre/post 脚本，不能只凭命令名放行；包含部署、发布、迁移或行为测试的复合脚本不能作为本配方。没有合适命令时记录 not-available，不能捏造 PASS。
3. **浏览器/视觉**：运行真实目标工程，打开准确路由；检查非白屏、资源、控制台致命错误、主要布局、关键内容、图标图表。原始 HTML 作为参考在相同视口/字体/数据状态下查看。桌面至少一个目标视口；明确响应式需求再增加对应视口。

稳定时间、时区、动画、字体加载与数据状态；可优先使用已有业务预览数据/现成场景，必要时在隔离的验证环境提供固定响应，不提交测试 fixture 或更改生产 API。无法获得代表性状态时标为 unverified，不强行生成虚假截图结论。

截图证据必须来自实际生成页面，manifest 的 CDN 示例预览不能替代项目验证。原始 HTML 的脚本在隔离环境、无生产凭据条件下渲染；业务预览默认绑定本地回环地址。

默认以模块、几何布局、资源和明显失真进行核对。像素差异/感知指标作为辅助，先校准再决定是否设置门槛，不先拍脑袋设 95% 相似度。

### D3. Guard 和预览生命周期

验证授权绑定 active TASK、Batch、worktree、lease、attempt、准确 argv/cwd 和环境配方。只允许本次冻结的检查/预览命令；Review 无验证授权，过期 attempt 不可复用。不以 Python wrapper 绕过现有 guard。

更新 `code_execution_guard.py`、必要的 shell 解析、hooks.json 文案、Workflow 提示和 Runtime 指引。当前 hooks 文案还提及已移出的 UTest 放行路径，须同步澄清，兼容旧 run 的逻辑单独隔离。

预览由 Runtime 持有 PID/进程启动身份、端口、日志、启动截止时间和总截止时间；按宿主平台清理进程组。Windows 和 POSIX 均覆盖。崩溃恢复时先核实进程身份，不能按端口杀用户其他进程。完成、失败、取消、失租均停止该 attempt 所有预览资源。

### D4. 有限修复

初次检查 + 最多两轮自动修复；只处理当前 findings。每轮重新绑定实际源码。suggestion 可记录为非阻断；明确 must-fix、工具失败与环境缺口分开。

超预算/两轮后仍不满足，停止当前任务并给出剩余缺陷或环境问题；不要用“建议”重新标记真实阻断缺陷。修复无关页面或全局主题必须有当前缺陷依据。

## 七、工作包 E：证据、完成门禁与集成（P1）

### E1. 证据分层

建议独立 FRONTEND_VERIFICATION 证据，由 Runtime 写入已有工程/证据空间；FRONTEND_ROUTE 只存路由、步骤及引用，不扩成任意大日志。

```json
{
  "schemaVersion": 1,
  "identity": {"taskId":"...", "taskRunId":"...", "batchId":"...", "parallelRunId":"...", "attemptId":"..."},
  "sourceBundleDigest": "...",
  "codeDigest": "...",
  "recipeDigest": "...",
  "environmentDigest": "...",
  "fidelityRequired": true,
  "assets": {"status":"passed", "mappingRef":"..."},
  "static": {"status":"passed", "reportRef":"..."},
  "projectCheck": {"status":"passed", "commandRef":"...", "logRef":"..."},
  "render": {"status":"passed", "pageUrl":"...", "viewport":{"width":1440,"height":900}, "actualScreenshotRef":"..."},
  "visual": {"status":"passed", "referenceScreenshotRef":"...", "findingsRef":"...", "reviewMethod":"agent-visual-review"},
  "overallStatus": "passed"
}
```

示例尺寸只是样例，真实视口由任务/原稿决定。机器检查与视觉判断区分来源；报告文件存在不能单独证明质量通过。

分项状态采用 passed/failed/not-run/not-available/stale；总体区分 passed/has-suggestions/blocked/unverified/degraded/failed，最终以 schema 统一命名。不新增能无条件放行的 unknown 状态。

### E2. 通过条件

finish-implementation 对适用任务检查：绑定正确、必要输入/资源完整、必需检查已执行、无 must-fix、相关摘要仍一致。HTML 还原任务的渲染和视觉未执行时不得总体通过；片段任务依照冻结的验证所有者契约延期到页面级 gate。

禁止只通过 `--review-status passed` 给新版严格任务放行；该参数可以保留为兼容摘要，但真实状态由完整证据推导。skipped-by-user 必须有明确授权引用，只能显示豁免，不能冒充验证通过。

涉及文件集合：目标页面、组件、样式、资源、共享依赖、路由、关键配置和锁文件。暂时不能可靠分析影响范围时，使用相关前端模块的保守快照，宁可多一次验证，避免漏掉全局 CSS 变化。日志、截图、生成目录不能进入代码摘要造成自失效。

### E3. 返修与集成

- 修改源码后旧证据置 stale；返修不能借用原先 passed。
- Review 返修即使走 single_repair_accepted，交付 gate 仍重新检查前端证据。
- 后续 TASK 改了共享组件/全局 CSS，受影响页面证据失效；页面验证所有者或 Batch gate 负责补跑。
- 候选集成工作树检查相关源码摘要；变化时运行受控验证，权限绑定集成候选和 Runtime 验证身份，不借用已经结束的 TASK 权限。
- 验证失败不能修改封存提交；交回定向 repair，重新 seal 后再入候选。最终不能将 Worktree 上的旧截图当成合并后版本证据。

修改：task_runner finish/repair、artifact_check、parallel_batch_stage、候选交付 gate、Workflow 修复/交付入口、engineering_contract、runtime_guidance 和相关证据 schema。

## 八、兼容迁移与发布顺序

分四批实施，每批都有明确验收：

| 批次 | 内容 | 依赖/退出条件 |
| --- | --- | --- |
| 1 | A 资源保真 + B 规则恢复 | 有损替换样本修复，已有保真规则仍可读 |
| 2 | C 输入/路由/依赖契约 | 新旧 schema 可读；分流正确，缺稿继续实现且不误报高保真通过 |
| 3 | D 验证 Runtime + guard + 提示词 | 三者原子启用，预览可回收，真实报告驱动修复 |
| 4 | E 完成/集成证据门禁 + 对照评估 | 修改即失效，返修/集成不能绕过，完整页面评估达标 |

建议冻结 run 级 `frontendVerificationPolicyVersion`；只对新 run 默认启用新严格契约，恢复旧 run 不偷偷升级其任务语义。旧证据标 legacy/unverified，不回填成新格式 passed；显式迁移时执行必要检查重新生成证据。

资源映射 v1 可读用于诊断，新的代码生成必须重新生成 v2；已有输出不做无依据的全仓资产替换。只在本任务明确触及的页面恢复视觉资源。

出问题时暂停新 run 启用新验证策略，保留日志与既有检查结果；不能回滚到“未知资源替换占位符”或把缺证据伪装 PASS。回滚不删除用户代码、不清理用户进程、不重写已完成 run 历史。

## 九、文件级改动清单

| 文件/范围 | 主要职责 |
| --- | --- |
| 新增 frontend-policy.md | 恢复专业规则唯一来源 |
| 根 SKILL、frontend-route、task-execution | 入口/顺序/授权边界一致 |
| 两条 HTML route、parser、组件规则、assets 指南 | 消除悬空引用、有损替换与内外层冲突 |
| process_assets.py、prepare_html_analysis.py | 资源事实、候选、可靠复制、失败传播 |
| ui_context.py、ui_context_writer.py、plan_json.py、Plan 技能 | 新契约的声明/投影/兼容/校验 |
| resolve_frontend_html_route.py、frontend_route_write_guard.py | 分流、输入缺口、当前步骤门禁 |
| code_task_context.py、engineering_context.py | 页面上下文与合法读取范围 |
| 新增 frontend_verification.py 及必要内部模块 | 验证 attempt、命令/预览/报告/恢复 |
| review_runner.py、html-post-review.md | 报告结构、退出码、人工核对；尽量复用原检查器 |
| code_execution_guard.py、code_shell_analysis.py、hooks.json | 精确授权、跨平台命令与提示一致 |
| task_runner.py、artifact_check.py | finish 与交付证据门禁 |
| parallel_batch_stage.py、Workflow 与实际候选交付实现 | 返修/候选验证，无绕过路径 |
| engineering_contract.py、runtime_guidance.py | 合约版本、可执行下一步和升级一致性 |

候选交付模块的准确调用点在实施时沿当前 Workflow 调用链确认；不凭文件名假定已有某个验证 API。

## 十、验证矩阵与完成标准

### 自动化回归

| 场景 | 必须结果 |
| --- | --- |
| 匿名 SVG、头像 PNG、sparkline | 不再自动灰块/通用图标/横线替代 |
| 两个目录同名资源、各种相对路径、CSS 外链资源 | 正确解析、无覆盖、资源内容一致 |
| 必需资源复制失败 | assetsReady=false，不能通过 |
| 图标库缺失、alias 不同、Vue/React 不同资源机制 | 不生成未经验证的导入 |
| Tailwind 主体坐标稿与局部装饰 | 前者正确分流，后者不被误切绝对定位路线 |
| 高保真输入缺失与纯规格任务 | 均可按规格实现；缺失来源透明记录，无原稿不要求参考截图 |
| runner 0/1/2、must-fix 与 suggestion | 正确处理，不把工具异常当通过 |
| 没有真实报告、过期摘要、跨任务证据 | finish/gate 拒绝 |
| 返修、共享 CSS 改动、集成冲突修复 | 旧证据失效，当前版本重新验证 |
| lease 过期、取消、崩溃、端口冲突 | 自有进程回收，不误杀其他进程 |
| 未授权命令、Review 调验证、旧 attempt | guard 拦截且说明准确原因 |
| 旧 run 恢复、新旧 UI/映射 schema | 有明确兼容状态，不篡改历史 |

优先扩展现有 test_frontend_route_gate、test_frontend_review_runner、test_frontend_task_start_order、test_code_execution_guard、test_code_stage_authority、Workflow repair/delivery 测试；新增资源处理和验证 Runtime 的行为测试。测试真实失败与边界，不只断言提示词含某句话。

### 真实页面评估

至少覆盖普通表单、Tailwind 设计导出稿、多图表/匿名 SVG 复杂页，以及同页多 HTML 资源输入。使用相同模型配置、工程、输入和视口，对照原技能、当前版、只修资产版、完整修复版；建议每组每页至少三次，以观察生成波动。

记录：关键模块/文案覆盖、资源加载、图标形状、图表 series、宏观布局、字体间距、主要交互状态、人工返修量、总耗时和工具调用量。不得以 token 下降代替质量提升。

发布必须满足：确定性回归全部通过；评估页无关键区块/资源丢失、白屏或致命控制台错误；无未处理 must-fix；主要布局和图表对照成立；任何未执行验证都透明显示。收益幅度由实际对照给出，不预先承诺还原率。

## 十一、最终交付物

1. 四批代码改动及相应测试结果。
2. 完整前端规则与迁移来源清单，记录原仓库 commit、文件对应关系和有意差异，防止后续根规则再次丢失。
3. 输入/资源/验证证据 schema 与兼容迁移说明。
4. 原技能与修复版的同页面对照报告、截图及未解决差异。
5. 运行失败恢复与预览进程清理说明。

本方案实施前不需要追加泛化调研。真实失败任务输入若暂不可用，可先完成确定性修复和合成样本验证；实际业务收益验收仍需真实页面，不能用合成样本冒充。

## 最小版实现验证记录

已落地资源保真与 CSS 引用、单一前端规则、TASK 级路由作用域、带缓存回检、按需工程检查/托管预览、源码证据失效、Batch/候选门禁及 Runtime 报告保护。无稿或来源不可读继续规格实现。

验证结果：

- 扩展 Python 回归 297 项完成，1 项原有跳过；末轮前端/任务/上下文相关 132 项通过，最后资源与验证 Runtime 14 项通过。
- Workflow 的上下文、Review 恢复、交付和重试共 46 项 Node 用例通过。
- 语法、hooks JSON、git diff --check 通过。
- skill-creator 的 quick_validate 在本机缺少 PyYAML，未安装额外依赖；已用标准库核查修改技能的 frontmatter 和前端规则路径。
- 更广检查中 3 项 EngineeringUtestTest 因旧 test 阶段已移除而失败，已用 HEAD 原始 parallel_batch_stage.py 复现；没有为本次前端修复恢复旧测试阶段。

尚未完成真实业务页面截图及原技能/修复版的耗时对照。截图接入、预览失败清理、视觉证据绑定用回归用例验证；不据此声称某个业务页面的实际还原率或运行时间。

## 二次核对与最小补丁（2026-11-10）

按用户“仍保持最小改动”的要求，仅修复核对中确认的断点，没有新增执行阶段、依赖安装或默认全量构建。

| 核对项 | 补齐内容 |
| --- | --- |
| 失败后的证据状态 | 新验证先撤销旧通过状态；超时/执行失败持久化 blocked，不能借用旧 PASS |
| 失败重试与成功缓存 | 只复用成功检查；相同源码下失败的检查仍能重试，成功缓存保留 |
| 本次源码覆盖 | 自动补入当前 TASK 改动的源码，避免只传某个无关 target 而遗漏实际变更 |
| 图片与截图失效 | 资源目标内容、公有静态目录变化会使旧结果失效；截图丢失/被改也不能继续通过 |
| 子目录与重复完成 | 候选中的模块路径按原任务绑定解析；重复 finish 同样校验当前前端证据 |
| 无稿任务隔离 | 无 UI_CONTEXT 的旧需求也按当前 TASK 分流，不借用其他页面 HTML；缺稿继续规格实现 |
| 最终状态接通 | 真实回检结果同步现有 FRONTEND_ROUTE 摘要，避免实现通过但 code_done 仍缺 reviewStatus |
| 资源路径接通 | CSS 根相对路径、SVG 内部引用按源位置重写；publicRoot 从分析传到资源处理及参考截图 |
| 规则引用 | 补技术栈兜底，清除仍指向根技能旧优先级/兜底章节的引用 |

仍需真实业务输入才能核实页面还原效果和生产耗时；回归用例证明流程与边界，不替代实际页面验收。

二次核对验证结果：相关 Python 回归共 307 项完成，1 项跳过；Workflow 的 46 项 Node 用例通过；`git diff --check` 与 Node/Python 语法检查通过。没有增加默认全量构建、依赖安装或新的 Workflow 阶段。

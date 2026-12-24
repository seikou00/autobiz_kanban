---
name: autodev-test-e2e
description: "Test 阶段的端到端验证节点（test.e2e）：把用户可见输出作为一个整体能力验证 —— 场景与用例设计、业务数据探索与先查后造/清理、页面筛选对账、模式探测、脚本编写/注册/回放、截图与结果对账、证据收编。Use when test.e2e 节点启用，需要做浏览器端到端与数据驱动验证。Not for: 确认测试范围与方案、起服务与跑单测/版本回归测试、接口到库断言与验收判定。"
license: MIT
---

# autodev-test-e2e

## 职责与边界

**这是 Test 阶段的一个依赖闭合节点（`test.e2e`）**，把 E2E 当作整体能力交付：
用例设计 ↔ 数据探索/造数/清理 ↔ 脚本编写/回放验证 ↔ 截图与结果对账在
**同一个节点 / 同一个会话内**反复往返，不拆成独立的数据节点或浏览器节点。

**不做**：不确定测试范围与测试方案、不编译构建、不起服务（服务由 `test.prepare` 节点起好并登记）、
不跑定向单测与版本回归测试、不写接口到库断言、不做验收判定与 `dev.test` 五块总结。

路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

**命令一条一条跑**（Test 节点命令不写 `cd … && …`、管道、`2>&1`；宿主会直接拒掉这种复合写法，实测报错：`Command forbidden: unsupported or dynamic shell syntax`）；流程记录 `flow.json` 用
`python -X utf8 "<插件根目录>/hooks/flow_sections.py" --feature "<特性名>"` 读，不要手写 `python -c` 猜结构。
完整规则见 `<插件根目录>/skills/references/command-execution.md`。

| 参考文档 | 内容 |
|---|---|
| `<插件根目录>/skills/autodev/autodev-test-e2e/references/env-resources.md` | 共享环境资源探测、业务数据六态、两份产物、共享库与数仓纪律 |
| `<插件根目录>/skills/autodev/autodev-test-e2e/references/data-execution.md` | 声明式造数引擎、批准边界、MySQL / HTTP 示例与失败恢复 |
| `<插件根目录>/skills/autodev/autodev-test-e2e/references/data-factories.md` | marker 纪律、密文引用、ClickHouse 等数仓纪律（应用内 API 测试的 Factory 在 `autodev-test-verify` 侧） |
| `<插件根目录>/skills/autodev/autodev-test-e2e/references/browser-e2e.md` | 影响分析、用例清单字段、模式流程、截图规则 |
| `<插件根目录>/skills/autodev/autodev-test-e2e/references/browser-script.md` | 脚本模板、格式、注册与回放、故障处理 |

## 输入与产出

| | 产物 |
|---|---|
| 只读输入 | `review/test-context.json`、`review/test-targets.json`、`review/test-scope.json`、`review/impact-analysis.json`、`review/evidence/env-probe.json`、运行中的服务（**测试准备节点**起好的，登记在 `review/processes.json`，运行时口径见 `review/evidence/runtime-config.json`） |
| 产出 | `review/browser-cases.json`、`review/test-data.json`、`review/evidence/data-probe.json`、`review/evidence/browser-mode.json`、`review/evidence/browser-test.json`、`review/browser-script.spec.ts`、`review/browser-script.json`、`review/evidence/screenshots/`、`review/evidence/explore/`、`review/script/`（临时查数 / 造数脚本） |

判定：共享资源**只认只读探测结果**；数据先查后造；造数批准由用户在终端 TTY
执行，agent 不得代批；探测先行；脚本模式必有脚本产物；清单与结果双向对账；四态判定。

**先读 `review/test-context.json` 和 `review/test-scope.json`**：用户给的地址、签名口径、
造数要求与节点决策（`testNodes`）都在产物里。**若 `test-scope.json.testNodes` 把
`test.e2e` 标为 `skipped`，本节点不应被执行**（看板会桥接跳过）。

## 0. 节点入口与出口

进入节点先推进到起点 checkpoint（幂等）：

```bash
python "<插件根目录>/hooks/update_checkpoint.py" --feature "<特性名>" --checkpoint test_e2e_in_progress
python "<插件根目录>/hooks/prepare_e2e.py" --feature "<特性名>"
```

`prepare_e2e.py`（或 `prepare_test.py --stage e2e`）只生成用例骨架、脚本计划/草稿与
E2E 缺口（`review/prepare-gaps-e2e.json`），不覆盖已有用例，不跑测试、不起服务。

### 0.1 先确认登录态，再开始计时

**顺序是硬的**：起服务 → 打开 baseUrl → **确认登录态可用** → 才开始计时与造数。

上一轮实测：首次访问被重定向到 `/404?sysid=...`（页面显示「无权限 / 请先登陆
财富W+后，再打开该页面」），在拿到可用登录态之前**白等了约 25 分钟** ——
而 E2E 阶段预算只有 3600 秒，等待把预算吃掉三分之二，后面 12 条用例「没时间跑」。

- **落在无权限页** → 立刻停下要一个**能用的登录态**（请用户在宿主内置浏览器里手动
  登录，或给一条带 `accesstoken` 的登录链接），**不要在无权限页上反复排查**。
- **等待期间不计预算** —— 用 `--pause` / `--resume` 把等待段从计时里摘出去：

```bash
python "<插件根目录>/hooks/record_e2e.py" --feature "<特性名>" --start
python "<插件根目录>/hooks/record_e2e.py" --feature "<特性名>" --pause     # 等登录
python "<插件根目录>/hooks/record_e2e.py" --feature "<特性名>" --resume    # 拿到登录态
```

- 登录态没拿到 → 相关用例记「无法判定 + 原因：登录需人工完成」，写进 `manualSteps`，
  **不要把整轮耗在登录上**。

### 0.2 节点出口：收工门禁

节点完成后**先跑收工门禁，再推进 checkpoint**：

```bash
python "<插件根目录>/hooks/preflight_check.py" --feature "<特性名>" --finish
```

- **四环（用例 ↔ 数据 ↔ 页面筛选 ↔ 结果）的校验全在这一次里** ——
  `preflight_check.py --finish` 走 `board_core/review/preflight.py` 的 `check_all`，
  缺清单、缺数据前提、`frontendFilters.pageStep` 缺失、清单与结果对不上、
  截图与结果对不上都会在这里**错误级**点名。
- **一次拿全，不要逐层返工** —— `check_all` 里的 `check_e2e_artifact_presence`
  会把**缺哪几份产物**一次列全（上一轮的门禁连跑 6 轮，每轮只暴露一层：
  58 → 48 → 35 → 21 → 5 → 2 处）。**按返回的清单一次补齐再重跑**。
- 退出码非 0 → **按返回的问题逐条修完再重跑这条命令**：缺产物就补产物，
  口径不对就改 `review/browser-cases.json` / `review/test-data.json` /
  `review/evidence/browser-test.json`；**不要带着错推进 checkpoint**。
- 这一步只是门禁，**不停服务** —— 服务要活到 `dev.test` 的收工检查之后
  （见 `<插件根目录>/skills/autodev/autodev-test-runtime/references/runtime.md`）。

门禁通过后再推进：

```bash
python "<插件根目录>/hooks/update_checkpoint.py" --feature "<特性名>" --checkpoint test_e2e_done
```

推进成功后按 `${pluginPath}/skills/references/ui-continuation-guide.md` 处理阶段完成：
输出用例/数据/脚本/结果与产物，提醒用户回到项目 UI、打开当前 Feature，按看板下一步提示新建对话进入
下一个已启用节点（`test.review`，如已跳过则为 `dev.test`）；**不得在当前对话中直接调用下一节点技能**。

## 1. 共享环境资源与业务数据（先查后造）

共享环境的 DDL / ES 索引 / Kafka topic 等资源，先把 `type/name/howToCreate/check/probe`
写入 `test-targets.json` 的 `envResources`，再运行：

```bash
python "<插件根目录>/hooks/env_probe.py" --feature "<特性名>"
```

- `envResources` 是待办清单；就绪状态只认 `review/evidence/env-probe.json` 的**只读探测**结果。
- 未就绪就停下请用户走**流水线**创建，最多探测 2 次；仍未就绪则受影响用例记「无法判定 / 未执行 + 原因」。
- **不 mock**、不代建、不假绿。凭据只进 `probe.env`，不进命令行、产物或报告。

### 1.1 场景枚举与六态

先枚举本轮全部数据场景再逐条走完流程：`browser-cases.json` 里每条依赖数据的用例（含
PRD 验收标准派生的用例）与 `impact-analysis.json` 中被动波及页面
（`impactKind: "collateral"` / `collateral: true`）都算不同场景。

硬规则：

1. 每个场景独立一条数据项（`D1/D2/...`），不同用例不得共用同一个 `data` id；
2. 每个数据项都完整执行「探页面筛选项 → 只读查 → 未命中就造 → 带筛选条件复查 → 记录证据」，
   不能因为第一个场景查到/造到数据就停；
3. 被动波及页面同样要造数，波及页面用例禁止用 `dataIndependent` 绕开；
4. 页面依赖的数据必须先查后造，禁止看到空白就直接判「没数据」。

数据记录字段：
- `pageRequest`：页面实际发出的请求 `{"method","path","params"}`，`params` 是页面真正在用的枚举码；
- `filterOptions`：登录人**看得见**的筛选项 `{"status":[{"value":"01","label":"在职"}]}`；
- `frontendFilters`：`[{"field","param","value","label","pageValue","pageStep"}]`，
  `field`/`value` 是**库层**（后端列名、库里存的值），`param`/`pageValue` 是
  **页面请求层**（前端参数名、页面实际提交的枚举码），`label` 是**页面显示层**
  （页面上显示的中文），`pageStep` 是页面可执行操作序列。
  **库里存的值与页面上的值本来就不相等** —— 页面提交的是枚举码时，
  把它写进 `pageValue`，别拿库里的值去对齐页面取值；
  **区分不同场景的入参（哪个机构、哪个日期、哪个口径）必须写进来** ——
  缺了它，脚本生成时就看不到，执行时只能落到默认入参（见 3.4）；
- 查数/造数记录写进 `review/evidence/data-probe.json`：`query/rows/anchor` 或
  `seed/marker/cleanup`，以及 `filterQuery/filterRows`（必须 > 0）。

业务数据状态只用六种：只读查 / 已定位 / 已造 / 缺写入口 / 缺口径模板 / 不可造·环境无数据。
共享库只新增带 marker 的行，不改删既有行、不动 DDL；跑完按 marker 精确清理并记录删除行数。

**临时查数 / 造数脚本一律写 `<特性目录>/review/script/`，不要落进代码仓库** ——
仓库里的新文件会改掉工作区指纹，让已生成的 `verification.json` 每次都被判
「验证之后代码又变了」，逼你反复重跑验证。落盘命令与理由见
`references/data-execution.md` 的「临时查数 / 造数脚本放哪」。

### 1.2 造数连的库必须是页面查的库

有 `review/evidence/runtime-config.json`（服务起好后插件落的）以它为准，否则回退读后端配置；
与 `test-targets.json` 的 `dataSources`（host/port/database）逐项比对，对不上 plan 阶段报错；
判不出来只提示不拦，不猜。声明了 `frontendFilters` 却在写入行里找不到对应字段/取值不一致，
造数引擎 plan 阶段直接报错。

### 1.3 声明式造数

引擎造数按 `plan → 用户 approve(seed) → run → verify（按需）→ 用户 approve(cleanup) →
cleanup → status` 调用。`approve` 只能由用户在终端 TTY 执行，agent 不得调用或代填批准；
造数与清理分别批准。字段、命令与恢复步骤见 `references/data-execution.md`；
marker 纪律与数仓纪律见 `references/data-factories.md`。

**用户回执「已批准并执行」不等于执行成功** —— 必须**自己复核**：

```bash
python "<插件根目录>/hooks/test_data.py" --feature "<特性名>" --project-dir "<项目绝对路径>" status
```

`status` 里的 `approvals` / `runs` 为空 = **造数压根没执行**。上一轮就是用户回了句
「已批准并执行」，但 `status` 里 `approvals: []`、`runs: []`、`execution: {}` ——
**全轮 0 造数**，却把结论写成「环境无数据」，分不清「口径不命中」与「表里确实没数据」。

**引擎有 plan、却没有任何 approval / run 证据时，不许把数据项结成
「环境无数据 / 不可造 / 缺写入口 / 缺口径模板」** —— 那些结论的前提是
「造数通道已经走过一遍」。收工门禁会**错误级**点名这一条。

## 2. 用例设计与定稿（E2E 内完成）

用例从 PRD 验收标准、受影响页面与后端用户可见输出派生；`browser-cases.json` 每条含
`id/name/criteria/menu/page/actions/expected/assertion/focus/data/status/reason`。

- 每个受影响页面都要有用例，被动波及页面不能漏（`impactKind: "collateral"` /
  `collateral: true`；骨架里 `criteria: []`、`impactPage`/`collateral`/`source: "impact"`）。
- 每条可端到端验证的验收标准生成独立用例，不同分支不得合并；超过 10 条必须拆轮执行。
- `actions` 要与 `test-data.json` 中该数据项的 `frontendFilters[].pageStep` 对得上
  （**页面用哪组筛选条件能筛到数据，必须来自数据探索的实测结果**）。
- 依赖数据的用例引用各自独立的 `data` id；纯接口契约用例写 `dataIndependent: true` 与
  `dataNote`，并写 `focusNote` 说明验什么。
- `focus` 必填：页面上能定位到改动那一处的文字；纯接口契约用例用 `focusNote` 替代。
- `assertion` 必须落到真实文本/响应字段，不能只断言「区域渲染 / 元素存在」。

**用例定稿 ↔ 数据探索 ↔ `pageStep` 必须在本节点内反复核对**：改了用例的
`actions` 就检查数据前提是否仍命中；探索到页面真实筛选项/枚举码后回写
`test-data.json` 的 `frontendFilters` 与 `data-probe.json`，再定稿用例。

## 3. 浏览器端到端执行

### 3.1 模式探测与选择（硬性第一步）

调用一次 `inAppBrowser_list_recordings`（或确认 `inAppBrowser_execute_recording` /
`inAppBrowser_list_recordings` 可用）探测回放能力，**不探测就没资格选模式**：

- 有回放能力 → **脚本模式**：一次性生成、注册 `save_browser_script.py`、交宿主
  `inAppBrowser_execute_recording` 回放，执行期不逐步决策；
- 确认没有 → **逐步模式（回退）**：按探测结果选择的初始模式；
- 有回放工具时合法回退只有三条：脚本修 1 次重跑 1 次仍失败，或 save hook 报索引损坏 /
  脚本库已满，或**回放上下文没有登录态**（`replay-context-no-login`）。
  数据缺失、控件难操作不是回退理由；
- 说了脚本模式就必须有 `browser-script.spec.ts` 与 `browser-script.json`；
- 探测结论写入 `review/evidence/browser-mode.json`：`mode`、`recordingTools`、`probe`、
  `probeResult`；有工具却回退时写 `fallbackType` 与 `fallbackReason`。

**`replay-context-no-login` 为什么是合法回退** —— **宿主新建的回放上下文与交互
面板不是同一份会话**。上一轮实测：用户在面板里用带 `accesstoken` 的链接登录，
交互上下文能正常进业务页，但**脚本回放时页面退回 `/404`「无权限」**。

那是**环境事实，不是脚本失败** —— 不该消耗「修 1 次重跑 1 次」的名额，
更不该把环境问题记成「未通过」。脚本要**自己认得出**这一页：命中无权限页就
`throw new UnverifiableError(...)`，记「无法判定」。`save_browser_script.py`
的静态校验会拦下**没有登录态哨兵**的脚本。

### 3.2 探索 → 执行两段式

- **探索阶段**只摸清控件交互，不判用例、不写 `review/evidence/browser-test.json`；探索截图放
  `review/evidence/explore/`，不是证据。
- **执行阶段**一次性生成脚本并注册回放，不许「探索完就地跑用例」。
- 交互写入脚本：稳定定位用 `getByRole` / `getByLabel`，筛选后等查询完成再断言；
  radio 点击 wrapper 后断言 `input` 的 `checked`；每次 `run(...)` 独立断言真实文本/字段/状态/URL。
- **前置断言不许用页面标题 / 壳文案** —— 上一轮脚本第一条断言写的是
  `expect(page.getByText("中台导航")).toBeVisible()`，登录态一变它就不成立，
  **一条弱前置断言把整批 6 条用例全堵死**。前置断言用**真实业务元素**
  （「指标类型」「查 询」按钮、`.ant-select` 数量）或**接口响应字段**。
- 先起服务、打开 baseUrl，再请用户在内置浏览器**手动**登录；只等一次、复用会话，
  不索要密码/token，并记入 `manualSteps`。**等登录期间用 `record_e2e.py --pause`
  把等待从预算里摘出去**。

### 3.3 脚本注册、回放与截图

- 浏览器阶段前后运行 `<插件根目录>/hooks/record_e2e.py --feature "<特性名>" --start` / `--end`。
- 脚本模式先读 `references/browser-script.md`；注册用 `<插件根目录>/hooks/save_browser_script.py`；
  回放前重新从 `review/browser-script.json` 读 `fileName` 与 `variableValues`；
  回放后抽查页面并运行 `<插件根目录>/hooks/finalize_browser_evidence.py`。
- 每条结果写 `page` 与 `shot`；状态统一四态 `通过 / 未通过 / 无法判定 / 未执行`，
  无法判定与未执行必须写 `reason`，环境/数据问题不计 `failed`。
- 截图前等组件渲染完且失败不能被吞；关闭弹窗/遮罩/toast/加载骨架屏；打开过日历/下拉/
  弹窗的，截图前确认浮层收起（按 ESC 后也要断言可见浮层数为 0）。
- **截图取景：要么整页，要么证明改动点在视口里** —— 上一轮只拍当前视口，
  客群 Tab 只拍到上半截「存量及增量」，**话术区（页面下方）压根没进画面**，
  复核时看不到话术区长什么样。两条出路二选一：
  `page.screenshot({ path, fullPage: true })`，或断言改动点 `toBeInViewport()`。
  `save_browser_script.py` 的静态校验会拦下两者都没有的脚本。
- **滚动到改动点之后要断言它可见**（`toBeVisible`）—— `scrollIntoViewIfNeeded()`
  找不到目标时会静默失败，拍出来的图里根本没有改动点。
- 判「通过」要写就绪凭据 `readyEvidence`：`ready` / `overlayClosed` / `focusReached`。
- 截图里必须有真实业务数据：每条结果写 `dataRows`，依赖数据的用例必须 >= 1。
- 每张截图写 `shotReview`（`case/shot/page/scenario/observed/matchesScenario`）；
  `matchesScenario: false` 的截图不得保留，运行 `prune_shots.py --keep-explore` 清理后重拍
  （**探索截图保留** —— 它们记录筛选项是怎么探出来的；删的是与场景不符和没人引用的图）。
- **一图多用按内容哈希判定** —— 上一轮按页面拍了 4 张，再**复制成 20 份**，
  每条用例各引一份，机械校验过了，实质是 20 条用例共用 4 张图。
  收工门禁会按文件 sha256 判定「不同路径、相同内容」的重复图并**错误级**点名。
  **但「数据缺失时多条用例渲染出同一张空列表图」是真会出现的情况** ——
  在**没验成**的用例里写 `sharedShotReason`（**原因必填**，只写 true 不算）豁免这一条，
  理由留在产物里给复核的人看；**「通过」的用例写了也照样点名**。
- **先定引用关系 → 再 prune** —— `prune_shots.py` 会把**既没被引用、也没有
  `shotReview` 决策**的图列进 `pendingDecision` 但**不删**（删了要重新登录才能重拍）；
  确需删除才加 `--force`。
- 判定顺序固定：HTTP 状态码 → 业务数据是否为空 → 最后才怀疑认证；401 分令牌过期 /
  签名校验失败 / 普通未授权三类，不许混判；矛盾的观测优先于自洽的解释。

### 3.4 逐用例差异化：每条用例有自己的入参与自己的断言

**上一轮实测**：8 条客群用例共用同一组查询条件（脚本里支行被写死成全局常量
「深圳罗湖支行」），**8 张截图字节只差几百字节，8 条却全记「通过」**。
「一图多用」按路径与 sha256 判重**两道都放行**（8 个不同路径、内容几乎相同）。

三条硬规则：

1. **探索阶段查到的不同机构 / 日期 / 口径，必须真的传进脚本** ——
   只留在探索笔记里等于没查；公共函数（`openPage` 这类）要把「哪一家机构、
   哪个口径」做成**参数**，由每条 `run()` 传自己的值。
2. **每条用例的断言必须落到本用例期望的那句话** —— 四选一的宽正则
   （`/整体获客表现(较好|一般|不均衡|不及预期)/`）**任何一屏都能命中**。
3. **多条用例不能共用同一段脚本** —— 一条用例被复制成 N 条，回放出来必然是
   同一张画面、同一份断言。

**插件会拦在哪**：

- **注册时**（`save_browser_script.py`）：脚本体一模一样 / 断言同一批文本而期望
  不同 → **硬拦，不写宿主索引**；
- **收工门禁**（`preflight_check.py --finish`）：清单里「页面 + 筛选入参 + 改动点」
  相同而期望不同 → **错误级点名**。

**豁免** —— 确实只能看同一屏时，在其中一条用例里写 `sharedScreenReason` + 原因
（**只写 true 不算**）。**拿不到该分支的真实数据时**如实记「无法判定 + 原因」，
不要用宽断言把它洗成「通过」。写法见 `references/browser-script.md`
「每条用例都要有自己的入参与自己的断言」。

## 4. 结果对账与 E2E 证据收编

- 清单与 `review/evidence/browser-test.json` 双向对账；脚本用例对照 `browser-script-cases.json` 的
  `missing/extra`，非空时 save 硬拦且不改宿主索引。
- 清单/结果/截图范围对齐：每个用例都执行并留截图，范围覆盖报告第 3 章要求的地方；
  缺清单、缺用例、缺数据前提、四环（用例↔数据↔页面筛选↔结果）任一断裂都会在
  **本节点出口的收工门禁（`preflight_check.py --finish`）里被错误级拦下** ——
  不跑那一步，断裂要等到下一个对话才暴露。
- 本节点负责收编的产物：`review/browser-cases.json`、`review/test-data.json`、
  `review/evidence/data-probe.json`、`review/evidence/browser-mode.json`、
  `review/evidence/browser-test.json`、`review/browser-script.*`、`review/evidence/screenshots/`。
- **本节点不写 `dev.test` 五块总结**；后续代码检视由 `test.review`（`autodev-test-review`）完成，
  验收判定与收口由 `dev.test`（`autodev-test-verify`）完成。

## 重试与收口上限

| 卡点 | 上限 | 超限处理 |
|---|---|---|
| 宿主回放能力探测 | 1 次 | 按探测结果选模式 |
| 等用户手动登录 | 1 次（最多等 10 分钟） | 记 `manualSteps` 与无法判定；**等待期间用 `record_e2e.py --pause` 包住，不计预算** |
| 浏览器脚本 | 修 1 次、重跑 1 次 | 按真实失败/无法判定收口；**回放上下文没登录态不算脚本失败**（走 `replay-context-no-login` 合法回退） |
| E2E 阶段总耗时 | 默认 3600 秒（累计记在 `review/evidence/e2e-budget.json`，**暂停段不计入**） | **停止剩余用例**，并用 `record_e2e.py --end --skipped-case "<用例名或id>"` 把被跳过的用例**逐条登记**到 `review/evidence/skipped-tests.json`（`reason` 写「E2E 阶段预算耗尽」、`blockedBy: ["code:budget-exceeded"]`），在总结里说明超预算；**不登记 = 报告里看不出哪些没跑** |
| 单条用例执行 | 默认 300 秒（`--timeout` 可覆盖） | 记超时失败/阻塞，继续下一条前先看服务存活 |

## 本技能不覆盖的事

不确定测试范围与测试方案；不探测共享环境资源的创建（只读探测，创建走流水线）；
不起服务、不跑定向单测与版本回归测试（`test.runtime`）；不写 `verification.json`、验收判定、
`dev.test` 五块总结（`dev.test`）。

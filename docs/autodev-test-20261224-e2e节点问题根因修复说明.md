# test.e2e 节点问题根因修复说明（2026-12-24）

- 来源：`D:\workspace\auto\20261210\test.e2e 节点执行问题与原因记录.md`（12 条现场问题）
- 范围：**只修插件防复发** —— 加门禁 / 静态校验 / 文档口径；
  **不重跑本轮 e2e**，不改被测工程，不补本轮遗留产物，不为环境类问题编造数据。
- 深度：全做（新增机制 + 门禁 + 文档 + 配套单测）。

## 处置口径（与 `autodev-test-20261222-test节点问题逐条处置清单.md` 一致）

| 口径 | 含义 |
|---|---|
| **插件已改** | 改了插件代码或文档，同一个坑不再复发 |
| **插件已加防护** | 插件改不了被测工程/环境，但会在更早的地方**查出来并说清楚**，不再静默放行 |
| **文档已写明** | 规则写进技能文档，由执行方遵守，插件不强制 |
| **环境/外部服务** | 依赖 dev 环境、登录态、数据库数据、岗位权限，本插件无法单方面消除；已写清识别方式与如实记录方式 |
| **工程侧待改** | 要被测工程/前端仓库改（不在本插件范围），已写清改法与验证方式 |

## 一、12 条问题逐条处置

| # | 现象 | 归因 | 本次处置（落点） | 状态 |
|---|---|---|---|---|
| 1 | Web 首次访问被拦在「无权限」，白等约 25 分钟，E2E 预算被消耗 3522/3600 秒 | 登录态缺失 + **等待时间计入 E2E 预算** | `hooks/record_e2e.py` 新增 `--pause` / `--resume`：等用户登录、等人工批准这段时间**不计入耗时与预算**（`--end` 计算耗时与预算时扣除暂停段，状态文件记 `pausedSeconds` / `pausedAt`）；SKILL.md 新增「0.1 先确认登录态，再开始计时」 | 插件已改（登录态本身属环境） |
| 2 | 脚本模式回放两次都在首个断言 15s 超时；回放结束后被重定向 `/404` | **回放上下文与交互面板不是同一份登录态**（`accesstoken` 只覆盖面板会话） | ① `preflight.py` 的 `BROWSER_FALLBACK_TYPES` 扩容到 4 个，新增 **`replay-context-no-login`** —— 该情形是**环境问题**，不再消耗「修 1 次重跑 1 次」的名额；② `hooks/save_browser_script.py` 新增 `_login_sentinel_problems()`：脚本体里必须同时出现「无权限/未登录/404/unauthorized/forbidden」标记**和** `throw new UnverifiableError`，把它记成「无法判定」而不是「未通过」；③ browser-script.md 故障对照表补「回放被重定向到 404/无权限」一行 | 插件已改 + 插件已加防护（登录态本身属环境） |
| 3 | 断言设计依赖页面标题「中台导航」，把整批 6 条用例一起堵死 | 前置断言用了**壳文案**，不证明业务页面真的加载出来 | browser-script.md 新增「**前置断言不许用页面标题 / 壳文案**」一节（给出可以/不可以对照表）；模板补 `assertLoginState()` 哨兵；`save_browser_script.py` 把「没有登录态哨兵」列为注册时点名的问题 | 插件已改 |
| 4 | `approve` / `run` 从未真正执行，`status` 返回 `approvals: []`、`runs: []`，全轮零造数 | `approve` 必须在用户终端 TTY 交互执行；**用户回执 ≠ 执行成功** | ① `preflight.py::check_engine_data()` 扩展：引擎项结成「环境无数据 / 不可造 / 缺写入口 / 缺口径模板」时，若**有 plan 无 approvals/runs** → **错误级**点名「造数流程未真正执行」；**连 plan 都没生成** → 错误级点名「造数流程压根没开始」（复查时补的第二档）；两档都禁止把「没造」说成「造不出来」。② data-execution.md「调用顺序与批准边界」补「用户回执 ≠ 执行成功，一律以 `status` 读回的 `status` 为准」 | 插件已加防护 |
| 5 | 客群/中收/AUM/树四个接口全部 200 + `success=true` 但列表为空、话术全 null | 快照日期 + 统计日 + 机构范围命不中数据（环境数据缺失）；且**分不清「口径没命中」与「表里确实没数据」** | ① `preflight.py` 新增 `_applied_filter_of()`：「环境无数据」分支必须写**实际过滤口径**（`appliedFilter` 字段，或 `query` 文本里含 where + =），缺失 → 提醒级；② data-execution.md 新增「写『环境无数据』之前，先把实际过滤口径写下来」一节 + 字段表补 `appliedFilter`；③ env-resources.md 六态表与环境无数据证据要求同步补 `appliedFilter` | 插件已加防护（数据本身属环境） |
| 6 | 「我的首页」路由对当前岗位（RB0906 总行财富顾问）不可达 | 前端路由层不对该岗位开放；接口可达但无话术数据 | browser-e2e.md 逐步模式新增「**无权限的页面：记无法判定 + 岗位**，禁止计 failed」；插件不代替业务系统开放权限 | 环境/外部服务 |
| 7 | 截图只截当前视口，页面下半截（话术区、资金流、资金流详情）没进画面 | `page.screenshot({ path })` 没传 `fullPage: true` | ① `save_browser_script.py` 新增 `_shot_framing_problems()`：脚本里有截图，就必须 `fullPage: true` **或** `toBeInViewport()`，两者都没有 → 注册时点名；② 模板改成整页拍；③ browser-script.md 补「截图取景」规则与故障对照表 | 插件已改 |
| 8 | 按页面拍 4 张，再复制成 20 份给 20 条用例各引用一份 | 为满足机械校验复制文件，图内容与用例不对应 | ① `preflight.py` 新增 `_file_sha256()` + `_shot_content_duplicate_problems()`：按**文件内容哈希**判定「一图多用」，**复制改名绕不过去**（已接入 `check_e2e_scope_alignment()`）；② browser-e2e.md 新增「一图多用：按文件内容判定」一节；③ **复查时补的出口**：内容哈希规则与原有的「同一路径被两条用例引用」规则叠在一起会让「数据缺失那轮」**无解**（多条用例渲染出的空列表本来就是同一张图）→ 新增 `sharedShotReason` 声明式豁免，**只有没验成的用例能豁免，「通过」的用例写了照样点名** | 插件已改 |
| 9 | `prune_shots --keep-explore` 把 4 张现场记录图全删了 | 先清空引用再 prune，顺序颠倒 | ① `hooks/prune_shots.py` 的 `plan_prune()` 改为：孤儿图分「已决策（删）」与「未决策（**只进 `pendingDecision`，不删**）」；新增 `--force` 才强制删除，输出补 `pendingDecision` 与 `warnings`；② browser-e2e.md 清理章节补「**先定引用关系 → 再 prune**」 | 插件已改 |
| 10 | E2E 预算被前期排查耗尽，12 条用例记「未执行」 | 等登录与两次回放超时都算在预算里 | 同第 1 条 —— `record_e2e.py --pause` / `--resume` 把等待段排除在耗时与预算之外 | 插件已改 |
| 11 | 收工门禁连续 6 轮点名（58 → 48 → 35 → 21 → 5 → 2 处），多花约 40 分钟 | 门禁是**多规则串联检查**，修完一层才暴露下一层；产物结构一次生成不完整 | `preflight.py` 新增 **`check_e2e_artifact_presence()`**：一次性盘点产物齐套性（用例清单 / 数据清单 / 探测记录 / 模式记录 / 执行结果 / 脚本副本 / 脚本注册记录），每个数据项都要有独立 probe 记录（含 B 批 `browser-cases.batchB.json`），并核对截图引用闭合；已接入 `check_all()` 与 `_e2e_scope()`（`NODE_CHECK_SCOPES["test.e2e"]`）—— **一次拿全，不再一层层剥**。**复查时又补一刀**：这一条原本在「用例清单缺失」时早退（清单缺失 → 只报缺清单 → 补完才报缺数据清单），已改为**文件齐套性不依赖清单**，缺清单的那一轮也会一次列全其他缺失产物 | 插件已改 |
| 12 | preflight 报「造数目标（主机未知）在运行时生效配置里找不到同类数据源」 | `test-targets.json` 里额外声明了 `kind: http` 的数据源，`runtime-config.json` 只登记 SQL 数据源 | `board_core/review/datasource.py::compare_data_sources()` 跳过 `kind == "http"` 的数据源（**只做 JDBC 比对**的那些才有同类源概念）；mysql / clickhouse 的严格比对不变 | 插件已改 |

## 二、本次改动清单

### 代码

| 文件 | 改动 |
|---|---|
| `board_core/review/preflight.py` | 新增 `check_e2e_artifact_presence()`（产物齐套性一次性盘点）、`_file_sha256()` + `_shot_content_duplicate_problems()`（按内容哈希判一图多用）、`_applied_filter_of()`（实际过滤口径核对）；扩展 `check_engine_data()`（有 plan 无 approvals/runs → 错误级点名「造数流程未真正执行」）；`BROWSER_FALLBACK_TYPES` 扩容到 4 个（新增 `replay-context-no-login`）；新增常量 `BATCH_CASES_FILE` |
| `board_core/review/datasource.py` | `compare_data_sources()` 跳过 `kind == "http"` 的数据源（问题 12 误报） |
| `board_core/review/httpdata.py` | **核验 / 清理请求放行 `countPath`** —— 修一个「HTTP 直接声明形式在 plan 阶段必然被拒」的缺陷（见「复查阶段补的四处」第 4 条） |
| `hooks/save_browser_script.py` | 新增 3 条静态校验并接入 `validate_script()`：`_login_sentinel_problems()`（登录态哨兵）、`_shot_framing_problems()`（截图取景）、`_focus_visibility_problems()`（滚动后必须断言改动点可见）；`SCRIPT_RULES` 补 3 条规则文案 |
| `hooks/prune_shots.py` | `plan_prune(feature_dir, keep_explore=False, force=False)`：未决策孤儿图只进 `pendingDecision` 不删；新增 `--force`；输出补 `pendingDecision` / `warnings` |
| `hooks/record_e2e.py` | 新增 `--pause` / `--resume`：暂停段不计入耗时与预算；`main()` 改为 start / end / pause / resume 四选一 |

### 单测

- 新增 `tests/test_e2e_node_issues.py`：**29 个用例**，覆盖上述 8 处新增/变更判定
  （含「用例清单缺失时仍一次列全其他缺失产物」「非 TTY 批准不落盘」「TTY 批准落盘且 status 读得回」
  「HTTP 直接声明形式能过 plan」「`sharedShotReason` 豁免与「通过」不可豁免」
  「连 plan 都没生成」这几条）。
- 回归：`tests.test_review_gates` + `tests.test_preflight_and_acceptance_consistency`（104 个）、
  `tests.test_pipeline_phases` + `tests.test_hook_rules`（27 个）全绿；
  连同新单测合计 **160 个 OK**。
- `tests.test_test_node_execution` 的 4 个 FAIL 是**既有失败**（`test.token` 节点，与本次改动无关），
  已用 `git stash` 对比确认。

### 文档

| 文件 | 改动 |
|---|---|
| `skills/autodev/autodev-test-e2e/SKILL.md` | 新增「0.1 先确认登录态，再开始计时」（含 `--pause` / `--resume` 用法）；收工门禁「一次拿全」；1.3 造数「用户回执 ≠ 执行成功」；3.1 合法回退三条 + `replay-context-no-login`；3.2 前置断言禁令；3.3 截图取景 / 一图多用按内容哈希 / 先定引用再 prune；重试上限表更新 |
| `references/browser-e2e.md` | 公共前置第 4 步登录态口径；新增「截图取景」与「一图多用：按文件内容判定」两节；清理章节新增「先定引用关系 → 再 prune」表；逐步模式新增「无权限的页面：记无法判定 + 岗位，禁止计 failed」；**复查时把三处「合法回退只有两条」统一成三条**（模式选择、脚本模式流程、逐步模式准入） |
| `references/browser-script.md` | 模板加 `assertLoginState()` 哨兵、滚动后 `toBeVisible()` 断言、`fullPage: true` 整页截图；新增「前置断言不许用页面标题 / 壳文案」一节；硬约束表补第 18–20 条；故障对照表补 3 行；`fallbackType` 改四选一 |
| `references/data-execution.md` | 「调用顺序与批准边界」补「用户回执 ≠ 执行成功」；字段表补 `appliedFilter`；新增「写『环境无数据』之前，先把实际过滤口径写下来」一节 |
| `references/env-resources.md` | 六态第 6 条与证据表补 `appliedFilter` 要求 |

## 三、验证方式（实测，非「单测全绿」）

- **门禁咬得住**：把改动前的 `browser-script.md` 模板抽出来跑 `validate_script()`，
  新规则点名 **2 处**（缺登录态哨兵、截图只拍视口）；改动后的模板跑同一校验 **0 问题**。
- **单测**：22 个新用例全绿；受影响的存量测试 104 + 27 全绿，合计 153 个 OK。

### 复查阶段补的六处（首轮实现之后的自审结果）

1. **齐套性检查自己也会早退** —— `check_e2e_artifact_presence()` 原先在
   「用例清单缺失」时直接返回，于是**清单缺失的那一轮只报「缺清单」**，
   补完清单才报「缺数据清单 / 缺探测记录」—— 问题 11 的老毛病在同一条规则里又留了一层。
   已改为**文件齐套性不依赖用例清单**，缺清单的那轮也一次列全其他缺失产物；
   ②③④（数据项探测记录 / B 批 / 截图引用闭合）才依赖清单。
2. **「合法回退只有两条」的旧口径还剩三处** —— `browser-e2e.md` 的模式选择、
   脚本模式流程、逐步模式准入三段仍写「两条」，与新增的
   `replay-context-no-login` 矛盾（照着写就会把合法回退判非法）。已统一为三条。
3. **`check_browser_mode()` 的 R2 提示文案也还写着「合法回退只有两条」** ——
   已改成「需要脚本痕迹的合法回退只有两条」，并补一句
   「`replay-context-no-login` 不需要脚本痕迹（那是环境事实）」。
4. **HTTP 直接声明形式在 plan 阶段必然被拒（真缺陷，靠真跑才发现）** ——
   为核实「审批后有没有状态写入」而真跑造数链路时撞上的：
   `httpdata.validate()` 只放行 `url/body/headers`，而 `dataexec._validate_item()`
   又要求核验必须声明 `countPath` —— **带 countPath 报「含不支持的字段」，
   不带又报「核验必须声明 countPath」，两种写法都被拒**。
   而执行期 `_count_rows()` 确实读 `countPath`。
   也就是说 `references/data-execution.md` 里那份 HTTP 直接声明示例**照抄就 plan 不过**，
   连带 cleanup（要求先有 verify）也用不了。
   已改 `httpdata.py`：GET / DELETE 放行 `countPath`，并加单测锁住。
5. **「一图多用」的两条规则叠在一起会无解（自审发现的死结）** ——
   路径规则（同一路径被两条用例引用）与新加的内容哈希规则（不同路径、内容相同）
   都是错误级。而**数据缺失时，多条用例渲染出的空列表本来就是同一张图** ——
   复制文件绕不过内容规则，共用路径绕不过路径规则，
   「环境无数据」那一轮根本收不了口。
   已加声明式出口 **`sharedShotReason`（原因必填，只写 true 不算）**：
   路径规则与内容规则都认它；**但只有没验成的用例能豁免** ——
   「通过」的用例验成了还跟另一条一模一样，那是在充数，照样点名。
6. **「造数压根没开始」没被单独点名** —— `check_engine_data()` 原先靠
   `load_plan()` 取计划，而**没有计划文件时它直接抛错**，
   于是「连 plan 都没生成」和「计划坏了」混成一句「造数引擎证据不可用」。
   已改为先看计划文件在不在：**没计划 → 错误级点名「造数流程压根没开始」**，
   计划在但哈希对不上 → 仍按证据不可用报。
   （顺带修了 `plan` 为空时 `plan.get("planHash")` 会炸的隐患。）

### 造数审批链路的实测结论（回答「审批后有没有状态写入」）

| 步骤 | 结果 |
|---|---|
| `test_data.py plan` | 生成 `data-plan.json`；**此时 `data-approval.json` 还不存在** |
| **非 TTY 调 approve**（agent 走这条路） | 直接报「approve 必须在用户终端交互执行，agent/非 TTY 调用无效」→ **退出码 1，什么都不写** |
| **用户在 TTY 里批准** | `data-approval.json` 落盘，`approvals` 里 1 条，含 `approvalId` / `approvedBy` / `approvedAt` / `expiresAt` / `scope` / `scopeHash` / `consumedAt` |
| `test_data.py status` | 读回 `approvals=1`、`runs=0`、`execution={}` |

**所以上一轮 `approvals: []` 的原因很清楚**：approve 压根没在 TTY 里执行过
（非 TTY 调用被硬拦，不留痕），于是「用户回执说批准了」与「磁盘上什么都没有」并存。
**审批本身是会写状态的** —— 前提是它真的在用户终端里跑过；判定依据只有
`status` 读回来的 `approvals` / `runs`，不是对话里的回执。
本次新增的 `check_engine_data()` 错误级判定就是拿这条事实兜底：
**有 plan、无 approvals、无 runs，却写成「环境无数据」→ 直接点名「造数流程未真正执行」。**

## 四、本轮明确不做的事（避免误解）

- **不重跑本轮 e2e** —— 现场记录里的 6 条「无法判定」与 14 条「未执行」仍需外部条件
  （终端 TTY 里真正执行 `approve` + `run`、或给一条已确认有数据的「支行 + 统计日期 + 计绩口径」组合）才能转成真实判定。
- **不改被测工程** —— 问题 6 的岗位权限、数据链路修复都不在本插件范围。
- **不为环境类问题编造数据** —— 问题 5 只做到「早发现 + 如实记录实际过滤口径」，
  插件不会替业务系统造数据来把「无法判定」洗成「通过」。

# 浏览器端到端：范围、用例、执行与证据

> 路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

仅在本次涉及前端界面、后端用户可见输出，或需要生成/执行浏览器用例时阅读。

## 判定范围

以下任一成立就必须浏览器验证：

- 本次改动涉及前端界面；
- 后端话术、提示语、错误信息、返回字段或状态会展示给用户；
- PRD 验收标准描述了用户可见行为。

在 `test-targets.json` 写 `browser.enabled=true`；第二种情况还要写 `browser.userVisibleOutput=true`。不能因「前端零改动」跳过。只有既无界面变化也无可见输出变化，或用户明确不测时，才设 `enabled=false` 并在 `delivery.json` 写 `browserTest.status="未执行"` 与真实原因。

## 影响分析：先确定点哪里

```bash
python "<插件根目录>/hooks/impact_analysis.py" --feature "<特性名>"
```

脚本从后端 diff 抽接口、反查前端调用与路由，生成 `review/impact-analysis.json`。候选 `source:"auto"` 不能直接当执行依据，必须补齐：

- `menu`：可照做的菜单路径，如「人员管理 > 人员列表」；
- `buttons`：与本次改动相关的按钮/操作；
- `page`：主展示页路径；
- `displayRole`：`main`（最终权威展示）或 `entry`（卡片/次要入口）；
- 角色：确认哪个账号可见表单、菜单与数据，注意 `curOrgType/isHead/orgType` 等分支。

补全后把 `source` 改为 `agent`。多个页面命中时，先按页面标题/需求名、独立路由、历史脚本、接口前缀确定主展示页；用例 `page` 只指主展示页，不把卡片入口混进同一用例。

**主页面之外的所有 `affectedPages` 都要覆盖** —— `impactKind: "collateral"`（`collateral: true`）是后端接口调用链 / 路由或代理配置带到的被动波及页面。`prepare_test.py` 会在验收标准用例之后追加 `波及页面：<page>` 用例（`criteria: []`、`impactPage`、`collateral: true`、`source: "impact"`）。每个受影响页面都要有匹配的用例（`page` / `impactPage` / `coversPages`），波及页面必须填真实 `assertion`、独立 `data` 并造数，不能用 `dataIndependent` 绕开；漏页或只截一张空图都会被前置检查拦下。

脚本无法定位时，不编页面。在 `notes` 写明原因，并在总结的「没测到什么」说明。

## 用例清单：从验收标准派生

```bash
python "<插件根目录>/hooks/prepare_test.py" --feature "<特性名>"
```

会按 PRD 验收标准生成 `review/browser-cases.json` 骨架，并由 `browserplan` 生成脚本计划/草稿。每条可端到端验证的验收标准至少一条独立用例；一条用例关联多个 `criteria` 时逐条展开，草稿每条都标 `pending assertion`，未补断言不得注册。同页面的不同分支不要合并。展开后超过 10 条必须给出明确错误，由你缩小范围或经确认分批，不得偷偷合并。

```json
{
  "cases": [{
    "id": "C1",
    "name": "导出超过 5000 条被拒",
    "criteria": ["FR1-1"],
    "menu": "人员管理 > 人员列表",
    "page": "/staff/list",
    "actions": ["点击导出", "选择超过上限的文件"],
    "expected": "提示超出上限，列表不变",
    "assertion": "超出上限",
    "focus": "导出",
    "data": "D1",
    "status": "未执行",
    "reason": ""
  }]
}
```

| 字段 | 要求 |
|---|---|
| `id/name` | 唯一编号与名称；`name` 必须和 `browser-test.json` 对得上 |
| `criteria` | 对应验收标准 id 数组，供报告覆盖/未覆盖判定；被动波及页面用例写 `[]` |
| `impactPage/collateral/source` | 被动波及页面用例由骨架生成：`impactPage` 是覆盖的页面、`collateral: true`、`source: "impact"`；`coversPages` 也可声明覆盖多个页面 |
| `menu/page` | 菜单路径与要完成的页面 |
| `actions` | 具体操作顺序，不只写「验证页面」 |
| `expected` | 可判断的业务预期 |
| `assertion` | 要断言的真实文本/响应字段；不能只写「区域渲染」 |
| `focus` | **改动点位置** —— 页面上能定位到改动那一处的文字；截图前会滚到那里。**纯接口契约用例例外**（见 `focusNote`） |
| `focusNote` | 纯接口契约用例（`dataIndependent`）写这条：说明这条用例验的是什么、为什么页面上没有对应改动点。**与 `focus` 二选一即可** |
| `data` | `test-data.json` 的数据 id；先查后造 |
| `status/reason` | 四态 `通过/未通过/无法判定/未执行`；无法判定与未执行必须写原因 |
| `dataIndependent/dataNote` | 不依赖业务数据时二者都写，说明原因 |
| `sharedScreenReason` | 这条用例**本来就只能和另一条看同一屏**时写，原因必填；只写 true 不算 |

断言必须落到实际话术、数值或状态。例如从响应体取 `comment` 后做正则匹配，或断言页面具体文字。不要用元素数量、区域标题、接口非 401 冒充业务通过。数据缺失时每条场景各记无法判定，不合并成一条宽泛用例。

清单与 `delivery.json` 的 `scenarios`、报告第 3 章双向覆盖；清单漏跑、跑了没截图、截图不存在、结果不在清单都会被自检点名。

## 两种模式怎么选

**模式选择附近先记住控件阻力**：antd 浮层挂在 `body` 时可能有 `-9999px` 离屏副本；radio 通常点 wrapper，业务状态在 `input.checked`。统一顺序是「语义定位 → 等 visible → 受控 force → 唯一可见节点坐标 → 业务断言」，不要用 DOM 派发点击或只断言文案出现。

**探测是硬性第一步，不许跳过**。调用一次 `inAppBrowser_list_recordings`，或确认回放工具存在。逐步点击工具存在不代表有脚本回放能力。

- 能返回列表（包括空列表）→ `recordingTools=true`，走脚本模式；
- 明确报工具不存在 → `false`，走逐步模式；
- 最多探测 1 次，定了不要反复换方式确认。

**没探测过就没资格选模式**；**探测结果决定模式**，不凭偏好。有回放工具时必须一次性生成脚本，注册后交宿主 `inAppBrowser_execute_recording` 执行全部用例，执行期不逐步决策。明确没有工具时直接选逐步模式，这是初始模式选择，不是“有工具却回退”。

**有回放工具时，合法回退只有三条**：脚本修 1 次重跑 1 次仍失败；save hook 报索引损坏或脚本库已满；**回放上下文没有登录态**（`replay-context-no-login` —— 宿主新建的回放上下文与交互面板不是同一份会话，页面被重定向到无权限页；那是环境问题，不是脚本失败）。控件难操作、数据缺失、脚本校验失败都**不是回退理由**。

### 模式记录

写入 `review/evidence/browser-mode.json`：

```json
{
  "mode": "stepwise",
  "recordingTools": false,
  "probe": "调用 inAppBrowser_list_recordings",
  "probeResult": "工具不存在",
  "fallbackReason": "",
  "fallbackType": ""
}
```

有工具却回退时 `fallbackReason` 必填，`fallbackType` **四选一**（`script-retry-exhausted` / `index-corrupt` / `library-full` / `replay-context-no-login` —— 最后一种是**回放上下文没有登录态**，属环境问题不是脚本失败），并保留已生成的 `browser-script.spec.ts`。**说了脚本模式就得有脚本产物**：权威脚本 `review/browser-script.spec.ts` 与注册记录 `review/browser-script.json` 缺一不可。

## 公共前置

1. **数据这一整套在本节点内做完** —— 每个场景都要走完
   「探页面筛选项 → 只读查 → 未命中就造 → 带筛选条件复查 → 记录证据」，
   **不再有"前面某个阶段已经造好数据"这回事**：查与造都在 `test.e2e` 节点内反复往返。
   - **顺序是硬的**：先登录打开页面 → 记下页面真实发的那次请求与看得见的选项
     （`pageRequest` / `filterOptions`）→ 只读查 → **没命中才造** →
     **造完按筛选条件再查一次**（`filterQuery` / `filterRows` 必须 > 0）→
     证据写进 `review/evidence/data-probe.json`，口径写进 `review/test-data.json`。
   - **造数与清理分别批准**：`plan → 用户 approve(seed) → run → verify（按需）→
     用户 approve(cleanup) → cleanup → status`；`approve` 只能由用户在终端 TTY 执行，
     **agent 不得调用或代填批准**（命令见 `data-execution.md`）。
   - **marker 纪律**：共享库只新增带 marker 的行，不改删既有行、不动 DDL；
     跑完按 marker 精确清理并记录删除行数（见 `data-factories.md`）。
   - 数据没到位（状态是「不可造 / 缺写入口 / 缺口径模板 / 环境无数据」）→ 这条用例记
     「无法判定 / 未执行 + 原因」，**不拿空页面截图顶数**。
2. 用 `start_service.py` 起后端/前端，地址不通就不执行。
3. 宿主内置浏览器打开 `baseUrl`；脚本模式让面板停在应用页，便于匹配 CDP target。
4. 请用户**手动**登录，只等一次，复用会话；不猜密码、不索要 token、不绕过登录。
   **落地在无权限页**（重定向到 `/404`、页面显示「无权限 / 请先登陆财富W+」）时，
   立刻要一个**能用的登录态**（手动登录，或一条带 `accesstoken` 的登录链接），
   **不要在无权限页上反复排查**。等待期间用
   `record_e2e.py --pause` / `--resume` 把等待从 E2E 预算里摘出去。
5. 没登录则相关用例记「无法判定 + 原因：登录需人工完成」，并写 `manualSteps`。
6. 浏览器阶段前后记时：

```bash
python "<插件根目录>/hooks/record_e2e.py" --feature "<特性名>" --start
python "<插件根目录>/hooks/record_e2e.py" --feature "<特性名>" --end
```

   **预算耗尽**（`review/evidence/e2e-budget.json` 的 `remainingSeconds` 到 0）→
   **停止剩余用例**，并把没跑的用例逐条登记（`--skipped-case` 可重复传）：

   ```bash
   python "<插件根目录>/hooks/record_e2e.py" --feature "<特性名>" --end --skipped-case "<用例名或id>"
   ```

   登记后这些用例会进 `review/evidence/skipped-tests.json` 的 `cases`
   （`reason` = 预算耗尽、`blockedBy` = `code:budget-exceeded`），报告里看得到「哪些没跑」。

## 脚本模式

先读 `<插件根目录>/skills/autodev/autodev-test-e2e/references/browser-script.md`，其中包含完整模板、宿主格式、交互写法与故障表。

### 探索 → 执行

**探索阶段**只摸清真实交互：日期面板、radio label、下拉搜索、级联、翻页等。不得判定用例、不得写 `browser-test.json`；探索截图放 `review/evidence/explore/`，**探索截图不是证据**。探索截图必须用 `browser_run_code_unsafe handler(page)`，格式为 `await page.screenshot({ path: "D:/绝对路径/review/evidence/explore/01.png" })`；不 import `node:fs`、不写相对路径，每批探索 2–3 条：

```ts
async (page) => {
  await page.screenshot({ path: "D:/proj/.autobizdevops/features/F-1/review/evidence/explore/01-radio.png" });
  await page.screenshot({ path: "D:/proj/.autobizdevops/features/F-1/review/evidence/explore/02-picker.png" });
}
```

**执行阶段**探索结束后一次性生成脚本，注册并回放。**不许「探索完就地跑用例」**，也不能边执行边逐步决策。

阻力应写进脚本：用 `getByRole` / `getByLabel` / `getByText`，日期面板用 `waitForSelector`，筛选后等真实查询完成，弹窗/toast 消失后截图。antd 浮层的 force/坐标方案见脚本参考。

### 注册与回放

1. 根据 `browser-script-plan.json`、草稿、前端源码和探索结果补全脚本，写入 `review/browser-script.spec.ts`。宿主要求单文件多用例：一个 `test(...)` 内放多条 `await run(...)`，不得拆成多个 `test()` 文件。
2. 注册：

   ```bash
   python "<插件根目录>/hooks/save_browser_script.py" --feature "<特性名>"
   ```

   `ok=false` 按 `problems` 修脚本；`missing/extra` 或重复用例非空时硬拦，宿主索引与脚本库均不修改。修 1 次、注册/重跑最多 1 次；仅「脚本修 1 次重跑 1 次仍失败」「索引损坏/库满」「回放上下文没有登录态」才可合法回退。
3. 回放前**重新读取 `review/browser-script.json`**，从该文件取 `fileName` 与 `variableValues` 调 `inAppBrowser_execute_recording`；不得凭记忆或复用旧脚本记录。变量键为 identifier，全部变量都要传。
4. 脚本逐用例截图并写 `review/evidence/browser-test.json`，失败不中断后续；每条结果带 `focus`（模板已写入），回放后逐张查看截图并补 `shotReview`（见下节「截图核对与清理」）。
5. 回放后 `browser_snapshot` 抽查真实业务结果，清理不符合要求的截图后运行：

   ```bash
   python "<插件根目录>/hooks/prune_shots.py" --feature "<特性名>" --keep-explore
   python "<插件根目录>/hooks/finalize_browser_evidence.py" --feature "<特性名>"
   python "<插件根目录>/hooks/evidence_check.py" --feature "<特性名>"
   ```

   **`--keep-explore` 必须带** —— 不带的话 `prune_shots.py` 会把
   `review/evidence/explore/` 下的探索截图一并删掉（它默认清探索目录）。
   探索截图记录的是「筛选项是怎么探出来的」，删了就没法复核数据探索过程；
   探索截图**仍然不是证据** —— 能不能当证据由 `browser-test.json` 的
   `shotReview` 决定，不是因为文件还在。

目标页匹配失败可重开 baseUrl 重试 1 次，计入同一上限。超限按未通过/无法判定如实记录。

注册后自动生成 `browser-script.json` 与 `browser-script-cases.json`。后者 `missing` 表示清单有用例未进脚本，`extra` 表示脚本用例未登记，二者都必须清空。finalize 在重算前校验 `plannedCases/scriptCases/results` 三方缺项、多项、重复，以及注册记录、宿主索引、执行文件、权威副本的 hash；任一不一致返回非 0，且不修改 `browser-test.json`。

## 逐步模式（初始选择或合法回退）

仅在探测确认无回放工具，或有上述三条合法回退理由并留痕时使用。

1. 起服务、打开 baseUrl；
2. 按清单 `menu` 进菜单，按 `actions` 操作，只测清单内场景；
3. 按 `expected` / `assertion` 判真实结果；
4. 登录由用户手动完成并记 `manualSteps`，只等一次；
5. 权限不足记录角色与现象，这是权限结论，不自动算测试失败；
6. 页面无数据走先查后造，受阻则记无法判定/未执行与原因；
7. 跑完落 `browser-test.json` 与截图，再 finalize / evidence_check。

不要「先点再补清单」，不要顺手点清单外页面。

### 无权限的页面：记「无法判定 + 岗位」，禁止计 `failed`

上一轮「我的首页」路由对当前岗位（`RB0906 总行财富顾问`）不可达 —— 页面显示
「无权限 / 请先登陆财富W+」，但**接口本身可达**（`/my_page/org-mid-query` 返回 3 条支行，
只是 `midProductCommentRespVO` 全为 null）。

**岗位没有某个页面的入口，是环境结论，不是功能缺陷**：

- 用例状态记 **「无法判定」**（不是「未通过」）——「未通过」会被读成「功能坏了」；
- `reason` 写清**岗位 + 现象**：「当前岗位 RB0906 无「我的首页」路由权限」；
- 要覆盖这个页面，需要一个**对该页面有权限的测试账号** —— 插件不能替用户要账号，
  如实记录即可。

同理，**「权限不足」与「数据为空」必须分开记**：前者是环境/账号问题，后者是业务数据问题。

## 截图

每张图先明确**要完成的页面**：写 `page`，**滚动到改动点**（清单里的 `focus`），
让关键列表/详情/结果可见。截图前关闭或避开：

- 弹窗、对话框、引导层；
- 遮罩、抽屉、侧边展开面板；
- toast、悬浮提示、cookie/隐私横幅；
- 加载骨架屏、转圈；
- 压住页面的开发者工具。

关不掉就换画面；实在避不开不要当证据，并在总结说明。插件只检查文件存在、可解码与尺寸，判断遮挡靠执行时保证。产物不写遮挡声明。

### 截图取景：要么整页，要么证明改动点在视口里

**上一轮拍到的图只有上半截** —— 客群 Tab 只拍到「存量及增量」，财富中收只拍到
「看产品 / 看管户渠道」，**页面下半截（话术区、资金流、资金流详情）压根没进画面**。
复核时看不到话术区究竟在哪里、是什么样。

根因是截图只拍当前视口（`page.screenshot({ path })` 不带 `fullPage`），而改动点在
页面下方。**两条出路二选一**：

```ts
// ① 整页拍
await page.screenshot({ path: EVIDENCE_DIR + "/" + shot, fullPage: true });

// ② 或：断言改动点确实在视口里
await expect(page.getByText(focus).first()).toBeInViewport();
```

**只滚动但没断言「它现在在视口里」** —— `scrollIntoViewIfNeeded()` 找不到目标时会
静默失败，拍出来的图里根本没有改动点，而 `readyEvidence.focusReached` 仍写着 `true`。
所以**滚动之后要补一条 `toBeVisible()`**。

`save_browser_script.py` 的静态校验会拦下「既没有 `fullPage`、也没有
`toBeInViewport()`」以及「滚动了却没断言可见」的脚本。

### 一图多用：按**文件内容**判定

「同一张图不得被多条用例复用」这条门禁**按路径去重** —— 上一轮按页面拍了 4 张，
再**复制成 `c1-group.png` … `c20-group.png` 共 20 份**，每条用例各引一份，
路径各不相同，机械校验完全绕过去 —— 实质是 20 条用例共用 4 张图。

**收工门禁现在按文件 sha256 判定**：不同用例引用不同路径、但**内容哈希相同** →
**错误级**点名。每个场景要有自己验证内容的截图；数据为空时如实记
「无法判定 + 原因」，**不拿同一张图复制多份顶数**。

### 真的只有这一张图时：写 `sharedShotReason` 说明理由

**上面两条规则叠在一起会无解**，所以插件留了一条**明写理由**的出口：

| 写法 | 结果 |
|---|---|
| 两条用例引用**同一个路径** | 路径规则点名（一图多用） |
| 两条用例引用**不同路径、内容相同** | 内容哈希规则点名（复制多份） |
| 在**没验成**的用例里写 `sharedShotReason: "<为什么画面确实一样>"` | **豁免** —— 路径规则与内容规则都不报 |
| 在**「通过」**的用例里写 `sharedShotReason` | **照样点名** —— 验成了还跟另一条一模一样，那是在充数 |

**为什么必须有这条出口** —— **数据缺失时，多条用例渲染出的空列表本来就是同一张图**。
复制文件绕不过内容规则，共用路径绕不过路径规则，不给出口，
「环境无数据」那一轮根本收不了口（这正是上一轮的现场）。

**只写 true 或空字符串不算豁免** —— 那还是拿同一张图充数，插件照样点名。
豁免要写清**为什么画面确实一样**（例：「两条用例命中同一条空列表，页面渲染完全一致，
且已记无法判定 + 原因」），理由会留在产物里给复核的人看。

### 多条用例不能共用同一屏 —— 逐用例差异化

上一轮实测（2026-12-24，行长分析报告优化）：**8 条客群用例共用同一组查询条件**
（脚本里支行被写死成全局常量「深圳罗湖支行」），**8 张截图字节只差几百字节**
（扫描线、光标），**8 条却全记「通过」**。

上面两条「一图多用」规则按**路径**与 **sha256** 判重 —— 8 张图路径不同、
内容几乎相同，**两道都放行**。插件能机械判的是更上游的东西：

| 门禁 | 判什么 | 在哪拦 |
|---|---|---|
| **清单层** | 「页面 + 筛选入参 + 改动点」完全相同，**期望却不同** | 收工门禁（`preflight_check.py --finish`）错误级 |
| **脚本层** | 两条用例的**脚本体一模一样** | 注册时（`save_browser_script.py`）硬拦 + 收工门禁 |
| **脚本层** | 两条用例**断言的是同一批文本**，期望却不同（断言过宽） | 注册时硬拦 + 收工门禁 |

**清单层怎么改才对** —— 给每条用例**不同的页面入参**：

```json
{"id": "C13", "name": "客群-愉康支行-排名3/4",
 "actions": ["指标类型=客群", "对比范围=同综支", "分行=深圳愉康支行", "点查询"],
 "expected": "整句话术含「不及预期」", "assertion": "不及预期"}
```

探索阶段查到的不同机构/日期/口径，**要真的写进 `actions` 与数据项的
`frontendFilters`** —— 只留在探索笔记里，脚本生成时就看不到，执行时只能落到
默认入参。

**豁免** —— 确实只能看同一屏时（例如两条用例验的是同一屏里的两个字段），
在其中一条用例里写 `sharedScreenReason` + 原因（**只写 true 不算**）：

```json
{"name": "客群-罗湖-字段A", "sharedScreenReason": "两条用例验的是同一屏里的两个字段，页面筛选条件本就相同"}
```

**拿不到该分支的真实数据时** —— 如实记「无法判定 + 原因」，
**不要用宽断言把它洗成「通过」**。

### 浮层开着时切下一个控件 —— 顺序要自己管

**浮层（日历面板 / 下拉）开着时去点另一个控件，outsideClick 会先关掉弹窗、
再把这次点击交给被点的那个控件** —— 一次点击干了两件事，顺序互相干扰。
实测场景：日历面板开着时点「统计口径」下拉，弹窗先被关掉，那次点击才落到下拉上。

- **逐步模式**：点下一个控件**之前**，先把当前浮层收掉（点面板的关闭/收起，
  或按 ESC 后**确认它真的没了**），再点下一个；
- **脚本模式**：用模板里的 `closeOverlays()`（按 ESC + **断言可见浮层数为 0**）
  在**切换控件前**和**截图前**各调一次，详见 `references/browser-script.md`；
- **「按 ESC 就算收掉了」是错的** —— 实测有页面按一下就收起，也有收不掉的，
  所以 ESC 只是「试一下」，**必须断言可见浮层数为 0** 才算收干净。

**这一步只影响交互顺序，不影响结论** —— 但**截图时浮层还开着**，
那张图就不能当「通过」的证据（浮层压着主体，读者看不到业务内容）。

### 截图前必须先等数据、再滚到改动点

**这两步是本轮实测补上的硬要求**，注册脚本时的静态校验会拦：

| 坑 | 拍出来的图 | 现在怎么做 |
|---|---|---|
| 数据还没加载完就拍 | 空列表 / 「暂无数据」 | 截图前 `waitForLoadState("networkidle")`、等骨架屏隐藏、或等表格行数出现 |
| 改动点在视口外 | 画面里全是无关内容，改动完全被遮住 | 截图前 `scrollIntoViewIfNeeded()` 滚到清单里的 `focus`（纯接口契约用例没有改动点，不要求滚动） |

**`focus` 是用例清单的必填字段** —— 写页面上能定位到改动那一处的文字
（「导出」按钮、某个字段名）。写不出来说明页面还没看，先探索。

**例外：纯接口契约用例**（声明了 `dataIndependent`）—— 它验的是接口响应，
页面上本来就没有改动点，硬写一个假的 `focus` 只会让脚本滚到不相干的地方。
这类用例改写 `focusNote` 说明这条用例验的是什么：

```json
{
  "id": "C2",
  "name": "导出接口超限返回 400",
  "data": "",
  "dataIndependent": true,
  "dataNote": "纯接口契约用例，不依赖业务数据",
  "focusNote": "改动只在接口响应里，页面上没有对应改动点；截图只留作环境证据"
}
```

**`focus` 与 `focusNote` 二选一即可** —— 页面上确实有改动点就照写 `focus`，
不必再补一份 `focusNote`。两个都不写会被前置检查拦下。

### 记下截图时的代码版本

**写 `review/evidence/browser-test.json` 时，在顶层记一次 git head**：

```json
{
  "gitHead": "dace704",
  "capturedAt": "2026-12-01T19:49:17",
  "cases": [ ... ]
}
```

**为什么要记**：截图是某个时刻拍的，代码后来又改了，那张截图证明的就不是当前代码的行为。报告拿到 `gitHead` 才能核对「这批截图是不是当前代码拍的」——不一致时会把相关场景标成「证据待重新确认」。

**在拍图那一刻记最准** —— 所以是「跑完之后写产物时」顺手记当时的 HEAD，不是事后回想。

- 一次回放是一批截图，对应同一个代码版本 → **顶层记一份就够**，不要逐条重复写；
- 记短哈希就行（`git rev-parse --short HEAD`）；
- 没记也能出报告，只是报告会说「未记录拍摄时的代码版本，无法核对是否过期」—— **不猜、不补**。

### 截图时页面要真的渲染完 —— 写就绪凭据

**「截图里有没有数据」查的是内容，「就绪凭据」查的是时机** ——
数据在，但组件还在转圈、浮层还开着，这张图照样不能当「通过」的证据。

- 每条**判「通过」**的结果都要写 `readyEvidence`：

  ```json
  "readyEvidence": {"ready": true, "overlayClosed": true, "focusReached": true}
  ```

  - `ready` —— 截图前确认过组件渲染完了（加载指示器已消失）；
  - `overlayClosed` —— 截图前确认过浮层收起了；
  - `focusReached` —— 截图前确认过滚到了改动点。

- **静态校验管写法，收工检查管运行时** —— 注册时拦「等待被空 catch 吞掉」
  「截图排在等待之前」「开过浮层不确认收起」；产物里查「判了通过却没有凭据」
  「凭据写着没就绪却判了通过」。
- **凭据写 false 却判「通过」** —— 自相矛盾，收工时点名。
- **老产物（这套机制上线前拍的图）确实补记不了** —— 在清单里写
  `readyEvidenceNotApplicable: true` + `readyEvidenceNotApplicableReason`
  说明原因；**只写 true 不写原因会被清单层拦下**（豁免必须有理由）。
- **纯接口契约类用例**（`dataIndependent: true`）不查 —— 页面上本来就没有
  业务组件。

### 截图里必须有真实数据

**空列表 / 「暂无数据」/ 只有筛选框的空页面，不是证据** —— 读者看到一张空图，
只会以为这次功能是坏的。截图必须拍到**真实业务数据**（列表里能看到行、详情里能看到字段值）。

- 每条结果写 `dataRows` —— 这张截图里可见的业务数据行数（整数）。
- 依赖业务数据的用例（没声明 `dataIndependent`）`dataRows` 必须 ≥ 1；
  为 0 或没写，前置检查会点名拦下 —— 空页面截图充数是硬伤，不是「小瑕疵」。
- **数据没到位时的正确做法**（按顺序）：
  1. 回到数据阶段按页面筛选项造数 —— 造的字段与取值要命中页面上的筛选条件
     （下拉是「在职/离职」就造在职那档，日期区间是近 7 天就造区间内的日期）；
  2. 造完**按筛选条件再查一次**，确认页面上真的查得到；
  3. 造不出来（无写入口 / 无口径模板 / 环境无数据）→ 这条用例记
     **「无法判定 / 未执行 + 原因」**，不拿空页面截图顶数。
- 纯接口契约类用例（页面本来就不依赖业务数据）声明 `dataIndependent: true` + `dataNote`，
  不查 `dataRows`。

### 「页面没数据」先查查询条件，再怀疑别的

**判定顺序固定**：HTTP 状态码 → 业务数据是否为空 → 最后才怀疑认证。

- **`200 + success:true + result 全 null`** —— 后端业务成功、**只是没查到数据**，
  这是「**查询条件命不中**」，**不是**接口挂了、**不是**签名问题。
  要做的是：核对本次用的筛选条件组合（用页面上真实存在的那组，
  别用默认值），去数据库确认该组合是否存在。
- **页面请求实测返回 200，就不存在「页面 401 / 前后端签名不一致」** ——
  拿「接口异常」的结论前，先在页面里**直接 `fetch` 一次**，
  看真实状态码与响应体，再下结论。
- **两个事实不可能同时为真**（例如「直连拿到 200」与「页面报 401」）——
  当场查清，不要在错误前提上继续深挖技术细节，更不要把它写进交付报告。

### 截图核对与清理（每张图都要对得上场景）

插件不做图像识别，但收工检查会用确定性规则核对结果里的 `shotReview`，
**每张保留的截图都要逐张打开查看**，确认它是该场景验证的内容后写入：

```json
"shotReview": {
  "case": "人员分页第 2 页",
  "shot": "screenshots/list-p2.png",
  "page": "/staff/list",
  "scenario": "第 2 页列出 10 条真实人员数据",
  "observed": "表格显示第 2 页 10 条记录，含姓名、工号与状态列",
  "matchesScenario": true
}
```

- `case` 必须是被核对的用例名或 id；`shot` 必须指向同一张截图文件（与结果 `shot` 一致）；
  `page`（写了就必须与用例/结果 `page` 一致）；`scenario` 与 `observed` 非空 ——
  写清截图里**实际看到**的数据/文本/字段，不是照抄预期。
- `matchesScenario` 必须是布尔值；只有 `true` 的截图才可保留，
  `false` 表示这张图与场景不符（空页面、拍错页面、拍错改动点等），必须删除重拍或把用例记未执行/无法判定 + 原因。
- 结果 `page` 必须与清单 `page` 一致；结果带 `focus` 时必须与清单 `focus` 一致；
  同一张图不得被多条用例复用；结果不能引用 `explore/` 下的探索截图。
- 收工检查还会扫描 `review/evidence/screenshots/`：未被任何结果引用的孤儿截图会被点名。
- 清理命令（只删 `review/evidence/` 内图片，不改 `browser-test.json`；
  `--dry-run` 先看清单）：

  ```bash
  python "<插件根目录>/hooks/prune_shots.py" --feature "<特性名>" --keep-explore
  ```

  它删除 `matchesScenario=false` 的截图、`screenshots/` 下未引用截图；`explore/` 下探索截图
  **本节点保留**（`--keep-explore`）—— 探索截图记录了筛选项是怎么探出来的，但**仍不是证据**，
  不能被任何用例引用。删掉被引用但判定不符的图后收工检查会
  继续点名「截图找不到」，必须重拍或如实改状态，不能留着充数。

### 先定引用关系 → 再 prune

**上一轮出过一次事**：agent 先把 `browser-test.json` 的引用清空，再跑
`prune_shots.py --keep-explore` —— 4 张「环境无数据」的**现场记录图**当场被当成
孤儿删掉（`removed` 4 张、`kept: []`），**要重新登录浏览器才能重拍**。

根因是「未被引用」有两种含义：**本来就没引用** 与 **引用被清空了**，脚本分不出来。

**现在插件分得清了**：

| 孤儿图的类型 | 判定依据 | 处置 |
|---|---|---|
| **已决策** | 有 `shotReview.matchesScenario == false` | 删 |
| **未决策** | 压根没有任何 `shotReview` 提到它 | **只列进 `pendingDecision`，不删** |

确需删除未决策的图时显式加 `--force`（输出里的 `warnings` 会说明为什么没删）。
**顺序仍然是：先决定每张图挂在哪条用例上 → 再 prune**。

## 结果产物

```json
{
  "total": 2,
  "passed": 1,
  "failed": 0,
  "skipped": 0,
  "blocked": 1,
  "cases": [
    {"name": "人员分页第 2 页", "status": "通过", "page": "/staff/list?page=2", "shot": "screenshots/list-p2.png", "focus": "工号", "dataRows": 10, "readyEvidence": {"ready": true, "overlayClosed": true, "focusReached": true}, "shotReview": {"case": "人员分页第 2 页", "shot": "screenshots/list-p2.png", "page": "/staff/list?page=2", "scenario": "第 2 页列出 10 条真实人员数据", "observed": "表格显示第 2 页 10 条真实人员记录", "matchesScenario": true}},
    {"name": "昨日话术核对", "status": "无法判定", "page": "/staff/list", "shot": "screenshots/copy.png", "dataRows": 0, "reason": "环境无数据，已排查写入口、权限与口径模板"}
  ],
  "manualSteps": ["登录（用户手动完成）"]
}
```

- 用例状态统一四态 `通过 / 未通过 / 无法判定 / 未执行`；环境/数据问题不计 `failed`，未执行计入 `skipped`。
- 顶层计数为 `total/passed/failed/skipped/blocked`，`failed` 与 `blocked` 分开。
- `cases` 必须是非空列表，payload 必须是对象；finalize 对空 `cases`、非对象 payload 或非对象条目返回非 0，绝不注入 manualSteps 或改写计数。
- 每条必须有 `page` 与相对 evidence 的 `shot`；截图会在报告中内联放大。
- 每条有截图的结果必须写 `shotReview`（`case/shot/scenario/observed/matchesScenario`），
  `matchesScenario` 必须为 `true` 才保留；不符截图用 `prune_shots.py` 清理后重拍。
  结果 `page` 与清单不一致、截图被多用、引用 `explore/` 图或存在孤儿截图都会被收工检查拦下。
- 每条必须写 `dataRows`（截图里可见的业务数据行数）；依赖业务数据的用例必须 ≥ 1，
  依赖声明了 `dataIndependent` 的用例才免检。
- 判「通过」的每条必须写 `readyEvidence`（截图时的就绪凭据）——
  `ready` / `overlayClosed` / `focusReached` 三项；缺项或写着「没就绪」却判通过，
  收工时点名。
- 手动登录必须写 `manualSteps`。
- 未执行/无法判定、未跑场景及原因同时进入总结与报告 3.5。

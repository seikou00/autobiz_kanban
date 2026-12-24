# 浏览器自动化脚本：生成规范与回放（脚本模式）

> 路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

**什么时候用这份文档**：浏览器端到端测试**默认走脚本模式** —— 你**一次性生成**
Playwright 风格脚本，宿主执行脚本跑完全部用例，**执行期不再逐步决策**。

**用之前先探测**（这一步不能跳过）：确认宿主工具列表里有
`inAppBrowser_execute_recording` / `inAppBrowser_list_recordings`，
或直接调一次 `inAppBrowser_list_recordings`。

**控件阻力先写清**：antd 浮层可能有离屏副本，radio 可能有点击 wrapper 与隐藏
input。按「语义定位 → visible → force → 唯一可见节点坐标 → 业务断言」处理；
radio 点 wrapper 后必须断言 input `checked`。这些都不是回退理由。

- **探测到** → 走本文件的脚本模式，**不要绕开它去逐步点页面**；
- **探测确认没有** → 按 `references/browser-e2e.md` 的「逐步模式（回退）」；
- **有回放工具时，合法回退只有三条**：
  1. 脚本修 1 次重跑 1 次仍失败；
  2. save hook 报「索引损坏 / 脚本库已满」；
  3. **回放上下文没有登录态**（`replay-context-no-login`）—— 宿主新建的回放上下文
     与交互面板不是同一份会话，页面被重定向到无权限页。
     明确没有回放工具时直接选逐步模式，那是初始模式选择，不算有工具却回退。

**探测结论要落盘** —— `${FEATURE_DIR}/review/evidence/browser-mode.json`
（`mode` / `recordingTools` / `probe` / `probeResult`；走逐步模式时必须有，
`fallbackReason` 在「探测到有却回退」时才填，同时必须写 `fallbackType`，**四选一**：
`script-retry-exhausted` / `index-corrupt` / `library-full` / `replay-context-no-login`。
**没落盘会被前置检查点名** —— 读者要能看出这一步是回退，不是把优先路径跳过了。

**脚本的权威副本永远在产物目录**：`${FEATURE_DIR}/review/browser-script.spec.ts`。
生成、修复、留档都以它为准；宿主脚本库里那份只是 hook 复制过去的**执行副本**
（宿主的回放工具只认自己库里的文件），由 hook 自动管理与清理，不用你关心。

## 准备阶段已经给了草稿

`hooks/prepare_test.py`（见 `<插件根目录>/skills/autodev/autodev-test-prepare/references/workflow.md`「一次探索准备」）在跑测试之前就生成两样：

| 产物 | 是什么 |
|---|---|
| `review/browser-script-plan.json` | 每条用例：目标页面、菜单路径、**从页面组件源码抽出来的控件候选**（按钮文字、label、placeholder、选项值）、待探索确认的交互点 |
| `review/browser-script-draft.spec.ts` | **草稿**：模板外壳 + 每条 criteria 一个独立 `run(...)` 块，选择器与断言留成 `TODO` / `pending assertion`，候选控件以注释列在代码块里；超过 10 条明确报错 |

**草稿不是能跑的脚本** —— 它的 `TODO` 要你在**探索之后**补。
补完写到**权威副本** `review/browser-script.spec.ts`，再注册。

**两个别搞混的路径**：

- `browser-script-draft.spec.ts` —— 草稿，**不能注册**。
  `save_browser_script.py` 认草稿标记（`autobizdevops:draft-script`）直接拒绝，
  不写注册记录。理由：草稿里的选择器还是 `TODO`，注册进去会被回放，
  **空壳跑通了就是假绿** —— 比没有脚本更危险（没有脚本会被前置检查点名，
  草稿却把报警关掉了）。
- `browser-script.spec.ts` —— 权威副本，**只有它算数**。
  前置检查看的就是这个文件在不在。

**控件候选的边界** —— 源码里静态写死的才抽得到（`<el-button>导出</el-button>`、
`label="部门"`、`placeholder="请输入姓名"`、`<el-option label="研发部" value="RD" />`）；
**动态渲染的抽不到**（`v-for`、i18n、组件二次封装）—— 抽不到就留空，**不硬凑**。
探索时确认后由你补进脚本。

## 流程（7 步）

0. **先写用例清单** —— `review/browser-cases.json`（见 `references/browser-e2e.md`「用例清单」）。
   **脚本里的每条用例都要能对上清单里的一条**（名字一致）——
   清单是执行依据，事后还要跟 `evidence/browser-test.json` 双向对账。
   同时**先走完「先查后造」**（`review/test-data.json` +
   `review/evidence/data-probe.json`，见 `<插件根目录>/skills/autodev/autodev-test-e2e/references/env-resources.md`「业务数据」）——
   **造数前先看前端页面有哪些筛选项**，造的数据要能被那些筛选条件查到；
   页面上一片空白，脚本跑通了也验不出东西；空白页截图也不能当证据。
1. 起服务：`python "<插件根目录>/hooks/start_service.py" --feature "<特性名>"`
   （按 `test-targets.json` 的 launch / baseUrl；起不来就不要往下走）。
2. 用宿主浏览器工具打开 `baseUrl`，**让浏览器面板停在应用页**
   （回放按面板当前页的 URL / 标题找目标页，停在空白页会匹配失败）。
3. 登录**请用户手动完成**（只等一次；没登录就把相关用例标
   「无法判定 + 原因：登录需人工完成」，记进 manualSteps —— 口径与逐步模式完全一样）。
   **等用户登录的这段时间不计入 E2E 预算** —— 用
   `record_e2e.py --pause` / `--resume` 包住这段（见 SKILL.md「0.1 先确认登录态」）。
4. **读前端源码 + `review/test-plan.md` + `review/browser-cases.json`，生成脚本**
   （规范见下），写到 `${FEATURE_DIR}/review/browser-script.spec.ts`。
   **探索完再生成**（见「探索 → 执行」节）—— 探索是为了摸清交互，
   不是为了先手动跑掉用例。
   **菜单路径与按钮以清单为准**（清单里的 `menu` / `actions` 就是操作指引）——
   清单是影响分析的结论，比临场猜靠谱。
5. 注册进宿主脚本库：

   ```bash
   python "<插件根目录>/hooks/save_browser_script.py" --feature "<特性名>"
   ```

   stdout 是 JSON：`{ok, fileName, variables, variableValues, ...}`。
   `ok=false` 时看 `problems`/`reason` **修脚本再注册**；有回放工具时，只有
   「修 1 次重跑 1 次仍失败」「索引损坏 / 脚本库已满」「回放上下文没有登录态」
   这三种才允许回退逐步模式（后两者对应 `fallbackType` 的
   `index-corrupt` / `library-full` / `replay-context-no-login`）。
6. **回放前重新读取 `${FEATURE_DIR}/review/browser-script.json`**，从文件里的
   `fileName` 与 `variableValues` 调宿主回放工具（如 `inAppBrowser_execute_recording`）。
   不凭记忆、不照抄旧记录；`variableValues` 以 identifier（`变量_xxx`）为键，
   全部变量都要传值（无变量传 `{}`），值按本轮实际输入改。
   脚本自己逐用例跑、截图、写 `review/evidence/browser-test.json`。
7. 回放返回后：`browser_snapshot` 抽查页面实际结果（回放成功不代表业务成功）→

   ```bash
   python "<插件根目录>/hooks/finalize_browser_evidence.py" --feature "<特性名>"
   python "<插件根目录>/hooks/evidence_check.py" --feature "<特性名>"
   ```

**失败修复有上限**：脚本执行失败，最多**修 1 次、重跑 1 次**（改产物目录的
权威副本 → 重新 save → 重新 execute）；「未找到 BrowserPanel 对应的 CDP target」
这类目标页匹配失败，重新打开 baseUrl 后重试 1 次，计同一上限。
超限就按未通过 / 无法判定如实记并写原因，别第三次。

## 脚本模板（照这个形状写）

```ts
import { test } from "@playwright/test";
// cmb-browser-panel-width: 1920
const 变量_搜索词 = "张三"; // 变量-搜索词
const EVIDENCE_DIR = "D:/proj/.autobizdevops/features/F-1/review/evidence";
test("本轮浏览器验证", async ({ page }) => {
  const fs = await import("node:fs");
  await page.setViewportSize({ width: 1920, height: 1080 });
  fs.mkdirSync(EVIDENCE_DIR + "/screenshots", { recursive: true });
  const cases = [];
  // 仅在已确认环境/数据使业务结果无法判定时抛它；普通断言失败不要抛。
  class UnverifiableError extends Error {
    constructor(message) { super(message); this.name = "UnverifiableError"; }
  }
  // **等组件真的渲染完** —— 骨架屏/转圈还在时拍到的是空列表图。
  // **失败不许吞**：等不到就把这条用例记成「无法判定 + 原因」，
  // 不许静默继续拍一张半成品图。
  const waitDataReady = async () => {
    // 网络空闲只是参考（长轮询页面永远不 idle），超时不致命。
    try { await page.waitForLoadState("networkidle", { timeout: 8000 }); } catch (e) {}
    // **加载指示器必须消失** —— 它还在就是组件没渲染完。
    try {
      await page.locator(".ant-spin-spinning, .ant-skeleton, .loading, .el-loading-mask")
        .first().waitFor({ state: "hidden", timeout: 8000 });
    } catch (e) {
      throw new UnverifiableError(
        "截图前组件没渲染完（加载指示器仍在）：" +
        String(e && e.message ? e.message : e).slice(0, 200));
    }
  };
  // **关掉浮层** —— 日历面板/下拉/弹窗开着会盖住主体。
  // **按 ESC 只是「试一下」** —— 实测有页面按一下就收起、
  // 也有收不掉的，所以按完必须**断言可见浮层数为 0**。
  // **收不掉就明确报出来** —— 不能拍一张浮层压着主体的图
  // 当「通过」的证据。
  // **这个函数还有一个用途** —— **切换到下一个控件之前**要先调用它：
  // 浮层开着时点另一个控件，outsideClick 会**先关掉弹窗、
  // 再触发被点的那个控件**，两次操作互相干扰
  // （实测：日历面板开着时点「统计口径」下拉，顺序就乱了）。
  const closeOverlays = async () => {
    await page.keyboard.press("Escape");
    const overlay = page.locator(
      ".ant-picker-dropdown:visible, .ant-select-dropdown:visible, .ant-modal-wrap:visible");
    try {
      await expect(overlay).toHaveCount(0, { timeout: 5000 });
    } catch (e) {
      // **再试一次 ESC** —— 有的页面第一次被输入框吃掉了。
      await page.keyboard.press("Escape");
      try {
        await expect(overlay).toHaveCount(0, { timeout: 5000 });
      } catch (e2) {
        throw new UnverifiableError(
          "浮层没收起（日历/下拉/弹窗还开着）：" +
          String(e2 && e2.message ? e2.message : e2).slice(0, 200));
      }
    }
  };
  // **登录态哨兵** —— **回放上下文与交互面板不是同一份会话**。
  // 上一轮实测：面板里用带 accesstoken 的链接登录，交互上下文能正常进业务页；
  // 但脚本回放时页面退回 /404「无权限」，脚本第一条弱前置断言 15 秒超时，
  // **整批 6 条用例全被堵死**。认不出这一页，脚本就会把「环境没登录」
  // 当成「功能坏了」，或者干脆卡在第一条断言上把整批拖死。
  // 命中无权限页 → 抛 UnverifiableError → 记「无法判定」，不是「未通过」。
  const assertLoginState = async () => {
    const wall = page.locator(
      "text=/无权限|没有权限|未登录|请先登录|登录失效/").first();
    if (await wall.isVisible().catch(() => false)) {
      throw new UnverifiableError(
        "回放上下文没有登录态，页面被重定向到无权限页：" + page.url());
    }
    if (/\/404(\?|$)/.test(page.url())) {
      throw new UnverifiableError("回放被重定向到 404：" + page.url());
    }
  };
  // **滚动到改动点** —— 改动在视口外时，拍到的全是无关内容。
  // **滚完必须断言可见** —— scrollIntoViewIfNeeded 找不到目标时会静默失败，
  // 拍出来的图里根本没有改动点，而 readyEvidence.focusReached 却写着 true。
  const scrollToFocus = async (focus) => {
    if (!focus) return;
    const target = page.getByText(focus, { exact: false }).first();
    try {
      await target.scrollIntoViewIfNeeded({ timeout: 5000 });
    } catch (e) {}
    await expect(target).toBeVisible({ timeout: 10000 });
  };
  // countRows：数出这张截图里可见的**业务数据行数**（表头不算）。
  // 空列表 / 「暂无数据」的截图不是证据 —— 依赖业务数据的用例这里必须 ≥ 1。
  // focus：改动点位置（清单里的 focus）—— 截图前滚到那一处。
  const run = async (name, pagePath, shot, fn, countRows, focus) => {
    let status = "通过";
    let reason = "";
    let dataRows = null;
    // **就绪凭据** —— 截图前有没有等到位、浮层有没有收起。
    let readyEvidence = { ready: false, overlayClosed: false, focusReached: false };
    try {
      await fn();
    }
    catch (e) {
      reason = String(e && e.message ? e.message : e).slice(0, 300);
      status = (e instanceof UnverifiableError) ? "无法判定" : "未通过";
    }
    // **登录态哨兵优先** —— 用例失败后先看是不是被重定向到无权限页：
    // 是的话把「未通过」改回「无法判定」（环境问题不是功能失败）。
    if (status === "未通过") {
      try {
        await assertLoginState();
      } catch (e2) {
        status = "无法判定";
        reason = String(e2 && e2.message ? e2.message : e2).slice(0, 300);
      }
    }
    // **截图前：等组件渲染完 + 关掉浮层 + 滚到改动点**。
    // 任何一步没做到，就不能算「通过」—— 图是半成品。
    if (status === "通过") {
      try {
        await waitDataReady();
        readyEvidence.ready = true;
        await closeOverlays();
        readyEvidence.overlayClosed = true;
        await scrollToFocus(focus);
        readyEvidence.focusReached = !!focus;
      } catch (e) {
        status = "无法判定";
        reason = String(e && e.message ? e.message : e).slice(0, 300);
      }
    }
    // **dataRows 在截图前数** —— 要对应图里真实可见的行数。
    if (status === "通过") {
      dataRows = countRows ? await countRows() : null;
    } else {
      dataRows = 0;
    }
    cases.push({ name, status, page: pagePath, shot, dataRows, readyEvidence, reason });
    // **整页拍** —— 上一轮只拍当前视口，页面下半截（话术区、资金流详情）
    // 压根没进画面，复核时看不到那些内容在哪。
    // 不整页拍的话，就改用 `await expect(target).toBeInViewport()` 证明改动点在画面里。
    try { await page.screenshot({ path: EVIDENCE_DIR + "/" + shot, fullPage: true }); } catch (e) {}
  };
  await run("人员列表第2页", "/staff/list?page=2", "screenshots/list-p2.png", async () => {
    await page.goto("http://localhost:5173/staff/list?page=2", { waitUntil: "domcontentloaded", timeout: 15000 });
    await expect(page.getByRole("table")).toBeVisible({ timeout: 10000 });
    await expect(page.getByRole("cell", { name: "张三" }).first()).toHaveText("张三");
  }, async () => (await page.getByRole("row").count()) - 1, "张三");
  // 进页不自动查询的列表：必须先完成筛选交互链再断言（按前端源码写）
  await run("按部门筛选查询", "/staff/list", "screenshots/list-filter.png", async () => {
    await page.goto("http://localhost:5173/staff/list", { waitUntil: "domcontentloaded", timeout: 15000 });
    await page.getByLabel("部门").selectOption("研发部");
    await page.getByRole("button", { name: "查询" }).click();
    await expect(page.locator(".ant-spin-spinning").first()).toBeHidden({ timeout: 10000 }); // 按实际页面改为唯一容器下的精确定位
    await expect(page.getByRole("row")).not.toHaveCount(0, { timeout: 10000 });
    await expect(page.getByRole("cell", { name: "研发部" }).first()).toHaveText("研发部");
  }, async () => (await page.getByRole("row").count()) - 1, "研发部");
  // 示例：数据六步排查后仍无法判定才这样抛，不把普通断言失败包装成 blocked。
  await run("昨日话术核对", "/staff/list", "screenshots/copy-check.png", async () => {
    await page.goto("http://localhost:5173/staff/list", { waitUntil: "domcontentloaded", timeout: 15000 });
    throw new UnverifiableError("环境无数据，已排查写入口、权限与口径模板");
  }, async () => 0, "话术");
  const passed = cases.filter(c => c.status === "通过").length;
  const failed = cases.filter(c => c.status === "未通过").length;
  const blocked = cases.filter(c => c.status === "无法判定" || c.status === "blocked" || c.status === "unverifiable").length;
  fs.writeFileSync(EVIDENCE_DIR + "/browser-test.json",
    JSON.stringify({ total: cases.length, passed, failed, skipped: 0, blocked, cases }, null, 2));
});
```

**五个动作是硬要求**（注册时的静态校验会拦）：

- **截图前必须等组件渲染完** —— 等待要写在 `screenshot` **之前**，
  而且**失败不能被空的 catch 吞掉**（`try { await waitForLoadState(...) } catch (e) {}`
  看着在等加载，实际超时后静默继续，**组件还没渲染完就照拍**）。
  `catch` 里要记下「没等到位」（如 `ready = false`）或抛 `UnverifiableError`
  把它变成「无法判定」；
- **截图前必须滚动到改动点** —— `scrollIntoViewIfNeeded()` 滚到清单里的 `focus`；
  逐条用例体里做、或放在 `run` 包装里做，**任一处有就算满足**；
- **滚完必须断言改动点可见** —— `scrollIntoViewIfNeeded()` 找不到目标时会
  **静默失败**，拍出来的图里根本没有改动点，而 `readyEvidence.focusReached`
  仍写着 `true`。补一条 `await expect(target).toBeVisible()`；
- **截图要么整页，要么证明改动点在画面里** —— `page.screenshot({ path, fullPage: true })`
  或 `await expect(target).toBeInViewport()`，二选一。只拍当前视口，
  页面下半截的内容就永远在画面外；
- **打开过日历 / 下拉 / 弹窗的，截图前必须确认浮层收起** —— 静态校验的**最低要求**
  是「有收浮层的动作」（断言不可见 `toBeHidden()`、断言可见浮层数为 0
  `toHaveCount(0)` 配合 `:visible`、或按 ESC `press("Escape")`）。
  **但 ESC 只是「试一下」** —— 运行时必须以**断言可见浮层数为 0** 为准，
  收不掉就抛 `UnverifiableError`，不许糊弄过去。

**还有一条必须自己写，不靠机器拦**：脚本里要有**登录态哨兵**
（模板的 `assertLoginState()`）—— 回放上下文与交互面板不是同一份会话，
页面可能被重定向到 `/404`「无权限」。命中就抛 `UnverifiableError`
（记「无法判定」），**不要记「未通过」**，也不要把整批用例卡死在第一条断言上。

少了任一个，这轮截图拍到的就是空列表、没改动的画面、或**浮层压着主体**的画面
—— 读者只会以为功能坏了。

**「参考性等待」可以吞，「把关性等待」不能吞** ——
`networkidle` 在长轮询页面上永远等不到，吞掉它没关系；但
「等骨架屏消失」「等表格行数出现」这类**决定画面是否完整**的等待，
一旦超时必须让脚本知道。

**浮层那条不是多余** —— antd 点日期格子时，**点到了禁用格（未来日期）
面板不会关**，拍出来的图就是日历面板压着主体。显式确认「面板没了」，
顺带证明那次点击真的选中了。

### 浮层开着时**切下一个控件**：两次操作会互相干扰

**这不是页面的 bug，是点击顺序的问题。** 浮层（日历面板 / 下拉）开着时
去点**另一个**控件，outsideClick 会**先关掉弹窗、再把这次点击交给被点的
那个控件** —— 一次点击干了两件事，顺序互相干扰。

实测场景：日历面板开着时点「统计口径」下拉 —— 弹窗先被 outsideClick 关掉，
那次点击才落到下拉上，两步叠在一起。表现是**操作结果不可预期**：
有时下拉没打开（点击被弹窗吃掉），有时下拉开了但值是上一次的。

**脚本里怎么写**：

- **切换到下一个控件之前，先把当前浮层收掉** —— 调用模板里的
  `closeOverlays()`（按 ESC + **断言可见浮层数为 0**），再点下一个控件；
- **不要靠「点一下就顺手关了」** —— 浮层不会自动收起，顺序必须自己管；
- **截图前也要收一次** —— 浮层压着主体的图不能当证据。

**「按 ESC 就算收掉了」这个口径是错的** —— 实测有页面按一下就收起，
也有收不掉的（antd 日历面板的收起时机不固定）。所以 ESC 只是「试一下」，
**必须断言可见浮层数为 0**（`toHaveCount(0)` 配合 `:visible`）才算收干净；
收不掉就明确报出来（抛 `UnverifiableError`），不许糊弄过去。

**纯接口契约用例例外**：清单里声明了 `dataIndependent` 且没写 `focus` 的用例，
页面上本来就没有改动点，没有可滚的地方 —— 静态校验**不要求**它有滚动动作
（但仍然要求「等组件渲染完」）。这类用例在清单里写 `focusNote` 说明验的是什么，
脚本里 `run(...)` 的 `focus` 参数传空串即可（`scrollToFocus` 遇空值直接返回）。

`EVIDENCE_DIR` 换成本 feature 的**绝对路径**（正斜杠）；baseUrl、页面路径、
选择器、筛选项都按被测项目实际写。用例多就多加几个 `await run(...)`。

**状态与计数必须按模板分开算**：用例统一四态 `通过 / 未通过 / 无法判定 / 未执行`
（回放模板产出前三态；未跑/未执行的条目仍须逐条保留，不能删掉）。顶层写
`total` / `passed` / `failed` / `skipped` / `blocked`；无法判定计入 `blocked`，
未执行计入 `skipped`。无法判定与未执行必须带 `reason`；**环境 / 数据缺失不得计
`failed`**。只有确认环境 / 数据使结果无法判定时才抛 `name='UnverifiableError'`
的 `Error`，普通断言失败仍走「未通过」，不能为了让统计好看而包装成 blocked。
`review/browser-cases.json` 与 `browser-test.json` 使用同一四态口径对账。

### 一个文件装多条用例 —— 这是**宿主硬约束**，不是偷懒

**`save_browser_script.py` 校验「恰好一个 `test(...)` 块」** ——
多写一个 `test()` 会被直接拒绝。所以脚本模式必须**单文件多用例**，
用多个 `await run(...)` 承载业务场景，不能拆成每个场景一个 `test()` 文件。

**「文件数 ≠ 场景数」** —— 一个脚本文件里可以有 N 条 `run(...)` 用例。
本次实测交付的是「1 个文件、4 条 `run()`」，评审时被质疑
「是不是漏写脚本」—— 所以产物里必须写清对照关系。

**注册完就有对照视图**（save hook 自动写）：

| 产物 | 是什么 |
|---|---|
| `review/browser-script.json` | 本次生效的脚本（`fileName` / `variableValues` / `lastRegisteredAt` / `effective: true`）、里面有哪些用例（`scriptCases`）、对照视图路径 |
| `review/browser-script-cases.json` | **有效脚本 ↔ 用例清单**对照：`scriptCases` / `plannedCases` / `missing`（清单里有、脚本里没有）/ `extra`（脚本里有、清单里没有） |

**`missing` 非空 = 该跑但没写进脚本**（要补），**`extra` 非空 = 跑了但没登记**
（要补进清单）。save 在写宿主索引/脚本库**之前**用共享纯名称对账硬拦这两项
及重复用例；失败时宿主库保持原样。finalize 重算前再对账
`plannedCases/scriptCases/results` 三方，并校验注册记录、索引、执行文件与权威副本
的 sha256；缺多重复或 hash 不一致均返回非 0，且不改 `browser-test.json`。
payload 非对象、`cases` 非列表/为空或用例条目非对象也同样非 0，不重算、不注入。

**同内容重复注册 = 幂等** —— save hook 比对脚本内容指纹
（sha256），**内容一样就复用已有条目、不新增**，并把同内容的重复条目清掉；
索引里**生效的那条永远排第一**。所以脚本库里不会再出现
「3 条一模一样的录制、只能靠 `createdAt` 猜哪条生效」的情况。

## 生成规范（决定脚本是不是真能跑过）

### 操作序列必须按前端真实交互逻辑写

**脚本不是「打开页面就断言有数据」的模板套用。** 生成前先读被测页面组件源码，
弄清**数据什么时候才出来**：

- 有的列表页**进页不自动查询**，必须**先选筛选项再点「查询」**才发请求；
- 有的按钮要先填必填项才解禁；
- 有的筛选是级联 / 受控组件（选了 A 才加载 B 的选项）。

操作链必须与页面逻辑一致：`选筛选项 → 点查询 → 等加载结束 → 断言结果`，
**漏一步就是假失败**。断言等**真实查询完成**（loading 消失 / 表格行出现，
expect 显式超时），禁止假设进页即有数据；「请先选择筛选条件」这类空态提示
本身可以作为断言对象（验证页面初始行为正确）。筛选控件用对应操作：
下拉 `selectOption` / 点选项、**日期走日历面板（见下一节，不能 `fill`）**、
级联按依赖顺序逐步选；
**选项值从源码或页面实际选项取，不凭空编**。

**筛选项必须用「查得到数据的那组条件」，不是页面默认值。**
本轮实测的坑：数据阶段查出「7/20+8/20 有数据」，浏览器阶段却用了页面
默认条件（当天 / D / time），查询命不中 → 表格全是「暂无数据」→
被误判成「接口 401 / 前后端签名不一致」。**用页面上真实存在的筛选条件
组合，并把它写进用例的 `actions`**（见 `browser-cases.json` 的
`actions`：要写「指标类型=客群 → 分行=深圳罗湖支行 → 点查询」这种
可执行序列，不能只写字段名）。

### 请求体的枚举值传**英文枚举码**，不传中文显示串

**传中文不报错，但结果是错的** —— 后端常这么写：

```java
String propType = "monthDay".equals(reqVo.getPropType()) ? "月日均" : "时点";
```

传「月日均」→ 条件不匹配 → **静默落成「时点」** → 结果集换了个口径，
页面看起来只是「没数据」，很容易被误判成接口问题。

所以请求体里枚举类字段（名字以 `Type` / `Cd` / `Code` / `Enum` / `Mode`
/ `Flag` 结尾）**一律传英文枚举码**：`propType: "monthDay"` 或 `"time"`。

**两处都会被机器拦，但只有这两处**：

- **浏览器脚本** —— `save_browser_script.py` 静态拦下「枚举字段传中文字面量」的脚本；
- **`review/ab-cases.json` 的请求体** —— 前置检查（开跑前与收工都查）按**错误级**拦下，
  版本回归测试与早期探针都吃这份清单。这个接口确实收中文时，在用例里写
  `allowChineseEnum: true` + `allowChineseEnumReason`（**原因必填**）。

**逐步模式（回退）下插件拦不到** —— 逐步模式由宿主 agent 直接点页面，插件拿不到
操作过程，这两条规则退化成「靠人/靠模型自觉」。所以走逐步模式时，日期与枚举这两处
要自己在证据里核对：截图里输入框的日期是不是用例写的那天、请求参数是不是枚举码。

### 每条用例都要有自己的入参与自己的断言

上一轮实测：**8 条客群用例共用同一段脚本**，8 张截图字节只差几百字节，
8 条却全记「通过」。原因有三层，**都在执行侧**：

1. **入参写死** —— `openPage(indicator, tabName)` 只收两个参数，支行与对比范围
   写成了**全局常量**「深圳罗湖支行」：

   ```ts
   // ❌ 8 条 run() 打开的是同一家支行 → 同一屏 → 同一张截图
   const 变量_支行 = "深圳罗湖支行";
   const openPage = async (indicator, tabName) => {
     await chooseIndicatorType(indicator);
     await chooseTab(tabName);
     await chooseSelect("branch", 变量_支行);   // ← 全局常量
   };
   ```

   ✅ **公共函数要把「哪一家机构、哪个口径」做成参数**，由每条 `run()` 传自己的值：

   ```ts
   const openPage = async (indicator, tabName, branchName, compareScope) => {
     await chooseIndicatorType(indicator);
     await chooseTab(tabName);
     await chooseSelect("bbkId", compareScope);
     await chooseSelect("branch", branchName);   // ← 每条用例自己的支行
   };
   await run("客群-愉康-排名3/4", "...", "...", async () => {
     await openPage("客群", "专业支行", "深圳愉康支行", "同综支");
     // 断言必须是**这家支行自己的那句结论**
     await expect(page.getByText("整体获客表现不及预期")).toHaveText(/不及预期/);
   }, ...);
   ```

2. **探索结果没进执行** —— 探索阶段其实已经抓到过不同结果（愉康支行「不及预期」、
   科苑支行「不均衡」），但只写进了探索笔记。**探索到的差异化必须变成脚本入参**，
   否则「查过了」与「验过了」是两回事。

3. **断言过宽** —— 四选一的正则任何一屏都能命中：

   ```ts
   // ❌ 要验「表现一般」，却用覆盖四种结论的正则 → 任何画面都通过
   await expect(page.getByText(/整体获客表现(较好|一般|不均衡|不及预期)/)).toBeVisible();
   ```

   ✅ **断言必须落到本用例期望的那句话**（期望写在清单的 `expected` /
   `assertion` 里，脚本里出现同一句文案）：

   ```ts
   await expect(page.getByText(/整体获客表现不及预期/)).toBeVisible();
   ```

**插件会拦在哪** ——

- **注册时**（`save_browser_script.py`）：两条用例的脚本体一模一样、或断言同一批
  文本而期望不同 → **硬拦，不写宿主索引**；
- **收工门禁**（`preflight_check.py --finish`）：清单里「页面 + 筛选入参 + 改动点」
  相同而期望不同 → **错误级点名**。

**豁免** —— 确实只能看同一屏时，在其中一条用例里写 `sharedScreenReason` + 原因
（**只写 true 不算**）。

### 断言必须落到**真实文本** —— 这是最容易糊弄过去的一环

**只断言「区域渲染了」= 没验到分支。** 本次实测的教训：

```ts
// ❌ 这样写：接口不是 401 就算通过，话术分支一条都没验到
if (allDenied(calls)) throw new UnverifiableError("...401...");
if (!/存量及增量/.test(txt)) throw new Error("未渲染「存量及增量」区域");
```

上面这段断言的是**区域标题**，不是**那句话变成什么样**。结果就是：
话术改了 7 个分支，脚本只验到了「页面能打开」。

**要断言响应体 / 页面上的那句话本身**：

```ts
// ✅ 从响应体里取 comment 字段做正则匹配
const commentOf = async () => {
  const res = apiBodies[apiBodies.length - 1];
  const body = await res.json();
  return body?.result?.commentQueryRespVO?.stockComments?.comment || "";
};

await run("客群-同组3支行-第2名→表现一般", "/CLDD/BranchIndexAna", "screenshots/c2.png", async () => {
  await pickGroup(); await clickQuery();
  // **截图前先等数据加载完、再滚到改动点** —— 否则拍到的是空列表或没改动的画面
  await page.waitForLoadState("networkidle", { timeout: 8000 });
  await page.getByText("表现一般", { exact: false }).first().scrollIntoViewIfNeeded({ timeout: 5000 });
  const c = await commentOf();
  if (!/，表现一般/.test(c)) throw new Error("话术未命中「表现一般」: " + c);
});
```

**三条硬要求**：

1. **每条验收标准一条用例** —— 场景清单的来源是 **PRD 的验收标准**，
   不是「受影响页面」。同一页面上的多个分支要**各占一条用例**；
2. **断言取真实文本** —— 从**响应体字段**或**页面上的具体文字**里取，
   不要断言区域标题、元素数量这类「结构存在」；
3. **「无法判定」不得合并用例** —— 数据拿不到时，**每条场景各留一条**、
   各自记「无法判定 + 原因」。合并成一条宽泛断言的后果是：
   **将来数据通了也验不出分支差异** —— 脚本里根本没有那个断言。

### **前置断言不许用页面标题 / 壳文案** —— 这一条单独拎出来说

**「进到页面了」不等于「业务可用」** —— 上一轮脚本的第一条断言是
「页面标题里有『中台导航』」，那是个**壳文案**，任何一页都能满足。
它有两个害处：

1. **它不证明页面可用** —— 真被重定向到 `/404`「无权限」时，
   这条壳断言要么超时、要么在另一个页面上也成立，**两种都把整批用例带偏**；
2. **它会把环境问题伪装成功能失败** —— 页面根本没渲染出来，
   断言失败被记成「未通过」，读者看到的是「功能坏了」。

所以前置断言只许用**能证明业务页面真的加载出来的信号**：

| 可以 | 不可以 |
|---|---|
| 业务区关键容器可见（表格、卡片、指标块） | 页面标题 / 面包屑 / 「中台导航」这类壳文案 |
| 关键业务文本出现（如「存量及增量」「话术」） | 通用框架元素（logo、侧边栏、页脚） |
| 请求已返回 200 且响应体里有业务字段 | 「页面上没有报错弹窗」这种消极断言 |

**再叠一层登录态哨兵**（模板的 `assertLoginState()`）：命中 `/404`
「无权限」「未登录」就抛 `UnverifiableError` 记「无法判定」，
**这是环境问题，不是功能失败**，也不该消耗「修 1 次重跑 1 次」的名额。

源码看不准的交互（如动态弹窗时机、只读日期面板、label 关联的 radio），
**生成阶段**可用 `browser_snapshot` 实际探一次页面确认 ——
**探索发生在生成期，执行期仍零模型决策**。
**测什么**以 test-plan / 本轮验收标准为准，**操作怎么走**以前端源码为准。

#### 探索 → 执行：两段式，不许混在一起

**探索阶段**（逐步操作宿主浏览器，只准摸，不准判）：

- 目的只有一个：搞清控件真实交互（怎么开面板、怎么按 label 选 radio、
  下拉怎么搜、翻页在哪）；
- **不判定任何用例结论**（不写「通过 / 未通过 / 无法判定」）；
- **不产出** `evidence/browser-test.json`；
- **截图不进** `evidence/screenshots/` —— 要留就落 `review/evidence/explore/`，
  **探索截图不是证据**。

**执行阶段**：探索一结束就生成脚本 → save → execute → finalize，
**不许「探索完就地跑用例」**（那样得到的证据不能复跑、也没有脚本留档）。

**遇到阻力就地逐步修补 = 走偏了** —— 这些阻力恰恰是脚本模式的适用场景：

| 阻力 | 写进脚本 |
|---|---|
| 快照 `ref` 频繁失效 | `page.getByRole` / `getByLabel` / `page.getByText`，**不用快照 ref** |
| 日期控件只读 | `await page.locator('input[readonly]').click()` + `page.waitForSelector('.calendar-cell')` |
| radio 要按 label 文本点 | 先语义定位 label/radio，等 wrapper `visible`，受控 `click({ force: true })`；随后断言真实 `input` `toBeChecked()`，不能只点完就算通过 |
| **antd 浮层 / radio wrapper / 离屏节点** | 按「语义定位 → visible → force → 唯一可见节点坐标 → 业务断言」；不要在多个同文案节点里盲点，也不要只断言结构出现 |
| 弹窗 / toast 挡主体 | `await expect(locator).toBeHidden()` 之后才截图 |
| **下拉只列前 N 项**（默认 10 个，目标不在里面） | 展开后**先输入关键字过滤**再点选：`await page.getByRole('combobox').fill('罗湖')` → 等选项过滤 → 再点那一项 |
| **换机构 / 换条件后话术或数据没刷新** | 换完条件必须**重新断言内容**（机构名、数值、话术文本）；页面若没刷新 → **判失败**，不要沿用上一轮的断言 |
| **刷新 / 打开页面后首点超时** | 先 `await expect(locator).toBeVisible({ timeout: 10000 })` 等目标元素出现再点，别在渲染完成前点 |
| **元素 visible 但 click 超时 / unstable** | 先 `await expect(locator).toBeVisible({ timeout: 10000 })` 确认可见，再受控使用 `await locator.click({ force: true })` 绕过命中稳定性检查；force 只绕过命中检查，**不放宽点击后的业务断言**，结果不对仍判未通过 |

### antd 浮层（Select / DatePicker）：点击超时不是 bug，是结构

**antd 的浮层 DOM 可能挂在 `body` 末尾**，并保留 `-9999px` 的离屏定位节点；
同文案 radio 也可能同时有 wrapper 与隐藏 input。**离屏副本不是业务节点**：
必须先筛出唯一可见节点，再操作。Playwright 对离屏/动画中节点的稳定性与视口检查
会失败，但可见副本通常可先走受控 force。

本次实测的三个现象，同一个根因：

| 现象 | 根因 |
|---|---|
| `browser_click` 下拉框超时 `waiting for element to be visible, enabled and stable` | 浮层节点离屏 / 位置在动画中，可操作性检查过不去 |
| `page.locator('#date').click()` 30 秒超时（元素文案已 resolve） | 命中了离屏的那份节点 |
| 日历单元格报 `Element is outside of the viewport`；`boundingBox` 返回 `x:-9999, y:-10009, w:0, h:0` | 拿到的就是那个离屏节点 |
| 同一元素 `getBoundingClientRect()` 却返回 `{x:110.9, y:99, w:185, h:32, vis:"visible"}` | **真正显示的是另一个节点** —— 按坐标点才对 |

**脚本里按这个顺序写**：

```ts
// ① 语义定位，先等可见；visible 不等于业务成功
const date = page.getByLabel("日期");
await expect(date).toBeVisible({ timeout: 10000 });

// ② 受控 force 只绕过命中稳定性检查，不放宽后续断言
await date.click({ force: true });
const picker = page.locator(".ant-picker-dropdown:visible");
await expect(picker).toHaveCount(1, { timeout: 10000 });

// ③ 单元格也必须唯一可见；有多个同文案节点时不要盲点第一个
const cell = page.locator(".ant-picker-cell-in-view:visible").filter({ hasText: /^24$/ });
await expect(cell).toHaveCount(1, { timeout: 10000 });
await cell.click({ force: true });
await expect(date).toHaveValue(/24/); // 真实业务状态

// ④ force 仍无法命中时，只对唯一可见节点取真实坐标
const box = await cell.boundingBox();
if (!box || box.x < 0 || box.y < 0 || box.width <= 0 || box.height <= 0) {
  throw new Error("日期单元格不是唯一可见节点");
}
await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
await expect(date).toHaveValue(/24/);
```

radio 必须点 wrapper，再断言 input 的选中状态（`checked` / `toBeChecked()`）：

```ts
const radio = page.getByRole("radio", { name: "启用" });
const wrapper = page.locator("label.ant-radio-wrapper:visible").filter({ has: radio });
await expect(wrapper).toHaveCount(1, { timeout: 10000 });
await wrapper.click({ force: true });
await expect(radio).toBeChecked();
```

**别做的事**：

- **别直接给日期控件赋值** —— `fill('#date', '2026-11-29')`、
  `evaluate` 里写 `.value = ...` 再派发 `input`/`change`，**都无效**：
  antd DatePicker 是**受控组件**，值会被回滚成默认值（本轮实测：设
  `2026-11-29` 被回滚成 `2026-12-02`），于是脚本以为日期设对了，
  实际查的是另一天的数据。`save_browser_script.py` 会静态拦下这种写法
  （**只在脚本模式**；逐步模式插件拿不到操作过程，拦不了，见上文「两处都会被机器拦」）；
- **别用「点不动就判失败」** —— 那是**脚本的问题**，不是页面的问题；
  按上面 ①→④ 顺序换写法；
- **别在页面里派发 ``mousedown`` + ``click``** —— 能点开，但那是
  **绕过 Playwright 可操作性检查**的写法，元素状态不对时也会「点成功」，
  后续断言全不可靠。只在 ①→③ 都不行、且已确认坐标对应可见节点时
  才用 ④（坐标点击）；
- **别把「点不开」记成「这条用例未通过」** —— 那是假失败。

**目标日期不在当前可见月要先翻月**；**未来日期是
`ant-picker-cell-disabled`，点不动** —— 要点过去的日期。

**探索阶段（逐步操作）同样适用** —— 逐步模式下遇到 antd 浮层点不动，
**先确认拿到的是不是唯一可见节点**（``getBoundingClientRect().x`` 是不是负的几万），
再按同一顺序用坐标点击；不派发 DOM 点击。

### 探索阶段（逐步操作宿主浏览器）的两个限制

- **没有 Node 能力**：探索截图必须用 `browser_run_code_unsafe handler(page)`，
  直接 `await page.screenshot({ path: "D:/绝对路径/review/evidence/explore/01.png" })`。
  **不写 `node:fs`、不写相对路径**；每批探索 2–3 条，集中截图。
  （正式 `.spec.ts` 由 Playwright 跑，**那里**的动态 import 才可用 —— 两处别混淆。）
- **宿主内置浏览器长时间不就绪**（连续几次报「内置浏览器未及时就绪」）：
  这是**宿主环境**的问题，不是脚本的问题 —— 记一笔、隔一会儿再试，
  别把整轮时间耗在反复重试上。

### 宿主脚本格式的硬约束（违反会被 save hook 拦下）

**这张表是全集** —— `save_browser_script.py` 校验不过时会把同样的清单
一起返回（不用靠试错一条条摸，「脚本只能修 1 次」）：

| # | 规则 |
|---|---|
| 1 | **恰好一个 `test(...)` 块**；收尾 `});` **独占一行、且是全文最后一个非空行**（宿主剥壳取「第一个 `test(` 行 → 全文最后一个 `});` 行」，写结果 JSON 的代码必须放在 test 块**内部**） |
| 2 | 头部只保留 `import { test } from "@playwright/test";`；**其他静态 import 一律不写** |
| 3 | 要 Node 能力用**动态 import**：`const fs = await import("node:fs");` —— 动态 import 合法，不要误改成静态 import；`require` 不存在 |
| 4 | **单动作 `timeout` 与 `setDefaultTimeout` / `setDefaultNavigationTimeout` 只接受 1–15000ms 的纯十进制数字**；不接受 0、数字下划线（`15_000`）、变量或表达式；默认超时不得省略 |
| 5 | **`waitForTimeout` 只接受 0–1000ms 的纯十进制数字**；同样禁下划线、变量与表达式 |
| 6 | 禁常量/空条件及无退出路径的**无界循环**：`while(true)`、`while(1)`、`do...while(true)`、`for(;;)`、`for(; true;)` 等 |
| 7 | **屏幕宽度元数据必写**：`// cmb-browser-panel-width: 1920`（桌面默认 **1920×1080**）；要仿真移动设备才加 `// cmb-browser-device-viewport: 390x844@3.000`。宽度确实要改的，补一行 `// cmb-browser-panel-width-reason: <为什么>` |
| 8 | **页面视口必须显式设成 1920×1080**：`await page.setViewportSize({ width: 1920, height: 1080 })` —— 面板宽度元数据只管宽度，**视口高度没人管**；不设的话页面按宿主窗口随手给的高度排版，测出来的布局与用户工位上的不是一回事 |
| 9 | **断言的期望值不许是占位假数据**（`test` / `demo` / `示例` / `xxx` / `待补充`…）—— 能跑不等于验到了东西；变量值同样是占位假数据时整条用例等于没验 |
| 10 | 变量行必须单行字面量：`const 变量_xxx = "值"; // 变量-显示名`（字符串或字符串数组；执行前按整行替换传参）。**业务输入才做变量**（搜索词、单号…）；路径、baseUrl 这类用普通 `const` |
| 11 | 要用 `test.step` 必须写 `await test.step("名字", async () => {...})` —— 行首裸 `test.step(` 会被宿主误当成 test 包装剥掉 |
| 12 | 注入可用的对象：`page` / `browser` / `context` / `expect`（playwright/test 的） |
| 13 | **通用 locator 必须做多命中静态检查**：`.ant-spin-spinning`、`button` 等可能匹配多处；按页面结构精确限定（如按钮 role + name、唯一容器后代），确有按序取元素意图时显式用 `.first()` / `.last()` / `.nth(i)`，不能放任严格模式因多命中失败 |
| 14 | 禁 `dispatchEvent` 合成 click；`getByRole("button", ...)` 必须带非空 `name` |
| 15 | 每条 `run(...)` 必须独立有业务断言：真实文本、字段值、选中态或 URL；只有 `toBeVisible` / `toBeHidden` / `toHaveCount` 属于弱断言，不能判通过 |
| 16 | **日期控件不能直接赋值**：`fill('#date', ...)`、写 `.value`、派发 `input`/`change` 一律不行 —— antd DatePicker 受控，值会被回滚成默认值；改成**点开日历面板 → 点 `td[title="目标日期"]` 的格子 → 断言输入框的值已变** |
| 17 | **请求体里枚举字段传英文枚举码**：`propType: "monthDay"`（不是「月日均」）—— 后端把非枚举值静默落成另一个口径，不报错但结果是错的 |
| 18 | **必须有登录态哨兵**：脚本体里要同时出现「无权限 / 未登录 / 404 / unauthorized / forbidden」这类标记**和** `throw new UnverifiableError`（写在共享 helper 或用例体里都算）—— 回放上下文丢登录态时认得出这一页，别把环境问题记成「未通过」，也别卡在第一条断言上拖死整批 |
| 19 | **截图要么整页要么证明改动点在视口里**：`page.screenshot({ path, fullPage: true })` 或 `toBeInViewport()`，二选一 —— 只拍当前视口会把页面下半截永远漏在画面外 |
| 20 | **滚动了就要断言改动点可见**：有 `scrollIntoViewIfNeeded` / `scrollIntoView` 就必须有 `toBeVisible()` —— 滚动失败是静默的，断言缺失就等于拍了一张没有改动点的图 |

### 其余硬性约定

- 选择器优先 `getByRole` / `getByLabel` / `getByText`（读前端源码定），
  button role 必须给 `name`；禁脆弱 XPath / nth-child 长链。
- 等待用 expect 断言或 `waitForLoadState`；**禁长睡眠（waitForTimeout 大值）、
  禁无界循环** —— 宿主回放**没有总超时**。`save_browser_script.py` 会拦截
  非纯数字/超限的 timeout、更多无界循环形态、`dispatchEvent` 合成 click、
  无 name 的 button role 与弱断言。
- **截图前关弹窗 / 等 toast 消失**（`expect(locator).toBeHidden()`），
  画面不能挡主体 —— 与逐步模式同一口径（见 `references/browser-e2e.md`「截图」）；
  拍完靠第 7 步 `browser_snapshot` 抽查。
- 每条用例带 `page`（要完成的页面路径）与 `shot`（相对 evidence 的截图路径）。
- 路径一律**正斜杠绝对路径**（文件上传也是 —— 相对路径宿主按 workspace 解析，
  容易错）。
- **不写凭据、不做登录动作** —— 登录已由用户手动完成，脚本从已登录页面出发，
  复用宿主浏览器的会话。
- 用例失败或无法判定都**不中断后续**（run 包装的 try/catch）；用例 ≤ 10 条；
  原因 / 失败信息截断进 `reason` / `error` 字段（≤300 字符），别把整段堆栈塞进产物。

## 冒烟验证（第一次在新宿主上跑脚本模式时先做）

生成一个 3 行探针脚本（打开 baseUrl + 动态 import 写一个 JSON + 截一张图），
走 save → execute 全链路，确认：

1. `browser-test.json` 与截图真落盘（验证动态 import 在该宿主可用）；
2. 宿主脚本库 UI 里能看到「自动测试-<feature>」条目；
3. 回放结束后浏览器面板还开着、登录态还在。

动态 import 不可用时，先确认脚本是否按模板放在 `test(...)` 内、是否由 Playwright
回放；仍不可用则把受影响用例记「无法判定 + 原因」并按上限收口。不要使用
静态 import 或非标准 require 绕过，也不要拆成多个 `test()` 文件，更不要据此
绕过脚本模式。探针产物验证完就删，别混进正式证据。

## 故障对照表

| 现象 | 原因 / 处置 |
|---|---|
| save hook 报「脚本形状校验没过」 | 按 problems 修权威副本再注册；常见：多个 test 块、收尾 `});` 后还有代码、变量不是单行字面量、其他静态 import |
| save hook 报「回放安全校验没过」 | 长睡眠、非纯数字/超限 timeout、无界循环、`dispatchEvent` 合成 click、无 name 的 button role 或只有弱断言 —— **改脚本**（用条件等待与真实业务断言），**不是**回退逐步模式的理由 |
| save hook 报「直接给日期控件赋值」 | antd DatePicker 受控，填进去的值会回滚成默认值 → 改成点开日历面板点 `td[title="目标日期"]` 的格子 |
| save hook 报「枚举字段传了中文」 | 枚举字段要传英文枚举码（`propType: "monthDay"`）—— 传中文后端会静默落成另一个口径 |
| save hook 报「索引损坏」 | 宿主 `browser.json` 坏了 —— **不覆盖**，请用户检查；本轮改逐步模式（合法回退之一） |
| save hook 报「脚本库已满」 | 50 条上限且多为用户条目 —— 请用户在宿主里清理；本轮改逐步模式（合法回退之一） |
| execute 报「录制脚本不存在」 | 重新跑 save hook 拿新 fileName（旧条目可能已被清理） |
| execute 报「缺少变量 / 未知变量」 | 回放前重新读 `review/browser-script.json`；variableValues 的键必须是该文件里的 identifier，全部变量都要传 |
| execute 报「未找到 BrowserPanel 对应的 CDP target」 | 浏览器面板没停在应用页 —— 重新打开 baseUrl 再重试 1 次（计上限） |
| execute 报「当前已有回放正在执行」 | 宿主全局单并发 —— 等上一个回放结束，别并行调 |
| **回放时页面被重定向到 `/404`「无权限」「未登录」** | **回放上下文与交互面板不是同一份会话**（面板的 `accesstoken` 只覆盖面板会话）—— 这是**环境问题不是脚本失败**：脚本里要有登录态哨兵把它记成「无法判定」；整批被堵死时按 `replay-context-no-login` 记进 `browser-mode.json` 的 `fallbackType`，**不算「修 1 次重跑 1 次」的名额** |
| 回放成功但用例全「未通过」 | 多半是操作链与页面逻辑不符（漏了筛选 / 查询步骤）—— 读前端源码修脚本，最多修 1 次 |
| **截图里看不到改动点**（图正常但要验的内容不在画面里） | 截图只拍了当前视口，改动点在页面下方 —— 改用 `fullPage: true` 整页拍，或先滚到改动点再断言 `toBeVisible()` |
| **`readyEvidence.focusReached` 是 `true` 但图里没有改动点** | `scrollIntoViewIfNeeded()` 找不到目标时会静默失败 —— 滚完补 `await expect(target).toBeVisible()` |
| 回放成功但 browser-test.json 没落盘 | 动态 import 在该宿主不可用 —— 按上文记无法判定与原因；不伪造文件，不拆成多个 `test()` 文件 |
| 工具列表里压根没有回放工具 | 探测过的结论：宿主未开启内置浏览器控制（CDP）或不支持 —— 走逐步模式，不报错不空等。**没探测过不算这条** |
| 下拉浮层点开但停在 `ant-slide-up-appear-prepare` 离屏态（`-9999px`、`opacity:0`），点击超时 | 宿主 Electron 的 rAF 被节流，浮层入场动画停在准备态 —— **不是页面坏了**。处置：先等浮层可见（`await expect(page.locator('.ant-select-dropdown')).toBeVisible({ timeout: 10000 })`），仍离屏就按「唯一可见节点 + 坐标点击」归位，或先点开再 `await expect(...)` 断言浮层可见，最后按 ESC 收起并断言可见浮层数为 0 |
| 下拉是 `rc-virtual-list`，目标项不在首批 DOM 里（`querySelector` 找不到） | 虚拟列表只渲染可视区的行 —— **目标项不在 DOM 里不是不存在**。处置：先输入关键字过滤（`await page.getByRole('combobox').fill('罗湖')`），过滤后仍找不到就滚动列表再查（最多 8 次，每次滚动后重新 `getByText`），命中后断言选中项文案 |
| 回放里 `page.evaluate` 的回调拿不到 Node 侧变量 | 回调在**浏览器上下文**执行，闭包不共享 Node 变量 —— 把取值当**参数传进去**（`page.evaluate((v) => …, value)`），不要在回调里引用外层变量 |
| 固定常量签名复用到多条用例后接口静默 401 | 签名与请求体绑定 —— **一条 body 一个签名**，用 `${FILE:...}` 引用逐条算出的签名文件，不要复用常量 |
| 页面文案找不到就判「未通过」 | 先确认是不是**空态**或文案改名了 —— 页面确实没有该文案时判「无法判定 + 原因」，不要判「未通过」 |

**索引里「生效」不是自述**：`effective` 由 `browser.json` 唯一条目、执行文件与
权威副本的实际 sha256 共同证明；元数据带 `lastRegisteredAt`，同内容复用也会更新它。
复用时 `--keep N` 包含当前生效条，旧自动条目保留 N-1 条，用户脚本始终不动。

**与宿主并发的说明**：hook 写索引用 tmp+rename（与宿主同姿势），但宿主不认
插件的锁 —— 恰好同一瞬间用户在宿主 UI 里增删脚本时，至多丢一条条目，
重新 save 即可恢复。脚本库条目带 `autobizdevops:` 描述前缀，hook 只清理
自己生成的旧条目（默认保留最新 3 条），**用户录的一条不动**。
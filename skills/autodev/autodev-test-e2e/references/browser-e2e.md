# Browser E2E: scope, cases, execution, and evidence

> Path convention. `<plugin root>` and `<feature>` are **placeholders**. Replace them with literal values before execution. `<plugin root>` is the plugin's literal absolute path, using forward slashes. The plugin root is two levels above this file. `<feature>` is the current feature name. **Do not use environment variables** such as `$PLUGIN_ROOT`, `$env:PLUGIN_ROOT`, or `$FEATURE_ID`. The host rejects commands containing environment expansion with `Command forbidden: unsupported or dynamic shell syntax`.

Read this reference only when the change affects the frontend, user-visible backend output, or browser-case generation or execution.

## Scope decision

Browser verification is required when any of the following is true.

- The change affects the frontend UI.
- Backend wording, prompts, errors, response fields, or status are shown to users.
- The PRD acceptance criteria describe user-visible behavior.

Write `browser.enabled=true` in `test-targets.json`. For the second condition also write `browser.userVisibleOutput=true`. Do not skip the check just because there are no frontend changes. Set `enabled=false` only when there is no UI or visible-output change, or when the user explicitly requests no browser test. In that case write `browserTest.status="未执行"` and the actual reason in `delivery.json`.

## Impact analysis: identify the target first

```bash
python "<plugin root>/hooks/impact_analysis.py" --feature "<feature>"
```

The script extracts APIs from the backend diff, traces frontend callers and routes, and generates `review/impact-analysis.json`. A candidate with `source:"auto"` cannot be used directly as execution evidence. Complete these fields first.

- `menu` is an actionable menu path such as `人员管理 > 人员列表`.
- `buttons` lists buttons or actions relevant to the change.
- `page` is the primary display-page path.
- `displayRole` is `main` for the authoritative final display or `entry` for a card or secondary entry.
- Confirm which account can see the form, menu, and data. Pay attention to `curOrgType`, `isHead`, `orgType`, and related branches.

After completing the fields, change `source` to `agent`. When multiple pages match, identify the primary page using the page title or requirement name, independent route, historical scripts, and API prefix. A case's `page` must refer only to the primary display page. Do not mix a card entry into the same case.

Every `affectedPages` entry must be covered. An `impactKind: "collateral"` entry (`collateral: true`) is a page reached through the backend call chain, route, or proxy configuration. `prepare_test.py` appends a case for each such page after the acceptance cases. The generated case has `criteria: []`, `impactPage`, `collateral: true`, and `source: "impact"`. Every affected page must have a matching `page`, `impactPage`, or `coversPages` value. It must also have a real `assertion`, independent `data`, and seeded data. Do not bypass it with `dataIndependent`. A missing page or a single empty screenshot is blocked by preflight.

If the script cannot locate a page, do not invent one. Record the reason in `notes` and explain it under `没测到什么` in the summary.

## Case list: derive from acceptance criteria

```bash
python "<plugin root>/hooks/prepare_test.py" --feature "<feature>"
```

This generates the `review/browser-cases.json` skeleton from the PRD acceptance criteria. `browserplan` then generates the script plan or draft. Create at least one independent case for each end-to-end verifiable acceptance criterion. Expand a case with multiple `criteria` item by item. A draft case with `pending assertion` must not be registered until its assertion is filled. Do not merge different branches on the same page. If expansion exceeds 10 cases, return an explicit error and narrow or split the scope after confirmation. Never merge silently.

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

| Field | Requirement |
|---|---|
| `id/name` | Use a unique ID and name. `name` must match the corresponding `browser-test.json` case. |
| `criteria` | An acceptance-criterion ID array used for report coverage. A collateral-page case writes `[]`. |
| `impactPage/collateral/source` | The generated collateral-page case writes `impactPage`, `collateral: true`, and `source: "impact"`. `coversPages` may declare several covered pages. |
| `menu/page` | The menu path and page to complete. |
| `actions` | The concrete action order. Do not write only `验证页面`. |
| `expected` | A verifiable business expectation. |
| `assertion` | The real text, value, or response field to assert. Do not write only `区域渲染`. |
| `focus` | Text that identifies the changed location on the page. The page scrolls there before the screenshot. Pure interface-contract cases use `focusNote` instead. |
| `focusNote` | For a pure interface-contract case (`dataIndependent`), explain what it verifies and why the page has no matching change point. Use either `focus` or `focusNote`. |
| `data` | The data ID from `test-data.json`. Query before seeding. |
| `status/reason` | The four exact states are `通过/未通过/无法判定/未执行`. `无法判定` and `未执行` require a reason. |
| `dataIndependent/dataNote` | Write both fields when business data is not required and explain why. |
| `sharedScreenReason` | Write a required reason when a case must share a screen with another case. `true` alone is insufficient. |

Assertions must target actual wording, values, or status. For example, extract `comment` from a response and match it with a regular expression, or assert the specific page text. Element counts, section headings, and an interface response that is merely not 401 do not prove business success. When data is missing, record each scenario as `无法判定`. Do not merge separate scenarios into one broad case.

The case list and `delivery.json` `scenarios` must cover each other, as must the list and chapter 3 of the report. Self-checks identify cases that were omitted, executed without screenshots, whose screenshots are missing, or whose results are absent from the list.

## Choosing between the two modes

Record control friction before choosing a mode. An Ant Design overlay mounted under `body` may have an off-screen `-9999px` copy. A radio button is usually clicked through its wrapper and its business state is in `input.checked`. Use this order: semantic locator, wait for visibility, controlled force, coordinates of the single visible node, then the business assertion. Do not dispatch DOM clicks or assert only that text appears.

**Probing is mandatory and must be the first step.** Call `inAppBrowser_list_recordings` once or confirm that replay tools exist. The presence of step-click tools does not imply script replay capability.

- If a list is returned, including an empty list, set `recordingTools=true` and use script mode.
- If the tool explicitly reports that it is unavailable, set `recordingTools=false` and use stepwise mode.
- Probe at most once. Do not keep changing modes after the choice.

You cannot choose a mode without probing. The probe result determines the mode. When replay tools exist, generate one script, register it, and let `inAppBrowser_execute_recording` execute all cases. Do not make stepwise decisions during execution. When no replay tool exists, choose stepwise mode as the initial mode selection.

When replay tools exist, only three fallback reasons are valid. One script fix followed by one rerun still fails, the save hook reports a corrupt index or a full script library, or the replay context has no login session (`replay-context-no-login`). The last case means that the host-created replay context is not the same session as the interaction panel and the page is redirected to an unauthorized page. Control difficulty, missing data, and script validation failure are not fallback reasons.

### Mode record

Write `review/evidence/browser-mode.json`.

```json
{
 "mode": "stepwise",
 "recordingTools": false,
 "probe": "call inAppBrowser_list_recordings",
 "probeResult": "tool unavailable",
 "fallbackReason": "",
 "fallbackType": ""
}
```

When falling back despite available tools, `fallbackReason` is required and `fallbackType` must be one of `script-retry-exhausted`, `index-corrupt`, `library-full`, or `replay-context-no-login`. Retain the generated `browser-script.spec.ts`. Script mode requires both `review/browser-script.spec.ts` and `review/browser-script.json`.

## Shared prerequisites

1. Complete the entire data flow in this node for every scenario. The order is page exploration, `只读查`, seed only after a miss, query again with the filters, and record evidence. Data is not considered seeded by an earlier stage. Querying and seeding both occur in the `test.e2e` node.
   - Log in and open the page first. Record the actual request and visible options in `pageRequest` and `filterOptions`.
   - Run `只读查`. Seed only after a miss.
   - Query again with the same filters after seeding. `filterQuery` and `filterRows` must show a match.
   - Write evidence to `review/evidence/data-probe.json` and the data definition to `review/test-data.json`.
   - Approve seeding and cleanup separately. The flow is `plan → user runs approve(seed) → run → verify() when needed → user runs approve(cleanup) → cleanup → status`. Only the user may run `approve` in a terminal TTY. The agent must not call `approve` or fill in approval. See `data-execution.md` for the command.
   - In a shared database, add only marker-tagged rows. Never edit or delete existing rows or change DDL. Clean up exactly by marker and record the deleted-row count. See `data-factories.md`.
   - If data is unavailable because it is `不可造`, `缺写入口`, `缺口径模板`, or `环境无数据`, record the case as `无法判定 / 未执行` with a reason. Do not substitute an empty-page screenshot.
2. Start the backend and frontend with `start_service.py`. Do not execute when the address is unreachable.
3. Open `baseUrl` in the host browser. In script mode, keep the panel on the application page so the CDP target can be matched.
4. Ask the user to log in manually once and reuse that session. Do not guess passwords, request tokens, or bypass login. If the page lands on `/404` or shows `无权限 / 请先登陆财富W+`, request a usable login state immediately, either by manual login or a login link with `accesstoken`. Do not repeatedly investigate an unauthorized page. During the wait, use `record_e2e.py --pause` and `--resume` so the wait is excluded from the E2E budget.
5. If the user has not logged in, record the related case as `无法判定` with reason `人工完成`, and write `manualSteps`.
6. Record the browser stage with:

```bash
python "<plugin root>/hooks/record_e2e.py" --feature "<feature>" --start
python "<plugin root>/hooks/record_e2e.py" --feature "<feature>" --end
```

When `review/evidence/e2e-budget.json` reaches `remainingSeconds: 0`, stop the remaining cases and register each unexecuted case with `--skipped-case`.

```bash
python "<plugin root>/hooks/record_e2e.py" --feature "<feature>" --end --skipped-case "<case name or id>"
```

The cases then appear in `review/evidence/skipped-tests.json` under `cases`, with `reason` set to budget exhaustion and `blockedBy` set to `code:budget-exceeded`.

## Script mode

Read `<plugin root>/skills/autodev/autodev-test-e2e/references/browser-script.md` first. It contains the complete template, host format, interaction style, and troubleshooting table.

### Exploration and execution

The exploration phase discovers real interactions such as date panels, radio labels, searchable dropdowns, cascades, and pagination. It does not judge cases and must not write `browser-test.json`. Store exploration screenshots under `review/evidence/explore/`. They are not evidence. Use `browser_run_code_unsafe handler(page)` with an absolute path and do not import `node:fs` or write a relative path. Capture two or three exploration shots per batch.

```ts
async (page) => {
  await page.screenshot({ path: "D:/proj/.autobizdevops/features/F-1/review/evidence/explore/01-radio.png" });
  await page.screenshot({ path: "D:/proj/.autobizdevops/features/F-1/review/evidence/explore/02-picker.png" });
}
```

After exploration, generate the script once, register it, and replay it. Do not run cases immediately after exploration or make stepwise decisions during execution. Encode control friction in the script with `getByRole`, `getByLabel`, `getByText`, `waitForSelector`, real completion waits, toast waits, and the Ant Design force or coordinate approach described by `browser-script.md`.

### Register and replay

1. Complete `browser-script-plan.json`, the draft, frontend source, and exploration results, then write `review/browser-script.spec.ts`. The host requires one file with multiple cases. Put multiple `await run(...)` calls inside one `test(...)`. Do not split the cases into multiple `test()` files.
2. Register it.

   ```bash
   python "<plugin root>/hooks/save_browser_script.py" --feature "<feature>"
   ```

   If `ok=false`, fix the listed `problems`. A non-empty `missing`, `extra`, or duplicate-case list is a hard failure. The host index and script library are left unchanged. Allow one script fix and at most one registration or replay. Only the three fallback reasons above permit a fallback.
3. Read `review/browser-script.json` again immediately before replay. Use its `fileName` and `variableValues` with `inAppBrowser_execute_recording`; do not rely on memory or an old record. Variable keys are identifiers, and every variable must be passed.
4. Write `review/evidence/browser-test.json` one case at a time. A failure must not stop later cases. Every result includes `focus` and `shotReview`.
5. After replay, use `browser_snapshot` to inspect the real result, remove unsuitable screenshots, and run:

   ```bash
   python "<plugin root>/hooks/prune_shots.py" --feature "<feature>" --keep-explore
   python "<plugin root>/hooks/finalize_browser_evidence.py" --feature "<feature>"
   python "<plugin root>/hooks/evidence_check.py" --feature "<feature>"
   ```

   Always include `--keep-explore`. Without it, `prune_shots.py` deletes the exploration directory. Exploration shots document how filters were discovered and remain outside the evidence set. Whether a shot is evidence is controlled by `browser-test.json` `shotReview`.

If the target page does not match, reopen `baseUrl` and retry once within the same limit. Record an honest `未通过` or `无法判定` result when the limit is exceeded.

Registration generates `browser-script.json` and `browser-script-cases.json`. `missing` means a listed case is absent from the script. `extra` means a script case is not listed. Both must be empty. `finalize_browser_evidence.py` checks `plannedCases`, `scriptCases`, and `results` for missing, extra, and duplicate cases, then checks the registration record, host index, execution file, authoritative copy, and hashes. Any mismatch returns non-zero and leaves `browser-test.json` unchanged.
The browser script validator checks `waitForLoadState`, `outsideClick` overlay handling, and the final `readyEvidence.focusReached` value. It accepts a `fullPage` screenshot or a `toBeInViewport()` assertion with visibility. It does not accept an empty `payload`, a `pendingDecision`, or a result that only changes `total/passed/failed/skipped/blocked` counts. `preflight_check.py`, `finalize_browser_evidence.py`, and `evidence_check.py` must all complete before the report is refreshed. Screenshot files are retained under `screenshots/` and are checked by SHA-256. The `kept` list from `prune_shots.py` must not include an unreviewed shot.

## Stepwise mode (initial choice or valid fallback)

Use stepwise mode only when probing confirms there is no replay tool or when one of the three valid fallback reasons is recorded.

1. Start the service and open `baseUrl`.
2. Follow each case's `menu` and `actions`, and test only listed scenarios.
3. Judge the real result against `expected` and `assertion`.
4. The user performs login manually. Wait once and record `manualSteps`.
5. Record insufficient permissions as an environment conclusion, not an automatic feature failure.
6. For page data, query before seeding. Record `无法判定` or `未执行` with a reason when blocked.
7. Write `browser-test.json`, then run `finalize_browser_evidence.py` and `evidence_check.py`.

Do not click outside the case list or add cases after exploring.

## Unauthorized pages use `无法判定`, never `未通过`

The `我的首页` route is currently unavailable to the `RB0906 总行财富顾问` role. The page shows `无权限 / 请先登陆财富W+`, while `/my_page/org-mid-query` is reachable and returns three branches with `midProductCommentRespVO` set to null.

Lack of a page entry for a role is an environment conclusion.

- Set the case status to **`无法判定`**, never `未通过`.
- Write the role and symptom in `reason`, for example `当前岗位 RB0906 无「我的首页」路由权限`.
- A role with access is required to cover the page. The plugin cannot request an account for the user, so record the limitation honestly.

Keep permission failure separate from empty business data. Both still require an honest environment or data reason.

## Screenshot requirements

For every screenshot, write the page being completed in `page` and scroll to the changed location in `focus`. Keep the relevant list, detail, or result visible. Close or avoid dialogs, modals, tours, overlays, drawers, expanded side panels, toasts, floating tips, cookie or privacy banners, loading skeletons, spinners, and developer tools covering the page. If an obstruction cannot be closed, use another view. Do not use the obstructed shot as evidence and explain the limitation in the summary. The plugin checks only file existence, decodability, and dimensions. Do not write an obstruction declaration into the artifact.

### Screenshot framing

Use one of the following two approaches. Capture the full page, or prove that the changed location is in the viewport.

```ts
// ① Full-page screenshot
await page.screenshot({ path: EVIDENCE_DIR + "/" + shot, fullPage: true });

// ② Prove that the change point is in the viewport
await expect(page.getByText(focus).first()).toBeInViewport();
```

If `focus` is below the viewport, call `scrollIntoViewIfNeeded()`, then verify `toBeVisible()` as well. The `save_browser_script.py` check requires either `fullPage` or `toBeInViewport()` plus visibility.

### Screenshot files and hashes

Each case requires its own screenshot path. Do not deduplicate by path. If four cases cover one page, use four paths such as `c1-group.png` through `c4-group.png`. The screenshot SHA-256 is checked against the case path and must be recalculated when the file changes. When data is empty, record `无法判定 + reason` instead of claiming success.

### Explain `sharedScreenReason`

When two cases intentionally share one screen, write the reason explicitly.

| Situation | Required record |
|---|---|
| Each case has a distinct path | `path()` is enough. |
| A case reuses a path | It must satisfy the content-hash rule. |
| Several cases share a path | Write `sharedScreenReason: "<reason>"`. |
| A `通过` case shares a path | Explain why the same page proves the case. |

An empty string or `true` alone is not an exemption. If a screenshot cannot prove the case, write the case as `无法判定` with a reason. If the page has no data, record `environmentdata` or the more specific blocker.

### Do not use screenshots as a case shortcut

As of 2026-12-24, eight cases are expected. Every case needs a planned action, a screenshot path, and a distinct case result. Use the preflight, registration, and evidence checks to validate the list. A case's `page` must be the page under test.

```json
{"id": "C13", "name": "客群-愉康支行-排名3/4",
 "actions": ["指标类型=客群", "对比scope=同综支", "分行=深圳愉康支行", "点查询"],
 "expected": "整句话术含\"不及预期\"", "assertion": "不及预期"}
```

Exploration must not fabricate case data. Write the real `actions` and `frontendFilters` discovered during exploration before generating and executing the script.

When two cases verify different fields on the same screen, write `sharedScreenReason` with a meaningful explanation. For example:

```json
{"name": "客群-罗湖-fieldA", "sharedScreenReason": "两条用例验的是同一屏里的两个field，页面筛选条件本就相同"}
```

Use real data. If data is unavailable, record `无法判定 + reason`; do not record `通过`.

### Overlay cleanup

Before every screenshot, close overlays and confirm that the visible overlay count is zero. Use the close button, `closeOverlays()` (ESC plus the visible-count check), or the pattern in `references/browser-script.md`. If ESC closes the page instead of the overlay, use the visible close button and verify that no overlay remains. A shot with an open overlay cannot support `通过`.

### Data and focus requirements

| Requirement | Check |
|---|---|
| Real data | Wait for `networkidle`, then wait for the skeleton or loading state to disappear. |
| Changed location | Call `scrollIntoViewIfNeeded()` for `focus`, unless this is a pure interface case with `focusNote`. |

`focus` must identify the changed location, such as a label or field. Explain why a page has no matching change point for an interface case and set `dataIndependent: true` with `focusNote`.

```json
{
 "id": "C2",
 "name": "导出interface超限返回 400",
 "data": "",
 "dataIndependent": true,
 "dataNote": "纯interface契约用例，不依赖业务data",
 "focusNote": "改动只在interfaceresponse里，page上没有对应改动点；screenshot只留作environment证据"
}
```

Use exactly one of `focus` and `focusNote`. Preflight rejects a case that has neither or both.

### Pin the browser-test evidence to the current Git head

Write the Git head in `review/evidence/browser-test.json`.

```json
{
 "gitHead": "dace704",
 "capturedAt": "2026-12-01T19:49:17",
 "cases": [...]
}
```

Compare `gitHead` with the current repository head. If they differ, confirm which revision was tested. Do not write an artifact that claims a different HEAD. Check it with `git rev-parse --short HEAD` and record the check.

### Page readiness evidence

An empty page or a page with only a header is not a successful data case. For a `通过` result, write `readyEvidence`.

```json
"readyEvidence": {"ready": true, "overlayClosed": true, "focusReached": true}
```

- `ready` confirms the page is loaded and the requested result is present.
- `overlayClosed` confirms no overlay blocks the result.
- `focusReached` confirms the changed location was reached.

The finish check rejects a `通过` result without this evidence. Never write `通过` while any value is false. For a genuine interface-only case, set `readyEvidenceNotApplicable: true` and provide `readyEvidenceNotApplicableReason`. A reason is required. A `dataIndependent: true` case is the interface-only exception.

### Require real data

Any page or result that depends on business data must show real data in the relevant row or field. Write the visible count in `dataRows`. A dependency-data case must have `dataRows >= 1`. Zero rows are a preflight failure unless the case is `dataIndependent`.

When data is unavailable, inspect the required filter and the page field, confirm the page filter, and classify the blocker as missing data, a missing writer, a missing template, or environment data. Record `无法判定 / 未执行 + reason` instead of an empty-page screenshot. An interface case that has no page-data dependency must set `dataIndependent: true`, `dataNote`, and may omit `dataRows`.

### Interpret page data in a fixed order

Use this order: HTTP status, data content, and page result.

- `200 + success:true + result:null` means the interface succeeded but returned no data. Check the real page result and the default filter before deciding.
- A page request returning 200 while the page shows 401 or unauthorized means the interface conclusion and page conclusion differ. Fetch and record the real status.
- A statement that both says `200` and says the page is 401 is contradictory. Do not record it in the evidence.

### Screenshot review and cleanup

For each result, finish the `shotReview` object after inspecting the screenshot.

```json
"shotReview": {
 "case": "人员分页第 2 页",
 "shot": "screenshots/list-p2.png",
 "page": "/staff/list",
 "scenario": "第 2 页列出 10 条真实人员data",
 "observed": "表格显示第 2 页 10 条记录，含姓名、工号与status列",
 "matchesScenario": true
}
```

`case` must identify the case ID. `shot` must be the result's screenshot file. `page` must match the result's `page`. `scenario` and `observed` must describe the actual data or field. `matchesScenario` must be a boolean. If it is false because the wrong page, wrong case, or missing data was captured, delete the result and record `未执行` or `无法判定` with a reason. A result's `page` and `focus` must match its case. Never use a screenshot from `explore/` as evidence.

Run the cleanup command with `--dry-run` first when needed, then run it for real.

```bash
python "<plugin root>/hooks/prune_shots.py" --feature "<feature>" --keep-explore
```

Delete shots whose `matchesScenario=false`. Keep `explore/` with `--keep-explore`, because those shots document discovery even though they are not evidence. The final evidence check requires every retained screenshot to have a case result.

### Prune safely

The agent must not delete screenshots merely to make `browser-test.json` pass. With `--keep-explore`, `prune_shots.py` records the number removed and the `kept` list. Review `warnings` before using `--force`. Prune only the case associated with the bad shot. A case without a valid shot must be recorded as `无法判定` or `未执行` with a reason.

## Result artifact

```json
{
 "total": 2,
 "passed": 1,
 "failed": 0,
 "skipped": 0,
 "blocked": 1,
 "cases": [
  {"name": "人员分页第 2 页", "status": "通过", "page": "/staff/list?page=2", "shot": "screenshots/list-p2.png", "focus": "工号", "dataRows": 10, "readyEvidence": {"ready": true, "overlayClosed": true, "focusReached": true}, "shotReview": {"case": "人员分页第 2 页", "shot": "screenshots/list-p2.png", "page": "/staff/list?page=2", "scenario": "第 2 页列出 10 条真实人员data", "observed": "表格显示第 2 页 10 条真实人员记录", "matchesScenario": true}},
  {"name": "昨日话术核对", "status": "无法判定", "page": "/staff/list", "shot": "screenshots/copy.png", "dataRows": 0, "reason": "environment无data，已排查写入口、permission与口径模板"}
 ],
 "manualSteps": ["登录(completed manually by the user)"]
}
```

- Case status uses only `通过`, `未通过`, `无法判定`, or `未执行`. Environment and data blockers use `未执行` or `无法判定`, not `failed`.
- `total`, `passed`, `failed`, `skipped`, and `blocked` must agree with the case list. A blocker is not a feature failure.
- Every result must be represented in `cases`. `finalize_browser_evidence.py` returns zero only when this is true. Write `manualSteps` when a user performed a step.
- A browser evidence result must include `page` and `shot`.
- A result must include `shotReview` with `case`, `shot`, `scenario`, `observed`, and `matchesScenario`. The shot must match the scenario and be cleaned by `prune_shots.py`.
- The result's `page` and focus must match the case, and `explore/` shots must not be used.
- Write `dataRows` for data-dependent cases and ensure it is at least 1. `dataIndependent` is the only exception.
- A `通过` result must include `readyEvidence` with `ready`, `overlayClosed`, and `focusReached` all true.
- Write `manualSteps` when the user completes a manual action.
- Every `未执行` or `无法判定` result must include a reason that appears in the summary.

## Contract tokens that must remain exact

Generated browser records keep the exact status values `通过`, `未通过`, `无法判定`, and `未执行`. Data records retain the six states `只读查`, `已定位`, `已造`, `缺写入口`, `缺口径模板`, and `不可造·环境无数据`. Required summary headings remain `测了什么`, `没测到什么`, `环境与前置`, and `结论`.

Evidence schemas keep `requiresUserFeedback` and its user prompt fields unchanged. Password material uses the `BEE_ENC_COMMON_` marker or an environment-variable reference.

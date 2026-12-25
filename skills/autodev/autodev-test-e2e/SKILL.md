---
name: autodev-test-e2e
description: "End-to-end verification node for the Test stage (test.e2e). Treat user-visible output as one capability and verify scenario/case design, business-data exploration and query-before-seed/cleanup, page-filter reconciliation, mode detection, script authoring/registration/replay, screenshots, result reconciliation, and evidence collection. Use when test.e2e is enabled for browser E2E and data-driven verification. Not for: deciding scope/plan, starting services, unit/version-regression tests, API-to-database assertions, or acceptance decisions."
license: MIT
---

# autodev-test-e2e

## Responsibility and boundary

This is a dependency-closed `test.e2e` node. Keep case design, data exploration/seed/cleanup, script authoring/replay, screenshot review, and result reconciliation in one node and session. Do not split it into separate data or browser nodes.

Do not decide scope or plan, compile, start services, run targeted unit/version-regression tests, write API-to-database assertions, decide acceptance, or write the `dev.test` five-section summary. `test.prepare` starts and registers services.

Use literal absolute values for `<plugin root>` and `<feature>`. Do not use environment expansion. Run one command at a time without `cd ... && ...`, pipes, or `2>&1`. Read `flow.json` with `flow_sections.py`. Full command rules are in `<plugin root>/skills/references/command-execution.md`.

| Reference | Content |
|---|---|
| `<plugin root>/skills/autodev/autodev-test-e2e/references/env-resources.md` | Shared-resource probing, six business-data states, two artifacts, shared DB and warehouse rules |
| `<plugin root>/skills/autodev/autodev-test-e2e/references/data-execution.md` | Declarative data engine, approval boundary, MySQL/HTTP examples, and recovery |
| `<plugin root>/skills/autodev/autodev-test-e2e/references/data-factories.md` | Marker rules, encrypted references, and ClickHouse/warehouse rules |
| `<plugin root>/skills/autodev/autodev-test-e2e/references/browser-e2e.md` | Impact analysis, case fields, modes, and screenshots |
| `<plugin root>/skills/autodev/autodev-test-e2e/references/browser-script.md` | Script template, format, registration/replay, and failures |

## Inputs and outputs

| | Artifact |
|---|---|
| Read-only input | `review/test-context.json`, `review/test-targets.json`, `review/test-scope.json`, `review/impact-analysis.json`, `review/evidence/env-probe.json`, and services started by `test.prepare` and registered in `review/processes.json` with runtime data in `review/evidence/runtime-config.json` |
| Output | `review/browser-cases.json`, `review/test-data.json`, `review/evidence/data-probe.json`, `review/evidence/browser-mode.json`, `review/evidence/browser-test.json`, `review/browser-script.spec.ts`, `review/browser-script.json`, `review/evidence/screenshots/`, `review/evidence/explore/`, and temporary scripts under `review/script/` |

Only read-only probe results establish shared-resource readiness. Query before seed. User performs seed approval in a terminal TTY; the agent must not approve on the user's behalf. Probe first. Script mode requires script artifacts. Reconcile cases and results in both directions. Use the four result states `通过 / 未通过 / 无法判定 / 未执行`.

Read `review/test-context.json` and `review/test-scope.json` first. If `testNodes.test.e2e=skipped`, do not run this node.

## 0. Entry and exit

```bash
python "<plugin root>/hooks/update_checkpoint.py" --feature "<feature>" --checkpoint test_e2e_in_progress
python "<plugin root>/hooks/prepare_e2e.py" --feature "<feature>"
```

`prepare_e2e.py` or `prepare_test.py --stage e2e` creates the case skeleton, script plan/draft, and `review/prepare-gaps-e2e.json`. It does not overwrite existing cases, run tests, or start services.

### 0.1 Confirm login before consuming budget

The order is strict: start services → open `baseUrl` → confirm usable login → begin timing and data work. If the page lands on an unauthorized page such as `/404?sysid=...`, stop and request a usable login from the user through the host browser or an `accesstoken` link. Do not spend the E2E budget troubleshooting that page.

Pause timing while waiting:

```bash
python "<plugin root>/hooks/record_e2e.py" --feature "<feature>" --start
python "<plugin root>/hooks/record_e2e.py" --feature "<feature>" --pause
python "<plugin root>/hooks/record_e2e.py" --feature "<feature>" --resume
```

Without login, mark affected cases `无法判定` with reason `登录需人工完成`, record `manualSteps`, and stop waiting after one attempt.

### 0.2 Finish gate

Run the finish gate before advancing the checkpoint:

```bash
python "<plugin root>/hooks/preflight_check.py" --feature "<feature>" --finish
```

`check_all` validates the four links between case, data, page filters, and result. It reports all missing artifacts, missing `frontendFilters.pageStep`, mismatched case/result ranges, and screenshot/result mismatches at error level. Fix every returned item together, then rerun. Do not advance on a nonzero exit. This gate does not stop services. Keep them alive through the `dev.test` finish check.

After it passes:

```bash
python "<plugin root>/hooks/update_checkpoint.py" --feature "<feature>" --checkpoint test_e2e_done
```

Follow `${pluginPath}/skills/references/ui-continuation-guide.md`, report cases/data/scripts/results, and open the next conversation for `test.review` or `dev.test`. Do not call the next node here.

## 1. Shared resources and business data

Write `type/name/howToCreate/check/probe` for each DDL, ES-index, Kafka-topic, or similar resource to `test-targets.json.envResources`, then run:

```bash
python "<plugin root>/hooks/env_probe.py" --feature "<feature>"
```

Readiness comes only from read-only `review/evidence/env-probe.json`. If unavailable, stop and ask the user to create it through the pipeline. Probe at most twice. Affected cases become `无法判定 / 未执行 + 原因`. Do not mock, create resources for the user, or fabricate a pass. Credentials belong only in `probe.env`.

Enumerate every data scenario before processing. Each data-dependent case, including a collateral page from `impact-analysis.json` (`impactKind: "collateral"` / `collateral: true`), is a separate scenario.

1. Give every scenario its own data item (`D1/D2/...`). Cases may not share a `data` ID.
2. For every item execute page-filter discovery → read-only query → seed only when missing → query again with filters → record evidence. Never stop after the first item.
3. Collateral pages also require data and may not use `dataIndependent` to bypass it.
4. Query before seed. Never classify a blank page as “no data” without checking.

Record `pageRequest`, visible `filterOptions`, and `frontendFilters` with `field/value` as database values, `param/pageValue` as page request values, `label` as the displayed Chinese text, and `pageStep` as an executable page action sequence. Include different institution/date/definition parameters so script generation does not fall back to defaults. Record `query/rows/anchor` or `seed/marker/cleanup` and `filterQuery/filterRows` in `review/evidence/data-probe.json`, with `filterRows > 0` for a data-backed case.

Use only these six business-data states: `只读查`, `已定位`, `已造`, `缺写入口`, `缺口径模板`, `不可造·环境无数据`. Add only marker-tagged rows to shared databases, never modify/delete existing rows or DDL. Clean exactly by marker and record deleted rows.

Temporary query/seed scripts always live in `<feature dir>/review/script/`. The runtime config is authoritative for the database and port. Compare it to `test-targets.json.dataSources`; mismatch fails planning, uncertainty is reported without guessing. The engine validates that declared `frontendFilters` map to written fields and values.

Use the declarative engine as `plan → user approve(seed) → run → verify (if needed) → user approve(cleanup) → cleanup → status`. Only the user in a TTY may approve. Verify the user's claim with:

```bash
python "<plugin root>/hooks/test_data.py" --feature "<feature>" --project-dir "<project absolute path>" status
```

Empty `approvals`/`runs`/`execution` means no seed ran. Without approval/run evidence, do not conclude `不可造·环境无数据`, `缺写入口`, or `缺口径模板`.

## 2. Case design

Derive cases from PRD acceptance, affected pages, and backend user-visible output. Each `browser-cases.json` case has `id/name/criteria/menu/page/actions/expected/assertion/focus/data/status/reason`.

Create a case for every affected and collateral page. Create one case per independently verifiable acceptance criterion and branch. Split more than ten cases into rounds. Match `actions` to that data item's `frontendFilters[].pageStep`. Data-dependent cases use an independent `data` ID. Pure API-contract cases use `dataIndependent: true`, `dataNote`, and `focusNote`. `focus` identifies the changed text on the page. `assertion` must name real text, response fields, or status.

Recheck cases, data exploration, and `pageStep` in this node after every edit. If actions change, revalidate data and rewrite filters/probe evidence before finalizing.

## 3. Browser execution

### 3.1 Detect mode first

Call `inAppBrowser_list_recordings` once, or confirm `inAppBrowser_execute_recording`/`inAppBrowser_list_recordings` availability. Do not choose a mode without this probe:

- With replay capability, use script mode. Generate and register with `save_browser_script.py`, then ask the host to replay via `inAppBrowser_execute_recording`.
- With no capability, use the selected step-by-step fallback.
- Legal fallback with a replay tool is limited to one script repair and rerun that still fails, a corrupt/full script index, or `replay-context-no-login`. Missing data or difficult controls are not fallback reasons.
- Script mode requires both `browser-script.spec.ts` and `browser-script.json`.
- Record `mode`, `recordingTools`, `probe`, and `probeResult` in `browser-mode.json`. A fallback also records `fallbackType` and `fallbackReason`.

A replay context without login is an environment fact, not script failure. Detect the unauthorized page, throw `UnverifiableError`, and record `无法判定`. Static script validation rejects a script with no login sentinel.

### 3.2 Explore then execute

Exploration learns controls only. It does not decide cases or write `browser-test.json`. Put exploration screenshots in `review/evidence/explore/`. The execution phase generates and registers the script once. Use stable locators such as `getByRole` or `getByLabel`, wait for filtering to complete, and assert real text/fields/status/URL in each independent `run(...)`. Do not use shell/title text as a prerequisite. Use real business elements or response fields. Start services, open `baseUrl`, ask the user to log in once in the host browser, reuse the session, never request a password/token, and record `manualSteps`. Pause budget while waiting.

### 3.3 Register, replay, and screenshots

Run `record_e2e.py --start` and `--end`. Read `references/browser-script.md`, register with `save_browser_script.py`, reread `fileName` and `variableValues` from `review/browser-script.json` before replay, inspect the page, and run `finalize_browser_evidence.py` after replay.

Every result has `page` and `shot` and one of `通过 / 未通过 / 无法判定 / 未执行`. `无法判定` and `未执行` require `reason`; environment/data issues are not `failed`. Wait for rendering, close dialogs/overlays/toasts/loaders, and ensure open dropdowns/calendars close before screenshots. Either use `page.screenshot({ path, fullPage: true })` or assert the changed point `toBeInViewport()`. After scrolling, assert `toBeVisible()`. Record `readyEvidence` (`ready`, `overlayClosed`, `focusReached`). Every screenshot result records `dataRows`, and data-dependent cases need at least one row.

Record `shotReview` as `case/shot/page/scenario/observed/matchesScenario`. Remove mismatches with `prune_shots.py --keep-explore`; retain exploration shots. Content-hash duplicate screenshots are error-level unless an unpassed case gives a required `sharedShotReason` with an explanation. Set references before pruning. Judge in fixed order: HTTP status, business-data emptiness, then authentication. Keep the three 401 categories distinct.

### 3.4 Unique input and assertion per case

Pass each discovered institution/date/definition into the script as a parameter. Assertions must target the expected sentence for that case, not a broad regex that matches any screen. Do not copy one script into multiple cases. Registration blocks identical script bodies or identical assertion groups for different expectations. Finish checks block identical page/filter/change-point entries with different expected results. When a truly shared screen is unavoidable, one case may carry `sharedScreenReason` and an explanation. If real data for a branch is unavailable, record `无法判定 + 原因` rather than broadening an assertion to pass.

## 4. Reconcile and collect evidence

Reconcile cases with `browser-test.json` and script cases. `missing` or `extra` makes save fail and must not change the host index. Each case must execute and retain a screenshot within the report scope. A broken case↔data↔page-filter↔result link is error-level at `preflight_check.py --finish`.

This node owns `browser-cases.json`, `test-data.json`, `data-probe.json`, `browser-mode.json`, `browser-test.json`, `browser-script.*`, screenshots, and exploration evidence. It does not write the `dev.test` summary. Review belongs to `test.review` and acceptance/closeout to `dev.test`.

## Retry and closeout limits

| Blocker | Limit | Closeout |
|---|---|---|
| Replay-capability probe | 1 | Choose from the result |
| Manual login | 1, at most 10 minutes | Record `manualSteps` and `无法判定`; pause timing |
| Browser script | Repair once, rerun once | Record the real result; no-login replay is a legal fallback |
| E2E budget | 3600 seconds, paused time excluded | Stop remaining cases and register each in `skipped-tests.json` with reason `E2E 阶段预算耗尽` and `blockedBy: ["code:budget-exceeded"]` |
| One case | 300 seconds by default | Record timeout/block and inspect service before the next case |

## This skill does not cover

Do not decide scope/plan, create shared resources, start services, run targeted unit/version-regression tests, write `verification.json`, decide acceptance, or write the `dev.test` summary. Hand those to the corresponding node or state `本轮未覆盖 + 原因`.

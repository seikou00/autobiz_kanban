---
name: autodev-test
description: "Manual Test-stage orchestrator and documentation index. The board splits Test into five independent nodes: test.prepare, test.runtime, test.e2e, test.review, and dev.test. This skill remains the manual full-Test controller and compatibility entry. Use when manually running preparation, targeted tests, E2E verification, code review, acceptance closeout in order, or reading node skills and options. Not for: long-term CI regression engineering, pure contract tests, redaction, migrations, or query-performance tests."
license: MIT
---

# autodev-test

## Goal and boundary

Verify **this release's changes**, not a permanent regression system. Create deterministic data, make real HTTP calls, validate JSON Schema contracts, reconcile persistence with raw SQL, verify affected pages in a browser, collect evidence, and decide each acceptance item.

Do not mock the application or database. Mock only third-party systems the project does not own. Never create a fake shared resource or a fake green result because a shared table, index, or topic is missing. Evidence must match the current workspace and affected code must be reverified.

This skill is a manual controller and index. It does not execute node details. The board chain is the recommended path. For a manual full run, dispatch each node in order.

`<plugin root>` and `<feature>` are placeholders. Replace them with literal values, not `$PLUGIN_ROOT`, `$env:PLUGIN_ROOT`, or `$FEATURE_ID`. Run one command at a time. The host rejects `&&`, `||`, `;`, pipes, `2>&1`, and redirection in Test-node commands. Read `flow.json` with `flow_sections.py`. Full rules are in `skills/references/command-execution.md`.

## Five Test nodes

| Order | Board node | Skill | Checkpoints | Responsibility/artifacts |
|---|---|---|---|---|
| 70 | `test.prepare` | `autodev-test-prepare/SKILL.md` | `test_in_progress` → `test_prepare_done` | Scope/impact, test plan/gaps, read-only resource probe, node selection, compile/build and service hosting, `test-scope.json`, `test-plan.md`, `prepare-gaps.json`, `impact-analysis.json`, `env-probe.json`, `processes.json`, `compile.txt` |
| 71 | `test.e2e` | `autodev-test-e2e/SKILL.md` | `test_e2e_in_progress` → `test_e2e_done` | E2E case design, query-before-seed/cleanup, mode probe, script/replay, screenshots, and reconciliation, with `browser-cases.json`, `test-data.json`, `data-probe.json`, `browser-mode.json`, `browser-test.json`, `browser-script.*`, and screenshots |
| 72 | `test.review` | `autodev-test-review/SKILL.md` | `test_review_in_progress` → `test_review_done` | Optional code review through `hooks/run_review.py`, `review/review.json`, `review/summary.json`, `CODE_REVIEW.md`, and intermediate `review.html` |
| 73 | `test.runtime` | `autodev-test-runtime/SKILL.md` | `test_runtime_in_progress` → `test_runtime_done` | Targeted unit and optional version-regression tests using the services from prepare, `unit-test.json`, and optional `differential-test.json` |
| 74 | `dev.test` | `autodev-test-verify/SKILL.md` | `test_verify_in_progress` → `test_done` | API-to-database verification, acceptance decisions, evidence self-checks, optional extra evidence, final report, five-section summary, and service stop |

Nodes pass artifacts and running services on disk. `test.prepare` starts services and `dev.test` stops them after the finish check. Intermediate nodes use `summary:false`; only `dev.test` returns the five-section summary.

Temporary query/seed scripts always go under `<feature dir>/review/script/`, never the repository. Repository files change the workspace digest and invalidate `verification.json`.

The order is compile and host services, then E2E against those services, then optional review and targeted runtime tests, then acceptance and closeout. `autodev-test-data` and `autodev-test-browser` are now internal E2E references, not registered skills. Code review is an independent optional node and differs from the final `dev.test` review evidence.

## User context and node selection

The board runs `test.prepare` → `test.e2e` → `test.review` → `test.runtime` → `dev.test`. Each node advances its checkpoint and follows `${pluginPath}/skills/references/ui-continuation-guide.md`, then the user opens a new conversation from the next enabled board node. `test.e2e`, `test.review`, and `test.runtime` may be enabled or skipped with a reason. `test.prepare` and `dev.test` are required.

Store the selection in `review/test-context.json.testNodes`:

```json
{
  "testNodes": {
    "test.e2e": {"state": "enabled"},
    "test.review": {"state": "enabled"},
    "test.runtime": {"state": "enabled"},
    "options": {
      "test.runtime": {"ab": "enabled"},
      "dev.test": {"extraEvidence": []}
    }
  }
}
```

Do not ask for light/standard/deep. `test.runtime.ab` is `enabled | skipped | required`, with `abReason` when skipped. `dev.test.extraEvidence` is `changed-line-coverage | test-effectiveness`. A skipped optional node is `{"state":"skipped","reason":"..."}`. Missing/invalid selection is an explicit gap. A custom template fixes its node set at creation and does not ask again.

The main agent must write all user context to `review/test-context.json` before dispatching any stage agent. This includes front/backend URLs, token method, **signature method and key source**, launch command, environment, database, and seed requirements. Subagents receive only the absolute path. If the file is absent, they must write `未提供 + 要谁补` and never guess.

For manual dispatch, use one task subagent per stage, strictly serial for stages 2–5. Stage 1 may use up to three read-only preparation agents in parallel. Prompts must include the absolute skill path, read/write artifact boundary, absolute context path, and expected return shape: conclusion + artifact paths + real gaps. Verify every returned conclusion before storing it. If a subagent is unavailable, run serially and record `未走子代理` in `review/evidence/`.

## Correct closeout order

```text
start services → probes → tests/version regression → refresh probe
→ preflight_check --finish (zero issues) → refresh report → stop services
```

Keep services alive through finish checks. The final summary must contain five sections under the contract: `测了什么`, result, `没测到什么`, `环境与前置`, and `结论`. Each node reports real evidence and real gaps. Do not use a passing node to hide an unexecuted or indeterminate node.

## Node closeout gates

Before `test_done`, validators require:

- `review/evidence/verification.json` must be valid JSON with a permitted outcome and `pass`. `incomplete`, `blocked`, and `pending` are not pass.
- `review/evidence/commands` must contain actual commands, phases, and exit codes. An empty `{"outcome":"pass"}` is invalid. A nonzero exit code cannot accompany `outcome=pass`. If a whole class truly does not apply, write `review/evidence/not-applicable.json` with the reason.

`dev.test` is locked in `skipPolicy.lockedNodes`. There is no skip route. If a test is not performed, record the real gap in evidence and summary.

## Retry and budget discipline

No new information means no repeated attempt. Environment probes, manual login, start commands, reruns, browser scripts, seed operations, artifact completion, and summary rewrites follow the limits in the node skills. The unified pipeline default is 5400 seconds, E2E is 3600 seconds, and manual login/seed approval waits no longer than 10 minutes. Preserve executed evidence and record skipped work.

## Done when

Scope is limited to this release. Untested, unexecuted, and indeterminate items have actual reasons. Unit tests have a new report, exit code, and `total>0`. APIs have Schema, error paths, raw SQL reconciliation, and deterministic isolated data. Browser cases match acceptance, data, filters, results, and screenshots. Version regression, acceptance, trustworthy verification, runtime checks, and self-checks are complete when applicable. A zero-diff comparison with empty business data is not validation. 401 is classified as token expiry, signature mismatch, or ordinary unauthorized. Every data scenario has independent `data` ID, probe/seed record, and page-filter evidence, including collateral pages. Every screenshot has `shotReview`, consistent page/change-point identity, and no orphan or explore screenshots in evidence. Temporary configuration is restored with `restoredSha256`, the finish check ran before service stop, and the final report and `dev.test` summary are returned.

## Out of scope

Do not use this controller for API-only contract testing, complete redaction/synthetic data, database migrations, query-performance work, cross-team contracts, or a permanent CI regression system. State `本轮未覆盖 + 原因` when such work is outside this run.

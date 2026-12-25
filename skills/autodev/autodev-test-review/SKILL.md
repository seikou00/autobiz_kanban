---
name: autodev-test-review
description: "Code-review node for the Test stage (test.review). Run hooks/run_review.py against uncommitted changes and produce review/review.json, review/summary.json, CODE_REVIEW.md, and an intermediate report. Optional node that may be skipped in testNodes with a reason. Use when test.review is enabled. Not for: changing business code, starting services, unit or version-regression tests, end-to-end verification, API-to-database assertions, acceptance decisions, or the five-section summary."
version: v1.0
---

# autodev-test-review

## Responsibility

**Only perform code review.** Call `hooks/run_review.py` to scan workspace changes and produce review results, a summary, and an intermediate report. This is the optional `test.review` board node (`test_review_in_progress` → `test_review_done`), after `test.e2e` and before `test.runtime`.

**Do not** change business code, start services, run targeted unit or version-regression tests, perform E2E verification, write acceptance decisions or the `dev.test` five-section summary, or stop an existing service.

`<plugin root>` and `<feature>` are placeholders. Replace the root with the plugin's literal absolute path and the feature with its literal name. Do not use `$PLUGIN_ROOT`, `$env:PLUGIN_ROOT`, or `$FEATURE_ID`. The host rejects environment expansion with `Command forbidden: unsupported or dynamic shell syntax`.

Run one command at a time. Test-node commands must not use `cd ... && ...`, pipes, or `2>&1`; the host rejects compound syntax. Read `flow.json` with `python -X utf8 "<plugin root>/hooks/flow_sections.py" --feature "<feature>"` rather than guessing its shape with `python -c`. Full rules are in `<plugin root>/skills/references/command-execution.md`.

## 0. Node entry and exit

Advance the entry checkpoint idempotently:

```bash
python "<plugin root>/hooks/update_checkpoint.py" --feature "<feature>" --checkpoint test_review_in_progress
```

**Read `testNodes` from `review/test-scope.json` first:**

- If `test.review` is `skipped`, this node must not run. The board bridges the skip, so end this turn.
- If it is absent or `enabled`, run the review below.

## 1. Run code review

```bash
python "<plugin root>/hooks/run_review.py" --feature "<feature>"
```

- By default scan uncommitted workspace changes, including index, working tree, and untracked files. Add `--repo "<repository root>"` for a repository root or `--files <a,b>` for selected files.
- Artifacts are `review/review.json` (raw result), `review/summary.json` (summary), `CODE_REVIEW.md` (human report), and `review.html` (intermediate page refreshed by `dev.test` for the final version).
- Read existing results only. Never hand-write or fabricate `review/review.json` or a passing conclusion. If `run_review.py` fails or has no reviewable changes, report its output truthfully.
- Rule scope comes from `board_core/review/review_config.json`. Do not change business code.
- The end of `run_review.py` prints the file path, template, and registration command for the remaining `dev.delivery` summary. Follow that output and the `dev.delivery` section of `<plugin root>/skills/SUMMARY-CONTRACT.md`. `dev.test` submits the section. This node only supplies review results and the reminder.

## 2. Complete the node

```bash
python "<plugin root>/hooks/update_checkpoint.py" --feature "<feature>" --checkpoint test_review_done
```

After the checkpoint advances, follow `${pluginPath}/skills/references/ui-continuation-guide.md`. Output the review conclusion and artifacts, remind the user to return to the project UI and open the Feature, and tell them to open a new conversation for `dev.test` from the next board prompt. Do not call the next node skill in this conversation.

## 3. Skip this node

- At preparation, record `{"state": "skipped", "reason": "<reason>"}` at `review/test-context.json.testNodes.test.review`, then rerun `prepare_test.py --stage scope`. A missing reason is an error from `testselection` / `preflight.check_test_selection`.
- There is no runtime skip entry. The board's skip button and `skip_node` registration were removed. The preparation decision controls execution. If the node is reached with `testNodes.test.review=skipped`, end the turn without changing the decision.
- The reason is stored in `workflowSkipReasons` as `{"test.review": "<reason>"}`. Report six-section rendering as `本轮按节点决策未做代码检视（原因…）`, keeping an explicit skip distinct from “no file was found”. Always write the reason.

### 3.1 Output when skipped

An intentional skip and no reviewable files are different. The report must distinguish them:

- Intentional skip: the `dev.delivery` summary and node output say `本次未做代码检视` and include the reason from `review/test-context.json.testNodes.test.review.reason` or `workflowSkipReasons["test.review"]`. Do not claim that the workspace was clean or was not a Git repository unless that is the actual fact, and do not fabricate review results.
- No files found: quote `run_review.py`'s `review/summary.json` result where scope is `clean` or `unavailable`. Do not rewrite or beautify it.

A skipped node still submits the `dev.delivery` section. Write `本轮未做代码检视及原因` and register it:

```bash
python "<plugin root>/hooks/collect_summary.py" --feature "<feature>" --node dev.delivery
```

Do not run `run_review.py` or manually advance `test_review_done` after a skip. Preparation selection (`apply_test_selection.py`) writes the skip checkpoint and `dev.test` can still close the stage.

## This skill does not cover

Do not determine test scope or plans, generate E2E cases/data/scripts, probe shared resources, seed data, start services, run targeted unit/version-regression tests, execute browser E2E, decide acceptance, or write the five-section summary. Hand those responsibilities to `test.prepare`, `test.runtime`, `test.e2e`, or `dev.test`.

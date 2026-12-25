---
name: autobizdevops
description: "Organize the complete project delivery lifecycle into four independently startable stages: biz, dev, test, and ops."
version: v1.4.0
---

# Core operating principles

- The repository root is the single entry point and is divided into `biz`, `dev`, `test`, and `ops`. When the user requests the full chain, continue `biz -> dev -> test -> ops` by state without repeatedly asking about internal stage changes. Pause only for a material ambiguity, a real solution trade-off, external authorization, or an irreversible operation. When the user requests one stage only, report after that stage and do not ask whether to continue.
- Run Specs, Design, and Plan in the main session by default and investigate local questions directly. Use `Explore-autodev` only when the scope is clear and independent lookup has value. Run an independent Design review only when requested or for a high-risk change. Keep one focused semantic Plan review, then re-review according to impact. Run Code through the fixed Workflow.
- Start every Python script with `python -X utf8 <script.py>`. This is equivalent to `PYTHONUTF8=1` and works on Windows, macOS, and Linux. Do not run bare `python <script.py>` or rely only on `PYTHONIOENCODING`.
- **Run one command at a time**. Do not combine commands with `cd <directory> && <command>`, add an ad-hoc pipe or `2>&1`, or use other compound syntax. The host rejects these forms with `Command forbidden: unsupported or dynamic shell syntax`. Re-run the command in a single-command form instead of retrying the rejected form. Write script paths as absolute paths (`"<plugin-root>/hooks/xxx.py"`). See `<plugin-root>/skills/references/command-execution.md`.
- **Every completed node must return a summary**. After a node reaches its `done` checkpoint, write its section to `<FEATURE_DIR>/summaries/<node id>.json` using the shape and rules in `SUMMARY-CONTRACT.md`. `update_checkpoint.py` returns `summaryRequired` with the missing section, file, and required shape. `hooks/stop_summary_gate.py` blocks a round that lacks the summary, so treat this as a gate.

## Directory and path conventions

`<plugin-root>` and `<feature>` are placeholders. Before execution, replace `<plugin-root>` with the literal absolute plugin path using forward slashes. Replace `<feature>` with the current feature name. **Do not use environment variables** (`$PLUGIN_ROOT`, `$env:PLUGIN_ROOT`, `$FEATURE_ID`). The host rejects environment-variable expansion with `Command forbidden: unsupported or dynamic shell syntax`.

### Repository directories

| Directory | Purpose |
|---|---|
| `autobiz/` | Biz-stage skills, including requirement clarification and PRD generation |
| `autodev/` | Dev/Test skills, including planning, coding, review, unit tests, verification, E2E, and test verification |
| `autoops/` | Ops skills for CI/CD pipelines and archiving |
| `templates/` | Standard artifact templates distributed inside stage skills for generating `PRD.md`, `proposal.md`, `specs/**/*.md`, `design.md`, and `PLAN.md` |

## Entry conventions

### User interaction protocol

Before any skill uses `request_user_input`, it must first read and follow `${pluginPath}/skills/references/ask-user-question.md`. Business-skill questions and options remain valid. Stage gates apply only when the shared protocol says a question is necessary. The shared protocol controls tool fields, question count, Other handling, automatic continuation, and text fallback.

The following are the direct entry points for the `autobizdevops` workflow. All Biz, Dev, Test, and Ops work must enter through these unified skills. Each entry routes its child skills by checkpoint and does not allow a child skill to bypass admission.

Use the independent `/autobizdevops-rollback` skill for cross-cutting rollback. Its state handling, artifact cleanup, Code-state reset, and optional source restoration are centralized in `hooks/rollback_stage.py`. Do not copy rollback logic into another workflow stage.

Use `/autobizdevops-artifact-sync` for artifact synchronization. It owns `FEATURE_API_DETAIL.md` generation, artifact upload, incremental synchronization, and retry of failed uploads. Its scripts live under that skill's `scripts/` directory. It is not a Board node and does not advance checkpoints. It does not upload automatically after a checkpoint update.

When a delivered feature has a defect or behavior needs adjustment, use `/autobizdevops-feature-fix` to locate the Feature and related artifacts, then start a standard multi-Batch repair or Lite multi-repository component repair.

### Skill mapping

| Stage | Skill | Repository file |
|---|---|---|
| autobiz | `/autobiz` | `autobiz/SKILL.md` |
| autodev | `/autodev` | `autodev/SKILL.md` |
| test node chain | `/autodev-test-prepare` → `/autodev-test-runtime` → `/autodev-test-e2e` (optional) → `/autodev-test-review` (optional) → `/autodev-test-verify` | `autodev/autodev-test-prepare/SKILL.md`, `autodev-test-runtime/SKILL.md`, `autodev-test-e2e/SKILL.md`, `autodev-test-review/SKILL.md`, `autodev-test-verify/SKILL.md` |
| autoops | `/autoops` | `autoops/SKILL.md` |

> `/autodev-test` is retained as a manual full-Test controller and documentation index for legacy habits and tests. The Board and managed workflow enter the current Test node skills directly.

### Checkpoint routing

After admission, a root entry must read the State snapshot and call `resolve_next_skill.py --json`. `/autobiz`, `/autodev`, and `/autoops` continue routing for the full workflow. `lite-v1` follows `nextAction.slashSkill` for the two Lite skills and the existing Ops skills.

During Test, enter the current node skill from `nextAction.slashSkill` in `resolve_next_skill.py --json`. On node completion, use `recommendedNextSkill`. Enter `/autodev-test-prepare`, `/autodev-test-runtime`, `/autodev-test-e2e`, `/autodev-test-review`, or `/autodev-test-verify` directly. Do not enter the legacy `/autodev-test` controller except for a manual full-Test run.

### State snapshot reads

Whenever a decision depends on the current `FEATURE_ID` checkpoint, first call the script to read `.autobizdevops/state.json`. For a known Feature, read its current checkpoint. For an unknown Feature, read the full JSON, call it `STATE`, and use `STATE.records` to select a Feature. Do not bypass the script by reading `state.json` manually.

```bash
# Known Feature
python -X utf8 "${pluginPath}/read_state_json.py" --feature "${feature}"

# Unknown Feature: read all records, then select or ask the user to select a Feature
python -X utf8 "${pluginPath}/read_state_json.py"
```

- When the user must select from candidate Features, follow `${pluginPath}/skills/references/ask-user-question.md`. Show at most three structured candidates when there are three or fewer. When there are more than three, show the complete slug list and put the three most relevant candidates in structured options. The client's Other free-text entry handles the remaining candidates. If `request_user_input` is unavailable, show the complete list and explicitly ask the user to reply with one slug. Do not advance a checkpoint without a clear selection.
- Re-run `read_state_json.py` every time the current checkpoint is needed. Do not reuse an earlier value or infer the checkpoint from `hooks.ndjson`, reports, or artifacts. The current checkpoint comes only from `read_state_json.py` and `state.json` output.

### Dynamic routing reads

All root routing decisions must use the effective workflow compiled from `${pluginPath}/board_core/board_config.json`:

```bash
python -X utf8 "${pluginPath}/hooks/resolve_next_skill.py" --json
```

- For `workflowTemplate=lite-v1`, use `nextAction.slashSkill`. After archiving, report the state only. If archive work remains, call `/autoops-archive` and continue the original iteration.
- When `workflowTemplate` is `custom-v1` (Custom), the node set is fixed when the Feature is created (the backbone plus required `test.prepare` and `dev.test`, with Test-stage E2E validation, code review, and targeted testing included according to selection): skip any unselected Test nodes for this iteration—do not ask about them or request their summaries or evidence.
- When `currentNodeId` belongs to Biz, enter `/autobiz`.
- When `currentNodeId` belongs to Dev, or the checkpoint is `prd_done` and the script selects the Dev profile, enter `/autodev`.
- When `currentNodeId` belongs to Test, or the checkpoint is `code_done`, enter the Test node skill returned by the script. Use `nextAction.slashSkill` inside a node and `recommendedNextSkill` after completion. The start point is `code_done` → `/autodev-test-prepare`, followed by runtime, optional E2E, optional review, and `dev.test` verification.
- When `currentNodeId` belongs to Ops, or the checkpoint is `test_done` or `cicd_done`, enter `/autoops`.
- Stop and ask the user to select or repair state when `ok: false`, the checkpoint is empty or unknown, or the Feature cannot be identified uniquely.

### Checkpoint update command

Advance checkpoints only with the unified script. Do not edit `state.json` or the generated `STATE.md` manually.

```bash
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint {checkpoint}
```

The static checkpoint table is not a fact source. When this document conflicts with `resolve_next_skill.py --json`, follow the script output.

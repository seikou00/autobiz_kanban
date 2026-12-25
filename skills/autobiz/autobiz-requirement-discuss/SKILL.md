---
name: autobiz-requirement-discuss
description: Biz-stage requirement clarification and formal PRD generation skill.
version: v1.4.0917
---

# /autobiz-requirement-discuss — Biz requirement clarification and PRD generation

## Artifact contract

- Artifact: `${pluginWorkspace}/${projectDir}/.autobizdevops/features/${feature}/PRD.md`
- When external material exists, also create `sources/SRC-NNN/` and `source-context.json`.

## Preparation

Read Feature state only through:

```bash
python -X utf8 "${pluginPath}/read_state_json.py" --feature "${feature}"
```

At the start of clarification, write the entry checkpoint:

```bash
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint prd_in_progress
```

When the user explicitly requests `重新 DISCUSS`, `重新讨论`, `重新分析`, or `重新梳理需求` and PRD already exists, delete that PRD and run the complete flow again.

## Implementation scope and analysis dimensions

Before analysis, read the scope already stated in the current conversation and inspect the Feature record:

```bash
python -X utf8 "${pluginPath}/hooks/implementation_scope.py" show --feature "${feature}"
```

Reuse scope when the conversation states it or the command returns `ok=true` and `source=user_confirmed`. Use the user's latest explicit adjustment. Continuing or restarting Discuss does not ask again for a confirmed scope. When no confirmed scope exists, follow `ask-user-question.md` and ask one `request_user_input` question: `本轮要实现哪些端？需求分析将按同一范围检查。` Use `implementation_scope` and options `仅前端`, `仅后端`, and `全栈（前后端）`, ordered by fit and marking the recommendation. `legacy_default` is not confirmation.

The same choice sets the scope and default analysis dimensions:

| User choice | `implementationScope` | Default dimensions |
|---|---|---|
| `仅前端` | `frontend_only` | common, business, frontend; backend interfaces are external |
| `仅后端` | `backend_only` | common, business, backend; pages/interactions are outside this release |
| `全栈（前后端）` | `full_stack` | common, business, frontend, backend, and cross-end consistency |

Do not ask separately for an analysis role. Additional user-requested viewpoints may add checks but cannot change confirmed scope or reopen the scope question.

Write a confirmed scope immediately:

```bash
python -X utf8 "${pluginPath}/hooks/implementation_scope.py" set \
  --feature "${feature}" \
  --scope "${implementationScope}" \
  --source user_confirmed
```

Add `## 当前实现范围` to `PRD.md` and record the corresponding analysis dimensions under current confirmed conclusions. Use the machine value from the table. `backend_only` also confirms no UI implementation. Run `ui_context_writer.py set-ui-required false` with a concrete `--reason` and `--decision-source user_confirmed`, then `confirm --decision-source user_confirmed` to close the UI decision as `confirmed`.

## Requirement clarification

At entry, use `write_todos` and mark each item complete. Do not skip these steps: establish requirement context, load domain knowledge, save the original snapshot, reformat the requirement, analyze, display and decide the issue list, guide the conversation and adjust the requirement, iterate until convergence, resolve pending decisions and converge the formal draft, update state, and validate.

### Establish context

Prefer Word (`.docx` / `.doc`), while Markdown, requirement notes, meeting minutes, and Feishu exports are also inputs. Extract every chapter and section according to the original directory tree. Do not assume fixed categories. Preserve the complete chapter tree, terminology, and writing style.

### Load domain knowledge

Follow `<UNIT>` reading rules. The clarification stage must read domain documents required by `deployUnit` as analysis context. Failure to read one does not stop clarification.

### Save the original snapshot

Copy original requirement files to `${pluginWorkspace}/${projectDir}/.autobizdevops/features/${feature}/prd_original/`. Save user-supplied external APIs and supplements as `SRC-NNN` under `sources/SRC-NNN/`.

### Reformat the requirement

Read `${pluginPath}/skills/autobiz/autobiz-requirement-discuss/references/prd-formatter.md` completely, then use `${pluginPath}/skills/autobiz/autobiz-requirement-discuss/references/prd_module.md` to rewrite the document into `${pluginWorkspace}/${projectDir}/.autobizdevops/features/${feature}/PRD.md`. Compare it item by item with the source for feature lists, details, fields/table rows, rules, links, copy, status, external collaboration, and acceptance. Fix omissions, weakening, or moved meaning before the next check.

Index every external API document or SQL script that constrains implementation or acceptance under `## 外部资料与实现约束`. Allocate stable `SRC-NNN` IDs and append only. Never renumber or reuse a deleted ID. Write `无` when none exists. Preserve known methods, paths, request/response shapes, errors, and timeouts in the matching FR or acceptance criteria. When sources exist, read `source-context.md` and generate `source-context.json` with its script.

### Analyze

Follow `references/analysis-guide.md`, reuse the confirmed scope and dimensions, and output only missing, unclear, or problematic items. Never invent an issue when none exists.

### Close UI scope

Read `${pluginPath}/skills/autobiz/references/ui-context.md` and use `hooks/ui_context_writer.py` to create/update `UI_CONTEXT.json`. Do not store page scope only in Markdown. The first write uses `decisionStatus=defaulted` and records pages, core interactions, loading/empty/error/success states, and visual-source type. Except for confirmed `backend_only`, show the issue list and ask the user to confirm UI scope, then write `decisionStatus=confirmed`. Do not invent capability/specRefs at PRD stage. Any page, interaction, design, HTML, or frontend-route requirement sets `uiRequired=true` and writes pages/interactions. Pure backend sets `uiRequired=false` with `notApplicableReason`. Archive user high-fidelity HTML with `ui_context_writer.py add-visual-source --source-file ...` under `feature/frontend-html/VIS`, and record missing visual input instead of fabricating a path. PRD only closes UI scope and visual sources. Specs locks `UI_CONTEXT.json`; Plan/Code consume it.

## Issue list and decisions

Use priorities P0 blocking, P1 important, and P2 optimization. Render:

```markdown
## 问题清单

| 序号 | 重要性 | 检查项 | 问题描述 | 功能定位 | 领域依据 | 优化建议 |
|------|--------|--------|----------|----------|----------|----------|
```

`领域依据` names the `<SYSTEM>` or `<UNIT>` document and original constraint, or `通用` for a purely generic rule. If every row says `通用`, redo analysis with existing entities, flows, and constraints.

When substantive issues exist, show the full list and immediately ask up to three P0 → P1 → P2 items. Do not ask whether discussion should begin. Merge new issues supplied through client Other / `其他` into the list without asking for another explanation. If no substantive issue exists, tell the user `需求检查完毕，未发现问题` and move directly to formal-draft convergence.

For each issue, show the check item, description, and suggestion. Generate 2–3 mutually exclusive options, put the recommendation first with `(Recommended)`, and do not manually add `其他`. Examples are `已明确` / `记录风险项`, `确认按建议处理` / `记录风险项`, and `确认按建议处理` / `本期不做`. If a concrete link/path/contact/config/file is required, prompt the user to type it through client Other / `其他`; do not offer empty actions such as `现在提供` or `补充说明`. Free-text supplements still need two preset options, usually `后续补充并继续 (Recommended)` and `缺少该信息前暂停`.

Use `ask-user-question.md` and `request_user_input`. Record each question, options, user choice, supplement, and confirmed decision in PRD. Process supplied files as discussion supplements. When frontend is in the analysis dimensions, register every supplied HTML filename, absolute source path, and purpose `前端页面/交互分析`.

A PRD is incrementally updated and always contains: a complete `需求摘要【核心】`, current confirmed conclusions, issue list and status including `领域依据`, pending items, assumptions/risks, dated discussion history, discussion supplements (the initial source is in `prd_original`), and `外部资料与实现约束`. During convergence, mark every confirmed and still-pending item.

## Iterate until convergence

Compare PRD to `analysis-guide.md` repeatedly. Return to analysis when P0/P1 remains. Show each result and let the user end the loop. Convergence requires an explicit user approval, a decision to defer/decline, all P0/P1 resolved with only acceptable P2, or two checks with no new substantive issue.

Before asking, show pending content, context, recommendation, alternative, and impact. Read `ask-user-question.md`, ask at most three items per round, use a short snake_case `id`, and do not set `autoResolutionMs`. Information gaps tell the user to paste concrete content through `其他`. Write the concrete decision into the requirement immediately, or under `当前已确认结论`. A user decision to defer writes `本期不做` or `二期`. A claim of possession is not delivery. Ask once more, then remove the dependency or pause if the material is still not provided.

Only a recorded concrete decision removes the pending item and `【待确认】` marker. Never self-resolve. Absorb substantive free replies without repeating the same choice. Before closeout, no pending chapter, `【待确认】`, TBD, `待补充`, `待提供`, `后续确认`, `以实际接口为准`, or `开发阶段补充` may remain. Confirm every `SRC-NNN` name, path, constraint scope, and status. Treat unavailable or unclear external contracts as information gaps. Do not update `prd_done` or validate until all items are recorded.

## Update state

```bash
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint prd_done
```

## Validation

```bash
python -X utf8 "${pluginPath}/skills/autobiz/hooks/biz_validate.py" prd --feature "${feature}"
```

A passing validator means PRD exists with the formal structure, every `SRC-NNN` snapshot and `source-context.json` is valid, checkpoint is `prd_done`, all P0/P1 and pending items are decided and written back, and all implementation dependencies are in `外部资料与实现约束`. Then read and follow `${pluginPath}/skills/references/ui-continuation-guide.md`.

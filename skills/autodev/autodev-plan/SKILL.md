---
name: autodev-plan
description: Turn confirmed behavior and technical design into tasks, real dependencies, and repository ownership, then generate and publish the Plan.
version: v4.0
---

# /autodev-plan — Delivery Plan

The main session normally executes this stage and produces one Plan input. The writer creates `plan.json`, Batches, and the human view `PLAN.md`.

## Inputs and evidence

Read proposal, specs, design, `.design-contract.lock.json`, `IMPLEMENTATION_SCOPE.json`, and `UI_CONTEXT.json`. Reuse confirmed facts. Search only relevant entry points when repository ownership or a real dependency is uncertain. Dispatch `Explore-autodev` only when independent search has value, with concrete questions, scope, and existing evidence. Stop once planning is supported.

```bash
python -X utf8 "${pluginPath}/read_state_json.py" --feature "${feature}"
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint plan_in_progress --stage "Delivery plan"
```

When input is missing, run `inspect_skill_contract.py autodev-plan --feature "${feature}" --plain` for the missing-input rule. Do not preload writer or gate source for normal execution.

## Plan input

Use `templates/plan-input.json` with `schemaVersion=autodev.plan`.

- A Task is one independently acceptable and repairable delivery slice within one repository and execution lane. Separate independent features. Shared pages, repositories, or interfaces are not merge reasons. Keep normal, boundary, permission, and failure branches for one behavior together. Do not split mechanically by file, method, assertion, or scenario count. Read `references/task-planning.md` only when a boundary is genuinely unclear.
- If deferring one behavior leaves the others independently deliverable, create one top-level `tasks[]` item per independently acceptable slice and omit `atomic`. The writer creates one Batch per item. Each item cites only its scenarios and contracts. A shared implementation belongs to one Task and consumers state the reuse point. Fill `dependsOn` only for a real earlier delivery.
- Use stable `TNNN` IDs. `outcome` describes the observable result. `workspace` is the repository logical ID. `dependsOn` contains real prerequisites only. Optional `components` records coarse ownership relative to the Git root and projects to `scope.modules`; later stages locate exact compile/test directories from source and test files. Array order is not dependency order.
- `implementationPoints` records key changes and boundaries. `testPoints` records behavior and failure paths to prove. `verification.intent` is one acceptance sentence. Avoid repeating content and do not predict implementation files, methods, commands, or Batches.
- `refs.requirements` and `refs.scenarios` cite real `specs/<capability>/spec.md#REQ-NNN` / `#SCN-NNN` and cover every scenario in this release. Fill `refs.api` / `refs.data` only when needed. Each `D-NNN` in this release has one primary delivery Task in `refs.decisions`. Other collaboration tasks may cite API/Data/Scenario. Do not shrink an existing scope to pass validation.
- Every Task explicitly has `ui`. Frontend implementation uses an object. Backend uses `null`. `uiRequired` says whether frontend implementation is needed and is independent of HTML or high-fidelity input. With no HTML use `ui.route="spec-driven-ui"`, ordinary HTML `standard-html`, high-fidelity HTML `absolute-html`.
- A page/component/interaction Task must fill `ui.pages`, `ui.interactions`, and `ui.route`. Read-only pages may have empty interactions. A pure frontend task that calls an existing interface or displays data remains frontend. Split mixed frontend/backend behavior by lane. The writer projects lane, visual source, and external source references from `ui` and Specs. Do not maintain derived fields by hand.

Without HTML, a frontend Task may use:

```json
{
  "ui": {
    "pages": ["PAGE-001"],
    "interactions": [],
    "route": "spec-driven-ui"
  }
}
```

Page IDs come from `UI_CONTEXT.json`. Do not bind a visual source unless one is real.

## Generate, review, and publish

Prepare a plan with the actual Git root:

```bash
python -X utf8 "${pluginPath}/hooks/plan_writer.py" prepare-plan \
  --feature "${feature}" --code-workspace "<ACTUAL_CODE_GIT_ROOT>" --body-stdin
```

`--code-workspace` is the real Git root. Repeat it for multi-repository plans. For one repository, `default` may be the logical ID. The writer validates references, coverage, design ownership, repository binding, and the DAG, and creates a `reviewing` plan. Fix structured errors in the input and prepare again. Do not hand-edit machine artifacts.

Use `materialized.batches[].taskIds` to confirm every Task occupies one Batch. If Tasks remain in one Batch, change only their grouping and prepare again.

Read `${pluginPath}/skills/references/review-protocol-plan.md` for one semantic Plan Critic review covering delivery boundaries, repository roles, UI/lane ownership, and real dependencies. Do not redo design exploration. After repair, review tasks and dependencies named in `reviewChanges`. Re-review all when shared requirement/design/scope changes. Reuse an existing passing conclusion when inputs are unchanged.

```bash
python -X utf8 "${pluginPath}/hooks/plan_writer.py" publish-plan --feature "${feature}"
python -X utf8 "${pluginPath}/hooks/stage_gate.py" validate --stage dev.plan --feature "${feature}"
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint plan_done
```

`publish-plan` finalizes the plan and projects `PLAN.md`; do not maintain Markdown independently. Later behavior or plan changes use Plan rollback and Code Workflow recovery. Ask the user only when behavior, a public contract, or a user trade-off changes, using `${pluginPath}/skills/references/ask-user-question.md`. Repair internal grouping and ordering yourself. Report a blocker when the same issue still fails after one repair. Summarize artifacts and verification, then follow `${pluginPath}/skills/references/ui-continuation-guide.md`.

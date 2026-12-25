---
name: autobizdevops-lite-plan
description: Clarify a lite-v1 Feature, confirm its multi-repository scope, and produce the lightweight specification and plan.
version: v1.0
---

# Lite specification and plan

Read `read_state_json.py --feature <slug>` and `resolve_next_skill.py --json`. Run only in `lite-v1` at `lite_plan_in_progress`. During planning, read code only and use file tools to write the current Feature artifact or the project glossary `CONTEXT.md`. Clarify any ambiguity that affects acceptance through the shared `skills/references/ask-user-question.md` protocol.

```bash
python -X utf8 "${pluginPath}/hooks/lite_delivery.py" inspect
```

Use the candidate repositories and session `<SCOPE>` to confirm this scope. When the state is `deferred`, run `lite_delivery.py bind` to bind `WORKSPACE_PATH` or the current directory. You may also use `bind --path <session or user-confirmed component directory or complete Git root>`. Inspect each component's code, constraints, and real validation entry point. When shared configuration must change or validation must run from a Git root, confirm that the complete Git root is bound and included in the plan.

Write `LITE_SPEC.md` in the Feature directory with `## Goals`, `## Acceptance Criteria`, and `## Repositories and Plan`. Acceptance items must be observable. The repository and plan section must list every participating `repoId`, component directory, implementation or verification-only responsibility, and validation method. Use `--repo R01` to select all bound components of a repository. For a specific component, use `--repo "R01:backend/A" --verify-only "R01:backend/B"`.

```bash
python -X utf8 "${pluginPath}/hooks/lite_delivery.py" plan --repo R01 --verify-only R02
python -X utf8 "${pluginPath}/hooks/stage_gate.py" validate --stage lite.plan --feature "${feature}"
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint lite_plan_done --expected-lite-plan-sha256 "<digest returned by plan>"
```

Run the last command separately. The platform Human Gate requests approval. If it is rejected or the digest changes, stay in the current stage. After success, report the accepted repository and component scope, then continue through the Board to `/autobizdevops-lite-code`.
